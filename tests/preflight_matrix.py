# Copyright (c) 2026 Real Time Enterprises, Inc.
"""Exercise tasks/preflight.yml under ansible-core 2.20 with mocked facts.

Run it from anywhere: ``python3 tests/preflight_matrix.py``. It needs ``uvx``
(to fetch ansible-core 2.20) and network access the first time.

It works on a temporary copy of the role, so nothing in the role changes. In
the copy only, the content-mount task gets its own tag, so it can run while
the Docker checks (which need a real Docker host) are skipped. Those two
Docker checks are therefore not covered here.

Each case is one valid or one broken configuration plus the text its failure
message must contain. Add a case whenever preflight gains a check.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

REAL = Path(__file__).resolve().parents[1]
UVX = shutil.which("uvx")
if UVX is None:
    sys.exit("uvx is required (it fetches ansible-core 2.20)")
WORK = Path(tempfile.mkdtemp(prefix="static-sites-preflight-"))
ROOT = WORK / "www"

(WORK / "roles").mkdir(parents=True)
shutil.copytree(REAL, WORK / "roles/docker_static_sites", ignore=shutil.ignore_patterns(".git", "tests"))
(ROOT / "atlas").mkdir(parents=True)
(ROOT / "archive.example.org").mkdir()

# Scratch copy only: give the mount check its own tag.
pf = WORK / "roles/docker_static_sites/tasks/preflight.yml"
text = pf.read_text()
marker = "  when: _static_sites_selected_static | length > 0\n  tags: molecule-notest\n"
assert text.count(marker) == 1
pf.write_text(text.replace(marker, "  when: _static_sites_selected_static | length > 0\n  tags: mount-check\n"))

# Scratch copy only: stop after preflight, so a valid configuration does not go on to
# create directories and containers on this machine. The argument spec still applies,
# because the role is entered through main.
(WORK / "roles/docker_static_sites/tasks/main.yml").write_text(
    "---\n- name: Preflight checks\n  ansible.builtin.import_tasks: preflight.yml\n"
)

(WORK / "play.yml").write_text(
    """---
- hosts: localhost
  gather_facts: false
  pre_tasks:
    - name: Fake the facts a real Debian host would have
      ansible.builtin.set_fact:
        ansible_facts:
          os_family: "{{ mock_os_family | default('Debian') }}"
          distribution: Ubuntu
          mounts: "{{ mock_mounts }}"
  roles:
    - docker_static_sites
