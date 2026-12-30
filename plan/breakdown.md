# Quillharbor milestone breakdown

The task is a full migration of a frozen PHP/MySQL microblogging community to a
canonical PostgreSQL service with dual-write, resumable backfill, reconcile,
cutover and rollback. Work is split into nine milestones; each checkpoint records
its artifact digests, UTC window, wait time, token accounting, exit code and
evidence file in `plan/checkpoints.jsonl`, and `python ops/dagcheck.py` rejects a
missing checkpoint, a dependency cycle or a digest drift.

## Dependency graph

```
        M0
       /  |  \
      M1  M2  |
       \  /   |
        M3    |
         \    |
          M4  |
           \  |
          M5  |
          /\   |
         M6 M7 |
          \/   |
          M8 ---+
```

Full node table (id, title, depends_on):

| Node | Depends on | Deliverable | Checkpoint (what must be true) | Evidence |
| --- | --- | --- | --- | --- |
| M0 | -- | frozen legacy reference + synthetic seed | 600 members, 3000 posts, 1500 revisions, 6000 likes, 3000 follows load; every edge case present; stack cold-boots 3x egress-free | evidence/ac1/boot.json |
| M1 | M0 | target schema, dual-write legacy mirror, compose stack | schema creates; writes in dual mode mirror MySQL with shared timestamps | evidence/ac2/grade-ref.json |
| M2 | M0 | canonical model library (text, time, PHP meta, graph, tags, mentions) | G1-G3 canonical views pass for all members/posts | evidence/ac2/grade-ref.json |
| M3 | M0, M1, M2 | backfill + reconcile | G2 parity, G5 drift detection, mode gating, rollback | evidence/ac2/grade-ref.json |
| M4 | M1, M2, M3 | HTTP API, identity, migration control | G1, G4, G6 green | evidence/ac2/grade-ref.json |
| M5 | M0, M4 | black-box grader (6 groups) | reference 6/6, starter 0/6 | evidence/ac2/grade.json |
| M6 | M5 | mutation matrix (30 single-point mutants) | all valid, all killed, 0 survived, 0 timeout | evidence/ac3/summary.json |
| M7 | M4, M5 | model trial + anti-cheat audit | 1 isolated trial recorded; 10 vectors blocked | evidence/ac5/audit.json |
| M8 | M0, M5, M6, M7 | rights, SBOM, documentation | RIGHTS_OK; synthetic=all; unknown licences=0 | evidence/ac6/rights.json |

## Timing, waiting and token accounting

Every checkpoint carries `started_at`, `ended_at`, `wait_ms`, `tokens_in`,
`tokens_out`, `exit_code` and `token_source`. Wall-clock windows come from the
filesystem timestamps of the produced artefacts and evidence files; `wait_ms` is
the span of each node in milliseconds. The agent runtime does not expose per-node
token counters, so `tokens_in`/`tokens_out` use a `characters/4` estimate of the
dependency and own artifact sizes and `token_source` states this explicitly.
The DAG check fails if any field is missing, any timestamp ends before it starts,
any wait or token value is negative, or any artifact digest changed.
