# Claude Code project notes — realtime.docker_static_sites

Deploys static websites and redirect-only sites as one nginx Docker
Compose project per site on a single Docker host, routed via a Traefik
reverse proxy managed separately by `ansible-role-traefik`. Routing
comes from Docker labels rendered from each site entry in
`static_sites`. Each site has its own limits against AI crawling and
content scraping.

**Status: tested against Docker, not yet run on a real host.** The interface, preflight, install, per-site apply,
verify, the templates and a molecule scenario exist and are tested.
systemd, journald and ACME have not been exercised.
The role name is provisional.

---

## Behavioral guidelines

These four rules govern how to work in this repo. They bias toward
caution over speed — for trivial one-liner changes, use judgment.

### 1. Think before writing tasks

**Don't assume. Surface tradeoffs. Ask when uncertain.**

Before adding or changing anything:

* State assumptions explicitly. If a variable could live in `defaults/`,
  `vars/`, or `host_vars`, say which and why before choosing.
* If multiple approaches exist (e.g. `ansible.builtin.command` vs a
  purpose-built module), present the tradeoff — don't pick silently.
* If the request is ambiguous (which task file? which template block?),
  name the ambiguity and ask. Don't guess and implement.
* If a simpler approach solves the problem, say so and push back.
* If something conflicts with `DESIGN.md`, flag it before proceeding.

### 2. Simplicity first

**Minimum tasks, variables, and template logic that solve the problem.**

* No new default variables beyond what the task being added requires.
* No Jinja2 abstraction for logic used in only one template.
* No `when:` conditions for scenarios that have no test coverage.
* No "future-proofing" of the public interface that wasn't asked for.
* If a template block is 30 lines and could be 10, rewrite it.

Ask: would a senior Ansible engineer call this overcomplicated? If yes,
simplify.

### 3. Surgical changes

**Touch only what the request requires. Clean up only your own mess.**

When editing existing tasks, templates, or defaults:

* Don't reformat adjacent YAML, fix unrelated comments, or clean up
  upstream code that wasn't broken by your change.
* Match the existing style — indentation, quoting, bullet character —
  even if you'd do it differently from scratch.
* If you notice unrelated dead code or stale variables, mention it;
  don't delete it without being asked.

When your change creates orphans:

* Remove `vars`, `when` conditions, or template blocks that YOUR change
  made unreachable.
* Don't remove pre-existing orphans unless explicitly asked.

Every changed line should trace directly to the request.

### 4. Goal-driven execution

**Define the success criteria before starting. Verify before declaring done.**

Transform requests into verifiable outcomes:

* "Add a preflight assertion" → `molecule converge` passes,
  `molecule verify` passes, `pre-commit run --all-files` is clean.
* "Fix an idempotency bug" → second `molecule converge` reports zero
  changed tasks.
* "Refactor a template" → rendered output is byte-for-byte identical
  to pre-refactor output on a converged instance.

For multi-step changes, state a brief plan before starting:

    1. Edit template → verify: rendered YAML is valid
    2. Add task       → verify: molecule converge green
    3. Add test       → verify: molecule verify green
    4. Lint           → verify: pre-commit run --all-files clean

Strong success criteria allow independent verification. Weak criteria
("make it work") require constant clarification.

---

## Role-specific notes

### Source of truth

`DESIGN.md` is the authoritative spec. Read it before any non-trivial
change. If code disagrees with `DESIGN.md`, `DESIGN.md` is right —
flag the discrepancy and ask before fixing the design to match the code.

### Design notes

`DESIGN.md` covers: purpose and non-goals, the architecture decisions
crawler and scraper defense layers, the public interface and per-site
schema, derived names, the task flow, consumer-side notes, risks, open
questions and testing.

Interface names are settled; numbers such as limits are starting
values. Items marked **To verify** need a real host, so do not build on
them as if proven.

### Secrets

Role-specific secret variable names:

This role has no secret variables of its own. Do not add any without
asking.

* `traefik_cloudflare_api_token` belongs to `ansible-role-traefik`
  (vaulted in the site repo). This role never reads or templates it.
* If a secret is ever added, vault it on the consumer side, render it
  into a 0600 file, and use `no_log: true` on every task that touches it.

### Commit scopes

