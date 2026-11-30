"""Build and validate the versioned JSON snapshot exchanged by service CI."""

import hashlib
import json
import re
from pathlib import Path

_SCHEMA = json.loads(Path(__file__).with_name("snapshot-v1.schema.json").read_text(encoding="utf-8"))
_VERSION = _SCHEMA["properties"]["schema_version"]["const"]
_JSON_TYPES = {dict: "object", list: "array", str: "string", int: "integer", type(None): "null"}
_IDENTITY_FIELDS = ("provider", "protocol", "version", "method", "route", "name")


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


def _member_pointer(pointer, key):
    return pointer + "/" + key.replace("~", "~0").replace("/", "~1")


def _validate_shape(value, rule, pointer):
    """Check the JSON Schema keywords used by the bundled contract."""
    if rule is False:
        raise ContractError(pointer, "unexpected member for this protocol")
    if "$ref" in rule:
        rule = _SCHEMA["$defs"][rule["$ref"].removeprefix("#/$defs/")]

    expected = rule.get("type")
    if expected:
        allowed = [expected] if isinstance(expected, str) else expected
        actual = _JSON_TYPES.get(type(value))
        if isinstance(value, float) and value.is_integer():
            actual = "integer"
        if actual not in allowed:
            raise ContractError(pointer, "expected " + " or ".join(allowed))
    if "const" in rule and value != rule["const"]:
        raise ContractError(pointer, f"expected {rule['const']!r}")
    if "enum" in rule and value not in rule["enum"]:
        raise ContractError(pointer, "expected one of " + ", ".join(rule["enum"]))
    if "minLength" in rule and len(value) < rule["minLength"]:
        raise ContractError(pointer, "expected a nonempty string")
    if "pattern" in rule and not re.fullmatch(rule["pattern"], value):
        raise ContractError(pointer, f"must match {rule['pattern']}")
    if "minimum" in rule and value < rule["minimum"]:
        raise ContractError(pointer, f"must be at least {rule['minimum']}")
    if "minItems" in rule and len(value) < rule["minItems"]:
        raise ContractError(pointer, "expected a nonempty array")

    if isinstance(value, dict):
        required = list(rule.get("required", []))
        for field, dependencies in rule.get("dependentRequired", {}).items():
            if field in value:
                required.extend(dependencies)
        for field in required:
            if field not in value:
                raise ContractError(_member_pointer(pointer, field), "required member")
        if "anyOf" in rule:
            alternatives = [option["required"] for option in rule["anyOf"]]
            if not any(all(field in value for field in fields) for fields in alternatives):
                choices = " or ".join(" and ".join(fields) for fields in alternatives)
                raise ContractError(pointer, f"expected {choices}")

        properties = rule.get("properties", {})
        for field, member in value.items():
            if field in properties:
                _validate_shape(member, properties[field], _member_pointer(pointer, field))
            elif rule.get("additionalProperties") is False:
                raise ContractError(_member_pointer(pointer, field), "unexpected member")
    if "items" in rule:
        for index, member in enumerate(value):
            _validate_shape(member, rule["items"], f"{pointer}/{index}")
    if "if" in rule:
        try:
            _validate_shape(value, rule["if"], pointer)
        except ContractError:
            _validate_shape(value, rule["else"], pointer)
        else:
            _validate_shape(value, rule["then"], pointer)


def _validate_endpoint(endpoint, operations, pointer):
    operation_id = endpoint["operation"]
    if operation_id not in operations:
        raise ContractError(f"{pointer}/operation", f"unknown operation {operation_id!r}")
    operation = operations[operation_id]
    if "path" in endpoint:
        fields = "inputs" if endpoint["direction"] == "input" else "outputs"
        if endpoint["path"] not in operation[fields]:
            raise ContractError(f"{pointer}/path", f"field is absent from {operation_id!r} {fields}")
    return operation


def _validate_evidence(evidence, pointer):
    path = evidence["file"]
    if "\\" in path or "\0" in path or any(part in ("", ".", "..") for part in path.split("/")):
        raise ContractError(f"{pointer}/file", "expected a normalized repo-relative POSIX path")


def _validate_references(snapshot):
    operations = {}
    identities = set()
    for index, operation in enumerate(snapshot["operations"]):
        pointer = f"/operations/{index}"
        operation_id = operation["id"]
        if operation_id in operations:
            raise ContractError(f"{pointer}/id", f"duplicate operation ID {operation_id!r}")
        identity = tuple(operation.get(key) for key in _IDENTITY_FIELDS)
        if identity in identities:
            raise ContractError(pointer, "duplicate operation identity")
        identities.add(identity)
        operations[operation_id] = operation

    for index, relation in enumerate(snapshot["relations"]):
        pointer = f"/relations/{index}"
        source = _validate_endpoint(relation["source"], operations, f"{pointer}/source")
        _validate_endpoint(relation["target"], operations, f"{pointer}/target")
        if source["provider"] != snapshot["service"]:
            raise ContractError(f"{pointer}/source/operation", "expected an operation of this service")
        if relation["kind"] == "call":
            for endpoint in ("source", "target"):
                if "path" in relation[endpoint]:
                    raise ContractError(f"{pointer}/{endpoint}/path", "call requires an operation reference")
        if relation["kind"] == "read" and "path" not in relation["target"]:
            raise ContractError(f"{pointer}/target/path", "read requires a field reference")
        _validate_evidence(relation["evidence"], f"{pointer}/evidence")

    for index, gap in enumerate(snapshot["coverage_gaps"]):
        pointer = f"/coverage_gaps/{index}"
        if "scope" in gap:
            _validate_endpoint(gap["scope"], operations, f"{pointer}/scope")
        _validate_evidence(gap["evidence"], f"{pointer}/evidence")


def _content_digest(snapshot):
    body = {key: value for key, value in snapshot.items() if key != "content_digest"}
    try:
        canonical = json.dumps(
            body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as error:
        raise ContractError("/content_digest", f"cannot encode snapshot: {error}") from error
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def _verify(snapshot, *, require_digest):
    if not isinstance(snapshot, dict):
        raise ContractError("", "expected object")
    if "schema_version" in snapshot:
        version = snapshot["schema_version"]
        if type(version) not in (int, float) or version != _VERSION:
            raise ContractError("/schema_version", f"unsupported snapshot schema version {version!r}")

    schema = _SCHEMA
    if not require_digest:
        required = [field for field in _SCHEMA["required"] if field != "content_digest"]
        schema = {**_SCHEMA, "required": required}
    _validate_shape(snapshot, schema, "")
    _validate_references(snapshot)

    digest = _content_digest(snapshot)
    if "content_digest" in snapshot and snapshot["content_digest"] != digest:
        raise ContractError("/content_digest", "SHA-256 does not match snapshot content")
    return digest


def validate_snapshot(snapshot: object) -> None:
    """Validate the version, shape, references and digest of a complete snapshot."""
    _verify(snapshot, require_digest=True)


def build_snapshot(payload: dict) -> dict:
    """Add the content digest to extractor output, verifying an existing digest if present."""
    digest = _verify(payload, require_digest=False)
    return {**payload, "content_digest": digest}
