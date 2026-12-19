# Copyright (c) 2026 Real Time Enterprises, Inc.
"""The files rendered for each site: nginx config, robots.txt and compose.yml."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
import yaml

from ._data import COMPOSE_DIR, CONTENT_ROOT, SITES

if TYPE_CHECKING:
    from testinfra.host import Host


def site_dir(name: str) -> str:
    return f"{COMPOSE_DIR}/{name}"


def conf(host: Host, name: str) -> str:
    return host.file(f"{site_dir(name)}/nginx/site.conf").content_string


def compose(host: Host, name: str) -> dict:
    return yaml.safe_load(host.file(f"{site_dir(name)}/compose.yml").content_string)


@pytest.mark.parametrize("name", SITES)
def test_directories(host: Host, name: str) -> None:
    assert host.file(site_dir(name)).mode == 0o750
    nginx = host.file(f"{site_dir(name)}/nginx")
    assert nginx.is_directory
    # The container's nginx user is not root and this directory is mounted into it.
    assert nginx.mode == 0o755


@pytest.mark.parametrize("name", SITES)
def test_files_are_world_readable(host: Host, name: str) -> None:
    assert host.file(f"{site_dir(name)}/nginx/site.conf").mode == 0o644
    assert host.file(f"{site_dir(name)}/compose.yml").mode == 0o644


@pytest.mark.parametrize("name", SITES)
def test_no_unrendered_template_text(host: Host, name: str) -> None:
    for path in (f"{site_dir(name)}/nginx/site.conf", f"{site_dir(name)}/compose.yml"):
        text = host.file(path).content_string
        assert "{{" not in text
        assert "{%" not in text


@pytest.mark.parametrize("name", SITES)
def test_compose_is_valid_and_named(host: Host, name: str) -> None:
    data = compose(host, name)
    assert data["name"] == f"static-{name}"
    assert data["services"]["nginx"]["container_name"] == f"static-{name}"
    assert data["networks"]["traefik_proxy"]["external"] is True


@pytest.mark.parametrize("name", SITES)
def test_container_is_hardened(host: Host, name: str) -> None:
    svc = compose(host, name)["services"]["nginx"]
    assert svc["read_only"] is True
    assert svc["cap_drop"] == ["ALL"]
    assert svc["security_opt"] == ["no-new-privileges:true"]
    assert svc["image"].startswith("nginxinc/nginx-unprivileged:")


@pytest.mark.parametrize("name", SITES)
def test_nginx_trusts_the_proxy_for_the_client_ip(host: Host, name: str) -> None:
    text = conf(host, name)
    assert "set_real_ip_from 172.16.0.0/12;" in text
    assert "real_ip_header X-Forwarded-For;" in text


@pytest.mark.parametrize("name", SITES)
def test_healthz_is_loopback_only(host: Host, name: str) -> None:
    text = conf(host, name)
    assert "location = /healthz" in text
    assert 'if ($realip_remote_addr != "127.0.0.1")' in text


@pytest.mark.parametrize("name", SITES)
def test_the_nginx_directory_is_mounted_whole(host: Host, name: str) -> None:
    """A single-file mount would keep the old inode after Ansible replaces the file."""
    volumes = compose(host, name)["services"]["nginx"]["volumes"]
    assert f"{site_dir(name)}/nginx:/etc/nginx/conf.d:ro" in volumes


def test_atlas_options(host: Host) -> None:
    text = conf(host, "atlas")
    assert 'add_header X-Robots-Tag "noindex, nofollow" always;' in text
    assert "expires 7d;" in text
    assert "burst=60" in text
    assert "autoindex" not in text
    assert "location = /robots.txt" in text


def test_atlas_robots_txt_keeps_its_dollar_sign(host: Host) -> None:
    f = host.file(f"{site_dir('atlas')}/nginx/robots.txt")
    assert f.mode == 0o644
    assert "Disallow: /*.pdf$" in f.content_string
    assert "Disallow: /private/" in f.content_string


def test_atlas_resources_merge_over_the_defaults(host: Host) -> None:
    svc = compose(host, "atlas")["services"]["nginx"]
    assert svc["pids_limit"] == 200
    assert svc["mem_limit"] == "256m"


def test_atlas_content_is_mounted_read_only(host: Host) -> None:
    volumes = compose(host, "atlas")["services"]["nginx"]["volumes"]
    assert f"{CONTENT_ROOT}/atlas:/usr/share/nginx/html:ro" in volumes


def test_atlas_wildcards_are_built_from_tls_zones(host: Host) -> None:
    labels = compose(host, "atlas")["services"]["nginx"]["labels"]
    assert labels["traefik.http.routers.atlas.tls.certresolver"] == "cloudflare"
    assert labels["traefik.http.routers.atlas.tls.domains[0].main"] == "*.atlas.molecule.test"
    assert labels["traefik.http.routers.atlas.tls.domains[1].main"] == "*.atlas.molecule.example"
    assert labels["traefik.http.routers.atlas.rule"] == (
        "Host(`www.atlas.molecule.test`) || Host(`www.atlas.molecule.example`)"
    )
    assert labels["traefik.http.middlewares.atlas-ratelimit.ratelimit.burst"] == "100"


def test_atlas_blocks_crawlers_in_traefik(host: Host) -> None:
    labels = compose(host, "atlas")["services"]["nginx"]["labels"]
    assert labels["traefik.http.routers.atlas-blockbots.service"] == "noop@internal"
    assert labels["traefik.http.routers.atlas-blockbots.priority"] == "10000"
    assert "GPTBot" in labels["traefik.http.routers.atlas-blockbots.rule"]


def test_archive_options(host: Host) -> None:
    text = conf(host, "archive")
    assert "autoindex on;" in text
    assert "expires 30d;" in text
    assert "X-Robots-Tag" not in text
    assert "location = /robots.txt" not in text


def test_archive_has_no_robots_file_and_no_wildcard(host: Host) -> None:
    assert not host.file(f"{site_dir('archive')}/nginx/robots.txt").exists
    labels = compose(host, "archive")["services"]["nginx"]["labels"]
    assert not [k for k in labels if "tls.domains" in k or k.endswith("tls.certresolver")]


def test_archive_empty_blocklist_creates_no_blockbots_router(host: Host) -> None:
    labels = compose(host, "archive")["services"]["nginx"]["labels"]
    assert not [k for k in labels if "blockbots" in k]


def test_oldname_redirects_and_mounts_no_content(host: Host) -> None:
    assert "return 301 https://archive.molecule.test$request_uri;" in conf(host, "oldname")
    volumes = compose(host, "oldname")["services"]["nginx"]["volumes"]
    assert not [v for v in volumes if "/usr/share/nginx/html" in v]


def test_container_logs_go_to_journald_with_a_site_tag(host: Host) -> None:
    logging = compose(host, "atlas")["services"]["nginx"]["logging"]
    assert logging["driver"] == "journald"
    assert logging["options"]["tag"].startswith("static-atlas.")