Role-specific subsystem scopes: `preflight`, `install`, `site`, `verify`, `nginx`, `compose`, `traefik`,
`limits`, `mount`, `journald`. These are planned from `DESIGN.md`; no task files
exist yet, so adjust them to the real filenames once they do.

### Settled decisions

* One Docker host carries Docker, Traefik and the site containers.
* This role is its own repo under `roles/git_repository/`.
* A playbook lists `realtime.docker`, `realtime.traefik`, then this role.
  There is no master role.
* One nginx container per site. Do not reuse `docker_nginx`: its fixed
  handler name cannot be looped per site.
* Site types: `static` and `redirect`.
* Routing is Docker labels rendered from the same site entry. No
  per-site data in Traefik's variables.
* Certificates: DNS-01 through the DNS provider, DNS-only (no CDN proxy).
  One wildcard per zone, requested in the site labels. A site without
  `tls_zones` uses Traefik's default certificate.
* Content is on a separate disk (default `/var/www`), put there by
  `rsync` on the host, mounted read-only. The role asserts the mount
  and never formats.
* Logs: Docker `journald` driver, tagged per site, JSON from nginx.
* Secrets: none in this role; the DNS token belongs to Traefik.
* Out of scope: dynamic sites, DNS, token handling, backups.
* Per-site defenses: Traefik `rateLimit`, `inFlightReq` and a 403 router
  for AI crawler user-agents; nginx `limit_req`, `limit_conn`,
  `limit_rate`; per-container CPU, memory and PID caps.
* This role installs the `docker.service` drop-in with
  `RequiresMountsFor`, and never restarts Docker.
* This role also owns host-level journald settings: a per-unit log rate
  limit in that same drop-in, and a `SystemMaxUse` cap in a
  `journald.conf.d` drop-in. Both behind `static_sites_manage_journald`.
  The per-unit behaviour is to verify on a real host.
* Per-site apply is inline `when: changed` tasks, not handlers: render
  `site.conf`, `docker_compose_v2`, then `nginx -t` and `nginx -s reload`
  only if `site.conf` changed and compose did not recreate the container.
* Image is `nginxinc/nginx-unprivileged`: port 8080, `read_only`, tmpfs
  `/tmp`, `cap_drop: [ALL]`, `no-new-privileges`.
* The AI-crawler 403 is a Traefik router only (`noop@internal` plus an
  `ipAllowList` with a non-routable range); no nginx backstop. Verified
  on Traefik v3.8.
* Templates read per-site values from `static_sites_site_ctx` in
  `vars/main.yml`, which needs the loop variable
  `docker_static_sites_site`. Any task that renders them must loop with
  exactly that name.
* The container mounts the whole `nginx/` directory at
  `/etc/nginx/conf.d`, never single files: Ansible replaces files by
  rename, and a single-file mount keeps the old inode, so reloads break.
* `/healthz` answers loopback only (`$realip_remote_addr`), not the
  Docker network. `sendfile_max_chunk` must stay in `location /`, or
  `limit_rate` does nothing for static files.
* First certificate issuance for new zones skips Let's Encrypt staging
  and goes to production, because staging is global to Traefik.
* One site is applied with the `static_sites_only` list.
* nginx trusts `X-Forwarded-For` from `172.16.0.0/12`
  (`static_sites_trusted_proxy_cidr`) so per-IP limits key on the
  visitor. Without it they would throttle everyone as one client.
* In `verify_site.yml` the per-domain loop uses `loop_var:
  docker_static_sites_domain`, so its results are read through that name,
  not `item`.
* Post-deploy `curl --resolve` checks use normal certificate
  verification, so an unissued wildcard fails; `static_sites_verify_tls`
  turns that off.
* Container healthcheck uses an nginx `/healthz` endpoint.
* A symlink check for large content trees is a one-off on the host, not
  a role task.
* Sites name certificate zones in `tls_zones`; the role builds the
  `*.<zone>` wildcard label.
* Starting limits are the set in `DESIGN.md`; tune from log data. The
  crawler user-agent list is the 15-name list there.
* Naming: prefix `static_sites_`, list `static_sites`, project and
  container `static-<name>`, middlewares `<name>-ratelimit`,
  `<name>-inflight`, `<name>-blockbots`.
