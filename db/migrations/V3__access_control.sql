-- The deployment administrator provisions a distinct login for each consumer and service CI.
DO $$
DECLARE
    group_name name;
BEGIN
    FOREACH group_name IN ARRAY ARRAY['dogstack_app', 'dogstack_ci']::name[] LOOP
        IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = group_name) THEN
            BEGIN
                EXECUTE format('CREATE ROLE %I NOLOGIN NOBYPASSRLS', group_name);
            EXCEPTION WHEN duplicate_object OR unique_violation THEN
                -- Another database in the cluster may provision the group concurrently.
                NULL;
            END;
        END IF;
        IF EXISTS (
            SELECT FROM pg_roles WHERE rolname = group_name
              AND (rolcanlogin OR rolbypassrls OR rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication)
        ) THEN
            RAISE EXCEPTION 'Unsafe Dogstack role: %', group_name;
        END IF;
    END LOOP;
END
$$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;

ALTER TABLE consumer ADD COLUMN db_role name UNIQUE;
ALTER TABLE service ADD COLUMN ci_role name UNIQUE;
ALTER TABLE snapshot ADD COLUMN import_xid xid8 NOT NULL DEFAULT pg_current_xact_id();

CREATE TABLE access_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    db_role name NOT NULL DEFAULT session_user,
    action text NOT NULL,
    consumer_id text NOT NULL,
    purpose text NOT NULL,
    user_id text NOT NULL,
    project_id text NOT NULL,
    workspace_id text NOT NULL,
    task_id text,
    snapshot_ids bigint[] NOT NULL
);

GRANT USAGE ON SCHEMA public TO dogstack_app, dogstack_ci;
GRANT SELECT ON consumer, dataset_reader, dataset, service, snapshot, snapshot_release,
    deployment, entity, relation, evidence, coverage_gap, card TO dogstack_app;
GRANT INSERT (action, consumer_id, purpose, user_id, project_id, workspace_id, task_id, snapshot_ids)
    ON access_audit TO dogstack_app;

GRANT SELECT ON service, snapshot, snapshot_release, deployment TO dogstack_ci;
GRANT INSERT (service_id, commit_sha, content_digest, schema_version, repo, extractor, config_digest)
    ON snapshot TO dogstack_ci;
GRANT INSERT (snapshot_id) ON snapshot_release TO dogstack_ci;
GRANT INSERT (environment, service_id, artifact, commit_sha, instance, started_at, ended_at)
    ON deployment TO dogstack_ci;
GRANT UPDATE (ended_at) ON deployment TO dogstack_ci;

ALTER TABLE consumer ENABLE ROW LEVEL SECURITY;
CREATE POLICY consumer_app ON consumer FOR SELECT TO dogstack_app
    USING (db_role = session_user);

ALTER TABLE dataset_reader ENABLE ROW LEVEL SECURITY;
CREATE POLICY dataset_reader_app ON dataset_reader FOR SELECT TO dogstack_app
    USING (
        purpose = current_setting('dogstack.purpose', true)
        AND EXISTS (
            SELECT FROM consumer AS c WHERE c.id = consumer_id
              AND c.id = current_setting('dogstack.consumer', true)
              AND c.project_id = current_setting('dogstack.project', true)
              AND c.workspace_id = current_setting('dogstack.workspace', true)
        )
        AND NULLIF(btrim(current_setting('dogstack.user_id', true)), '') IS NOT NULL
    );

-- The configured limit bounds the session limit, even if a caller sets a broader value.
CREATE FUNCTION dogstack_read_audiences(requested_dataset text) RETURNS text[]
    LANGUAGE sql STABLE SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT ARRAY(
        SELECT audience FROM unnest(c.audiences) AS audience
        WHERE audience = ANY(string_to_array(current_setting('dogstack.audiences', true), ','))
    )
    FROM dataset_reader AS d JOIN consumer AS c ON c.id = d.consumer_id
    WHERE d.dataset_id = requested_dataset
      AND c.db_role = session_user
      AND c.id = current_setting('dogstack.consumer', true)
      AND c.project_id = current_setting('dogstack.project', true)
      AND c.workspace_id = current_setting('dogstack.workspace', true)
      AND d.purpose = current_setting('dogstack.purpose', true)
      AND NULLIF(btrim(current_setting('dogstack.user_id', true)), '') IS NOT NULL
$$;

ALTER TABLE dataset ENABLE ROW LEVEL SECURITY;
CREATE POLICY dataset_app ON dataset FOR SELECT TO dogstack_app
    USING (dogstack_read_audiences(id) IS NOT NULL);

ALTER TABLE service ENABLE ROW LEVEL SECURITY;
CREATE POLICY service_app ON service FOR SELECT TO dogstack_app
    USING (dogstack_read_audiences(dataset_id) IS NOT NULL);
CREATE POLICY service_ci ON service FOR SELECT TO dogstack_ci
    USING (ci_role = session_user);

ALTER TABLE snapshot ENABLE ROW LEVEL SECURITY;
CREATE POLICY snapshot_read ON snapshot FOR SELECT TO dogstack_app, dogstack_ci
    USING (EXISTS (SELECT FROM service AS svc WHERE svc.id = service_id));
CREATE POLICY snapshot_ci_import ON snapshot FOR INSERT TO dogstack_ci
    WITH CHECK (EXISTS (SELECT FROM service AS svc WHERE svc.id = service_id AND svc.ci_role = session_user));