"""
)

BASE_SITES = [
    {
        "name": "atlas",
        "domains": ["www.atlas.example.net", "www.atlas.example.com"],
        "tls_zones": ["atlas.example.net", "atlas.example.com"],
        "expires": "7d",
        "x_robots_tag": "noindex, nofollow",
        "limits": {"nginx": {"req_burst": 60}, "traefik": {"rate_period": "500ms"}},
    },
    {
        "name": "play",
        "type": "redirect",
        "domains": ["www.play.example.com"],
        "tls_zones": ["play.example.com"],
        "redirect": {"to": "https://archive.example.org"},
    },
    {
        "name": "archive",
        "domains": ["archive.example.org"],
        "content_dir": f"{ROOT}/archive.example.org",
        "autoindex": True,
        "blocked_user_agents": [],
    },
]
GOOD_MOUNT = [{"mount": str(ROOT), "size_total": 126_000_000_000}]


def case(  # noqa: PLR0913
    name: str,
    expect: str | None,
    *,
    sites: list[dict[str, Any]] | str | None = None,
    extra: dict[str, Any] | None = None,
    mounts: list[dict[str, Any]] | None = None,
    mutate: Callable[[list[dict[str, Any]]], object] | None = None,
) -> tuple[str, str | None, dict[str, Any]]:
    s = copy.deepcopy(BASE_SITES if sites is None else sites)
    if mutate:
        mutate(s)
    v = {
        "static_sites": s,
        "static_sites_content_root": str(ROOT),
        "mock_mounts": GOOD_MOUNT if mounts is None else mounts,
    }
    v.update(extra or {})
    return name, expect, v


CASES = [
    case("valid full config", None),
    case(
        "valid, only redirect site selected (no content checks)",
        None,
        extra={"static_sites_only": ["play"]},
        mounts=[],
    ),
    case("valid, empty blocked list on a site", None),
    # platform
    case("not Debian", "supports Debian and Ubuntu hosts only", extra={"mock_os_family": "RedHat"}),
    # list shape
    case("empty static_sites", "non-empty list", sites=[]),
    case("static_sites is a string (spec rejects it first)", "dictionary requested", sites="nope"),
    case("name has uppercase/underscore", "must be lowercase letters", mutate=lambda s: s[0].update(name="Foo_Bar")),
    case("duplicate names", "duplicate site names: atlas", mutate=lambda s: s[1].update(name="atlas")),
    case("site with no domains", "has no domains", mutate=lambda s: s[0].update(domains=[])),
    case(
        "domain with uppercase",
        "must be a lowercase hostname",
        mutate=lambda s: s[0].update(domains=["WWW.atlas.example.net"], tls_zones=["atlas.example.net"]),
    ),
    case(
        "domain with backtick",
        "must be a lowercase hostname",
        mutate=lambda s: s[0]["domains"].append("a`) || Host(`b.example.com"),
    ),
    case("domain with no dot", "must be a lowercase hostname", mutate=lambda s: s[2].update(domains=["localhost"])),
    case(
        "two different duplicate domains are both named",
        "www.atlas.example.net, www.play.example.com",
        mutate=lambda s: s[2]["domains"].extend(["www.atlas.example.net", "www.play.example.com"]),
    ),
    case(
        "same domain in two sites",
        "domains used by more than one site",
        mutate=lambda s: s[2]["domains"].append("www.play.example.com"),
    ),
    # certificates
    case(
        "tls_zones written as wildcard",
        "not a wildcard",
        mutate=lambda s: s[0].update(tls_zones=["*.atlas.example.net"]),
    ),
    case(
        "tls_zones but no resolver",
        "static_sites_traefik_certresolver is empty",
        extra={"static_sites_traefik_certresolver": ""},
    ),
    case(
        "zone does not cover domain",
        "is not covered by a wildcard",
        mutate=lambda s: s[0].update(tls_zones=["atlas.example.net"]),
    ),
    case(
        "apex domain not covered by wildcard",
        "is not covered by a wildcard",
        mutate=lambda s: s[0]["domains"].append("atlas.example.net"),
    ),
    case(
        "two labels deep not covered",
        "is not covered by a wildcard",
        mutate=lambda s: s[0]["domains"].append("a.b.atlas.example.net"),
    ),
    # redirect
    case("redirect without target", "needs redirect.to", mutate=lambda s: s[1].pop("redirect")),
    case(
        "redirect target not a URL",
        "needs redirect.to",
        mutate=lambda s: s[1].update(redirect={"to": "archive.example.org"}),
    ),
    case(
        "redirect target with semicolon",
        "needs redirect.to",
        mutate=lambda s: s[1].update(redirect={"to": "https://a.example.com;return 200"}),
    ),
    # nginx / traefik values
    case("bad expires", "expires must look like", mutate=lambda s: s[0].update(expires="7 days; autoindex on")),
    case(
        "x_robots_tag with quote",
        "x_robots_tag may contain only",
        mutate=lambda s: s[0].update(x_robots_tag='noindex"; add_header X-Evil 1'),
    ),
    case(
        "req_rate wrong format",
        "nginx limits must be",
        mutate=lambda s: s[0].update(limits={"nginx": {"req_rate": "fast"}}),
    ),
    case(
        "rate wrong format",
        "nginx limits must be",
        mutate=lambda s: s[0].update(limits={"nginx": {"rate": "1m; evil"}}),
    ),
    case(
        "role-wide nginx limit bad",
        "nginx limits must be",
        extra={
            "static_sites_nginx_limits": {
                "req_rate": "5r/s",
                "req_burst": 20,
                "conn_per_ip": 10,
                "rate_after": "10 m",
                "rate": "1m",
            }
        },
    ),
    case(
        "traefik period wrong",
        "rate_period must look like",
        mutate=lambda s: s[0].update(limits={"traefik": {"rate_period": "1 second"}}),
    ),
    case(
        "blocked UA with pipe",
        "may contain only letters",
        mutate=lambda s: s[2].update(blocked_user_agents=["Good", "Bad|.*"]),
    ),
    case(
        "role-wide blocked UA with backtick",
        "may contain only letters",
        extra={"static_sites_blocked_user_agents": ["GPTBot", "a`b"]},
    ),
    # only
    case("static_sites_only typo", "which is not in static_sites", extra={"static_sites_only": ["atlsa"]}),
    # content
    case(
        "content_dir outside root",
        "must be an absolute path under",
        mutate=lambda s: s[2].update(content_dir="/srv/elsewhere"),
    ),
    case(
        "content_dir with ..",
        "must be an absolute path under",
        mutate=lambda s: s[2].update(content_dir=f"{ROOT}/../etc"),
    ),
    case(
        "content_dir is the root's sibling prefix",
        "must be an absolute path under",
        mutate=lambda s: s[2].update(content_dir=f"{ROOT}-evil/x"),
    ),
    case("content dir missing", "does not exist", mutate=lambda s: s[0].update(content_dir=f"{ROOT}/not-there")),
    case("content root not mounted", "must be a separate mount", mounts=[]),
    case("content root mount too small", "Found 50 GB", mounts=[{"mount": str(ROOT), "size_total": 50_000_000_000}]),
    case(
        "missing dir ignored when site not selected",
        None,
        mutate=lambda s: s[0].update(content_dir=f"{ROOT}/not-there"),
        extra={"static_sites_only": ["archive"]},
    ),
]


def run(item: tuple[str, str | None, dict[str, Any]]) -> tuple[str, bool, str]:
    name, expect, extra_vars = item
    vf = WORK / f"vars-{CASES.index(item)}.json"
    vf.write_text(json.dumps(extra_vars))
    proc = subprocess.run(  # noqa: S603
        [
            UVX,
            "--from",
            "ansible-core>=2.20,<2.21",
            "ansible-playbook",
            "play.yml",
            "-e",
            f"@{vf}",
            "--skip-tags",
            "molecule-notest",
        ],
        cwd=WORK,
        env={**os.environ, "ANSIBLE_ROLES_PATH": str(WORK / "roles"), "ANSIBLE_NOCOWS": "1"},
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    out = proc.stdout + proc.stderr
    msg = ""
    for line in out.splitlines():
        if '"msg":' in line and "fatal" in line:
            msg = line
    if "assertion" in out and not msg:
        msg = out
    if expect is None:
        ok = proc.returncode == 0
        detail = "passed" if ok else "UNEXPECTED FAILURE: " + (msg or out)[-300:]
    else:
        ok = proc.returncode != 0 and expect in " ".join(out.split())
        detail = (
            "failed as expected"
            if ok
            else f"WANTED {expect!r}; rc={proc.returncode}; got: " + " ".join((msg or out).split())[-260:]
        )
    return name, ok, detail


def main() -> int:
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(run, CASES))

    bad = 0
    for name, ok, detail in results:
        sys.stdout.write(("PASS " if ok else "FAIL ") + name + ("" if ok else "\n     " + detail) + "\n")
        bad += not ok
    sys.stdout.write(f"\n{len(results) - bad}/{len(results)} cases behaved as expected\n")
    shutil.rmtree(WORK, ignore_errors=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