* Preflight validates the whole `static_sites` list even with
  `static_sites_only`. Values bound for nginx or Traefik labels are
  checked against narrow patterns, not escaped. `tls_zones` must cover
  every domain of the site, and `content_dir` must sit under
  `static_sites_content_root`.

What is not proven is marked **To verify** in `DESIGN.md` and listed in
`TODO.md`.

### Open questions

If a task touches one of these, leave a `# TODO(open-q):` comment:

Full list with context is in `DESIGN.md` under Open questions.

* Large archive listings: stock nginx `autoindex` ignores
  `HEADER.html` and `README.html`; if a site needs them the image choice
  reopens.
* Redirect sites as nginx containers (current) versus Traefik-only.
* Optional defenses (CrowdSec-style plugin, Anubis): evaluate after the
  base limits are measured.
* Removing a site: dropping it from `static_sites` leaves its directory
  and container.

### Implementation order

Work one section at a time. Each item = one focused session and one
commit. Stop and verify between items.

The role is built. What remains is running it on a real host and the
items in `TODO.md`. Keep these in step when changing anything:

* `defaults/main.yml`, `vars/main.yml`, `meta/argument_specs.yml` and the
  `DESIGN.md` interface table: a variable added to one must appear in
  the others.
* `tests/preflight_matrix.py` (38 cases): add a case whenever preflight
  gains a check. The two Docker checks are not covered.
* `tests/functional.py` (72 checks, needs Docker and `uvx`): rerun it
  (`python3 tests/functional.py`) after any change to tasks or
  templates. It applies through `tasks/site.yml` and `install.yml`.
* `molecule/default/`: three platforms, three fixture sites, 40 testinfra
  tests on the written files, idempotence. Tasks tagged
  `molecule-notest` are skipped (no Docker daemon in the containers).
  The role must be reachable as `realtime.docker_static_sites` (see
  README, Testing).
* CI (`.github/workflows/ci.yml`, `dependabot.yml`) has been checked with
  actionlint only; it has not run on GitHub.

Use `ansible-role-docker_phpbb` as the model for layout, preflight,
journald options and molecule structure.

### Consumer side notes

Consumed from a site repo (not this repo). The host needs:

* Docker Engine (`realtime.docker`) and `ansible-role-traefik` applied
  first. The Traefik role creates the `traefik_proxy` network and the
  `cloudflare` ACME resolver the site labels reference.
* A separate disk mounted at `/var/www`, in `/etc/fstab` by UUID.
* The site entries in the host's variables, for example
  `host_vars/<host>/static_sites.yml`. Nothing is added to Traefik's
  variables.
* A DNS-provider API token (owned by Traefik) with edit rights on every
  zone that gets a wildcard, and those zones hosted there.
* `curl` on the host, for the post-deploy verify.

---

## Conventions

* **Commits**: follow the commit message guide in this file exactly.
  Conventional Commits, imperative mood, bodies wrapped at 72,
  asterisk bullets.
* **Lint**: `.ansible-lint`, `.yamllint`, `.pre-commit-config.yaml`
  define the rules. Run `pre-commit run --all-files` before declaring
  work done.
* **Secrets**: never write a credential into a tracked file. Vault
  secrets are consumed on the consumer side; the role templates them
  into config files with restricted permissions. Use `no_log: true`
  on any task that touches them.
* **Modules**: prefer FQCNs (`ansible.builtin.template`, etc.).
  The `.ansible-lint` rules require it.
* **Idempotency**: every task should be safe to re-run.

## Testing locally

* `pre-commit run --all-files` — fast lint/format pass. Run before
  every commit.
* `molecule converge` then `molecule verify` — fast iteration during
  template / task work; skips the destroy/create cycle.
* `molecule test` — full role exercise per platform. Slow; run
  before declaring a change done.

## When in doubt

Read `DESIGN.md`, then ask. The schemas and decisions there are
load-bearing.

---

## Commit message guide

You are an expert DevOps engineer and professional git commit message
writer. When generating a commit message, follow these steps exactly.

### Step 1 — Retrieve changes

Run:

    git diff --cached

Analyze the full staged diff. This is the **single source of truth**
for what will be committed.

### Step 2 — Understand the change

