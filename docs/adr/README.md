# Architecture Decision Records

One page per significant decision: context, decision, alternatives, consequences.

| ADR | Decision |
|---|---|
| [0001](0001-server-rendered-ui.md) | Server-rendered pages with Flask and plain JavaScript |
| [0002](0002-engine-adapter.md) | Use the validated engine as a library through an adapter |
| [0003](0003-background-jobs.md) | Celery with Redis for background jobs |
| [0004](0004-database.md) | SQLite for development, PostgreSQL for demo and server |
| [0005](0005-content-addressed-files.md) | Store uploaded files by SHA-256 |
| [0006](0006-typed-core-json-display.md) | Typed tables for trades and checks, JSON rows for display sheets |
| [0007](0007-progress-polling.md) | Progress by polling |
| [0008](0008-mapping-versions.md) | Version reference workbooks as whole files in version 1 |
| [0009](0009-repositories.md) | Internal repository plus a sanitised public repository |
| [0010](0010-decimal-money.md) | Decimal for money |
