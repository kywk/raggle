ALTER TABLE relation ADD COLUMN origin text
    CHECK (origin IN ('declared','extracted','reviewed','ai_proposed'));

-- Even direct SQL imports cannot expose proposed audiences, roles or reads.
CREATE POLICY effective_permissions ON entity AS RESTRICTIVE FOR SELECT TO dogstack_app
    USING (
        (attributes #>> '{field_sources,audiences}') IS DISTINCT FROM 'ai_proposed'
        AND ((attributes #>> '{field_sources,effect}') IS DISTINCT FROM 'ai_proposed'
             OR attributes->>'effect' = 'write')
        AND ((attributes #>> '{field_sources,required_roles}') IS DISTINCT FROM 'ai_proposed'
             OR cardinality(required_roles) = 0)
    );
CREATE POLICY effective_supplies ON relation AS RESTRICTIVE FOR SELECT TO dogstack_app
    USING (kind <> 'supplies' OR origin IS DISTINCT FROM 'ai_proposed');
