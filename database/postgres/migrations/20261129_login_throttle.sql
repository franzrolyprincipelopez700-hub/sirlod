BEGIN;

CREATE TABLE IF NOT EXISTS login_throttles (
    browser_id uuid PRIMARY KEY,
    failures smallint NOT NULL CHECK (failures BETWEEN 1 AND 5),
    expires_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS login_throttles_expiry ON login_throttles (expires_at);

ALTER TABLE login_throttles ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON login_throttles FROM PUBLIC;

DROP POLICY IF EXISTS login_throttles_api ON login_throttles;
CREATE POLICY login_throttles_api ON login_throttles
    USING (current_user = 'sirlod_practica_app')
    WITH CHECK (current_user = 'sirlod_practica_app');

DO $$
DECLARE
    role_name text;
BEGIN
    FOR role_name IN SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated', 'service_role') LOOP
        EXECUTE format('REVOKE ALL ON login_throttles FROM %I', role_name);
    END LOOP;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'sirlod_practica_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON login_throttles TO sirlod_practica_app;
    END IF;
END
$$;

COMMIT;
