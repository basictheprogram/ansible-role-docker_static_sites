# ansible-role-docker_static_sites — Design

Status: **implemented and tested against Docker**; not yet run on a real
host. The role name is provisional. Items marked **To verify** need a real
host or a real certificate authority and cannot be settled in a test
container. See [Testing](#testing) for what is and is not covered.

## Purpose

Run several small static websites on one Docker host, one nginx container
per site, behind a Traefik instance already running on the same host. All of
it is deployed by Ansible from a single `static_sites` list.

Typical sites: a large frozen archive served with directory listings, a
site made of many small files (map tiles, images), and one or more
redirect-only sites. Each gets its own limits against heavy crawling.

## Goals

* Deploy everything from Ansible. No hand-edited compose files on the host.
* Maintain one site without touching the others: separate compose project,
  config directory and container per site, and a way to apply one site only.
* Give each site its own limits against heavy AI crawling and content
  scraping.
* No per-site data in Traefik's variables. Routing comes from labels
  rendered from the same site entry that renders the container.

## Non-goals

* Dynamic sites (PHP, databases, wiki engines). Static content and
  redirects only.
* No Traefik management, no image build, no Docker installation. Compose via
  `community.docker.docker_compose_v2` only.
* No content delivery. Content is put on the host directly (for example by
  `rsync`), never through a container. The role only mounts it read-only.
* No DNS changes, no DNS-provider token handling (Traefik owns the token),
  no firewall changes.
* No backups.
* No master role. A playbook lists `realtime.docker`, `realtime.traefik`,
  then this role, in that order.

---

## Architecture decisions

### Host and composition

One host carries Docker, Traefik and the site containers.

```
internet -> Traefik (80/443) -> nginx container per site
                |                    |
           Docker labels        /var/www/<site> (ro)
           (traefik_proxy)
```

### Web server

nginx, one container per site. Not `docker_nginx`: that role uses a fixed
handler name, which cannot be looped per site.

### Routing and certificates

Traefik reads each container's labels over the shared `traefik_proxy`
network (created and owned by `ansible-role-traefik`). Routers pin their
certificate on the router itself:

```
traefik.http.routers.<site>.tls=true
traefik.http.routers.<site>.tls.certresolver=cloudflare
traefik.http.routers.<site>.tls.domains[0].main=*.atlas.example.net
traefik.http.routers.<site>.tls.domains[1].main=*.atlas.example.com
```

* DNS-01 through an existing resolver (default name `cloudflare`) defined in
  Traefik's own variables. DNS is DNS-only, with no CDN proxy in front.
* One wildcard per zone, so individual hostnames are not published in
  Certificate Transparency logs, which scrapers enumerate.
* A site with no `tls_zones` emits no `tls.domains` and uses Traefik's
  default certificate (for example a wildcard the host already has).
* A site lists its zones in `tls_zones` (for example `atlas.example.net`)
  and the role builds the `*.<zone>` wildcard label from each.
* A wildcard does not cover the zone apex. If an apex ever needs serving,
  `tls_zones` needs an apex option; it is not designed.

Rejected: adding each site's zones to Traefik's own certificate list. It
would work, but puts per-site data in Traefik's variables.

### Content and storage

* Content lives on a separate disk mounted at `/var/www` (configurable).
* One directory per site: `/var/www/<dir>`. Each container bind-mounts only
  its own directory, read-only, at `/usr/share/nginx/html`.
* Switching a site from `rsync` to git or a pipeline later changes only how
  files arrive; containers and labels do not change.
* The role never formats a disk.

**Mount safety.** If the disk were unmounted when Docker starts, bind
mounts silently use an empty directory on the root disk and the sites serve
404s with no error. Two guards:

1. Preflight asserts that the content root is a separate mount whose size is
   at least `static_sites_content_min_size_gb`, and fails otherwise.
2. `docker.service` needs `RequiresMountsFor=<content root>`. This role
   installs a systemd drop-in (`/etc/systemd/system/docker.service.d/`) and
   runs `daemon-reload`. It does **not** restart Docker, which would bounce
   Traefik and everything else on the host. The drop-in takes effect at the
   next Docker start.

Also check that the mount is in `/etc/fstab` by UUID.

**Symlinks.** Symlinks resolve inside a bind mount only if they stay within
the mounted directory. Checking is a one-off after the content is copied,
not a role task: walking a very large tree on every run is slow. Run
`find /var/www/<dir> -type l \( -lname '/*' -o -lname '../*' \)` on the host
and record the result.

**File permissions.** nginx workers read as a non-root user from a read-only
mount, so files must be world-readable (for example `rsync
--chmod=D755,F644`).

### Logging

Each container uses Docker's `journald` driver with a per-site tag and an
`env` label, as `ansible-role-traefik` does. Container output then reaches
the journal, where any journald log shipper picks it up, labelled by
`syslog_identifier` and `container`; the role only keeps tags consistent.
nginx writes a JSON `log_format` to stdout so client IP, path, user-agent,
status and bytes are queryable per site.

journald's rate limit can drop lines during a heavy crawl, and a small root
disk needs a cap on the persistent journal. This role owns both, set on
purpose:

* Rate limit: `LogRateLimitIntervalSec` and `LogRateLimitBurst` in the same
  `docker.service` drop-in as `RequiresMountsFor`. journald most likely
  rate-limits per sending unit, and dockerd sends every container's output,
  so all containers (Traefik included) share `docker.service`'s limit and a
  crawl on one site could drop another's lines. Setting it per unit needs
  only `daemon-reload`, not a journald restart. **To verify** on a real host
  before relying on it.
* Journal size: `SystemMaxUse` in a `journald.conf.d` drop-in, applied by
  restarting `systemd-journald`. This one is host-wide.

Both are switched by `static_sites_manage_journald` and can be turned off
if a host already sets them elsewhere.

### Secrets

This role needs **no secrets of its own**: the DNS-provider token lives with
Traefik (`traefik_cloudflare_api_token`) and nginx serves public content.

---

## Crawler and scraper defense

The threat is heavy crawling and scraping by AI scanners, not exploit
probing. Visitors reach Traefik with their real IP and DNS is DNS-only, so
per-IP limits work and all defense is ours.

### Layers

| Layer | Control | Where |
|---|---|---|
| Traefik router | `rateLimit` and `inFlightReq` middlewares per site | site's own labels |
| Traefik router | higher-priority router matching known AI crawler user-agents, answers 403 | site's own labels |
| nginx | `limit_req`, `limit_conn`, `limit_rate` | rendered per-site conf |
| Container | CPU, memory and PID caps | compose |
| Large listings | consider `autoindex off`, or limit it, on the huge paths | per-site `autoindex` |
| Cache | long `expires` on frozen content | per-site `expires` |
| Honest bots | `robots.txt`, `X-Robots-Tag` | per-site conf |
| Optional | CrowdSec-style plugin, Anubis challenge proxy | evaluate separately |

Traefik cannot throttle bandwidth, so large downloads are limited in nginx.
The traefik role defines no rate limits and has no plugin support
(`traefik_extra_middlewares` appears only in its `DESIGN.md` and is not
implemented). Defining middlewares in the site labels avoids changing it.

### Details

* **nginx must see the real client IP.** Behind Traefik, nginx's
  `$remote_addr` is Traefik's container address, so `limit_req` and
  `limit_conn` keyed on it would throttle every visitor as one client. The
  per-site conf sets `set_real_ip_from <static_sites_trusted_proxy_cidr>`
  (default `172.16.0.0/12`, as `docker_phpbb` does for `mod_remoteip`),
  `real_ip_header X-Forwarded-For` and `real_ip_recursive on`. The JSON log
  then records the client, not the proxy.
* **403 for AI crawlers in Traefik**, as a router only, with no nginx
  backstop. Traefik v3 has no "return 403" middleware. Use a router at
  higher priority whose rule is
  `Host(...) && HeaderRegexp(`User-Agent`, `(?i)(GPTBot|ClaudeBot|...)`)`,
  `service: noop@internal`, and an `ipAllowList` middleware with a
  non-routable range, which rejects everyone with 403. **Verified** against
  a real Traefik v3.8 (`tests/functional.py`): the router parses, outranks
  the site router, and answers 403 to a matching user-agent on every path
  and on the redirect site, while other user-agents and a site with an empty
  list are unaffected. A token matches anywhere in the header,
  case-insensitively, so `MyGPTBotFan` is blocked too; that is accepted.
* **Starting limit values** are guesses to tune from log data, not
  measurements. A page that loads many tiles at once needs a generous burst
  or real visitors get throttled. Sites with many small files or a huge
  archive are expected to need per-site overrides.
* **Initial crawler list** (`static_sites_blocked_user_agents`): GPTBot,
  ChatGPT-User, OAI-SearchBot, ClaudeBot, anthropic-ai, CCBot, Bytespider,
  PerplexityBot, Amazonbot, meta-externalagent, Diffbot, ImagesiftBot,
  Omgilibot, cohere-ai, Timpibot. Review it before use. User-agent matching
  only stops crawlers that identify themselves.
* **Health endpoint.** nginx serves `/healthz` (200, no access log) to
  loopback only, not to the whole Docker network: Traefik is on that network
  and would otherwise pass the path through to visitors. The test uses
  `$realip_remote_addr`, the address that actually connected, so an
  `X-Forwarded-For: 127.0.0.1` header cannot get past it (tested). A
  redirect site's `/` returns a redirect, so the container healthcheck
  cannot use it. A TCP check was rejected: it would not notice a broken
  config or an empty mount.
* **Image and container hardening.** `nginxinc/nginx-unprivileged`, which
  runs as a non-root user and listens on **8080**, so the Traefik service
  port label is 8080, not 80. Compose sets `read_only: true` with a tmpfs on
  `/tmp` (the image keeps its pid file and temp paths there),
  `cap_drop: [ALL]` and `security_opt: [no-new-privileges:true]`. The image
  has stock `autoindex` only, which ignores `HEADER.html` and `README.html`
  files in a listed directory.

### Template details

Each of these was found by a test, not assumed.

* **Per-site values** come from `static_sites_site_ctx` in `vars/main.yml`,
  a lazily evaluated dict built from the loop variable
  `docker_static_sites_site`. It applies the defaults and the per-site
  override merges once, so the three templates do not repeat them. Any
  task that renders a template must loop with
  `loop_var: docker_static_sites_site`.
* **The whole `nginx/` directory is mounted** at `/etc/nginx/conf.d`
  (read-only), not `site.conf` and `robots.txt` as single files. A
  single-file mount follows the file's inode, and Ansible replaces files by
  rename, so after an update the container kept the old inode: nginx saw a
  stale, truncated file and `nginx -s reload` failed. The directory mount
  sees the new file, and it also hides the image's own `default.conf`.
  `robots.txt` is served with `alias` from that directory; the image's
  `nginx.conf` includes only `*.conf`, so the extra file is inert. It is a
  file and not an inline `return` so `$` in robots rules is not read as an
  nginx variable.
* **`sendfile_max_chunk 256k`** is set in `location /`. Without it
  `limit_rate` does nothing for static files (nginx hands the whole file to
  the kernel in one call): a 12 MB download over `limit_rate 1m` after
  `10m` took 0.25 s instead of about 2 s.
* **`limit_req_log_level notice`** (and the same for `limit_conn`). The
  access log already records every 429, and nginx's default `[error]` line
  for each one doubled the volume and made crawls look like errors.
* **JSON access log** goes to stdout with `remote_addr` (the real client)
  and `proxy_addr` (the connecting proxy). Verified: valid JSON on every
  line, and a client sent in `X-Forwarded-For` is the one the limits and
  log use.
* **Traefik labels** use quoted keys because `tls.domains[i].main` contains
  brackets. The blockbots router priority is
  `static_sites_blockbots_priority` (10000), above the automatic priority
  of any site router (about 20 to 70 in the tests).

### Reducing exposure

Traefik reads labels through the Docker socket, which is effectively root on
the host. That is inherent in co-locating the proxy and the sites. A
read-only socket proxy would reduce it; out of scope here, a Traefik-role
question.

---

## Public interface

Prefix `static_sites_`. The list itself is `static_sites`. Implemented in
`defaults/main.yml` and validated by `meta/argument_specs.yml`, which
Ansible runs before any task. Spec `default:` values only document the
interface; `defaults/main.yml` is the source of truth.

The role-wide dicts (`static_sites_resources`, `static_sites_nginx_limits`,
`static_sites_traefik_limits`) are replaced whole when a consumer sets
them, because Ansible does not merge variable dicts. Their spec keys are
therefore all required, so a partial override fails with a clear message
instead of a missing key in a template. A **site's** `limits` and
`resources` are the key-by-key way to change a single value.

### Role-wide defaults (`defaults/main.yml`)

| Variable | Default | Notes |
|---|---|---|
| `static_sites` | `[]` | **Required.** One entry per site (schema below). |
| `static_sites_only` | `[]` | When non-empty, only these site names are applied. Lets one site be deployed without touching the others. Tags cannot do this: they are static. |
| `static_sites_compose_dir` | `/opt/static-sites` | Each site gets `<dir>/<name>/`. |
| `static_sites_content_root` | `/var/www` | Must be a separate mount. |
| `static_sites_content_min_size_gb` | `100` | Preflight floor, in decimal GB. Set it a little under your content disk. |
| `static_sites_manage_docker_mount_dropin` | `true` | Install the `docker.service` drop-in (`RequiresMountsFor`, and the log rate limit when `static_sites_manage_journald` is on). |
| `static_sites_image` | `nginxinc/nginx-unprivileged:stable-alpine` | Image family is fixed by the port and hardening. Pin a tag. Listens on 8080. |
| `static_sites_restart_policy` | `unless-stopped` | |
| `static_sites_traefik_docker_network` | `traefik_proxy` | Must match `traefik_docker_network`. |
| `static_sites_traefik_entrypoint` | `websecure` | A wrong name silently drops the route. |
| `static_sites_traefik_certresolver` | `cloudflare` | Name of a resolver in `traefik_acme_resolvers`. |
| `static_sites_traefik_extra_middlewares` | `[]` | For example `security-headers@file`. |
| `static_sites_trusted_proxy_cidr` | `172.16.0.0/12` | nginx real-IP trust range. |
| `static_sites_resources` | `{memory: 256m, cpus: "1.0", pids: 100}` | Per container. |
| `static_sites_nginx_limits` | `{req_rate: 5r/s, req_burst: 20, conn_per_ip: 10, rate_after: 10m, rate: 1m}` | Starting values; per-site override merges over this. |
| `static_sites_traefik_limits` | `{rate_average: 20, rate_period: 1s, rate_burst: 50, inflight: 20}` | Starting values. |
| `static_sites_blocked_user_agents` | list above | A site's own list replaces it; an empty list there turns blocking off for that site. |
| `static_sites_compose_log_driver` | `journald` | |
| `static_sites_manage_journald` | `true` | Writes the docker.service log rate limit and a `journald.conf.d` size cap. |
| `static_sites_journald_rate_limit_interval` | `30s` | Per-unit, in the docker.service drop-in. |
| `static_sites_journald_rate_limit_burst` | `50000` | Well above the systemd default of 10000 per interval, to survive a crawl. Starting value; size from log data. |
| `static_sites_journald_system_max_use` | `2G` | Persistent journal cap. Starting value. |
| `static_sites_journald_labels` | `{env: "{{ static_sites_environment \| default('prod') }}"}` | Matches the traefik role. |
| `static_sites_verify` | `true` | Run post-deploy checks (needs `curl` on the host). |
| `static_sites_verify_tls` | `true` | Set `false` while using Let's Encrypt staging. |

### Per-site entry (`static_sites[]`)

```yaml
static_sites:
  - name: atlas                      # required; slug [a-z0-9-]+, unique
    type: static                     # static (default) | redirect
    domains:                         # required; unique across all sites
      - www.atlas.example.net
      - www.atlas.example.com
      - www.atlas.example.org
    tls_zones:                       # empty -> default cert
      - atlas.example.net            # role renders the *.atlas.example.net wildcard
      - atlas.example.com
      - atlas.example.org
    content_dir: /var/www/atlas      # default: <content_root>/<name>
    autoindex: false
    expires: 7d
    robots_txt: |                    # optional; served at /robots.txt
      User-agent: *
      Disallow:
    x_robots_tag: ""                 # optional header value
    limits:                          # optional; merged key by key over the role-wide limits
      nginx: {req_burst: 60}         # any subset of static_sites_nginx_limits
      traefik: {rate_burst: 100}     # any subset of static_sites_traefik_limits
    resources: {pids: 200}           # optional; merged over static_sites_resources
    blocked_user_agents: []          # optional; replaces the role-wide list ([] = no blocking)

  - name: play
    type: redirect
    domains: [www.play.example.com, www.play.example.org, www.play.example.net]
    tls_zones: [play.example.com, play.example.org, play.example.net]
    redirect:
      to: https://archive.example.org
      status: 301
      preserve_path: true            # keep the request path and query string
```

* `type: redirect` mounts no content and renders `return <status>
  <to>$request_uri;`. `redirect.to` is required for it (preflight);
  `status` defaults to 301 and must be 301, 302, 307 or 308.
* A large archive site typically sets `content_dir`, empty `tls_zones` (so
  it uses the default certificate), a long `expires` and `autoindex: true`.
* The directory name is `content_dir`, not `name`, because `name` becomes a
  Compose project name, which cannot contain dots.

### Derived names

| Thing | Value |
|---|---|
| Compose project | `static-<name>` |
| Container | `static-<name>` |
| Site directory | `<compose_dir>/<name>/` (`compose.yml`; `nginx/site.conf`, plus `nginx/robots.txt` when `robots_txt` is set; `nginx/` is mounted whole) |
| Router / service / middlewares | `<name>`, `<name>-ratelimit`, `<name>-inflight`, `<name>-blockbots` |
| journald tag | `static-<name>.<inventory_hostname>` |

Middleware names are unique per site, because all sites share one Traefik
docker provider namespace.

---

## Task flow

```
main.yml
  preflight.yml
    ansible-core >= 2.20, Debian family
    static_sites non-empty; names are slugs and unique; domains valid and
           unique across ALL sites; tls_zones cover every domain;
           redirect.to valid; values bound for nginx and Traefik are safe
    static_sites_only names exist
    content_dir under content_root; content_root is a separate mount,
           size >= min; each selected static site's content_dir exists
    Docker socket, traefik_proxy network exist   (molecule-notest)
  install.yml
    docker.service.d drop-in: RequiresMountsFor, log rate limit (daemon-reload)
    journald.conf.d drop-in: SystemMaxUse        (restart systemd-journald)
  site.yml   (include_tasks, once per selected site,
              loop_var: docker_static_sites_site)
    create <compose_dir>/<name>/ and nginx/
    render nginx/site.conf, nginx/robots.txt (when set), compose.yml
    docker_compose_v2 present
    reload nginx in that container when site.conf changed
  verify.yml + verify_site.yml        (per site, per domain)
    curl --resolve <host>:443:127.0.0.1 and check the status
```

### Preflight

Written in `tasks/preflight.yml` and exercised by `tests/preflight_matrix.py`
(38 cases under ansible-core 2.20: valid configurations, and one broken
configuration per check with the message it must produce).

* The whole `static_sites` list is validated on every run, even with
  `static_sites_only`, because a routing collision between a selected and an
  unselected site still breaks the host. Only the checks that touch the host
  (content mount, content directories, Docker) are limited to selected sites,
  and a run that selects only redirect sites skips the content checks.
* **Values that reach generated config are checked, not escaped.** Site
  names, domains, zones, redirect targets, blocked user-agents, `expires`,
  `X-Robots-Tag`, and the nginx and Traefik limit values must match narrow
  patterns (the `static_sites_*_pattern` constants in `vars/main.yml`). A
  quote, semicolon, backtick, brace or whitespace cannot reach nginx or a
  Traefik label. The alternative, escaping, was rejected: a broken value should
  fail the run, not be quietly rewritten.
* **`tls_zones` must cover the site's domains.** A wildcard covers one label
  (`www.zone`), not two (`a.b.zone`) and not the bare zone. If they do not
  match, Traefik would silently serve the default certificate; preflight
  fails first. This also means an apex domain on a site with `tls_zones` is
  rejected until the apex option noted under Routing exists.
* **`content_dir` must be under `static_sites_content_root`** (no `..`).
  Otherwise a site could point outside the mount and bypass the check that
  the content disk is mounted.
* The content mount size is compared in decimal GB (10^9 bytes), which is
  slightly more lenient than GiB, so a disk with filesystem overhead still
  clears a floor set just under its nominal size.

### Per-site apply, no shared handler

nginx config is bind-mounted, so Compose does not see it change. Plain
handlers cannot loop, which is why `docker_nginx` was rejected. `site.yml`
registers the result of rendering `site.conf` and runs the reload as the
next task with `when: <result> is changed`, instead of using a handler.
This keeps the work per-site and failures isolated. Handlers with templated
names were considered and not chosen.

Tested by `tests/functional.py`, against Docker:

* A config-only change (`site.conf`) leaves compose with nothing to do, so
  the reload task runs `docker exec static-<name> nginx -t` and then
  `nginx -s reload`. The test confirms the container id is unchanged and
  the new limit is live. A broken config fails at `nginx -t`, before the
  reload, so the old config keeps serving (this path is not tested).
* A compose-level change (the memory cap) makes `docker_compose_v2`
  recreate the container, and the reload tasks then skip, since the new
  container already has the new file.
* A second run with nothing changed reports no changes.
* `robots.txt` is removed from the site's `nginx/` directory when a site
  stops setting `robots_txt`. Site directories and containers of sites
  dropped from `static_sites` are not removed (the role never deletes).
* `install.yml` writes the two drop-ins (idempotent), removes the
  journald one when `static_sites_manage_journald` is off, and removes the
  docker one when both settings that feed it are off. The `daemon-reload`
  and the journald restart are tagged `molecule-notest` and are not
  exercised by the test; the container-less paths are checked by running
  with the drop-in paths pointed at scratch files.
* The role writes files without setting an owner, so they belong to the
  user Ansible runs as (root under `become`, which this role needs anyway).

### Verification after deploy

A label typo (entrypoint, middleware name) drops the route with no error,
and a missing certificate shows up as the default cert being served. The
traefik role's preflight cert checks cover only its own sites, not these
labels. So `verify.yml` requests each domain with
`curl --resolve host:443:127.0.0.1` and **normal certificate verification**:
when a wildcard has not been issued, Traefik serves its default certificate,
the hostname does not match, and curl fails with exit 60. That catches the
silent failure. Retries cover DNS-01 issuance delay. While using Let's
Encrypt staging set `static_sites_verify_tls: false`.

* For each selected site and each of its domains, `curl --resolve
  <host>:443:127.0.0.1` over HTTPS to `/`, expecting 200, or the configured
  status for a redirect site (no redirects are followed). No DNS is
  involved. A site that serves neither an index file nor an autoindex
  answers 403 and fails the check, which also catches an empty content
  mount that has no autoindex.
* Each failing domain is retried 18 times, 10 seconds apart (3 minutes), for
  a first DNS-01 order. The first domain that still fails stops the run,
  so a failed issuance costs one wait, not one per domain.
* A site with a non-empty blocked-user-agent list also gets one request with
  its first token as the user-agent, expecting 403. That catches a
  mislabelled `<name>-blockbots` router, which fails silently.
* Failure messages name the domain, the status received and the curl exit
  code. Exit code 60 adds that the wildcard has probably not been issued
  and points at the Traefik log.
* The address, port, retries, delay and timeout are constants in
  `vars/main.yml` (`static_sites_verify_*`), not public variables; the test
  overrides the port to reach a test Traefik. `curl` must be installed on
  the host; a missing one fails with a message that says so.
* Tested: a healthy deployment passes; an untrusted certificate fails with
  exit 60 and its explanation; a stopped site fails naming its domain; a
  crawler token the deployed router does not list fails with the blockbots
  message. Not tested: a real wildcard being issued (no ACME), and the
  retry waiting for a slow issuance (the test uses one retry).

---

## Consumer side

A playbook (illustrative):

```yaml
- hosts: web
  roles:
    - role: realtime.docker
    - role: realtime.traefik
    - role: realtime.docker_static_sites
```

The `static_sites` list goes in the host's variables
(`host_vars/<host>/static_sites.yml`). Traefik's own variables need **no**
per-site additions. The DNS-provider API token needs edit rights on every
zone that gets a wildcard, and those zones must be hosted there first.

---

## Risks

* **Lost content mount.** Covered by the preflight assert and the
  `RequiresMountsFor` drop-in. An unmounted content root otherwise serves
  empty sites silently.
* **Crawl becomes disk reads.** A host whose RAM cannot hold the content in
  page cache is I/O-bound while a crawler walks a large archive, regardless
  of nginx limits; limits are the defense.
* **Let's Encrypt staging is global.** `traefik_acme_caserver` applies to the
  whole Traefik instance, and the traefik role's staging procedure deletes
  the staging `acme-*.json`, which can also hold certificates the host
  already relies on. So the first issuance for new zones goes straight to
  production. Cost: a mistake (wrong token scope, zone not yet hosted at the
  DNS provider) burns a production order, and a repeatedly failing order can
  hit the failed-validation limit. Check token scope and zone hosting before
  the first run.
* **journald drops** under a heavy crawl; see Logging.

---

## Open questions

* **Archive directory listings.** Listings give crawlers a map of every
  file, so the limits and the 403 router carry the defense for a large
  archive. Stock nginx `autoindex` ignores `HEADER.html` and `README.html`;
  if a site depends on them, the image choice reopens (a fancyindex build, or
  another server).
* **Redirect site as a container or as Traefik only.** The role keeps one
  nginx container per site, including redirect sites. A Traefik
  `redirectregex` middleware with `noop@internal` would need no container.
  Revisit if the extra container is not worth it.
* **Optional defenses.** A CrowdSec-style plugin and an Anubis challenge
  proxy for the worst sites. Evaluate after the base limits are measured.
* **Removing a site.** Dropping a site from `static_sites` leaves its
  directory and container. Decide whether the role should offer a removal
  mode.

---

## Testing

All of these run in CI (`.github/workflows/ci.yml`).

* `tests/preflight_matrix.py`: preflight under ansible-core 2.20 with mocked
  facts, 38 cases. The Docker checks are not covered.
* `tests/functional.py`: applies four sites through the role's own
  `site.yml` and `install.yml` into real nginx containers behind a real
  Traefik v3.8, then checks routing, headers, `robots.txt`, redirects,
  per-client limits, the bandwidth cap, hardening, idempotence, the reload
  and recreate paths, the crawler 403, the Traefik rate limit and verify
  (72 checks).
* `molecule/default/`: Debian trixie, Ubuntu noble and Ubuntu resolute
  containers (geerlingguy images) with three fixture sites and 40 testinfra
  tests on the files the role writes, plus idempotence. The containers have
  no Docker daemon, so everything tagged `molecule-notest` is skipped (the
  mount and Docker checks, `docker compose up`, the nginx reload, the
  systemd reload and journald restart, verify).

Not covered anywhere: ACME and the DNS-provider resolver (the test Traefik
uses its default certificate), the journald logging driver (Docker Desktop
has none; the test uses `json-file`), systemd itself, check mode, and a
broken `site.conf` during an update.

## References

* `ansible-role-traefik`: `README.md` and `DESIGN.md` (label convention,
  `web` and `websecure` entrypoints, network `traefik_proxy`).
* `ansible-role-docker_phpbb`: model for a Traefik-labelled container
  (`phpbb_traefik_*` variables, preflight, journald, molecule layout).
* `ansible-role-docker_nginx`: nginx in Docker; reference only.
* `ansible-role-docker`.
