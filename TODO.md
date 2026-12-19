# TODO — docker_static_sites

See `DESIGN.md` for context on each item.

## Repository

- [ ] **Create the GitHub repo and push.** The repo has a local history on
  `main` and no remote. The `issue_tracker_url` in `meta/main.yml` assumes
  `github.com/basictheprogram/ansible-role-docker_static_sites`; change it if
  the repo lives elsewhere.
- [ ] **CI has not run.** `.github/workflows/ci.yml` and `dependabot.yml`
  (from `ansible-role-docker_phpbb`) are checked with `yamllint` and
  `actionlint` only, because a workflow cannot run until the repo is on
  GitHub. Three jobs: lint (pre-commit), molecule (3 platforms x
  ansible-core 2.20 and latest) and a `behaviour` job that runs
  `tests/preflight_matrix.py` and `tests/functional.py` on the runner's
  Docker. Watch the first runs for: `uv` from pip providing `uvx`, the
  functional test on Linux (it has only run on Docker Desktop), and
  `ansible-core` latest in the molecule matrix.
- [ ] **CI branch is `main`.** `docker_phpbb` uses `ansible-core-2.20`
  because it was migrated on a branch; a new repo has no reason to. Change the
  `branches` lists and the dependabot comment if the default branch differs.
- [ ] **Action versions** are copied from `docker_phpbb` (checkout v7,
  setup-python v7, cache v6). The cached table in
  `roles/_template/github-actions-versions.md` is stale; do not use it.
  Dependabot keeps the pins current once the repo exists.
- [ ] **Role name is provisional.** If it changes, update `meta/main.yml`,
  `README.md`, `CLAUDE.md`, the `static_sites_` prefix and the
  `issue_tracker_url`.
- [ ] **`roles/_template/.gitignore` is not sorted**, so the
  `file-contents-sorter` pre-commit hook fails on every role synced from it.
  Sort the template's file once.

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
