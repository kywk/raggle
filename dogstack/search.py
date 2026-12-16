"""Rank visible entity summaries within the selected snapshots."""

from dataclasses import dataclass
from typing import Literal

from psycopg import Connection
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from dogstack.access import ReaderIdentity, authorized_read
from dogstack.embeddings import EmbeddingProvider, configured_provider, vectors
from dogstack.store import SnapshotRef


@dataclass(frozen=True, slots=True)
class SearchHit:
    snapshot: SnapshotRef
    kind: str
    id: str
    title: str
    summary: str
    required_roles: tuple[str, ...]
    sources: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SearchResult:
    status: Literal["complete", "no_version"]
    hits: tuple[SearchHit, ...] = ()


    degraded: Literal["lexical_only"] | None = None


_VISIBLE = """
WITH selected AS (
    SELECT DISTINCT ON (s.service_id) s.id, s.service_id, s.commit_sha, s.content_digest
    FROM snapshot s JOIN service svc ON svc.id = s.service_id
    LEFT JOIN snapshot_release r ON r.snapshot_id = s.id
    WHERE svc.dataset_id = ANY(%(datasets)s::text[])
      AND (%(service)s::text IS NULL OR s.service_id = %(service)s)
      AND (s.commit_sha = %(commit)s OR (%(commit)s::text IS NULL AND r.snapshot_id IS NOT NULL))
    ORDER BY s.service_id, r.released_at DESC NULLS LAST, s.id DESC
), visible AS NOT MATERIALIZED (
    SELECT e.*, s.service_id, s.commit_sha, s.content_digest
    FROM selected s JOIN entity e ON e.snapshot_id = s.id
    WHERE e.audiences && %(audiences)s::text[] AND (%(kind)s::text IS NULL OR e.kind = %(kind)s)
)
"""

_MATCH = """(title = %(query)s OR id = %(query)s OR keywords @> ARRAY[%(query)s]::text[]
             OR title %%> %(query)s OR summary %%> %(query)s)"""

# Keep ORDER BY distance + LIMIT together for the HNSW expression index.
_NEAREST = """
    SELECT b.snapshot_id, b.kind, b.id, b.embedding::vector({dim}) <=> %(vector)s::vector AS distance
    FROM entity_embedding b JOIN visible v USING (snapshot_id, kind, id)
    WHERE b.model = %(model)s AND b.dimensions = {dim}
      AND NOT EXISTS (
          SELECT FROM selected s
          WHERE EXISTS (SELECT FROM visible v WHERE v.snapshot_id = s.id)
            AND NOT EXISTS (SELECT FROM entity_embedding x WHERE x.snapshot_id = s.id
                            AND x.model = %(model)s AND x.dimensions = {dim})
      )
    ORDER BY distance LIMIT %(pool)s
"""

_RANK = """
, nearest AS ({nearest}),
semantic AS (
    SELECT snapshot_id, kind, id, row_number() OVER (ORDER BY distance, snapshot_id, kind, id) AS sr
    FROM nearest
), lexical AS (
    SELECT snapshot_id, kind, id, row_number() OVER (
        ORDER BY (title = %(query)s OR id = %(query)s) DESC,
                 (keywords @> ARRAY[%(query)s]::text[]) DESC,
                 GREATEST(word_similarity(%(query)s, title), word_similarity(%(query)s, summary)) DESC,
                 word_similarity(%(query)s, title) DESC, service_id, kind, id
    ) AS lr
    FROM visible WHERE {match} AND
        (%(hybrid)s OR title = %(query)s OR id = %(query)s OR NOT EXISTS (SELECT FROM nearest))
    ORDER BY lr LIMIT %(pool)s
)
SELECT snapshot_id, service_id, commit_sha, content_digest, kind, id, title, summary, required_roles,
       lr IS NOT NULL, sr IS NOT NULL, EXISTS (SELECT FROM nearest)
FROM lexical FULL JOIN semantic USING (snapshot_id, kind, id)
JOIN visible USING (snapshot_id, kind, id)
ORDER BY (title = %(query)s OR id = %(query)s) DESC,
         (coalesce(1.0 / (60 + lr), 0) + coalesce(1.0 / (60 + sr), 0)) DESC,
         lr, sr
LIMIT %(limit)s
"""


def _params(scope, service, commit, kind, query, limit):
    return dict(datasets=list(scope.dataset_ids), audiences=list(scope.audiences),
                service=service, commit=commit, kind=kind, query=query, limit=limit)


def _hit(row, sources):
    snapshot, service, commit, digest, kind, id_, title, summary, roles = row
    return SearchHit(SnapshotRef(snapshot, service, commit, digest), kind, id_, title, summary,
                     tuple(roles), sources)


