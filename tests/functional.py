# Copyright (c) 2026 Real Time Enterprises, Inc.
"""Render the role's templates and run the result for real in Docker.

Run it from anywhere: ``python3 tests/functional.py``. It needs ``uvx`` (to
fetch ansible-core 2.20) and a reachable Docker daemon (Docker Desktop is
fine). The first run pulls three small images.

What it does, on a throwaway copy of the role and throwaway names (every
container is ``static-sstest-*`` plus ``sstest-traefik``, the network is
``sstest_proxy``), so nothing real is touched:

1. Run the role's own ``tasks/site.yml`` for four sites (static with every
   option, archive-style autoindex, two redirects). That renders
   ``site.conf``, ``compose.yml`` and ``robots.txt`` and starts the
   containers. The ``community.docker`` collection is fetched for it.
2. ``docker compose config`` and ``nginx -t`` on every rendered file.
3. Test the containers directly (tests/functional/client_tests.sh): content,
   headers, robots.txt, symlinks, redirects, per-real-client-IP limits,
   bandwidth cap, /healthz.
4. Apply again and expect no changes (idempotence). Change a limit and
   expect nginx to reload in the same container, with the new limit live.
   Change a memory cap and expect the container to be recreated.
5. Run ``tasks/install.yml`` against scratch paths (``molecule-notest``
   tasks skipped) and check both drop-ins, their removal, and idempotence.
6. Start a real Traefik v3.8 and test through it over TLS (traefik_tests.sh):
   the router labels parse, every domain routes, the crawler 403 works, and
   the Traefik rate limit throttles one client but not another.
7. Remove everything it created, unless ``--keep`` is given.

It does not test ACME (there is no Cloudflare), journald (Docker Desktop has
none, so the json-file driver stands in), systemd (the daemon-reload and
journald restart tasks), or preflight (see preflight_matrix.py).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REAL = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent / "functional"
NET = "sstest_proxy"
TRAEFIK = "sstest-traefik"
CURL = "curlimages/curl:latest"
TRAEFIK_IMAGE = "traefik:v3.8"
NGINX_IMAGE = "nginxinc/nginx-unprivileged:stable-alpine"
SITES = ["atlas", "redirect", "archive", "legacy"]  # short names; real names get "sstest-"
PLAY = """---
- hosts: localhost
  gather_facts: false
  tasks:
    - name: Apply every site
      ansible.builtin.include_role:
        name: docker_static_sites
        tasks_from: site
      loop: "{{ static_sites }}"
      loop_control:
        loop_var: docker_static_sites_site
        label: "{{ docker_static_sites_site.name }}"
"""
VERIFY_PLAY = """---
- hosts: localhost
  gather_facts: false
  tasks:
    - name: Select every site, as preflight would
      ansible.builtin.set_fact:
        _static_sites_selected: "{{ static_sites }}"
    - name: Verify every site
      ansible.builtin.include_role:
        name: docker_static_sites
        tasks_from: verify
"""
INSTALL_PLAY = """---
- hosts: localhost
  gather_facts: false
  tasks:
    - name: Install host drop-ins
      ansible.builtin.include_role:
        name: docker_static_sites
        tasks_from: install
"""


class FunctionalError(Exception):
    """A check failed; the message says which."""


def docker_bin() -> str:
    """Find the docker CLI, including Docker Desktop's own location."""
    found = shutil.which("docker")
    if found:
        return found
    fallback = Path.home() / ".docker/bin/docker"
    if fallback.exists():
        return str(fallback)
    msg = "docker CLI not found"
    raise FunctionalError(msg)


