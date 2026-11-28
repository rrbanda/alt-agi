-- PostgreSQL initialisation for Altoguarda intelligence stack.
-- Runs once when the postgres container first starts (empty data directory).
-- Creates the application roles used by the ORB worker and reader.

-- Executor role: used by the ORB worker and migrations (read + write)
CREATE ROLE alt_paper_executor WITH LOGIN PASSWORD :'executor_pass';

-- Reader role: used by the intelligence-export reader (read-only)
CREATE ROLE alt_paper_reader   WITH LOGIN PASSWORD :'reader_pass';

-- Grant executor full access on the database
GRANT ALL PRIVILEGES ON DATABASE observer TO alt_paper_executor;

-- Reader gets connect; table grants follow after migrations run
GRANT CONNECT ON DATABASE observer TO alt_paper_reader;
