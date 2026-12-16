"""Validate local AI proposals and merge only allowed metadata fields."""

import hashlib
import json
from importlib.resources import files
from pathlib import Path
from tempfile import NamedTemporaryFile

from jsonschema import Draft202012Validator

from dogstack.snapshot import read_json, validate_snapshot

_SCHEMA = Draft202012Validator(json.loads(files("dogstack").joinpath("metadata.schema.json").read_text()))
_PRIORITY = {"ai_proposed": 0, "extracted": 1, "reviewed": 2, "declared": 3}


def _entries(document, root):
    error = next(_SCHEMA.iter_errors(document), None)
    if error:
        raise ValueError(f"metadata {error.json_path}: {error.message}")
    entries = {}
    for item in document["entries"]:
        key = item["kind"], item["id"], item["field"], item.get("param", "")
        if key in entries:
            raise ValueError(f"duplicate metadata entry: {key}")
        file = Path(item["file"])
        path = (root / file).resolve()
        if file.is_absolute() or not path.is_relative_to(root) or not path.is_file():
            raise ValueError(f"invalid evidence file: {file}")
        with path.open(encoding="utf-8") as stream:
            if not any(i == item["line"] for i, _ in enumerate(stream, 1)):
                raise ValueError(f"missing evidence line: {file}:{item['line']}")
        entries[key] = item
    return entries


def _supply(snapshot, item, identifier):
    edges = snapshot["relations"]
    matches = [edge for edge in edges if edge["kind"] == "supplies"
               and edge["target"]["id"] == item["id"] and edge["field_path"] == item["param"]]
    if any(edge["origin"] == "declared" for edge in matches):
        return False
    if matches and item["status"] == "ai_proposed":
        return False
    edges[:] = [edge for edge in edges if edge not in matches]
    edges.append({
        "kind": "supplies", "source": {"kind": "schema_field", "id": item["value"]},
        "target": {"kind": "operation", "id": item["id"]}, "field_path": item["param"],
        "origin": item["status"], "evidence_ids": [identifier],
    })
    return True


def _merge(snapshot, entries, proposed):
    entities = {(e["kind"], e["id"]): e for e in snapshot["entities"]}
    unmapped = {gap["scope"]["id"] for gap in snapshot["coverage_gaps"]
                if gap["kind"] == "spring_mapping" and "scope" in gap}
    for index, (key, item) in enumerate(entries.items()):
        entity = entities.get(key[:2])
        if entity is None:
            raise ValueError(f"unknown metadata target: {key}")
        field, status = item["field"], item["status"]
        identifier = f"metadata:{index}"
        if field == "supplies":
            applied = _supply(snapshot, item, identifier)
        else:
            sources = entity["field_sources"]
            origin = sources.get(field)
            # Empty extractor defaults are gaps. Explicit empty declarations are binding.
            missing = origin != "declared" and not entity.get(field)
            if field == "effect" and entity["id"] in unmapped and origin == "extracted":
                missing = True
            applied = missing or origin is None or _PRIORITY[status] > _PRIORITY[origin]
            if applied:
                fallback = {"audiences": [], "required_roles": [], "effect": "write"}
                entity[field] = fallback.get(field, item["value"]) if status == "ai_proposed" else item["value"]
                sources[field] = status
                entity["evidence_ids"].append(identifier)
        if not applied:
            if key in proposed:
                raise ValueError(f"proposal does not fill a gap: {key}")
            continue
        snapshot["evidence"].append({
            "id": identifier, "file": item["file"], "line": item["line"],
            "method": "ai-extracted" if status == "ai_proposed" else "reviewed",
        })


def apply_metadata(snapshot, root, proposals=None):
    overlay = root / ".dogstack/metadata.yaml"
    if overlay.is_symlink() or not overlay.resolve().is_relative_to(root):
        raise ValueError("metadata must be inside checkout")
    entries = _entries(read_json(overlay), root) if overlay.exists() else {}
    updates = _entries(proposals, root) if proposals is not None else {}
    for key, item in updates.items():
        if item["status"] != "ai_proposed" or entries.get(key, {}).get("status") == "reviewed":
            raise ValueError("enrich cannot grant or replace reviewed status")
        entries[key] = item
    if entries:
        _merge(snapshot, entries, updates)
        document = {"entries": list(entries.values())}
        encoded = json.dumps([snapshot["config_digest"], document], sort_keys=True).encode()
        snapshot["config_digest"] = "sha256:" + hashlib.sha256(encoded).hexdigest()
    validate_snapshot(snapshot)
    if updates:
        overlay.parent.mkdir(exist_ok=True)
        with NamedTemporaryFile("w", dir=overlay.parent, encoding="utf-8", delete=False) as stream:
            json.dump(document, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        Path(stream.name).replace(overlay)
