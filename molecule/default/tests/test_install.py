# Copyright (c) 2026 Real Time Enterprises, Inc.
"""Host-level files: the compose directory and the two systemd drop-ins."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._data import COMPOSE_DIR, CONTENT_ROOT, DOCKER_DROPIN, JOURNALD_DROPIN

if TYPE_CHECKING:
    from testinfra.host import Host


def test_compose_directory(host: Host) -> None:
    d = host.file(COMPOSE_DIR)
    assert d.is_directory
    assert d.mode == 0o750


def test_docker_dropin_exists(host: Host) -> None:
    f = host.file(DOCKER_DROPIN)
    assert f.is_file
    assert f.mode == 0o644


def test_docker_dropin_requires_the_content_mount(host: Host) -> None:
    assert f"RequiresMountsFor={CONTENT_ROOT}\n" in host.file(DOCKER_DROPIN).content_string


def test_docker_dropin_raises_the_log_rate_limit(host: Host) -> None:
    text = host.file(DOCKER_DROPIN).content_string
    assert "LogRateLimitIntervalSec=30s" in text
    assert "LogRateLimitBurst=50000" in text


def test_journald_dropin_caps_the_journal(host: Host) -> None:
    f = host.file(JOURNALD_DROPIN)
    assert f.is_file
    assert "SystemMaxUse=2G" in f.content_string