ALTER TABLE snapshot_release ENABLE ROW LEVEL SECURITY;
CREATE POLICY release_read ON snapshot_release FOR SELECT TO dogstack_app, dogstack_ci
    USING (EXISTS (SELECT FROM snapshot AS s WHERE s.id = snapshot_id));
CREATE POLICY release_ci_publish ON snapshot_release FOR INSERT TO dogstack_ci
    WITH CHECK (EXISTS (
        SELECT FROM snapshot AS s JOIN service AS svc ON svc.id = s.service_id
        WHERE s.id = snapshot_id AND svc.ci_role = session_user
    ));

ALTER TABLE deployment ENABLE ROW LEVEL SECURITY;
CREATE POLICY deployment_read ON deployment FOR SELECT TO dogstack_app, dogstack_ci
    USING (EXISTS (SELECT FROM service AS svc WHERE svc.id = service_id));
CREATE POLICY deployment_ci_insert ON deployment FOR INSERT TO dogstack_ci
    WITH CHECK (EXISTS (SELECT FROM service AS svc WHERE svc.id = service_id AND svc.ci_role = session_user));
CREATE POLICY deployment_ci_close ON deployment FOR UPDATE TO dogstack_ci
    USING (
        ended_at IS NULL
        AND EXISTS (SELECT FROM service AS svc WHERE svc.id = service_id AND svc.ci_role = session_user)
    )
    WITH CHECK (
        ended_at IS NOT NULL
        AND EXISTS (SELECT FROM service AS svc WHERE svc.id = service_id AND svc.ci_role = session_user)
    );

-- Child rows can only be written by the owning CI in the transaction that imports their snapshot.
DO $$
DECLARE
    target_table name;
BEGIN
    FOREACH target_table IN ARRAY ARRAY['entity', 'relation', 'evidence', 'coverage_gap', 'card']::name[] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', target_table);
        EXECUTE format('GRANT INSERT ON %I TO dogstack_ci', target_table);
        EXECUTE format(
            'CREATE POLICY import_ci ON %I FOR INSERT TO dogstack_ci WITH CHECK (EXISTS (
                SELECT FROM snapshot AS s JOIN service AS svc ON svc.id = s.service_id
                WHERE s.id = snapshot_id AND s.import_xid = pg_current_xact_id() AND svc.ci_role = session_user
            ))', target_table
        );
    END LOOP;
END
$$;

CREATE POLICY entity_app ON entity FOR SELECT TO dogstack_app
    USING (EXISTS (
        SELECT FROM snapshot AS s JOIN service AS svc ON svc.id = s.service_id
        WHERE s.id = snapshot_id AND audiences && dogstack_read_audiences(svc.dataset_id)
    ));

-- Evaluate local references inside the importing snapshot. Cross-service references
-- use the latest formal snapshot the reader can access for the referenced service.
CREATE FUNCTION dogstack_visible_entity(
    origin_snapshot bigint, referenced_service text, referenced_kind text, referenced_id text
) RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT EXISTS (
        SELECT FROM entity
        WHERE entity.snapshot_id = CASE
            WHEN referenced_service = origin.service_id THEN origin.id
            ELSE (
                SELECT s.id FROM snapshot AS s JOIN snapshot_release AS r ON r.snapshot_id = s.id
                WHERE s.service_id = referenced_service ORDER BY r.released_at DESC, s.id DESC LIMIT 1
            )
        END
          AND entity.kind = referenced_kind AND entity.id = referenced_id
    )
    FROM snapshot AS origin WHERE origin.id = origin_snapshot
$$;

CREATE POLICY relation_app ON relation FOR SELECT TO dogstack_app
    USING (
        dogstack_visible_entity(snapshot_id, source_service, source_kind, source_id)
        AND (
            dogstack_visible_entity(snapshot_id, target_service, target_kind, target_id)
            OR (
                kind = 'defined_in' AND target_kind = 'evidence'
                AND EXISTS (SELECT FROM snapshot AS s WHERE s.id = snapshot_id AND s.service_id = target_service)
            )
        )
    );

CREATE POLICY coverage_app ON coverage_gap FOR SELECT TO dogstack_app
    USING (EXISTS (
        SELECT FROM snapshot AS s WHERE s.id = snapshot_id
          AND (scope_id IS NULL OR dogstack_visible_entity(s.id, s.service_id, scope_kind, scope_id))
    ));

CREATE POLICY evidence_app ON evidence FOR SELECT TO dogstack_app
    USING (
        EXISTS (SELECT FROM entity AS e WHERE e.snapshot_id = evidence.snapshot_id AND evidence.id = ANY(e.evidence_ids))
        OR EXISTS (
            SELECT FROM relation AS r WHERE r.snapshot_id = evidence.snapshot_id
              AND (evidence.id = ANY(r.evidence_ids) OR (r.target_kind = 'evidence' AND r.target_id = evidence.id))
        )
        OR EXISTS (
            SELECT FROM coverage_gap AS g WHERE g.snapshot_id = evidence.snapshot_id AND evidence.id = ANY(g.evidence_ids)
        )
    );

CREATE POLICY card_app ON card FOR SELECT TO dogstack_app
    USING (dogstack_visible_entity(snapshot_id, split_part(operation_id, ':', 1), 'operation', operation_id));
