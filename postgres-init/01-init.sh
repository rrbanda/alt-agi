#!/bin/bash
# Runs automatically inside the PostgreSQL container on first start.
# Creates application roles using environment variables for passwords.
set -e

EXECUTOR_PASS="${POSTGRES_EXECUTOR_PASSWORD:-altagi-executor-dev}"
READER_PASS="${POSTGRES_READER_PASSWORD:-altagi-reader-dev}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
    DO \$\$
    BEGIN
      IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'alt_paper_executor') THEN
        CREATE ROLE alt_paper_executor WITH LOGIN PASSWORD '${EXECUTOR_PASS}';
      END IF;
      IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'alt_paper_reader') THEN
        CREATE ROLE alt_paper_reader WITH LOGIN PASSWORD '${READER_PASS}';
      END IF;
    END
    \$\$;

    -- PostgreSQL 15+ restricts schema public — executor needs CREATE to run migrations
    GRANT ALL PRIVILEGES ON DATABASE ${POSTGRES_DB} TO alt_paper_executor;
    GRANT CREATE, USAGE ON SCHEMA public TO alt_paper_executor;
    ALTER DATABASE ${POSTGRES_DB} OWNER TO alt_paper_executor;
    GRANT CONNECT ON DATABASE ${POSTGRES_DB} TO alt_paper_reader;
    GRANT USAGE ON SCHEMA public TO alt_paper_reader;
EOSQL

echo "Roles alt_paper_executor and alt_paper_reader created."
