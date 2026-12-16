"""Emit a validated Dogstack snapshot from OpenAPI JSON and Spring sources."""

import argparse
import hashlib
import json
from pathlib import Path

from dogstack.snapshot import read_json, validate_snapshot

from .calls import trace_calls
from .supplies import supplies
from .java import HTTP_METHODS, IDENTIFIER, Handler, scan_handlers
from .openapi import OpenAPI, pointer_part, text

AUDIENCES = {"policyholder", "sales_agent", "staff"}
READ_METHODS = {"GET", "HEAD", "OPTIONS"}


def _check_list(values, location: str, allowed=None) -> None:
    if not isinstance(values, list) or any(not text(value) for value in values):
        raise ValueError(f"{location} 須為非空白字串的陣列")
    if len(values) != len(set(values)) or (allowed is not None and set(values) - allowed):
        raise ValueError(f"{location} 含重複或不支援的值")


def _read_config(path: Path | None) -> dict:
    config = read_json(path) if path is not None else {}
    keys = {"write_annotations", "audience_annotations", "overrides", "supplies", "client_wrappers", "max_call_depth"}
    if not isinstance(config, dict) or config.keys() - keys:
        raise ValueError("擷取設定只接受 write_annotations、audience_annotations、overrides、supplies、client_wrappers、max_call_depth")
    config = {"write_annotations": [], "audience_annotations": {}, "overrides": {}, **config}
    _check_list(config["write_annotations"], "write_annotations")
    if not isinstance(config["audience_annotations"], dict) or not isinstance(config["overrides"], dict):
        raise ValueError("audience_annotations 與 overrides 須為 JSON 物件")

    for name in [*config["write_annotations"], *config["audience_annotations"]]:
        if not IDENTIFIER.fullmatch(name):
            raise ValueError(f"標註名稱須為 Java 簡名：{name!r}")
    for name, audiences in config["audience_annotations"].items():
        _check_list(audiences, f"audience_annotations.{name}", AUDIENCES)
    for operation, override in config["overrides"].items():
        if not isinstance(override, dict) or override.keys() - {"effect", "audiences", "keywords"}:
            raise ValueError(f"overrides[{operation!r}] 只接受 effect、audiences、keywords")
        if "effect" in override and override["effect"] not in ("read", "write"):
            raise ValueError(f"overrides[{operation!r}].effect 須為 read 或 write")
        for key in override.keys() & {"audiences", "keywords"}:
            _check_list(override[key], f"overrides[{operation!r}].{key}", AUDIENCES if key == "audiences" else None)
    return config


def _source_policy(handler: Handler, method: str, config: dict) -> tuple[str, list[str]]:
    effect = "write"
    if method in READ_METHODS and not handler.annotations.intersection(config["write_annotations"]):
        effect = "read"
    audience_markers = config["audience_annotations"]
    restrictions = [set(audience_markers[name]) for name in handler.annotations if name in audience_markers]
    audiences = sorted(set.intersection(*restrictions)) if restrictions else []
    return effect, audiences


def _inside_root(root: Path, relative: Path) -> Path:
    resolved = (root / relative).resolve()
    if not resolved.is_relative_to(root):
        raise ValueError(f"來源路徑超出 repo 根目錄：{relative}")
    return resolved


