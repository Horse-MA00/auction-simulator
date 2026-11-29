# Database setup and compatibility

The SQLAlchemy storage layer supports SQLite for local development and PostgreSQL for concurrent use. The receiver, event reducer and authorization projection are shared by both backends.

## Choosing a database

SQLite is the default and needs no separate server. PostgreSQL is the recommended deployment database when several researchers run concurrent experiments. Accounts, sessions, versioned strategies, agent decisions and ordered run events fit a relational model. PostgreSQL provides transactions, constraints, row locking and multi-version concurrency control. These capabilities are described in the [official PostgreSQL overview](https://www.postgresql.org/about/).

The environment settings are resolved in this order:

1. Non-empty `AUCTION_DATABASE_URL`, such as `postgresql+psycopg://USER:PASSWORD@HOST:5432/DATABASE`.
2. `AUCTION_DB_PATH`, defaulting to `data/auction.sqlite3`.

The app and administrator CLI must use the same setting. Special characters inside connection URL credentials must be percent-encoded. Never commit a URL containing a real password.

## Existing SQLite installations

Keep the existing SQLite file and start the updated backend with its original `AUCTION_DB_PATH`. Startup creates any missing tables alongside the existing accounts, runs and events.

When upgrading from the three-portal version, existing administrators retain their usernames, passwords and valid sessions. Accounts created for manual bidding or hosting remain in the database and cannot sign in to the lab. Historical hosted runs remain in storage and are excluded from lab queries. To give a researcher access, provision a laboratory account with an available username:

```bash
uv run python -m backend.auction_sim.admin create admin
```

No automatic migration moves SQLite accounts or experiments into PostgreSQL. Changing the connection setting selects another database; the old SQLite file remains available. Export completed experiments before planning a separate migration. A JSON export is an audit record, not a database backup or an implemented import format.

## Development container and test administrator

`compose.dev.yaml` is for local development and testing only. It starts PostgreSQL 18 and the application without a `.env` file. The database password defaults to `auction-dev`, PostgreSQL is published on `127.0.0.1:5433` (`POSTGRES_PORT`), and the application on `127.0.0.1:8000` (`AUCTION_PORT`).

```bash
docker compose -f compose.dev.yaml up --build        # application and database
docker compose -f compose.dev.yaml up --wait postgres    # database only
```

The dev container runs `python -m backend.auction_sim.dev_seed` before starting Uvicorn. The fixture connects to `auction-dev-postgres:5432/auction` using the network alias assigned in the dev Compose project. It creates the local administrator `admin` with password `admin` only when that name is available. For a database-only setup, run `docker compose -f compose.dev.yaml run --rm --build --no-deps simulator python -m backend.auction_sim.dev_seed` after starting PostgreSQL. Ordinary application startup never seeds an account. Use the dev volume only for local testing because its accounts persist across restarts.

When its volume is first created, the container also runs `docker/postgres/init/01-create-test-database.sql`, which creates the `auction_test` database for the integration tests below. Initialization scripts do not run again on an existing volume; remove the volume with `docker compose -f compose.dev.yaml down -v` to recreate it.

## PostgreSQL Compose

`compose.postgres.yaml` is a standalone alternative to the default SQLite Compose configuration. It starts PostgreSQL 18 and the same application image. Provide `POSTGRES_PASSWORD` in a local `.env` file. The example file intentionally has no password value. A generated hexadecimal password, such as the output of `openssl rand -hex 32`, is suitable for the URL interpolation used by this Compose file.

```bash
docker compose -f compose.postgres.yaml up --build
docker compose -f compose.postgres.yaml exec simulator python -m backend.auction_sim.admin create admin
```

The application binds to loopback. Its host port defaults to 8000 and can be changed with `AUCTION_PORT`. PostgreSQL has no published host port and is reached through the private Compose network. The database and account password configured by the PostgreSQL image are separate from application user passwords.

PostgreSQL 18 stores data under a versioned directory beneath `/var/lib/postgresql`, so the named volume mounts that parent directory. This follows the [official PostgreSQL Docker image guidance](https://hub.docker.com/_/postgres). Do not reuse the older `/var/lib/postgresql/data` mount convention for this configuration.

The PostgreSQL image's initialization environment variables apply only when its data volume is empty. Editing `.env` later does not rotate an existing database password. Maintain the volume and use database administration tools for credential changes and backups. For a managed or public deployment, provision an application-scoped database role and configure the managed database's TLS connection requirements.

## Concurrency and transactions

SQLite serializes writes with `BEGIN IMMEDIATE`. PostgreSQL mutations lock the run row before selecting its next actor and committing the resulting snapshot and event. Concurrent requests can therefore advance different runs while serialized writes prevent duplicate settlement of the same run. Reader transactions use repeatable-read snapshots on PostgreSQL so a request projects a consistent state and event history.

## Integration tests

The normal test suite uses temporary SQLite databases. PostgreSQL tests are enabled only when `AUCTION_TEST_DATABASE_URL` is present:

```bash
# Set AUCTION_TEST_DATABASE_URL to a dedicated test database in your environment.
uv run pytest backend/tests/test_postgres.py
```

With the development container running, the dedicated database is available at `postgresql+psycopg://auction:auction-dev@127.0.0.1:5433/auction_test`.

These tests create a uniquely named schema per test, then remove only that schema. The test account therefore needs permission to create schemas. Use a dedicated test database. Without the variable, PostgreSQL tests are skipped rather than reported as having passed. The GitHub Actions PostgreSQL job starts a disposable PostgreSQL 18 service and supplies this setting.
