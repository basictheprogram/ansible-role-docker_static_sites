# TODO — docker_static_sites

See `DESIGN.md` for context on each item.

## Repository

- [x] **GitHub repo** created and pushed (2026-12-19):
  `github.com/basictheprogram/ansible-role-docker_static_sites`, public.
- [x] **CI runs and passes** on GitHub (lint, molecule on 3 platforms x
  ansible-core 2.20 and latest, and the behaviour job). The first run failed
  because the runner has no `shfmt`; the workflow now installs it. The
  behaviour job's functional test passes on Linux.
- [x] **CI branch is `ansible-core-2.20`** (2026-12-19), the default branch,
  matching `docker_phpbb`. The `branches` lists in `ci.yml` and the
  dependabot comment follow it. `main` still exists on GitHub; delete it once
  nothing points at it.
- [ ] **Action versions** are copied from `docker_phpbb` (checkout v7,
  setup-python v7, cache v6). The cached table in
  `roles/_template/github-actions-versions.md` is stale; do not use it.
  Dependabot keeps the pins current once the repo exists.
- [ ] **Role name is provisional.** If it changes, update `meta/main.yml`,
  `README.md`, `CLAUDE.md`, the `static_sites_` prefix and the
  `issue_tracker_url`.
- [ ] **`roles/_template/.gitignore` is not sorted**, so the
  `file-contents-sorter` pre-commit hook fails on every role synced from it.
  Sort the template's file once. (The 2026-12-19 sync kept this role's
  sorted copy.)
- [ ] **`roles/_template/.pre-commit-config.yaml` is behind this role.** The
  merged Dependabot PRs moved gitleaks to v8.30.1, ruff-pre-commit to v0.17.7
  and hadolint to v2.16.1; the template still pins v8.30.0, v0.15.16 and
  v2.14.0. The sync kept this role's newer revs. Bump the template, or every
  role synced from it starts a hook behind.
- [ ] **`roles/_template/CLAUDE.md` "Testing locally" tells readers to run
  `molecule converge`/`verify`/`test` locally**, which contradicts the
  CI-only rule for molecule (the images use too much disk). The sync kept the
  template wording; change the template, then re-sync.

## Testing gaps

- [ ] **Keep the argument-spec checks.** They were run once from a scratch
  copy with a stub task (valid input passes; bad type, missing `domains`,
  typo'd keys, partial limits override, bad redirect status and non-integer
  burst are rejected). Re-create them as a molecule scenario so they do not
  depend on a scratch copy.
- [ ] **Two preflight checks are untested:** the Docker socket and the
  `traefik_proxy` network. They need a Docker host and are tagged
  `molecule-notest`. The socket check was seen to fail on a Mac with no
  socket; the network check was never reached. It is the same task as in
  `docker_phpbb`, with a different variable name.
- [ ] **`tests/preflight_matrix.py` and `tests/functional.py` stay outside
  molecule:** they need `uvx` and, for the second, a Docker daemon, which
  the molecule containers lack. They run in CI as the `behaviour` job.
- [ ] **Untested paths in the apply tasks:** a broken `site.conf` (the
  `nginx -t` task should fail the run and leave the old config serving),
  check mode, and removing a site from `static_sites` (the role leaves its
  directory and container; decide whether that is acceptable).
- [ ] **Verify against a real certificate:** the test Traefik serves a
  self-signed one, so only `static_sites_verify_tls: false` passes and the
  strict mode is only tested as a failure. Confirm on a real host that a real
  wildcard passes with verification on, and how long the first issuance takes
  against the 3-minute retry window (18 x 10 s; the constants are in
  `vars/main.yml`).
- [ ] **Verify the templates on a real host:** the journald logging driver
  (tag and `labels` option), ACME with the DNS provider issuing the per-zone
  wildcards, and `$remote_addr` showing the real client (it needs the real
  Traefik entrypoint, whose forwarded-header trust the test Traefik only
  approximates).
- [ ] **Verify on a real host that journald rate-limits per unit**, so the
  `docker.service` `LogRateLimit*` drop-in covers every container.

## Design follow-ups

- [ ] **`curl` on the host.** verify needs it and the role does not install
  it. Decide whether the role should.
- [ ] **`content_dir` must sit under `static_sites_content_root`.** A
  per-site opt-out is the alternative, but it weakens the mount guard.
- [ ] **A bare-zone (apex) domain on a site with `tls_zones` is rejected.**
  Intended for now, since a wildcard does not cover the apex. If an apex is
  ever served, `tls_zones` needs an apex option (not designed).
- [ ] **A partial override of a role-wide limits dict fails validation.**
  That is intended; mention it in the README example.
- [ ] **`static_sites_content_min_size_gb` defaults to 100**, which suits one
  deployment. Decide whether a generic default should be lower, or unset
  and required.
- [ ] Review the initial crawler user-agent list, the starting request
  limits and the journald rate-limit burst once there is log data. All are
  guesses.
- [ ] Before the first production certificate issuance (staging is skipped,
  see Risks in `DESIGN.md`), confirm the DNS-provider token has edit rights
  on the new zones and the zones are hosted there.
