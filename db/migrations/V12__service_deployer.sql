-- Existing services retain the CI fallback until their first CD binding.
DO $$
BEGIN
    BEGIN
        CREATE ROLE dogstack_cd NOLOGIN NOBYPASSRLS;
    EXCEPTION WHEN duplicate_object OR unique_violation THEN
        NULL;
    END;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'dogstack_cd'
               AND (rolcanlogin OR rolbypassrls OR rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication))
    THEN
        RAISE EXCEPTION 'Unsafe Dogstack CD role';
    END IF;
END
$$;

ALTER TABLE service ADD COLUMN cd_role name UNIQUE,
    ADD CONSTRAINT distinct_service_writers CHECK (cd_role IS DISTINCT FROM ci_role OR cd_role IS NULL);

GRANT USAGE ON SCHEMA public TO dogstack_cd;
GRANT SELECT (id, cd_role) ON service TO dogstack_cd;
GRANT SELECT, INSERT (environment, service_id, artifact, commit_sha, instance, started_at, ended_at, release_label),
    UPDATE (ended_at) ON deployment TO dogstack_cd;

CREATE POLICY service_cd ON service FOR SELECT TO dogstack_cd USING (cd_role = session_user);
CREATE POLICY deployment_cd_read ON deployment FOR SELECT TO dogstack_cd
    USING (EXISTS (SELECT 1 FROM service s WHERE s.id = service_id AND s.cd_role = session_user));
CREATE POLICY deployment_cd_insert ON deployment FOR INSERT TO dogstack_cd
    WITH CHECK (EXISTS (SELECT 1 FROM service s WHERE s.id = service_id AND s.cd_role = session_user));
CREATE POLICY deployment_cd_close ON deployment FOR UPDATE TO dogstack_cd
    USING (ended_at IS NULL AND EXISTS (
        SELECT 1 FROM service s WHERE s.id = service_id AND s.cd_role = session_user))
    WITH CHECK (ended_at IS NOT NULL AND EXISTS (
        SELECT 1 FROM service s WHERE s.id = service_id AND s.cd_role = session_user));

ALTER POLICY deployment_ci_insert ON deployment
    WITH CHECK (EXISTS (SELECT 1 FROM service s WHERE s.id = service_id
        AND s.ci_role = session_user AND s.cd_role IS NULL));
ALTER POLICY deployment_ci_close ON deployment
    USING (ended_at IS NULL AND EXISTS (SELECT 1 FROM service s WHERE s.id = service_id
        AND s.ci_role = session_user AND s.cd_role IS NULL))
    WITH CHECK (ended_at IS NOT NULL AND EXISTS (SELECT 1 FROM service s WHERE s.id = service_id
        AND s.ci_role = session_user AND s.cd_role IS NULL));
