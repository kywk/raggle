CREATE TABLE dataset (
    id text PRIMARY KEY,
    owner_id text NOT NULL
);

CREATE TABLE consumer (
    id text PRIMARY KEY,
    project_id text NOT NULL UNIQUE,
    workspace_id text NOT NULL UNIQUE,
    audiences text[] NOT NULL,
    CHECK (audiences <@ ARRAY['policyholder', 'sales_agent', 'staff']::text[])
);

CREATE TABLE dataset_reader (
    dataset_id text NOT NULL REFERENCES dataset,
    consumer_id text NOT NULL REFERENCES consumer,
    purpose text NOT NULL,
    PRIMARY KEY (dataset_id, consumer_id, purpose)
);

CREATE TABLE service (
    id text PRIMARY KEY,
    dataset_id text NOT NULL REFERENCES dataset
);

CREATE TABLE snapshot (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    service_id text NOT NULL REFERENCES service,
    commit_sha text NOT NULL CHECK (commit_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
    content_digest text NOT NULL CHECK (content_digest ~ '^sha256:[0-9a-f]{64}$'),
    schema_version integer NOT NULL CHECK (schema_version = 2),
    repo text NOT NULL,
    extractor jsonb NOT NULL,
    config_digest text NOT NULL,
    UNIQUE (service_id, commit_sha)
);

CREATE TABLE snapshot_release (
    snapshot_id bigint PRIMARY KEY REFERENCES snapshot,
    released_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE entity (
    snapshot_id bigint NOT NULL REFERENCES snapshot,
    kind text NOT NULL CHECK (kind IN ('feature', 'operation', 'schema_field', 'symbol', 'error_code')),
    id text NOT NULL,
    title text NOT NULL,
    summary text NOT NULL,
    keywords text[] NOT NULL,
    audiences text[] NOT NULL,
    required_roles text[] NOT NULL,
    evidence_ids text[] NOT NULL,
    attributes jsonb NOT NULL,
    PRIMARY KEY (snapshot_id, kind, id),
    CHECK (audiences <@ ARRAY['policyholder', 'sales_agent', 'staff']::text[])
);

CREATE TABLE evidence (
    snapshot_id bigint NOT NULL REFERENCES snapshot,
    id text NOT NULL,
    location jsonb NOT NULL,
    PRIMARY KEY (snapshot_id, id)
);

CREATE TABLE relation (
    snapshot_id bigint NOT NULL REFERENCES snapshot,
    ordinal integer NOT NULL,
    kind text NOT NULL CHECK (kind IN (
        'uses', 'navigates_to', 'call', 'read', 'forward', 'derive', 'validate',
        'deserialize', 'raises', 'implements', 'defined_in'
    )),
    source_service text NOT NULL,
    source_kind text NOT NULL,
    source_id text NOT NULL,
    target_service text NOT NULL,
    target_kind text NOT NULL,
    target_id text NOT NULL,
    field_path text,
    evidence_ids text[] NOT NULL,
    PRIMARY KEY (snapshot_id, ordinal)
);

CREATE TABLE coverage_gap (
    snapshot_id bigint NOT NULL REFERENCES snapshot,
    ordinal integer NOT NULL,
    kind text NOT NULL,
    reason text NOT NULL,
    scope_kind text,
    scope_id text,
    evidence_ids text[] NOT NULL,
    PRIMARY KEY (snapshot_id, ordinal),
    CHECK ((scope_kind IS NULL) = (scope_id IS NULL))
);

CREATE TABLE card (
    snapshot_id bigint NOT NULL REFERENCES snapshot,
    id text NOT NULL,
    operation_id text NOT NULL,
    template jsonb NOT NULL,
    PRIMARY KEY (snapshot_id, id)
);

CREATE TABLE deployment (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    environment text NOT NULL CHECK (environment <> ''),
    service_id text NOT NULL REFERENCES service,
    artifact text NOT NULL CHECK (artifact <> ''),
    commit_sha text NOT NULL CHECK (commit_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
    instance text CHECK (instance <> ''),
    started_at timestamptz NOT NULL,
    ended_at timestamptz,
    CHECK (ended_at > started_at),
    UNIQUE NULLS NOT DISTINCT (service_id, environment, artifact, instance, started_at)
);
