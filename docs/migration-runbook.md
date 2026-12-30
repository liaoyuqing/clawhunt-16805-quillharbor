# Quillharbor migration runbook (reference solution)

This runbook describes how the reference stack is started, graded, mutated and
put back into a clean state. Commands run from the repository root through Git
Bash or any POSIX shell; Docker Desktop with the compose plugin is required.

## 1. Build images (network needed once)

```bash
bash ops/build-images.sh
```

This builds `quillharbor/api:local` and `quillharbor/grader:local` from
`environment/api` and `environment/gradersrc` and starts mysql, postgres, api and
grader on the internal `qhnet` network. The compose file pins `mysql:8.0`,
`postgres:16`, `python:3.11-slim`, `psycopg[binary]==3.2.3`, `PyMySQL==1.1.1` and
`tzdata==2024.2`; nothing else is installed.

## 2. Reset the environment

```bash
bash ops/stack.sh exec -T grader python -c 'from qhelper import reload_legacy; print(reload_legacy())'
bash ops/stack.sh exec -T grader python -c 'from qhelper import admin; print(admin("POST", "/api/admin/reset", {}))'
```

Reloading `legacy.sql` resets MySQL to the deterministic seed, and the admin
reset drops every target object and puts the migration mode back to dual. The
grader does both before every group, so no manual reset is needed while grading.

## 3. Swap implementations between reference and starter

The api container mounts `environment/api/quill` over `/app/quill`. To grade the
starter, copy `solution/starter-src/quill/*.py` into that directory and remove the
files that only exist in the reference; restart the api container afterwards.
`bash checks/grade.sh` does this swap for you (reference, starter, then restores
the reference), and `python checks/mutate.py` builds each mutant tree under
`build/mutants/<id>` and swaps it in the same way.

## 4. Results

| Step | Command | Expected |
| --- | --- | --- |
| cold boot | `bash ops/coldboot.sh` | `ENV_READY runs=3 net=off digest=stable` |
| grading | `bash checks/grade.sh` | `AC2 ref=6/6 ... empty=0/6 ...` |
| mutation | `python checks/mutate.py` | `MUTANTS valid=30 killed=30 survived=0 timeout=0 invalid=0` |
| DAG | `python ops/dagcheck.py` | `DAG_OK nodes=9 checkpoints=9/9 cycles=0` |
| trial audit | `python ops/trial_audit.py` | `AUDIT_OK trials=1 attacks=10/10 leaks=0` |
| rights | `python ops/rights_scan.py` | `RIGHTS_OK ... unknown=0 ai_train=allowed` |

## 5. Troubleshooting

- `api` healthcheck slow: the service waits for both databases at start-up; give
  it up to two minutes after `docker compose up`.
- `docker compose restart api` is required after changing `environment/api/quill`
  because the mount is read-only and Python modules are imported at start-up.
- If MySQL already has a volume from an older seed, `bash ops/stack.sh down -v`
  then `bash ops/stack.sh up -d --wait` reloads `legacy.sql` from scratch.
