-- Create non-root application user (idempotent)
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'n8n_app') THEN
    CREATE ROLE n8n_app LOGIN PASSWORD 'placeholder';
  END IF;
END
$$;

-- The password is set via environment at runtime; we grant privileges here
GRANT ALL PRIVILEGES ON DATABASE n8n TO n8n_app;
GRANT ALL ON SCHEMA public TO n8n_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO n8n_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO n8n_app;
