"""Map OpenAPI 3 JSON operations onto the DR-02 operation payload."""

import re
from collections import defaultdict
from urllib.parse import unquote


def pointer_part(name: str) -> str:
    return name.replace("~", "~0").replace("/", "~1")


def text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def schema_type(schema: dict) -> str:
    value = schema.get("type")
    if isinstance(value, list):
        return " | ".join(sorted(set(value)))
    if value:
        return value
    if "properties" in schema or "additionalProperties" in schema:
        return "object"
    return "array" if "items" in schema else "unknown"


class OpenAPI:
    def __init__(self, document: dict):
        self.document = document

    def resolve(self, value, issues: set[str], refs: frozenset[str] = frozenset()):
        while isinstance(value, dict) and "$ref" in value:
            ref = value["$ref"]
            if not isinstance(ref, str) or not ref.startswith("#/"):
                issues.add(f"僅支援文件內的參照：{ref!r}")
                return {}, refs
            if ref in refs:
                issues.add(f"略過循環參照：{ref}")
                return {}, refs
            refs = refs | {ref}
            value = self.document
            try:
                for part in unquote(ref[2:]).split("/"):
                    key = part.replace("~1", "/").replace("~0", "~")
                    value = value[int(key)] if isinstance(value, list) else value[key]
            except (KeyError, IndexError, TypeError, ValueError):
                issues.add(f"找不到文件內的參照：{ref}")
                return {}, refs
        return value if isinstance(value, dict) else {}, refs

    def json_schemas(self, content: dict, issues: set[str]):
        for media_type, media in sorted(content.items()):
            mime = media_type.partition(";")[0].strip().lower()
            if mime == "application/json" or mime.endswith("+json"):
                if "schema" in media:
                    yield media["schema"]
                else:
                    issues.add(f"缺少 JSON 型別定義：{media_type}")
            else:
                issues.add(f"略過非 JSON 內容：{media_type}")

    def parameters(self, path_item: dict, operation: dict, issues: set[str]) -> list[dict]:
        parameters = {}
        for raw in [*path_item.get("parameters", []), *operation.get("parameters", [])]:
            param, _ = self.resolve(raw, issues)
            if not param:
                continue
            location, name = param["in"], param["name"]
            if location not in {"path", "query"}:
                issues.add(f"快照參數不支援 {location}：{name}")
                continue
            schema = param.get("schema")
            if schema is None:
                schema = next(self.json_schemas(param.get("content", {}), issues), {})
            schema, _ = self.resolve(schema, issues)
            parameters[location, name] = {
                "name": name, "in": location, "type": schema_type(schema),
                "required": param.get("required", False),
            }

        if "requestBody" in operation:
            body, _ = self.resolve(operation["requestBody"], issues)
            for raw in self.json_schemas(body.get("content", {}), issues):
                schema, refs = self.resolve(raw, issues)
                for name, body_param in self.body_params(
                    schema, body.get("required", False), issues, refs,
                ):
                    key = ("body", name)
                    if key in parameters:
                        previous = parameters[key]
                        body_param["type"] = _type_union({previous["type"], body_param["type"]})
                        body_param["required"] = previous["required"] and body_param["required"]
                    parameters[key] = body_param
        return [parameters[key] for key in sorted(parameters)]

    def body_params(self, schema: dict, required: bool, issues: set[str], refs: frozenset[str]):
        properties = schema.get("properties", {})
        for name, raw in properties.items():
            field, _ = self.resolve(raw, issues, refs)
            yield name, {
                "name": name, "in": "body", "type": schema_type(field),
                "required": required and name in schema.get("required", []),
            }
        for raw in schema.get("allOf", []):
            branch, branch_refs = self.resolve(raw, issues, refs)
            if branch:
                yield from self.body_params(branch, required, issues, branch_refs)
        if not properties and not schema.get("allOf"):
            yield "$", {"name": "$", "in": "body", "type": schema_type(schema), "required": required}

    def response_fields(self, operation: dict, issues: set[str]) -> list[dict]:
        fields = defaultdict(list)
        for status, raw in sorted(operation.get("responses", {}).items()):
            if re.fullmatch(r"2(?:[0-9]{2}|XX)", status) is None:
                continue
            response, _ = self.resolve(raw, issues)
            for schema in self.json_schemas(response.get("content", {}), issues):
                for path, field_type, label in self._fields(schema, "", issues):
                    fields[path].append((field_type, label))
        return [
            {"path": path, "type": _type_union({item[0] for item in records}),
             "label": records[0][1], "llm_visible": False}
            for path, records in sorted(fields.items())
        ]

    def _fields(self, raw, path: str, issues: set[str], refs: frozenset[str] = frozenset()):
        schema, refs = self.resolve(raw, issues, refs)
        if not schema and isinstance(raw, dict) and "$ref" in raw:
            return
        properties = schema.get("properties", {})
        branches = [branch for key in ("allOf", "oneOf", "anyOf") for branch in schema.get(key, [])]
        for name, nested in sorted(properties.items()):
            child_path = f"{path}.{name}" if path else name
            yield from self._fields(nested, child_path, issues, refs)
        for branch in branches:
            yield from self._fields(branch, path, issues, refs)
        if "items" in schema:
            yield from self._fields(schema["items"], f"{path or '$'}[]", issues, refs)
        elif not properties and not branches:
            field_path = path or "$"
            label = text(schema.get("title")) or field_path.rsplit(".", 1)[-1]
            yield field_path, schema_type(schema), label


def _type_union(types: set[str]) -> str:
    return " | ".join(sorted({part for value in types for part in value.split(" | ")}))