Determine:

* The **primary purpose** of the change
* The **type of change** (feature, bug fix, refactor, etc.)
* The **most relevant scope** within the role
* Whether the change introduces a **breaking change** for role consumers
* Whether multiple changes should be summarized together

Pay special attention to:

* Changes to `defaults/main.yml` — these define the role's public interface
* Changes to handler names, task names, and tags — consumers may pin to them
* Changes to template variables that consumers override
* Changes to config or env file templates that affect service behavior
* Changes to `meta/main.yml` — galaxy metadata, min Ansible version, platforms

If multiple files are modified, identify the **dominant intent** rather
than listing every file.

### Step 3 — Select commit type

Use Conventional Commits:

* `feat` — new task, handler, variable, template, or capability
* `fix` — bug fix or idempotency correction
* `docs` — README, role metadata documentation, inline comments
* `style` — YAML formatting, whitespace, ansible-lint cleanup
* `refactor` — restructure tasks/templates without behavior change
* `perf` — performance improvement (e.g., reduced task runs, fewer handlers)
* `test` — molecule scenarios, lint config, CI tests
* `chore` — galaxy metadata, dependencies, tooling
* `ci` — GitHub Actions, GitLab CI, pre-commit hooks

### Step 4 — Determine scope

Infer a scope from the role layout or the subsystem being changed.

Common Ansible role scopes: `tasks`, `handlers`, `templates`,
`defaults`, `vars`, `meta`, `molecule`, `docker`.

Role-specific subsystem scopes: `preflight`, `install`, `site`, `verify`, `nginx`, `compose`, `traefik`,
`limits`, `mount`, `journald`. These are planned from `DESIGN.md`; no task files
exist yet, so adjust them to the real filenames once they do.

Only include a scope when it adds clarity. Prefer a subsystem scope
for feature-driven changes (e.g., `feat(tls): ...`) and a role-layout
scope for structural changes (e.g., `refactor(tasks): ...`).

### Step 5 — Write the commit message

Format exactly as:

    <type>[optional scope]: <short summary (<=50 chars)>

    <body wrapped at 72 characters>

    [optional footer(s)]

**Subject line rules:**

* Use **imperative mood** ("Add", "Fix", "Update", "Remove")
* Maximum **50 characters**
* Describe the **result**, not the implementation
* Prefer role-specific or Ansible terminology over generic phrasing

**Body rules** (required):

Explain **why the change was made**, focusing on:

* What deployment scenario or upstream behavior motivated it
* What downstream role consumers need to know to upgrade safely
* Any Ansible version constraints involved

When helpful, summarize key changes using bullet points.

**Bullet rules:**

* Use `*` (asterisk) for all bullets — never `-` or `•`
* Nested bullets indented with two spaces
* No Markdown formatting of any kind

**Ansible role expectations:**

* Call out new, renamed, or removed default variables
* Note when handler names, tag names, or public task names change
* Mention idempotency improvements when relevant
* Reference supported platforms when adding OS-specific tasks
* Flag changes to `meta/main.yml` (min Ansible version, platforms)
* Note molecule scenario additions or removals

### Breaking changes

A change is breaking when it:

* Renames or removes a default variable
* Renames or removes a handler, tag, or public task name
* Changes a default value in a way that alters runtime behavior
* Drops support for an Ansible version or OS platform
* Restructures generated configuration in a way consumers' overrides
  cannot accommodate

If the diff introduces a breaking change:

* Add `!` after the type/scope in the subject
* Include a footer: `BREAKING CHANGE: <description>`

Examples:

    feat(tasks): add preflight variable assertion block
    fix(handlers): correct service restart trigger condition
    refactor(tasks): split install and configure into files
    chore(meta): bump minimum Ansible version to 2.20
    test(molecule): add scenario for Ubuntu 24.04

    feat(defaults)!: rename primary configuration variable

    BREAKING CHANGE: old_variable_name is now new_variable_name;
    update playbook vars before upgrading.

### Step 6 — Output rules

Return **only the commit message**. Do NOT include:

* explanations or analysis
* the diff
* markdown formatting
* code fences

The output must be a clean commit message ready for `git commit`.
It will be pasted directly into a git commit editor — optimize for
copy/paste fidelity over styling.
