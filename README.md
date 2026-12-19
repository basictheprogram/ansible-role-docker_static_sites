# Ansible Role: docker_static_sites

[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg?style=popout-square)](LICENSE)
[![ansible-core](https://img.shields.io/badge/ansible--core-%3E%3D2.20-lightgrey.svg?style=popout-square)](https://docs.ansible.com/ansible/latest/installation_guide/intro_installation.html)

Deploys static websites and redirect-only sites as one
[nginx](https://nginx.org/) Docker Compose project per site on a single
Docker host. Assumes [Traefik](https://traefik.io/) is already running and
managing TLS, deployed via
[`ansible-role-traefik`](https://github.com/basictheprogram/ansible-role-traefik).
Routing comes from Docker labels rendered from each site's entry, so no
per-site data lives in Traefik's variables. Each site has its own limits
against heavy crawling and content scraping.

> **Status: tested against Docker, not yet run on a real host.** The
> variables and their validation, preflight, the templates, the host
> drop-ins, the per-site apply (render, start, reload on change) and the
> post-deploy verify all exist and are tested, including a molecule
> scenario on three distributions. systemd, journald and ACME have not been
> exercised, and the role name is provisional. For the architecture and the
> decisions, see [DESIGN.md](DESIGN.md).

## Requirements

- Ansible core >= 2.20
- `community.docker` collection, declared in `requirements.yml`; install
  with `ansible-galaxy collection install -r requirements.yml`
- Docker Engine installed and running on the target host
  (`realtime.docker`)
- [`ansible-role-traefik`](https://github.com/basictheprogram/ansible-role-traefik)
  applied before this role (creates the `traefik_proxy` Docker network,
  starts Traefik, and defines the ACME resolver the site labels reference)
- A separate disk mounted at `/var/www` for site content (see
  [Content](#content))

## Supported Platforms

| OS     | Versions                        |
|--------|---------------------------------|
| Ubuntu | noble (24.04), resolute (26.04) |
| Debian | trixie (13)                     |

These match `docker_phpbb`.

## What it does

For each entry in `static_sites` the role:

1. Create `<static_sites_compose_dir>/<name>/` and render an nginx config
   and a `compose.yml` from the entry.
2. Start one container, `static-<name>`, attached to the Traefik network,
   with its content directory mounted read-only.
3. Emit Traefik labels: router, TLS (a wildcard per zone, DNS-01 through
   Cloudflare), rate-limit and in-flight middlewares, and a router that
   answers 403 to known AI crawler user-agents.
4. Apply per-site nginx limits (`limit_req`, `limit_conn`, `limit_rate`),
   cache headers, `robots.txt`, and per-container CPU, memory and PID caps.
5. Log through Docker's `journald` driver with a per-site tag, in JSON, so
   a journald log shipper can pick it up.
6. Check each hostname after deploy with `curl --resolve`, so a mistyped
   label or a missing certificate fails the run instead of failing quietly.

A site can be applied on its own with `static_sites_only: [<name>]`, leaving
the other sites untouched.

## Variables

Defaults are in `defaults/main.yml` and every variable is described in
`meta/argument_specs.yml`, which Ansible checks before the role runs. The
full table with notes is in [DESIGN.md](DESIGN.md#public-interface).
Override `static_sites_nginx_limits`, `static_sites_traefik_limits` and
`static_sites_resources` as a whole dict; use a site's `limits` and
`resources` to change single keys.

| Variable | Purpose |
|---|---|
| `static_sites` | **Required.** List of site entries (below). |
| `static_sites_only` | Apply only the named sites. |
| `static_sites_compose_dir` | Where per-site compose projects live (`/opt/static-sites`). |
| `static_sites_content_root` | Content disk mount point (`/var/www`). |
| `static_sites_content_min_size_gb` | Preflight floor for that mount. |
| `static_sites_image` | nginx image and tag; `nginxinc/nginx-unprivileged` (listens on 8080). |
| `static_sites_manage_docker_mount_dropin` | Install the `docker.service` drop-in (`RequiresMountsFor=/var/www`). |
| `static_sites_manage_journald` | Set the docker.service log rate limit and a journal size cap. |
| `static_sites_traefik_docker_network` | Must match `traefik_docker_network`. |
| `static_sites_traefik_entrypoint` | Traefik entrypoint (`websecure`). |
| `static_sites_traefik_certresolver` | Resolver name, for example `cloudflare`. |
| `static_sites_nginx_limits`, `static_sites_traefik_limits` | Role-wide request and bandwidth limits; a site entry can override them. |
| `static_sites_blocked_user_agents` | Crawler user-agents answered with 403. |
| `static_sites_resources` | Per-container memory, CPU and PID caps. |
| `static_sites_verify`, `static_sites_verify_tls` | Post-deploy checks (needs `curl` on the host); turn off TLS checking while using Let's Encrypt staging. |

### Site entry

```yaml
static_sites:
  - name: atlas
    type: static                    # static (default) | redirect
    domains:
      - www.atlas.example.net
      - www.atlas.example.com
      - www.atlas.example.org
    tls_zones:                      # empty uses Traefik's default cert
      - atlas.example.net           # the role builds the *.atlas.example.net wildcard
      - atlas.example.com
      - atlas.example.org
    content_dir: /var/www/atlas
    autoindex: false
    expires: 7d

  - name: play
    type: redirect
    domains: [www.play.example.com, www.play.example.org, www.play.example.net]
    tls_zones: [play.example.com, play.example.org, play.example.net]
    redirect:
      to: https://archive.example.org
      status: 301
      preserve_path: true
```

### Secrets

This role has no secrets of its own. The Cloudflare API token belongs to
Traefik (`traefik_cloudflare_api_token`, vaulted in the site repo), and it
needs DNS edit on every zone that gets a wildcard.

## Content

Content lives on a separate disk mounted at `/var/www`, with one directory
per site. Each container mounts only its own directory, read-only.

- Content is put on the host with `rsync` (or similar), never through a
  container. It must be world-readable.
- The role never formats a disk. Preflight fails unless `/var/www` is a
  separate mount of at least the expected size.
- If the disk is missing when Docker starts, bind mounts would silently use
  an empty directory on the root disk. The role installs a
  `RequiresMountsFor=/var/www` drop-in for `docker.service` (it does not
  restart Docker). Check that the mount is in `/etc/fstab` by UUID.
- A heavy crawl can make journald drop log lines, and the root disk is
  small. The role also sets a docker.service log rate limit and a
  journal size cap; turn that off with `static_sites_manage_journald: false`
  if the host sets them elsewhere.
- Symlinks inside a site must stay within that site's directory, or they
  break inside the container. The role does not check this; do it once
  by hand after a large tree is copied (see `DESIGN.md`).

## Example Playbook

```yaml
- hosts: web
  roles:
    - role: realtime.docker
    - role: realtime.traefik
    - role: realtime.docker_static_sites
```

Per-site data goes in `host_vars/<host>/static_sites.yml`. Nothing is needed
in the host's `traefik.yml`.

## Out of scope

- Traefik, Docker, DNS, Cloudflare and firewall configuration.
- Backups, including of the content disk.
- Dynamic sites (PHP, databases, wiki engines).

## Testing

Preflight has a test matrix: `python3 tests/preflight_matrix.py`. It runs
38 valid and broken configurations under ansible-core 2.20 (fetched with
`uvx`) and checks each failure message. The Docker checks are not covered.

The tasks and templates have a functional test: `python3 tests/functional.py`.
It needs `uvx`, network the first time (ansible-core 2.20, the
`community.docker` collection and three images) and a Docker daemon (Docker
Desktop is fine). It applies four sites through the role's own `site.yml`,
validates the output with `docker compose config` and `nginx -t`, and checks
routing, headers, `robots.txt`, redirects, the per-client rate limits, the
bandwidth cap and the container hardening. It then checks that a second run
changes nothing, that a config change reloads nginx in the same container,
that a compose change recreates it, and the `install.yml` drop-ins (against
scratch paths). Last, it starts a real Traefik v3.8 and checks routing over
TLS, the crawler 403, the post-deploy verify (one pass and three failures)
and the Traefik rate limit. Everything it creates is
named `sstest`, and it removes it afterwards (`--keep` leaves it,
`--no-traefik` skips the Traefik half). ACME, journald and systemd are not
covered.

Molecule (`molecule/default/`) runs the role on Debian trixie, Ubuntu noble
and Ubuntu resolute containers and checks, with testinfra, the files it
writes: both drop-ins, and for three fixture sites the nginx config,
`robots.txt` and `compose.yml` (valid YAML, hardening, Traefik labels,
mounts). It checks idempotence too. The containers have no Docker daemon, so
tasks tagged `molecule-notest` are skipped. To run it locally the role
directory must be reachable as `realtime.docker_static_sites`:

```bash
mkdir -p /tmp/roles && ln -s "$PWD" /tmp/roles/realtime.docker_static_sites
ANSIBLE_ROLES_PATH=/tmp/roles ANSIBLE_ALLOW_BROKEN_CONDITIONALS=true \
  uvx --from molecule --with "molecule-plugins[docker]" --with pytest-testinfra \
  --with "ansible-core>=2.20,<2.21" molecule test --platform-name debian-trixie
```

On Docker Desktop also set
`DOCKER_HOST=unix://$HOME/.docker/run/docker.sock`. The same lint needs the
role directory name: run `ansible-lint` from a copy named
`realtime.docker_static_sites`, with `ANSIBLE_ROLES_PATH` set to its parent.

CI (`.github/workflows/ci.yml`) runs three jobs on every push and pull
request to `main`: lint (pre-commit, which includes ansible-lint, ruff,
yamllint, shellcheck and shfmt); molecule on the three platforms, each with
the oldest supported ansible-core (2.20) and the newest; and a `behaviour`
job that runs `tests/preflight_matrix.py` and `tests/functional.py` on the
runner's Docker. Dependabot updates the action and pre-commit pins weekly.

See [DESIGN.md](DESIGN.md#testing) for what each suite covers and what is not covered.

## License

MIT

## Author

Bob Tanner
