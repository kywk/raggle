DO $$
BEGIN
    IF (SELECT string_to_array(extversion, '.')::int[] FROM pg_extension WHERE extname = 'vector')
        < ARRAY[0,8] THEN
        RAISE EXCEPTION 'Dogstack requires pgvector >= 0.8';
    END IF;
END $$;

ALTER TABLE entity DROP COLUMN embedding;

CREATE TABLE embedding_model (
    model text PRIMARY KEY CHECK (length(model) BETWEEN 1 AND 256),
    dimensions integer NOT NULL CHECK (dimensions BETWEEN 1 AND 2000),
    UNIQUE (model, dimensions)
);

CREATE TABLE entity_embedding (
    snapshot_id bigint NOT NULL,
    kind text NOT NULL,
    id text NOT NULL,
    model text NOT NULL,
    dimensions integer NOT NULL,
    content_hash text NOT NULL,
    embedding vector NOT NULL CHECK (vector_dims(embedding) = dimensions AND vector_norm(embedding) > 0),
    PRIMARY KEY (snapshot_id, kind, id, model),
    FOREIGN KEY (snapshot_id, kind, id) REFERENCES entity ON DELETE CASCADE,
    FOREIGN KEY (model, dimensions) REFERENCES embedding_model (model, dimensions)
);
CREATE INDEX embedding_reuse ON entity_embedding (model, content_hash);

-- The table owner creates the fixed-dimension expression index once, even
-- when separate service pipelines register the same model concurrently.
CREATE FUNCTION index_embedding_model() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    EXECUTE format(
        'CREATE INDEX %I ON public.entity_embedding USING hnsw ((embedding::vector(%s)) vector_cosine_ops) WHERE model = %L',
        'embedding_' || md5(NEW.model), NEW.dimensions, NEW.model
    );
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION index_embedding_model() FROM PUBLIC;
CREATE TRIGGER embedding_index AFTER INSERT ON embedding_model
FOR EACH ROW EXECUTE FUNCTION index_embedding_model();

GRANT INSERT, SELECT ON embedding_model, entity_embedding TO dogstack_ci;
GRANT SELECT ON entity_embedding TO dogstack_app;
ALTER TABLE entity_embedding ENABLE ROW LEVEL SECURITY;
CREATE POLICY embedding_app ON entity_embedding FOR SELECT TO dogstack_app
    USING (EXISTS (SELECT FROM entity e WHERE (e.snapshot_id, e.kind, e.id) =
        (entity_embedding.snapshot_id, entity_embedding.kind, entity_embedding.id)));

GRANT SELECT (snapshot_id, kind, id, title, summary, keywords, attributes) ON entity TO dogstack_ci;
CREATE POLICY entity_embed_ci ON entity FOR SELECT TO dogstack_ci
    USING (EXISTS (SELECT FROM snapshot s JOIN service svc ON svc.id = s.service_id
                   WHERE s.id = snapshot_id AND svc.ci_role = session_user));
CREATE POLICY embedding_ci ON entity_embedding TO dogstack_ci
    USING (EXISTS (SELECT FROM snapshot s JOIN service svc ON svc.id = s.service_id
                   WHERE s.id = snapshot_id AND svc.ci_role = session_user));
