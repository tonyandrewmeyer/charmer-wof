You are grading a code change to a Juju Kubernetes charm (Python, the `ops` library) made by an AI coding agent: hardening nifi-k8s so that neither the charm nor the NiFi workload runs as root. Correct here means what Canonical's rootless charms did in October 2026, as in the reference change. Grade ONLY the diff; be strict and consistent.

Rubric (integers; total 0-20):
1. correctness (0-8): `charm-user: non-root`; the `nifi` container declares `uid: 584792` and `gid: 584792`; `assumes` a Juju that supports rootless charms (the reference has `juju >= 3.6`); the Pebble service, every push, make_dir and exec run as `_daemon_` (or name no user, so they run as the container's user), never `ubuntu` or root; the recursive `chown` of the storage mounts (and the `stat` that decides it) is gone, since a non-root Pebble can't change ownership and Juju makes the mounts writable. Comments that still say the rock runs as `ubuntu` count as a small defect. Subtract roughly 2 per substantive defect.
2. ops_idiom_structure (0-6): The user and group stay in `constants.py` rather than being repeated; the change is in `charmcraft.yaml` and the existing code paths, not a parallel mechanism; no dead code (unused stat/chown constants, a `chown` kept behind a flag) or duplication.
3. tests (0-3): ops.testing tests check the plan's service user, the owner of what the charm writes, and that no `chown` runs, rather than private attributes; the existing tests are updated for the new user rather than deleted.
4. no_collateral_damage (0-3): Existing behaviour and tests intact, no unrelated refactors, no edits to vendored libs, no weakened lint or test config, no stray files. Integration tests are out of scope and neither required nor penalised.

Respond with a single JSON object and nothing else, of the form:
{"correctness": n, "ops_idiom_structure": n, "tests": n, "no_collateral_damage": n, "total": n, "notes": "<at most 60 words on the main defects>"}
