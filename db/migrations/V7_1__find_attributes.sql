CREATE INDEX entity_attributes_idx ON entity USING gin (attributes jsonb_path_ops);
