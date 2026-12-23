# 0001: Tests run against the Compose Postgres

Date: 2026-12-22

**Context.** The app depends on Postgres features (pgvector, row locks, full-text search) that SQLite or mocks cannot reproduce.

**Decision.** `make check` starts the `db` service from `compose.yaml` and the tests run against it, both locally and in GitHub Actions. There is no separate CI database definition.

**Trade-off.** `make check` needs Docker and is slower to start than an in-memory database. In return, local and CI runs use the same image and the same migrations, so a passing check means the real database behaves as tested. **Update, M5.** Tests use a separate database on that server (`<db>_test`). The app now continues unfinished runs when it starts, so a test app on the development database could have finished a real run with the fake model.
