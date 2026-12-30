# Third-party components

The task itself is first-party code under Apache-2.0. Only these external
components are used, all pulled at image build time (pinned versions):

| Component | Version | Kind | Licence | Source |
| --- | --- | --- | --- | --- |
| python | 3.11-slim | container image | PSF-2.0 | docker.io/library/python |
| mysql | 8.0 | container image | GPL-2.0-only | docker.io/library/mysql |
| postgres | 16 | container image | PostgreSQL Licence | docker.io/library/postgres |
| psycopg[binary] | 3.2.3 | library | LGPL-3.0-only | pypi.org |
| PyMySQL | 1.1.1 | library | MIT | pypi.org |
| tzdata (wheel) | 2024.2 | data | Apache-2.0 | pypi.org |
| IANA tz database | 2024a | data | public domain | IANA via tzdata |

No third-party source is copied into this repository. The frozen legacy
reference under environment/legacy is first-party synthetic code, not an
upstream distribution. Full component list: docs/sbom.json.
