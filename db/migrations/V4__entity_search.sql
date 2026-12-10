CREATE EXTENSION IF NOT EXISTS vector;

ALTER TABLE entity ADD COLUMN embedding vector;

CREATE INDEX entity_search_idx ON entity USING gin (title gin_trgm_ops, summary gin_trgm_ops, keywords);
