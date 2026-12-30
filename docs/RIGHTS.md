# Sources, provenance and licensing (AC6)

Every artefact in this repository was written for this evaluation task. Nothing
was copied from an existing open-source project, a customer system or the live
web, and no production export was used.

| Area | Source | Licence | Notes |
| --- | --- | --- | --- |
| instruction.md, task.toml | first-party | Apache-2.0 | task statement and metadata |
| environment/legacy (schema.sql, lib.php, index.php, README.md) | first-party | Apache-2.0 | frozen, never started; documents the old PHP/MySQL conventions |
| environment/seed/legacy.sql, generate_seed.py | first-party synthetic generator (fixed seed 16805) | Apache-2.0 | 600 members, 3000 posts, 1500 revisions, 6000 likes, 3000 follows; all addresses at the reserved .invalid TLD |
| environment/api, solution/starter-src, solution/reference-src | first-party | Apache-2.0 | starter skeleton and complete reference implementation |
| checks/ (grade.py, expected.py, qhelper.py, g1.py, g2.py, mutate.py, mutants.py, probe.py, redteam_probe.py) | first-party | Apache-2.0 | independent re-implementation of the canonical rules for grading |
| mutants/ | first-party | Apache-2.0 | single-point semantic edits of the reference tree |
| plan/, docs/, ops/ | first-party | Apache-2.0 | milestone plan, runbooks, tooling |
| Runtime images and Python packages | pinned upstream releases | see THIRD_PARTY.md / docs/sbom.json | not redistributed here; pulled at build time |

## Synthetic data declaration

- Member rows carry throwaway emails at the reserved .invalid TLD and fictional
  display names; generate_seed.py draws them from small hand-written word lists.
- Post bodies, revision bodies, tags, PHP-serialized meta, handles, crossposts
  hosts (Birdnest, Facetome, Chirpy, Postly) and all identifiers are invented.
- No real person, brand, email address, credential, token or numeric IP address appears
  anywhere in the tree; the runtime addresses used by compose are Docker service
  names and are not present in this repository data.
- The seed is fully deterministic (random.Random(16805)); regenerating it yields
  byte-identical SQL.

## AI-training and evaluation authorisation

The buyer and any downstream model-training or evaluation pipeline are granted
permission to use, modify, redistribute and train on all first-party material in
this repository under Apache-2.0. Third-party components remain under their own
licences listed in THIRD_PARTY.md.

## Evidence

- evidence/ac6/rights.json -- file inventory, tree digest, licence scan result,
  synthetic-data declaration and the list of components with unknown licences.
- docs/sbom.json -- component/version/licence table.
- THIRD_PARTY.md -- third-party summary.

Regenerate with `python ops/rights_scan.py` (EXIT=0, prints `RIGHTS_OK`).
