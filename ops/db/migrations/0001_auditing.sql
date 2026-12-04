-- ═══════════════════════════════════════════════════════════════════════════
-- 0001_auditing.sql — audit_logs tamper-evidence + immutability (baseline)
-- ═══════════════════════════════════════════════════════════════════════════
-- Merged from the retired Phase-6 pair (PLAN_V3 §Phase B, Appendix B):
--   * scripts/migration_phase6_audit_hash.sql       (VULN-6.6 hash chain)
--   * scripts/migration_phase6_audit_immutable.sql  (VULN-6.6 immutability)
--
-- Objects created (semantically identical to the sources — R-B2):
--   * extension pgcrypto
--   * function compute_audit_hash()  + trigger audit_hash_trigger (BEFORE INSERT)
--   * function prevent_audit_modify() + triggers prevent_audit_update (BEFORE
--     UPDATE), prevent_audit_delete (BEFORE DELETE), prevent_audit_truncate
--     (BEFORE TRUNCATE, per statement)
--   * REVOKE UPDATE, DELETE, TRUNCATE ON audit_logs FROM PUBLIC (contract
--     STEP B.1). Table owners (the bot's POSTGRES_USER) keep their rights, so
--     application INSERTs are unaffected.
--
-- Idempotency (R-B3): CREATE EXTENSION IF NOT EXISTS / CREATE OR REPLACE
-- FUNCTION / DROP TRIGGER IF EXISTS + CREATE TRIGGER / ADD|DROP COLUMN IF
-- EXISTS. Three merge adjustments, idempotency/compilation-only (R-B2):
--   1. the backfill loop skips rows whose row_hash is already set, and seeds
--      prev_h from the newest hashed row — so a re-run on a fully-hashed table
--      performs zero UPDATEs and therefore cannot collide with the immutability
--      triggers created later in this same file;
--   2. the backfill runs BEFORE the immutability triggers are created
--      (original: two files, hash-then-immutable — order preserved);
--   3. bug fix over the source: the inner exception condition
--      `feature_not_enabled` does not exist in PostgreSQL (SQLSTATE 0A000 is
--      `feature_not_supported`) — the source trigger function could not even
--      compile on PostgreSQL 15; semantics unchanged (same guard: leave
--      row_hash NULL if pgcrypto's digest() is unavailable).
--
-- The runner owns transactions: this file contains no BEGIN/COMMIT.
-- ═══════════════════════════════════════════════════════════════════════════

-- ── 1. Enable pgcrypto for SHA-256 digest() ─────────────────────────────────
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ── 2. Hash chain columns (NULL initially — backfilled below) ───────────────
ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS prev_hash CHAR(64);
ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS row_hash  CHAR(64);

-- ── 3. Drop updated_at column (audit rows are immutable — VULN-6.6) ─────────
ALTER TABLE audit_logs DROP COLUMN IF EXISTS updated_at;

-- ── 4. Drop any legacy updated_at trigger from previous migrations ──────────
DROP TRIGGER IF EXISTS trg_set_updated_at_audit_logs ON audit_logs;
DROP FUNCTION IF EXISTS set_updated_at_audit_logs();

-- ── 5. compute_audit_hash(): row_hash = SHA-256 over canonical JSON + chain ─
-- prev_hash is set by the trigger to the row_hash of the previous audit row
-- (ordered by id DESC), or NULL if there is no previous row.
CREATE OR REPLACE FUNCTION compute_audit_hash()
RETURNS TRIGGER AS $$
DECLARE
    canonical_json TEXT;
    prev_row_hash  CHAR(64);
BEGIN
    -- Skip hash computation for SQLite (during dev tests) — pgcrypto may not
    -- be available. The application-layer audit_service also computes hashes
    -- for portability.
    BEGIN
        SELECT row_hash INTO prev_row_hash
          FROM audit_logs
         WHERE row_hash IS NOT NULL
         ORDER BY id DESC
         LIMIT 1;
    EXCEPTION WHEN OTHERS THEN
        prev_row_hash := NULL;
    END;

    NEW.prev_hash := prev_row_hash;

    -- Canonical JSON representation — column order matters for hash stability
    canonical_json := json_build_object(
        'id',          NEW.id,
        'admin_id',    NEW.admin_id,
        'action',      NEW.action,
        'target_type', NEW.target_type,
        'target_id',   NEW.target_id,
        'details',     NEW.details,
        'created_at',  NEW.created_at,
        'prev_hash',   NEW.prev_hash
    )::text;

    -- SHA-256 hex digest (64 chars)
    BEGIN
        NEW.row_hash := encode(digest(canonical_json::bytea, 'sha256'), 'hex');
    EXCEPTION WHEN feature_not_supported THEN
        -- pgcrypto not available — leave row_hash NULL (app layer handles)
        NEW.row_hash := NULL;
    END;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- ── 6. BEFORE INSERT trigger ────────────────────────────────────────────────
DROP TRIGGER IF EXISTS audit_hash_trigger ON audit_logs;
CREATE TRIGGER audit_hash_trigger
BEFORE INSERT ON audit_logs
FOR EACH ROW EXECUTE FUNCTION compute_audit_hash();

-- ── 7. Backfill existing rows (id ASC so each prev_hash links to prior row) ─
-- Merge adjustment: only rows with row_hash IS NULL are (re)hashed, and the
-- chain seed is taken from the newest already-hashed row. On a table that is
-- fully hashed this loop is a no-op — see header note (R-B3).
DO $$
DECLARE
    r RECORD;
    prev_h CHAR(64) := NULL;
    canon  TEXT;
    h      CHAR(64);
BEGIN
    SELECT row_hash INTO prev_h
      FROM audit_logs
     WHERE row_hash IS NOT NULL
     ORDER BY id DESC
     LIMIT 1;

    FOR r IN SELECT id, admin_id, action, target_type, target_id, details, created_at
             FROM audit_logs
             WHERE row_hash IS NULL
             ORDER BY id ASC LOOP
        canon := json_build_object(
            'id',          r.id,
            'admin_id',    r.admin_id,
            'action',      r.action,
            'target_type', r.target_type,
            'target_id',   r.target_id,
            'details',     r.details,
            'created_at',  r.created_at,
            'prev_hash',   prev_h
        )::text;
        BEGIN
            h := encode(digest(canon::bytea, 'sha256'), 'hex');
        EXCEPTION WHEN OTHERS THEN
            h := NULL;
        END;
        UPDATE audit_logs SET prev_hash = prev_h, row_hash = h WHERE id = r.id;
        prev_h := h;
    END LOOP;
END $$;

-- ── 8. prevent_audit_modify(): raises on UPDATE / DELETE / TRUNCATE ─────────
CREATE OR REPLACE FUNCTION prevent_audit_modify()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'VULN-6.6: audit_logs is immutable — UPDATE and DELETE are not allowed';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS prevent_audit_update ON audit_logs;
CREATE TRIGGER prevent_audit_update
BEFORE UPDATE ON audit_logs
FOR EACH ROW EXECUTE FUNCTION prevent_audit_modify();

DROP TRIGGER IF EXISTS prevent_audit_delete ON audit_logs;
CREATE TRIGGER prevent_audit_delete
BEFORE DELETE ON audit_logs
FOR EACH ROW EXECUTE FUNCTION prevent_audit_modify();

DROP TRIGGER IF EXISTS prevent_audit_truncate ON audit_logs;
CREATE TRIGGER prevent_audit_truncate
BEFORE TRUNCATE ON audit_logs
FOR EACH STATEMENT EXECUTE FUNCTION prevent_audit_modify();

-- ── 9. Immutability REVOKE (defense-in-depth; owners keep their rights) ─────
REVOKE UPDATE, DELETE, TRUNCATE ON audit_logs FROM PUBLIC;

-- Verification (manual, after applying):
--   SELECT id, action, prev_hash, row_hash FROM audit_logs ORDER BY id DESC LIMIT 5;
--   UPDATE audit_logs SET action = 'TEST' WHERE id = 1;   -- must raise VULN-6.6
--   TRUNCATE audit_logs;                                   -- must raise VULN-6.6
