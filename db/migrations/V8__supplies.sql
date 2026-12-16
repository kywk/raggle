ALTER TABLE relation DROP CONSTRAINT relation_kind_check,
    ADD CHECK (kind IN ('uses','navigates_to','call','read','forward','derive','validate',
                        'deserialize','raises','implements','defined_in','supplies'));

-- Only the administrator records consumer review, never a service CI writer.
CREATE TABLE supply_confirmation (
    consumer_id text REFERENCES consumer,
    snapshot_id bigint,
    ordinal integer,
    PRIMARY KEY (consumer_id, snapshot_id, ordinal),
    FOREIGN KEY (snapshot_id, ordinal) REFERENCES relation
);
ALTER TABLE supply_confirmation ENABLE ROW LEVEL SECURITY;
GRANT SELECT ON supply_confirmation TO dogstack_app;
CREATE POLICY own_confirmation ON supply_confirmation FOR SELECT TO dogstack_app
    USING (consumer_id IN (SELECT id FROM consumer)
           AND (snapshot_id, ordinal) IN (SELECT snapshot_id, ordinal FROM relation));
