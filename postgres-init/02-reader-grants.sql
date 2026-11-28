-- Run AFTER alembic migrations have created the tables.
-- Grants the reader role SELECT on all ORB tables.
-- Called by the migrate service after alembic upgrade head.

\c observer

GRANT USAGE ON SCHEMA public TO alt_paper_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO alt_paper_reader;

-- Ensure future tables are also readable
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT SELECT ON TABLES TO alt_paper_reader;