def extract(args: argparse.Namespace) -> dict:
    root = args.root.resolve()
    openapi_path = _inside_root(root, args.openapi)
    java_root = _inside_root(root, args.java_root)
    if not java_root.is_dir():
        raise ValueError(f"找不到 Java 原始碼目錄：{args.java_root}")
    openapi_file = openapi_path.relative_to(root).as_posix()
    document = read_json(openapi_path)
    if not isinstance(document, dict) or not text(document.get("openapi")).startswith("3.") or not isinstance(document.get("paths"), dict):
        raise ValueError(f"{openapi_file} 須為含 paths 的 OpenAPI 3 JSON 文件")
    api = OpenAPI(document)
    config = _read_config(args.config)
    config_bytes = json.dumps(
        {"openapi": openapi_file, "java_root": java_root.relative_to(root).as_posix(), **config},
        sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")

    handlers, source_gaps, methods = scan_handlers(root, java_root)
    evidence = {}
    entities = []
    gaps = []
    used_overrides = set()

    def java_evidence(file: str, line: int) -> str:
        identifier = f"java:{file}:{line}"
        evidence[identifier] = {"id": identifier, "file": file, "line": line, "method": "source-annotation"}
        return identifier

    for source_gap in source_gaps:
        identifier = java_evidence(source_gap["file"], source_gap["line"])
        gaps.append({"kind": "spring_mapping", "reason": source_gap["reason"], "evidence_ids": [identifier]})

    def openapi_evidence(pointer: str) -> str:
        identifier = f"openapi:{pointer}"
        evidence[identifier] = {"id": identifier, "file": openapi_file, "symbol": pointer, "method": "openapi"}
        return identifier

    for route, raw in sorted(document["paths"].items()):
        if route.startswith("x-"):
            continue
        path_issues = set()
        path_item, _ = api.resolve(raw, path_issues)
        path_pointer = f"#/paths/{pointer_part(route)}"
        for reason in sorted(path_issues):
            gaps.append({
                "kind": "openapi_schema", "reason": reason,
                "evidence_ids": [openapi_evidence(path_pointer)],
            })
        for method in sorted(HTTP_METHODS):
            if method.lower() not in path_item:
                continue
            operation = path_item[method.lower()]
            key = f"{method} {route}"
            operation_id = f"{args.service}:{key}"
            evidence_ids = [openapi_evidence(f"{path_pointer}/{method.lower()}")]
            scope = {"kind": "operation", "id": operation_id}
            override = config["overrides"].get(key, {})
            if key in config["overrides"]:
                used_overrides.add(key)

            matches = handlers.get((method, route), ())
            evidence_ids.extend(dict.fromkeys(java_evidence(handler.file, handler.line) for handler in matches))
            effect, audiences = "write", []
            if len(matches) == 1:
                effect, audiences = _source_policy(matches[0], method, config)
            else:
                reason = "找不到對應的 Java 操作宣告" if not matches else "找到多個對應的 Java 操作宣告"
                gaps.append({
                    "kind": "spring_mapping", "reason": reason,
                    "scope": scope, "evidence_ids": evidence_ids,
                })
            audiences = override.get("audiences", audiences)
            if not audiences and "audiences" not in override:
                gaps.append({
                    "kind": "spring_audience", "reason": "無法從 Java 標註判定受眾",
                    "scope": scope, "evidence_ids": evidence_ids,
                })

            issues = set()
            params = api.parameters(path_item, operation, issues)
            fields = api.response_fields(operation, issues)
            for reason in sorted(issues):
                gaps.append({
                    "kind": "openapi_schema", "reason": reason,
                    "scope": scope, "evidence_ids": evidence_ids[:1],
                })
            sources = dict.fromkeys(("title", "summary", "keywords", "audiences", "effect"), "extracted")
            sources.update(dict.fromkeys(override, "declared"))
            if len(matches) == 1:
                annotations = matches[0].annotations
                if annotations.intersection(config["audience_annotations"]):
                    sources["audiences"] = "declared"
                if annotations.intersection(config["write_annotations"]):
                    sources["effect"] = "declared"
            entities.append({
                "field_sources": sources,
                "kind": "operation", "id": operation_id,
                "title": text(operation.get("summary")) or text(operation.get("operationId")) or key,
                "summary": text(operation.get("description")) or text(operation.get("summary")),
                "keywords": override.get("keywords", []), "audiences": audiences,
                "method": method, "route": route, "effect": override.get("effect", effect),
                "params": params, "response_fields": fields, "evidence_ids": evidence_ids,
            })
            for field in fields:
                path = field["path"]
                entities.append({
                    "field_sources": {key: sources[key] if key == "audiences" else "extracted"
                                      for key in ("title", "summary", "keywords", "audiences")},
                    "kind": "schema_field", "id": f"{operation_id}#output:{path}",
                    "operation_id": operation_id, "direction": "output",
                    "title": field["label"], "summary": "", "keywords": [],
                    "path": path, "type": field["type"], "audiences": audiences,
                    "evidence_ids": evidence_ids[:1],
                })

    stale_overrides = config["overrides"].keys() - used_overrides
    if stale_overrides:
        raise ValueError(f"覆寫清單含未出現在 OpenAPI 的操作：{', '.join(sorted(stale_overrides))}")
    relations = supplies(entities, config.get("supplies", []), evidence, args.config.name if args.config else None)
    if "client_wrappers" in config or "max_call_depth" in config:
        trace_calls(config, handlers, methods, entities, relations, evidence, gaps)
    return {
        "schema_version": 3,
        "service": args.service,
        "repo": args.repo,
        "commit": args.commit,
        "extractor": {"name": "dogstack-spring", "version": "1.0.0"},
        "config_digest": "sha256:" + hashlib.sha256(config_bytes).hexdigest(),
        "entities": entities,
        "relations": relations,
        "evidence": list(evidence.values()),
        "coverage_gaps": gaps,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Java 服務的 repo 根目錄")
    parser.add_argument("--openapi", type=Path, required=True, help="相對於 repo 根目錄的 OpenAPI JSON 路徑")
    parser.add_argument("--java-root", type=Path, default=Path("src/main/java"), help="相對於 repo 根目錄的 Java 原始碼目錄")
    parser.add_argument("--config", type=Path, help="標註與人工覆寫設定的 JSON 路徑")
    parser.add_argument("--service", required=True, help="Dogstack 服務識別")
    parser.add_argument("--repo", required=True, help="來源 repo 識別")
    parser.add_argument("--commit", required=True, help="目前檢出的完整 Git commit SHA")
    args = parser.parse_args()
    try:
        snapshot = extract(args)
        validate_snapshot(snapshot)
        output = json.dumps(snapshot, ensure_ascii=False, indent=2, allow_nan=False)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
        parser.exit(1, f"Spring 擷取器：{error}\n")
    print(output)


if __name__ == "__main__":
    main()
