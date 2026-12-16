"""Build a catalog bundle from the consumer's visible, formal snapshots."""

import hashlib
import json
from datetime import UTC, datetime

from psycopg import Connection
from psycopg.rows import tuple_row

from dogstack.access import ReaderIdentity, ReadScope, authorized_read
from dogstack.store import SnapshotRef


def _read_releases(scope: ReadScope) -> list[tuple]:
    # Select all releases and their contents in the same statement snapshot.
    with scope.connection.cursor(row_factory=tuple_row) as cursor:
        cursor.execute(
            """WITH releases AS (
                   SELECT DISTINCT ON (s.service_id) s.id, s.service_id, s.commit_sha, s.content_digest
                   FROM snapshot AS s JOIN snapshot_release AS r ON r.snapshot_id = s.id
                   JOIN service AS svc ON svc.id = s.service_id
                   WHERE svc.dataset_id = ANY(%(datasets)s)
                   ORDER BY s.service_id, r.released_at DESC, s.id DESC
               )
               SELECT r.id, r.service_id, r.commit_sha, r.content_digest,
                      (SELECT jsonb_agg(to_jsonb(e))
                       FROM (SELECT kind, id, title, summary, keywords, required_roles, attributes
                             FROM entity
                             WHERE snapshot_id = r.id AND audiences && %(audiences)s::text[]
                               AND (attributes #>> '{field_sources,audiences}') IS DISTINCT FROM 'ai_proposed'
                               AND (attributes #>> '{field_sources,effect}') IS DISTINCT FROM 'ai_proposed'
                               AND (kind = 'feature' OR (kind = 'operation' AND attributes->>'effect' = 'read'))
                       ) AS e),
                      (SELECT jsonb_agg(to_jsonb(c) - 'snapshot_id') FROM card AS c WHERE c.snapshot_id = r.id),
                      (SELECT jsonb_agg(jsonb_build_array(edge.target_id, edge.field_path,
                                  'user_select:' || (f.attributes->>'operation_id') || '#' || (f.attributes->>'path')))
                       FROM relation edge
                       JOIN entity f ON f.snapshot_id = edge.snapshot_id AND f.kind = 'schema_field'
                                    AND f.id = edge.source_id AND f.audiences && %(audiences)s::text[]
                       JOIN evidence ev ON ev.snapshot_id = edge.snapshot_id AND ev.id = edge.evidence_ids[1]
                       LEFT JOIN supply_confirmation sc ON sc.snapshot_id = edge.snapshot_id
                            AND sc.ordinal = edge.ordinal AND sc.consumer_id = current_setting('dogstack.consumer')
                       WHERE edge.snapshot_id = r.id AND edge.kind = 'supplies'
                         AND edge.origin IS DISTINCT FROM 'ai_proposed'
                         AND ((edge.origin = 'reviewed' AND ev.location->>'method' = 'reviewed')
                              OR ev.location->>'method' = 'declared'
                              OR sc.ordinal IS NOT NULL))
               FROM releases AS r""",
            {"datasets": list(scope.dataset_ids), "audiences": list(scope.audiences)},
        )
        return cursor.fetchall()


def _bind_parameters(operations, supplies):
    for operation in operations:
        for param in operation["params"]:
            choices = supplies.get((operation["id"], param["name"]), set())
            if param["source"] is None and len(choices) == 1:
                param["source"] = next(iter(choices))
            elif (param["source"] or "").startswith("user_select:") and param["source"] not in choices:
                param["source"] = None


def _bound_features(features, operations):
    # Feature parameters have no supplies endpoint. Require the same approved
    # parameter and source on a visible operation.
    approved = {(p["name"], p["source"]) for op in operations for p in op["params"]}
    return [feature for feature in features if all(
        not p["source"].startswith("user_select:") or (p["name"], p["source"]) in approved
        for p in feature["params"]
    )]


def _has_parameter_sources(params: list[dict], available_fields: dict[str, set[str]]) -> bool:
    for parameter in params:
        source = parameter.get("source")
        if source is None:
            return False
        if source.startswith("user_select:"):
            operation_id, _, path = source.removeprefix("user_select:").rpartition("#")
            if path not in available_fields.get(operation_id, ()):
                return False
    return True


