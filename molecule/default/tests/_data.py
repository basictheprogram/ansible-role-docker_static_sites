# Copyright (c) 2026 Real Time Enterprises, Inc.
"""Constants shared by the tests. They mirror molecule/default/group_vars/all.yml."""

from __future__ import annotations

COMPOSE_DIR = "/opt/static-sites"
CONTENT_ROOT = "/var/www"
DOCKER_DROPIN = "/etc/systemd/system/docker.service.d/10-static-sites.conf"
JOURNALD_DROPIN = "/etc/systemd/journald.conf.d/10-static-sites.conf"

SITES = ("atlas", "archive", "oldname")