def _nearest(params, query, provider):
    try:
        provider = provider or configured_provider()
        if provider:
            vector, = vectors(provider, [query])
            params.update(model=provider.model, vector=vector)
            return _NEAREST.format(dim=int(provider.dimensions))
    except (ValueError, OSError, RuntimeError):
        pass
    return None


def search(
    connection: Connection, reader: ReaderIdentity, *, text: str, kind: str | None = None,
    service: str | None = None, commit: str | None = None, limit: int = 20,
    mode: Literal["hybrid", "lexical", "semantic"] = "hybrid",
    provider: EmbeddingProvider | None = None,
) -> SearchResult:
    """Search the latest release per service, or an explicitly requested commit."""
    if limit <= 0 or mode not in ("hybrid", "lexical", "semantic"):
        raise ValueError("invalid search mode or limit")
    query = text.strip()
    with authorized_read(connection, reader, "search") as scope:
        if scope is None or not scope.dataset_ids or not scope.audiences or not query:
            return SearchResult("no_version")
        params = _params(scope, service, commit, kind, query, limit)
        params.update(pool=max(limit, 50), hybrid=mode == "hybrid")
        nearest = None if mode == "lexical" else _nearest(params, query, provider)
        with connection.cursor(row_factory=tuple_row) as cursor:
            cursor.execute("SET LOCAL pg_trgm.word_similarity_threshold = '0.6'")
            if nearest:
                cursor.execute("SET LOCAL hnsw.iterative_scan = 'strict_order'")
            else:
                nearest = "SELECT snapshot_id, kind, id, 0 AS distance FROM visible WHERE false"
            # A custom plan can match the bound model to its partial index.
            cursor.execute(_VISIBLE + _RANK.format(nearest=nearest, match=_MATCH), params, prepare=False)
            rows = cursor.fetchall()
            hits = tuple(
                _hit(row, tuple(name for name, ok in (("lexical", lex), ("semantic", sem)) if ok))
                for *row, lex, sem, _ in rows
            )
        if not hits:
            return SearchResult("no_version")
        scope.match(*(hit.snapshot for hit in hits))
        degraded = mode != "lexical" and not rows[0][-1]
        return SearchResult("complete", hits, "lexical_only" if degraded else None)


FILTERS = {
    "operation": {"method", "effect", "param_name", "param_in", "response_path"},
    "feature": {"kind", "url_template"},
    "schema_field": {"operation_id", "direction", "path", "type"},
    "symbol": {"symbol"},
    "error_code": {"code"},
}


def _attributes(kind, filters):
    if kind not in FILTERS or not isinstance(filters, dict) or filters.keys() - FILTERS[kind]:
        raise ValueError("unsupported find kind or filter")
    if not all(isinstance(value, str) and value.strip() for value in filters.values()):
        raise ValueError("expected non-empty string filter values")
    attributes = filters.copy()
    if "kind" in attributes:
        attributes["feature_kind"] = attributes.pop("kind")
    if "response_path" in attributes:
        attributes["response_fields"] = [{"path": attributes.pop("response_path")}]
    # Both constraints must match the same parameter.
    param = {key: attributes.pop("param_" + key) for key in ("name", "in") if "param_" + key in attributes}
    if param:
        attributes["params"] = [param]
    return attributes


def find(
    connection: Connection, reader: ReaderIdentity, *, kind: str, filters: dict[str, str],
    text: str | None = None, service: str | None = None, commit: str | None = None, limit: int = 20,
) -> SearchResult:
    """Match a fixed set of entity attributes and optional lexical text."""
    if limit <= 0:
        raise ValueError("find limit must be positive")
    attributes = _attributes(kind, filters)
    query = (text or "").strip()
    with authorized_read(connection, reader, "find") as scope:
        if scope is None or not scope.dataset_ids or not scope.audiences:
            return SearchResult("no_version")
        params = _params(scope, service, commit, kind, query, limit)
        params["attributes"] = Jsonb(attributes)
        with connection.cursor(row_factory=tuple_row) as cursor:
            cursor.execute("SET LOCAL pg_trgm.word_similarity_threshold = '0.6'")
            cursor.execute(_VISIBLE + f"""
                SELECT snapshot_id, service_id, commit_sha, content_digest, kind, id, title, summary, required_roles
                FROM visible WHERE attributes @> %(attributes)s AND (%(query)s = '' OR {_MATCH})
                ORDER BY service_id, id LIMIT %(limit)s""", params)
            hits = tuple(_hit(row, ("structured",)) for row in cursor)
        if not hits:
            return SearchResult("no_version")
        scope.match(*(hit.snapshot for hit in hits))
        return SearchResult("complete", hits)
