-- Snapshot IDs narrow the graph query. Snapshot and entity RLS still check the
-- reader's dataset and audience; a session-supplied ID grants no access.
CREATE FUNCTION dogstack_graph_snapshots() RETURNS bigint[]
    LANGUAGE sql STABLE SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT NULLIF(current_setting('dogstack.graph_snapshots', true), '')::bigint[]
$$;

CREATE OR REPLACE FUNCTION dogstack_visible_entity(
    origin_snapshot bigint, referenced_service text, referenced_kind text, referenced_id text
) RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT EXISTS (
        SELECT FROM entity
        WHERE entity.snapshot_id = ANY(CASE
            WHEN referenced_service = origin.service_id THEN ARRAY[origin.id]
            WHEN dogstack_graph_snapshots() IS NOT NULL THEN ARRAY(
                SELECT s.id FROM snapshot AS s
                WHERE s.service_id = referenced_service AND s.id = ANY(dogstack_graph_snapshots())
            )
            ELSE ARRAY(
                SELECT s.id FROM snapshot AS s JOIN snapshot_release AS r ON r.snapshot_id = s.id
                WHERE s.service_id = referenced_service ORDER BY r.released_at DESC, s.id DESC LIMIT 1
            )
        END)
          AND entity.kind = referenced_kind AND entity.id = referenced_id
    )
    FROM snapshot AS origin WHERE origin.id = origin_snapshot
$$;

CREATE POLICY relation_graph_selection ON relation AS RESTRICTIVE FOR SELECT TO dogstack_app
    USING (COALESCE(snapshot_id = ANY(dogstack_graph_snapshots()), true));