class Runner:
    """Holds the scratch directory and runs every command."""

    def __init__(self) -> None:
        """Locate tools and make the scratch directory."""
        uvx = shutil.which("uvx")
        if uvx is None:
            msg = "uvx is required (it fetches ansible-core 2.20)"
            raise FunctionalError(msg)
        self.uvx = uvx
        self.docker = docker_bin()
        self.work = Path(tempfile.mkdtemp(prefix="static-sites-functional-")).resolve()
        self.out = self.work / "out"
        self.www = self.work / "www"
        self.failures: list[str] = []
        with socket.socket() as sock:  # a free local port for Traefik's 443
            sock.bind(("127.0.0.1", 0))
            self.verify_port = sock.getsockname()[1]

    def run(self, args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
        """Run a command, capture its output, optionally raise on failure."""
        proc = subprocess.run(args, capture_output=True, text=True, check=False)  # noqa: S603
        if check and proc.returncode != 0:
            msg = f"{' '.join(args[:4])} failed:\n{proc.stdout}{proc.stderr}"
            raise FunctionalError(msg)
        return proc

    def dkr(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        """Run the docker CLI."""
        return self.run([self.docker, *args], check=check)

    def compose(self, site: str, *args: str) -> subprocess.CompletedProcess[str]:
        """Run docker compose against one rendered site."""
        return self.dkr("compose", "-f", str(self.out / f"sstest-{site}/compose.yml"), *args)

    def say(self, text: str) -> None:
        """Print one progress line."""
        sys.stdout.write(f"{text}\n")
        sys.stdout.flush()

    # -- setup ---------------------------------------------------------------

    def prepare(self) -> None:
        """Copy the role, fetch its collections, write the plays, and make content."""
        role = self.work / "roles/docker_static_sites"
        shutil.copytree(REAL, role, ignore=shutil.ignore_patterns(".git", "tests", ".ruff_cache"))
        (self.work / "play.yml").write_text(PLAY)
        (self.work / "install.yml").write_text(INSTALL_PLAY)
        (self.work / "verify.yml").write_text(VERIFY_PLAY)
        # The collections path must point at the scratch directory too, or galaxy
        # sees a copy installed elsewhere and does nothing.
        galaxy = [
            self.uvx, "--from", "ansible-core>=2.20,<2.21", "ansible-galaxy", "collection", "install",
            "-r", str(REAL / "requirements.yml"), "-p", str(self.work / "collections"),
        ]  # fmt: skip
        env = {**os.environ, "ANSIBLE_COLLECTIONS_PATH": str(self.work / "collections")}
        proc = subprocess.run(galaxy, capture_output=True, text=True, check=False, env=env)  # noqa: S603
        if proc.returncode != 0:
            msg = f"collection install failed:\n{proc.stdout}{proc.stderr}"
            raise FunctionalError(msg)
        # No content_dir in the site definitions: the default <content_root>/<name> is under test too.
        for sub in ("sstest-atlas/tiles", "sstest-archive/lists/thread1"):
            (self.www / sub).mkdir(parents=True)
        (self.www / "sstest-atlas/index.html").write_text("<html>atlas home</html>\n")
        (self.www / "sstest-atlas/tiles/t1.png").write_text("png\n")
        (self.www / "sstest-atlas/big.bin").write_bytes(bytes(12 * 1024 * 1024))
        (self.www / "sstest-archive/index.html").write_text("<html>archive</html>\n")
        (self.www / "sstest-archive/lists/thread1/thread.html").write_text("<html>thread one</html>\n")
        (self.www / "sstest-archive/lists/thread1/index.html").symlink_to("thread.html")
        # The nginx user in the image is not the owner of these files.
        for path in [self.www, *self.www.rglob("*")]:
            if path.is_dir():
                path.chmod(0o755)
            elif not path.is_symlink():
                path.chmod(0o644)

    def vars_json(self, atlas_limits: dict | None = None, atlas_resources: dict | None = None) -> Path:
        """Write the extra-vars file for the four test sites."""
        atlas = {
            "name": "sstest-atlas",
            "domains": ["www.atlas.example.net", "www.atlas.example.com"],
            "tls_zones": ["atlas.example.net", "atlas.example.com"],
            "expires": "7d",
            "x_robots_tag": "noindex, nofollow",
            "robots_txt": "User-agent: *\nDisallow: /*.pdf$\nDisallow: /private/\n",
        }
        if atlas_limits:
            atlas["limits"] = atlas_limits
        if atlas_resources:
            atlas["resources"] = atlas_resources
        sites = [
            atlas,
            {
                "name": "sstest-redirect",
                "type": "redirect",
                "domains": ["www.play.example.com", "www.play.example.org"],
                "tls_zones": ["play.example.com", "play.example.org"],
                "redirect": {"to": "https://archive.example.org/"},
            },
            {
                "name": "sstest-archive",
                "domains": ["archive.example.org"],
                "autoindex": True,
                "expires": "30d",
                "blocked_user_agents": [],
            },
            {
                "name": "sstest-legacy",
                "type": "redirect",
                "domains": ["old.example.org"],
                "redirect": {"to": "https://new.example.org", "status": 302, "preserve_path": False},
            },
        ]
        data = {
            "static_sites_compose_dir": str(self.out),
            "static_sites_content_root": str(self.www),
            "static_sites_traefik_docker_network": NET,
            "static_sites_compose_log_driver": "json-file",  # Docker Desktop has no journald
            "static_sites": sites,
        }
        path = self.work / "vars.json"
        path.write_text(json.dumps(data, indent=1))
        return path

    def run_play(self, vars_file: Path, play: str, extra: list[str] | None) -> subprocess.CompletedProcess[str]:
        """Run a play with ansible-core 2.20."""
        env = {
            **os.environ,
            "ANSIBLE_ROLES_PATH": str(self.work / "roles"),
            "ANSIBLE_COLLECTIONS_PATH": str(self.work / "collections"),
            "ANSIBLE_NOCOWS": "1",
            "ANSIBLE_LOCAL_TEMP": str(self.work / "tmp"),
            "PATH": f"{Path(self.docker).parent}{os.pathsep}{os.environ['PATH']}",
        }
        cmd = [
            self.uvx, "--from", "ansible-core>=2.20,<2.21", "ansible-playbook",
            str(self.work / play), "-e", f"@{vars_file}", *(extra or []),
        ]  # fmt: skip
        return subprocess.run(cmd, capture_output=True, text=True, check=False, env=env)  # noqa: S603

    def apply(self, vars_file: Path, play: str = "play.yml", extra: list[str] | None = None) -> int:
        """Run a play that must succeed and return how many tasks changed."""
        proc = self.run_play(vars_file, play, extra)
        if proc.returncode != 0:
            msg = f"ansible-playbook {play} failed:\n{proc.stdout[-3000:]}{proc.stderr[-1500:]}"
            raise FunctionalError(msg)
        found = re.search(r"changed=(\d+)", proc.stdout)
        return int(found.group(1)) if found else -1

    # -- checks --------------------------------------------------------------

    def record(self, name: str, *, ok: bool, detail: str = "") -> None:
        """Print one PASS/FAIL line and remember failures."""
        self.say(f"{'PASS' if ok else 'FAIL'} {name}")
        if not ok:
            self.say(detail)
            self.failures.append(name)

    def static_checks(self) -> None:
        """Run docker compose config and nginx -t on every rendered file."""
        for site in SITES:
            proc = self.compose(site, "config", "-q")
            self.record(f"compose config {site}", ok=proc.returncode == 0, detail=proc.stderr)
            proc = self.dkr(
                "run",
                "--rm",
                "--read-only",
                "--tmpfs",
                "/tmp",  # noqa: S108
                "-v",
                f"{self.out / f'sstest-{site}/nginx'}:/etc/nginx/conf.d:ro",
                NGINX_IMAGE,
                "nginx",
                "-t",
                check=False,
            )
            self.record(f"nginx -t {site}", ok=proc.returncode == 0, detail=proc.stderr)

    def wait_healthy(self) -> None:
        """Wait until every site container reports healthy."""
        for _ in range(60):
            states = [
                self.dkr(
                    "inspect", f"static-sstest-{s}", "--format", "{{.State.Health.Status}}", check=False
                ).stdout.strip()
                for s in SITES
            ]
            if all(state == "healthy" for state in states):
                return
            time.sleep(1)
        msg = f"containers did not become healthy: {states}"
        raise FunctionalError(msg)

    def in_curl(self, script: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        """Run one of the shell test scripts inside a curl container."""
        args = ["run", "--rm", "--network", NET, "-v", f"{SCRIPTS / script}:/t.sh:ro", "--entrypoint", "sh"]
        for key, value in env.items():
            args += ["-e", f"{key}={value}"]
        return self.dkr(*args, CURL, "/t.sh", check=False)

    def script_check(self, script: str, env: dict[str, str]) -> None:
        """Run a shell test script, echo its PASS/FAIL lines, record the result."""
        proc = self.in_curl(script, env)
        self.say(proc.stdout.rstrip())
        self.record(script, ok=proc.returncode == 0, detail=proc.stderr)

    def traefik_up(self) -> None:
        """Start a real Traefik against the site labels (self-signed, no ACME)."""
        self.dkr(
            "run",
            "-d",
            "--name",
            TRAEFIK,
            "--network",
            NET,
            "-p",
            f"127.0.0.1:{self.verify_port}:443",
            "-v",
            "/var/run/docker.sock:/var/run/docker.sock",
            TRAEFIK_IMAGE,
            "--api.insecure=true",
            "--entrypoints.web.address=:80",
            "--entrypoints.websecure.address=:443",
            "--entrypoints.websecure.forwardedheaders.trustedips=127.0.0.1/32,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16",
            "--providers.docker=true",
            "--providers.docker.exposedbydefault=false",
            f"--providers.docker.network={NET}",
            "--certificatesresolvers.cloudflare.acme.email=test@example.invalid",
            "--certificatesresolvers.cloudflare.acme.storage=/tmp/acme.json",
            "--certificatesresolvers.cloudflare.acme.caserver=https://127.0.0.1:9/directory",
            "--certificatesresolvers.cloudflare.acme.httpchallenge.entrypoint=web",
        )
        self.wait_routers()

    def api(self, path: str) -> object:
        """GET a JSON document from the Traefik API."""
        proc = self.dkr(
            "run",
            "--rm",
            "--network",
            NET,
            "--entrypoint",
            "curl",
            CURL,
            "-s",
            f"http://{TRAEFIK}:8080{path}",
            check=False,
        )
        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError:
            return []

    def wait_routers(self) -> None:
        """Wait until Traefik has read every site's labels."""
        for _ in range(30):
            routers = {r["name"]: r for r in self.api("/api/http/routers") if isinstance(r, dict)}  # type: ignore[attr-defined]
            if all(f"sstest-{s}@docker" in routers for s in SITES):
                return
            time.sleep(1)
        msg = "Traefik did not pick up all four sites"
        raise FunctionalError(msg)

    def router_checks(self) -> None:
        """Check the router table as Traefik parsed our labels."""
        routers = {r["name"]: r for r in self.api("/api/http/routers")}  # type: ignore[attr-defined]
        bad = {n: r.get("error") for n, r in routers.items() if r["provider"] == "docker" and r["status"] != "enabled"}
        self.record("every docker router is enabled", ok=not bad, detail=str(bad))
        block = routers.get("sstest-atlas-blockbots@docker", {})
        self.record(
            "blockbots router: priority 10000 on noop@internal",
            ok=block.get("priority") == 10000 and block.get("service") == "noop@internal",
            detail=str(block),
        )
        domains = [d["main"] for d in routers["sstest-atlas@docker"].get("tls", {}).get("domains", [])]
        self.record(
            "tls.domains built from tls_zones",
            ok=domains == ["*.atlas.example.net", "*.atlas.example.com"],
            detail=str(domains),
        )
        self.record(
            "site without tls_zones has no tls.domains",
            ok="domains" not in routers["sstest-archive@docker"].get("tls", {}),
        )
        self.record(
            "empty blocked_user_agents creates no blockbots router",
            ok="sstest-archive-blockbots@docker" not in routers,
        )

    def traefik_ratelimit(self) -> None:
        """Tighten the Traefik limit, recreate atlas, hammer from two clients."""
        self.apply(
            self.vars_json(
                {"nginx": {"req_rate": "1000r/s", "req_burst": 1000}, "traefik": {"rate_average": 5, "rate_burst": 5}}
            )
        )
        for _ in range(30):
            mw = self.api("/api/http/middlewares/sstest-atlas-ratelimit@docker")
            if isinstance(mw, dict) and mw.get("rateLimit", {}).get("average") == 5:
                break
            time.sleep(1)
        first = self.in_curl("traefik_ratelimit.sh", {"TRAEFIK": TRAEFIK}).stdout.strip()
        count = int(first.split()[1]) if first.startswith("429") else -1
        self.record("Traefik throttles a client that hammers", ok=count >= 10, detail=first)
        # Another container has another IP and so its own bucket.
        other = self.dkr(
            "run", "--rm", "--network", NET, "--entrypoint", "curl", CURL,
            "-sk", "--connect-to", f"www.atlas.example.net:443:{TRAEFIK}:443",
            "-o", "/dev/null", "-w", "%{http_code}", "https://www.atlas.example.net/",
            check=False,
        ).stdout.strip()  # fmt: skip
        self.record("a different client is not throttled", ok=other == "200", detail=other)

    def container_id(self, site: str) -> str:
        """Return a site container's id, to tell a reload from a recreate."""
        return self.dkr("inspect", f"static-sstest-{site}", "--format", "{{.Id}}").stdout.strip()

    def burst_count(self) -> int:
        """Return how many of 30 quick requests the atlas nginx refuses."""
        out = self.in_curl("burst_count.sh", {"ATLAS": "static-sstest-atlas"}).stdout.strip()
        return int(out.split()[1]) if out.startswith("429") else -1

    def apply_checks(self) -> None:
        """Test idempotence, a config-only update (reload) and a compose update (recreate)."""
        base = self.vars_json()
        again = self.apply(base)
        self.record("a second apply changes nothing", ok=again == 0, detail=f"changed={again}")
        before_id = self.container_id("atlas")
        before = self.burst_count()
        # A config-only change: burst 20 -> 7. Ansible replaces site.conf by rename.
        changed = self.apply(self.vars_json({"nginx": {"req_burst": 7}}))
        self.record("config-only change is applied", ok=changed > 0, detail=f"changed={changed}")
        self.record("config-only change reloads, does not recreate", ok=self.container_id("atlas") == before_id)
        after = self.burst_count()
        self.record(
            "the reloaded nginx enforces the new burst",
            ok=before < 15 <= after,
            detail=f"429s of 30 before={before} after={after}",
        )
        self.wait_healthy()
        # A compose-level change: the memory cap. Compose must recreate the container.
        self.apply(self.vars_json({"nginx": {"req_burst": 7}}, {"memory": "128m"}))
        self.wait_healthy()
        mem = self.dkr("inspect", "static-sstest-atlas", "--format", "{{.HostConfig.Memory}}").stdout.strip()
        self.record("compose-level change recreates the container", ok=mem == str(128 * 1024 * 1024), detail=mem)
        self.record("recreate gives a new container id", ok=self.container_id("atlas") != before_id)
        self.apply(base)  # back to the defaults for the tests that follow
        self.wait_healthy()

    def install_checks(self) -> None:
        """Run tasks/install.yml against scratch paths and check the drop-ins."""
        docker_drop = self.work / "etc/docker.service.d/10-static-sites.conf"
        journald_drop = self.work / "etc/journald.conf.d/10-static-sites.conf"
        base = self.vars_json()
        paths = [
            "-e", f"static_sites_docker_dropin_path={docker_drop}",
            "-e", f"static_sites_journald_dropin_path={journald_drop}",
            "--skip-tags", "molecule-notest",
        ]  # fmt: skip
        self.apply(base, "install.yml", paths)
        docker_text = docker_drop.read_text()
        self.record(
            "docker drop-in requires the content mount",
            ok=f"RequiresMountsFor={self.www}\n" in docker_text,
            detail=docker_text,
        )
        self.record("docker drop-in raises the log rate limit", ok="LogRateLimitBurst=50000" in docker_text)
        self.record("journald drop-in caps the journal", ok="SystemMaxUse=2G" in journald_drop.read_text())
        again = self.apply(base, "install.yml", paths)
        self.record("install is idempotent", ok=again == 0, detail=f"changed={again}")
        self.apply(base, "install.yml", [*paths, "-e", '{"static_sites_manage_journald": false}'])
        self.record("journald drop-in removed when not managed", ok=not journald_drop.exists())
        docker_text = docker_drop.read_text()
        self.record(
            "docker drop-in keeps the mount but loses the log limit",
            ok="RequiresMountsFor" in docker_text and "LogRateLimit" not in docker_text,
            detail=docker_text,
        )
        self.apply(
            base,
            "install.yml",
            [*paths, "-e", '{"static_sites_manage_journald": false, "static_sites_manage_docker_mount_dropin": false}'],
        )
        self.record("docker drop-in removed when nothing is managed", ok=not docker_drop.exists())

    def verify_checks(self) -> None:
        """Run tasks/verify.yml against the real Traefik: one pass and three failures."""
        base = self.vars_json()
        extra = [
            "-e",
            json.dumps(
                {
                    "static_sites_verify_port": self.verify_port,
                    "static_sites_verify_tls": False,
                    "static_sites_verify_retries": 1,
                    "static_sites_verify_delay": 1,
                }
            ),
        ]
        proc = self.run_play(base, "verify.yml", extra)
        self.record("verify passes on a healthy deployment", ok=proc.returncode == 0, detail=proc.stdout[-2500:])

        # The test Traefik has no trusted certificate, so normal verification must fail,
        # and the message must say why (curl exit 60).
        strict = ["-e", json.dumps({**json.loads(extra[1]), "static_sites_verify_tls": True})]
        proc = self.run_play(base, "verify.yml", strict)
        self.record(
            "verify fails on an untrusted certificate and says so",
            ok=proc.returncode != 0 and "curl exit code 60" in proc.stdout and "wildcard" in proc.stdout,
            detail=proc.stdout[-1500:],
        )

        # A site that is not answering: stop its container.
        self.dkr("stop", "static-sstest-legacy")
        for _ in range(20):
            routers = {r["name"] for r in self.api("/api/http/routers") if isinstance(r, dict)}  # type: ignore[attr-defined]
            if "sstest-legacy@docker" not in routers:
                break
            time.sleep(1)
        proc = self.run_play(base, "verify.yml", extra)
        self.record(
            "verify fails and names the domain of a stopped site",
            ok=proc.returncode != 0 and "old.example.org answered" in proc.stdout.replace("\n", " "),
            detail=proc.stdout[-1500:],
        )
        self.dkr("start", "static-sstest-legacy")
        self.wait_healthy()
        self.wait_routers()

        # A crawler token that the deployed router does not list gets 200, not 403.
        wrong = json.loads(base.read_text())
        wrong["static_sites"][0]["blocked_user_agents"] = ["Zzunlistedbot"]
        wrong_file = self.work / "vars_wrong.json"
        wrong_file.write_text(json.dumps(wrong))
        proc = self.run_play(wrong_file, "verify.yml", extra)
        self.record(
            "verify fails when the crawler 403 is not in place",
            ok=proc.returncode != 0 and "blockbots router is not working" in proc.stdout.replace("\n", " "),
            detail=proc.stdout[-1500:],
        )

    # -- cleanup -------------------------------------------------------------

    def cleanup(self) -> None:
        """Remove every container and the network, then the scratch directory."""
        for site in SITES:
            if (self.out / f"sstest-{site}/compose.yml").exists():
                self.compose(site, "down", "--remove-orphans").returncode  # noqa: B018
        self.dkr("rm", "-f", TRAEFIK, check=False)
        self.dkr("network", "rm", NET, check=False)
        shutil.rmtree(self.work, ignore_errors=True)


def main() -> int:
    """Run everything; return a process exit code."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
    parser.add_argument("--keep", action="store_true", help="leave containers and scratch files in place")
    parser.add_argument("--no-traefik", action="store_true", help="skip the Traefik half")
    args = parser.parse_args()
    runner = Runner()
    try:
        if runner.dkr("network", "inspect", NET, check=False).returncode == 0:
            msg = f"network {NET} already exists: remove it first (docker network rm {NET})"
            raise FunctionalError(msg)  # noqa: TRY301
        runner.say(f"scratch directory: {runner.work}")
        runner.prepare()
        runner.dkr("network", "create", NET)
        first = runner.apply(runner.vars_json())
        runner.record("first apply creates everything", ok=first > 0, detail=f"changed={first}")
        runner.static_checks()
        runner.wait_healthy()
        runner.script_check(
            "client_tests.sh",
            {
                "ATLAS": "static-sstest-atlas",
                "ARCHIVE": "static-sstest-archive",
                "REDIRECT": "static-sstest-redirect",
                "LEGACY": "static-sstest-legacy",
            },
        )
        runner.apply_checks()
        runner.install_checks()
        if not args.no_traefik:
            runner.traefik_up()
            runner.router_checks()
            runner.script_check("traefik_tests.sh", {"TRAEFIK": TRAEFIK})
            runner.verify_checks()
            runner.traefik_ratelimit()
    except FunctionalError as exc:
        runner.say(f"ERROR {exc}")
        runner.failures.append(str(exc).split("\n", maxsplit=1)[0])
    finally:
        if args.keep:
            runner.say(f"kept: scratch {runner.work}, network {NET}")
        else:
            runner.cleanup()
    if runner.failures:
        runner.say(f"\n{len(runner.failures)} failed: {runner.failures}")
        return 1
    runner.say("\nall functional checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
