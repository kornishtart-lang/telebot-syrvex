-- Provision a tenant in the shared PostgreSQL.
-- Variables: {TENANT_ID}, {PG_DATABASE}, {PG_ROLE}, {PG_PASSWORD},
--            {PG_CONNECTION_LIMIT}, {PG_STATEMENT_TIMEOUT}
-- Run as: psql -U postgres -f this.sql (superuser)
-- Idempotent: safe to run multiple times.
-- ملاحظة: الحدود معلَّمة (لا مسطرة 10/30000) لأن خطة pro ترفعها
-- (768M/connlimit 20) — انظر botctl_lib/state.py: PLANS.

DO $$
BEGIN
    -- 1. Role (login with password)
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{PG_ROLE}') THEN
        CREATE ROLE {PG_ROLE} LOGIN PASSWORD '{PG_PASSWORD}'
            CONNECTION LIMIT {PG_CONNECTION_LIMIT};
        RAISE NOTICE 'Created role {PG_ROLE}';
    ELSE
        RAISE NOTICE 'Role {PG_ROLE} already exists';
    END IF;

    -- 2. Database (owner = role)
    IF NOT EXISTS (SELECT FROM pg_database WHERE datname = '{PG_DATABASE}') THEN
        EXECUTE 'CREATE DATABASE {PG_DATABASE} OWNER {PG_ROLE}';
        RAISE NOTICE 'Created database {PG_DATABASE}';
    ELSE
        RAISE NOTICE 'Database {PG_DATABASE} already exists';
    END IF;
END $$;

-- 3. Revoke public access (defense in depth)
REVOKE ALL ON DATABASE {PG_DATABASE} FROM PUBLIC;
GRANT CONNECT ON DATABASE {PG_DATABASE} TO {PG_ROLE};
GRANT ALL ON DATABASE {PG_DATABASE} TO {PG_ROLE};

-- 4. Per-tenant statement timeout (applied at connection time)
-- Set via ALTER ROLE so it's the default for every session
ALTER ROLE {PG_ROLE} SET statement_timeout = {PG_STATEMENT_TIMEOUT};  -- 30 seconds (basic)
ALTER ROLE {PG_ROLE} SET lock_timeout = 5000;        -- 5 seconds
ALTER ROLE {PG_ROLE} SET idle_in_transaction_session_timeout = 60000;  -- 60 seconds
