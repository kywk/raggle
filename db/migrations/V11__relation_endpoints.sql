-- The symbol layer adds many relations, and a graph query looks them up at every step.
-- Hash indexes accept identifiers of any length.
CREATE INDEX relation_source_idx ON relation USING hash (source_id);
CREATE INDEX relation_target_idx ON relation USING hash (target_id);
