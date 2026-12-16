ALTER TABLE snapshot DROP CONSTRAINT snapshot_schema_version_check,
    ADD CHECK (schema_version = 3) NOT VALID;
ALTER TABLE relation DROP CONSTRAINT relation_kind_check,
    ADD CHECK (kind IN ('uses','navigates_to','call','read','forward','derive','validate',
                        'deserialize','raises','implements','defined_in','supplies','invokes','imports'));
