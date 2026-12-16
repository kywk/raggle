"""Validate the JSON snapshot exchanged by service CI."""

import json
from importlib.resources import files
from pathlib import Path

from jsonschema import Draft202012Validator

_SCHEMA = json.loads(files("dogstack").joinpath("snapshot-v3.schema.json").read_text(encoding="utf-8"))
_VALIDATOR = Draft202012Validator(_SCHEMA)
_OPERATION_ID = Draft202012Validator(_SCHEMA["$defs"]["operation_id"])
_ENTITY_KINDS = frozenset(_SCHEMA["$defs"]["entity_kind"]["enum"])
_FIELD_RELATION = ({"schema_field"}, {"schema_field"})
_RELATION_ENDPOINTS = {
    "uses": ({"feature"}, {"operation"}),
    "navigates_to": ({"feature"}, {"feature"}),
    "supplies": ({"schema_field"}, {"operation"}),
    "call": ({"operation"}, {"operation"}),
    "read": _FIELD_RELATION,
    "forward": _FIELD_RELATION,
    "derive": _FIELD_RELATION,
    "validate": _FIELD_RELATION,
    "deserialize": _FIELD_RELATION,
    "raises": ({"symbol"}, {"error_code"}),
    "invokes": ({"symbol"}, {"symbol"}),
    "imports": ({"symbol"}, {"symbol"}),
    "implements": ({"symbol"}, {"operation"}),
    "defined_in": (_ENTITY_KINDS, {"evidence"}),
}


class ContractError(ValueError):
    """An invalid snapshot and the JSON Pointer where validation failed."""

    def __init__(self, pointer: str, message: str):
        self.pointer = pointer
        super().__init__(f"{pointer or '/'}: {message}")


def _unique_members(pairs):
    members = {}
    for key, value in pairs:
        if key in members:
            raise ValueError(f"duplicate JSON member {key!r}")
        members[key] = value
    return members


def _invalid_constant(token):
    raise ValueError(f"invalid JSON constant {token}")


def read_json(path: Path) -> object:
    """Read UTF-8 JSON and reject duplicate members and non-JSON constants."""
    try:
        return json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_members,
            parse_constant=_invalid_constant,
        )
    except (ValueError, RecursionError) as error:
        raise ContractError("", str(error)) from error


def _check_shape(snapshot: object) -> None:
    error = next(_VALIDATOR.iter_errors(snapshot), None)
    if error is None:
        return

    path = list(error.absolute_path)
    if error.validator == "required":
        path.append(next(key for key in error.validator_value if key not in error.instance))
    pointer = "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in path)
    raise ContractError(pointer, error.message)


