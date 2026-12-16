"""Run reference extractors against a fixed checkout without database access."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

from dogstack.snapshot import read_json, validate_snapshot

EXTRACTORS = Path(__file__).resolve().parents[1] / "extractors"


def _extract(root, config, commit, service, repo, openapi, java_root):
    if (root / openapi).is_file() and (root / java_root).is_dir():
        if not service or not repo:
            raise ValueError("Spring requires --service and --repo")
        command = [sys.executable, "-m", "extractors.spring", "--service", service,
                   "--repo", repo, "--openapi", openapi, "--java-root", java_root]
    elif (any(root.glob("nuxt.config.*")) or (root / "app/pages").is_dir()
          or (root / "pages").is_dir()):
        command = ["node", str(EXTRACTORS / "nuxt/cli.mjs")]
    else:
        raise ValueError("unknown stack; use the full AI snapshot workflow")
    command.extend(["--root", str(root), "--commit", commit])
    if config is not None:
        command.extend(["--config", str(config)])
    result = subprocess.run(command, cwd=EXTRACTORS.parent, capture_output=True, encoding="utf-8")
    if result.returncode:
        raise ValueError(result.stderr.strip())
    return json.loads(result.stdout)


def _merge(snapshot, metadata):
    entities = {(e["kind"], e["id"]): e for e in snapshot["entities"]}
    for index, item in enumerate(metadata["entries"]):
        key = item["kind"], item["id"]
        field = item["field"]
        if key not in entities or field not in ("title", "summary", "keywords", "audiences", "required_roles", "effect"):
            raise ValueError(f"invalid metadata entry {index}")
        entity = entities[key]
        if item["status"] != "reviewed" or entity["field_sources"].get(field) == "declared":
            continue
        entity[field] = item["value"]
        entity["field_sources"][field] = "reviewed"
        identifier = f"metadata:{index}"
        entity["evidence_ids"].append(identifier)
        snapshot["evidence"].append({"id": identifier, "file": item["file"], "line": item["line"],
                                     "method": "reviewed"})
    encoded = json.dumps([snapshot["config_digest"], metadata], sort_keys=True).encode()
    snapshot["config_digest"] = "sha256:" + hashlib.sha256(encoded).hexdigest()


def analyze(*, root: Path, commit: str, config=None, service=None, repo=None,
            openapi="openapi.json", java_root="src/main/java"):
    root = root.resolve()
    if config is None:
        config = next((p for p in (root / ".dogstack/config.json", root / "config.json") if p.is_file()), None)
    snapshot = _extract(root, config and config.resolve(), commit, service, repo, openapi, java_root)
    overlay = root / ".dogstack/metadata.yaml"
    if overlay.exists():
        _merge(snapshot, read_json(overlay))
    validate_snapshot(snapshot)
    return snapshot
