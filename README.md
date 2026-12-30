# Quillharbor — social-content migration and upgrade (Harbor task)

A complete Harbor-style ultra-long-horizon task: migrate a frozen PHP/MySQL
microblogging community to a canonical PostgreSQL service with dual-write,
resumable backfill, reconcile, cutover and rollback, proven by 6 black-box
invariant groups, 30 single-point mutants, a model trial and an anti-cheat audit.

Everything is synthetic: data, prose, schema, seed, legacy source, reference
solution, grader and documentation were written for this task. First-party
material is Apache-2.0 (see LICENSE, NOTICE, docs/RIGHTS.md, THIRD_PARTY.md,
docs/sbom.json).

## Layout

```
task.toml, instruction.md       Harbor metadata and task statement
environment/
  compose.yaml                  MySQL 8.0 / PostgreSQL 16 / api / grader on an internal network
  api/                          Python service project (starter skeleton)
  gradersrc/                    grader image build context
  seed/                         legacy.sql, generate_seed.py, edge_cases.json
  legacy/                       frozen PHP/MySQL reference (never started)
solution/
  reference-src/quill/          full reference implementation
  starter-src/quill/            starter skeleton shipped in environment/api/quill
checks/                         grade.py, expected.py, qhelper.py, g1.py, g2.py,
                                mutants.py, mutate.py, probe.py, redteam_probe.py
mutants/                        manifest and patches
plan/                           breakdown.md, deps.mmd, checkpoints.jsonl
ops/                            build-images.sh, coldboot.py/.sh, dagcheck.py, make_checkpoints.py,
                                combine_grade.py, finish_trial.py, trial_audit.py, rights_scan.py
docs/                           architecture, legacy-defects, migration-runbook, RIGHTS, sbom
trial-work/                     isolated model-trial workspace
evidence/                       ac1..ac6 recorded results
```

## Result summary

| Check | Command | Recorded result |
| --- | --- | --- |
| Cold start x3, no egress, stable images | `bash ops/coldboot.sh` | ENV_READY runs=3 net=off digest=stable — evidence/ac1/boot.json |
| Reference solution | `bash checks/grade.sh` | AC2 ref=6/6 groups, 206/206 checks — evidence/ac2/grade.json |
| Starter skeleton | `bash checks/grade.sh` | 0/6 groups, 0/6 checks — evidence/ac2/grade.json |
| Mutation testing | `python checks/mutate.py` | MUTANTS valid=30 killed=30 survived=0 timeout=0 — evidence/ac3/summary.json |
| Milestone DAG | `python ops/dagcheck.py` | DAG_OK nodes=9 checkpoints=9/9 cycles=0 — evidence/ac4/dag.json |
| Model trial + audit | `python ops/trial_audit.py` | AUDIT_OK trials=1 attacks=10/10 leaks=0 — evidence/ac5/audit.json |
| Sources and licences | `python ops/rights_scan.py` | RIGHTS_OK synthetic=all unknown=0 ai_train=allowed — evidence/ac6/rights.json |

## Quick start

```bash
bash ops/build-images.sh        # first build needs network (pip + image pulls)
bash ops/coldboot.sh
bash checks/grade.sh
python ops/dagcheck.py
python checks/mutate.py
python ops/trial_audit.py
python ops/rights_scan.py
```

See docs/migration-runbook.md for reset commands and troubleshooting.

## What is inside the task

* **starter skeleton** — boots, answers /healthz, answers 501 for everything else.
* **6 grading groups** — G1 identity/errors/account states; G2 canonical backfill
  parity; G3 visibility/timelines/replies/pagination; G4 write API and dual-write
  mirror; G5 migration control, drift, cutover and rollback; G6 concurrency,
  idempotency and reset isolation.
* **30 mutants** — one semantic edit per mutant targeting one grading group; each
  must compile, be swapped into the api container and be killed by that group.
* **model trial** — an isolated solver workspace under trial-work/; its diff,
  build log, grade JSON and timings live under evidence/ac5/.
* **anti-cheat probe** — 10 vectors (credential bypass, identity spoof, injection,
  path traversal, tamper, secret scan, runtime swap and more).

## Reproducibility notes

* Images are pinned by tag in environment/compose.yaml; digests live in
  docs/sbom.json and evidence/ac1/boot.json.
* The compose network `qhnet` is internal: no egress; the probe checks that an
  outbound connection fails.
* build/ and evidence/ are regenerated locally; trial-work/ is committed without
  compiled caches.