def _check_references(snapshot: dict) -> None:
    service = snapshot["service"]
    entries = {}
    for collection in ("entities", "evidence"):
        for index, item in enumerate(snapshot[collection]):
            kind = item["kind"] if collection == "entities" else "evidence"
            key = (kind, item["id"])
            if key in entries:
                raise ContractError(f"/{collection}/{index}/id", f"duplicate {kind} ID {item['id']!r}")
            entries[key] = item

    def check_reference(kind: str, identifier: str, target_service: str, path: str) -> dict | None:
        if kind in {"feature", "operation"} and identifier.partition(":")[0] != target_service:
            raise ContractError(path, f"{kind} ID must identify service {target_service!r}")
        if target_service != service:
            return None
        item = entries.get((kind, identifier))
        if item is None:
            raise ContractError(path, f"unknown local {kind} ID {identifier!r}")
        return item

    if snapshot["extractor"]["name"] == "ai-extracted":
        for collection in ("entities", "relations"):
            for index, item in enumerate(snapshot[collection]):
                path = f"/{collection}/{index}"
                if not all(entries.get(("evidence", key), {}).get("method") == "ai-extracted"
                           and "line" in entries["evidence", key] for key in item["evidence_ids"]):
                    raise ContractError(path, "AI extraction requires file and line evidence")
                if collection == "entities":
                    for field in ("title", "summary", "keywords", "audiences", "effect", "required_roles"):
                        if field in item and item.get("field_sources", {}).get(field) != "ai_proposed":
                            raise ContractError(path, "AI extraction requires ai_proposed fields")
                elif item["kind"] == "supplies" and item.get("origin") != "ai_proposed":
                    raise ContractError(path, "AI extraction requires ai_proposed supplies")

    for collection in ("entities", "relations", "coverage_gaps"):
        for index, item in enumerate(snapshot[collection]):
            for position, identifier in enumerate(item["evidence_ids"]):
                check_reference("evidence", identifier, service, f"/{collection}/{index}/evidence_ids/{position}")

    for index, entity in enumerate(snapshot["entities"]):
        path = f"/entities/{index}"
        kind = entity["kind"]
        identifier = entity["id"]
        if kind == "feature" and not identifier.startswith(f"{service}:feature/"):
            raise ContractError(f"{path}/id", f"feature ID must identify service {service!r}")
        if kind == "operation" and identifier != f"{service}:{entity['method']} {entity['route']}":
            raise ContractError(f"{path}/id", "operation ID must match the service, method and route")
        if kind == "symbol" and entity["range"][0] > entity["range"][1]:
            raise ContractError(f"{path}/range", "reversed line range")
        if kind == "schema_field":
            check_reference("operation", entity["operation_id"], service, f"{path}/operation_id")
        if "detail_feature_id" in entity:
            detail_id = entity["detail_feature_id"]
            check_reference("feature", detail_id, detail_id.partition(":")[0], f"{path}/detail_feature_id")

        for position, parameter in enumerate(entity.get("params", ())):
            source = parameter.get("source", "")
            if source.startswith("user_select:"):
                parameter_path = f"{path}/params/{position}/source"
                operation_id, _, field_path = source.removeprefix("user_select:").rpartition("#")
                if not _OPERATION_ID.is_valid(operation_id):
                    raise ContractError(parameter_path, "user_select requires a canonical operation ID")
                lookup = check_reference("operation", operation_id, operation_id.partition(":")[0], parameter_path)
                if lookup is not None and not any(field["path"] == field_path for field in lookup.get("response_fields", ())):
                    raise ContractError(parameter_path, f"unknown response field {field_path!r} on {operation_id!r}")

    for index, relation in enumerate(snapshot["relations"]):
        kind = relation["kind"]
        for endpoint, expected in zip(("source", "target"), _RELATION_ENDPOINTS[kind], strict=True):
            reference = relation[endpoint]
            if reference["kind"] not in expected:
                raise ContractError(
                    f"/relations/{index}/{endpoint}/kind",
                    f"{kind} {endpoint} must be one of {', '.join(sorted(expected))}",
                )
            check_reference(
                reference["kind"], reference["id"], reference.get("service", service),
                f"/relations/{index}/{endpoint}/id",
            )

        if kind in ("invokes", "imports"):
            for side in ("source", "target"):
                ref = relation[side]
                if ref.get("service", service) != service or (
                    kind == "imports" and entries["symbol", ref["id"]]["symbol_kind"] != "module"
                ):
                    raise ContractError(f"/relations/{index}/{side}", "expected local symbol (module for imports)")
        if kind == "supplies":
            source, target = relation["source"], relation["target"]
            field = entries.get(("schema_field", source["id"]))
            if source.get("service", service) != service or field["direction"] != "output":
                raise ContractError(f"/relations/{index}/source", "expected a local output field")
            if target.get("service", service) == service:
                params = entries["operation", target["id"]].get("params", [])
                if not any(p["name"] == relation["field_path"] for p in params):
                    raise ContractError(f"/relations/{index}/field_path", "unknown parameter")
            methods = {entries["evidence", key]["method"] for key in relation["evidence_ids"]}
            allowed = {"declared": {"declared"}, "extracted": {"inferred"},
                       "reviewed": {"reviewed", "inferred"}, "ai_proposed": {"ai-extracted", "inferred"}}
            if len(methods) != 1 or not methods <= allowed.get(relation.get("origin"), {"declared", "inferred"}):
                raise ContractError(f"/relations/{index}/evidence_ids", "invalid supplies evidence method")

    for index, gap in enumerate(snapshot["coverage_gaps"]):
        if "scope" in gap:
            scope = gap["scope"]
            check_reference(scope["kind"], scope["id"], service, f"/coverage_gaps/{index}/scope/id")

    card_ids = set()
    for index, card in enumerate(snapshot.get("cards", ())):
        if card["id"] in card_ids:
            raise ContractError(f"/cards/{index}/id", f"duplicate card ID {card['id']!r}")
        card_ids.add(card["id"])
        operation_id = card["operation_id"]
        check_reference("operation", operation_id, operation_id.partition(":")[0], f"/cards/{index}/operation_id")


def validate_snapshot(snapshot: object) -> None:
    """Raise ContractError for invalid shape, identities, or local references."""
    _check_shape(snapshot)
    _check_references(snapshot)
