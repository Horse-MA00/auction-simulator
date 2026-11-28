-- Executed by the postgres image only when its data volume is first initialized.
-- A separate database for `pytest backend/tests/test_postgres.py`, which creates and
-- drops its own schemas there (see docs/database.md).
CREATE DATABASE auction_test OWNER auction;