def _project_feature(entity: dict) -> dict:
    attributes = entity["attributes"]
    return {
        "id": entity["id"],
        "title": entity["title"],
        "summary": entity["summary"],
        "keywords": entity["keywords"],
        "url_template": attributes["url_template"],
        "params": attributes.get("params", []),
        "kind": attributes["feature_kind"],
        "required_roles": [] if attributes.get("field_sources", {}).get("required_roles") == "ai_proposed"
                          else entity["required_roles"],
    }


def _project_operation(entity: dict, service: str) -> dict:
    attributes = entity["attributes"]
    return {
        "id": entity["id"],
        "service": service,
        "method": attributes["method"],
        "route": attributes["route"],
        "effect": attributes["effect"],
        "summary": entity["summary"],
        "keywords": entity["keywords"],
        "params": [
            {"name": parameter["name"], "in": parameter["in"], "source": parameter.get("source")}
            for parameter in attributes.get("params", ())
        ],
        "response_fields": [
            {"path": field["path"], "type": field["type"], "label": field["label"], "llm_visible": False}
            for field in attributes.get("response_fields", ())
        ],
        "detail_feature_id": attributes.get("detail_feature_id"),
    }


def _available_operations(operations: list[dict]) -> tuple[list[dict], dict[str, set[str]]]:
    # An operation can become unavailable when one of its parameter sources is removed.
    while True:
        available_fields = {
            operation["id"]: {field["path"] for field in operation["response_fields"]}
            for operation in operations
        }
        bound_operations = [
            operation for operation in operations if _has_parameter_sources(operation["params"], available_fields)
        ]
        if len(bound_operations) == len(operations):
            return bound_operations, available_fields
        operations = bound_operations


def export_catalog(connection: Connection, reader: ReaderIdentity) -> dict:
    """Return the consumer's catalog v1 or a no_version result for denied access."""
    with authorized_read(connection, reader, "export_catalog") as scope:
        if scope is None or not scope.dataset_ids or not scope.audiences:
            return {"status": "no_version"}

        snapshots: dict[str, SnapshotRef] = {}
        features: list[dict] = []
        operations: list[dict] = []
        cards: list[tuple[str, dict]] = []
        supplies = {}
        for snapshot_id, service, commit, digest, entities, snapshot_cards, edges in _read_releases(scope):
            for target, name, source in edges or ():
                supplies.setdefault((target, name), set()).add(source)
            snapshots[service] = SnapshotRef(snapshot_id, service, commit, digest)
            for entity in entities or ():
                if entity["kind"] == "feature":
                    features.append(_project_feature(entity))
                else:
                    operations.append(_project_operation(entity, service))
            cards.extend((service, card) for card in snapshot_cards or ())

        _bind_parameters(operations, supplies)
        operations, available_fields = _available_operations(operations)
        features = [feature for feature in _bound_features(features, operations)
                    if _has_parameter_sources(feature["params"], available_fields)]
        feature_ids = {feature["id"] for feature in features}
        for operation in operations:
            if operation["detail_feature_id"] not in feature_ids:
                operation["detail_feature_id"] = None
        cards = [(service, card) for service, card in cards if card["operation_id"] in available_fields]
        # Card IDs are unique within their source snapshots.
        cards.sort(key=lambda item: (item[1]["id"], item[0]))

        services = (
            {feature["id"].partition(":")[0] for feature in features}
            | {operation["service"] for operation in operations}
            | {service for service, _ in cards}
        )
        sources = [snapshots[service] for service in sorted(services)]
        scope.match(*sources)
        bundle = {
            "bundle_version": 1,
            "consumer": reader.consumer,
            "audiences": sorted(set(scope.audiences)),
            "source_snapshots": [
                {"service": ref.service, "snapshot_ref": ref.commit, "content_digest": ref.content_digest}
                for ref in sources
            ],
            "features": sorted(features, key=lambda item: item["id"]),
            "operations": sorted(operations, key=lambda item: item["id"]),
            "cards": [card for _, card in cards],
        }
        canonical = json.dumps(bundle, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        return {
            **bundle,
            "generated_at": datetime.now(UTC).isoformat(),
            "digest": f"sha256:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}",
        }
