"""Match output fields to parameters, preserving declaration vs inference."""


def supplies(entities, declarations, evidence, config_file):
    fields = {e["id"]: e for e in entities if e["kind"] == "schema_field"}
    operations = {e["id"]: e for e in entities if e["kind"] == "operation"}
    matches = {}
    for target, operation in operations.items():
        for param in operation["params"]:
            for key, field in fields.items():
                if (field["operation_id"] != target and field["path"].split(".")[-1] == param["name"]
                        and field["type"] == param.get("type") and field["type"] != "unknown"):
                    matches[key, target, param["name"]] = None

    if not isinstance(declarations, list):
        raise ValueError("supplies 須為陣列")
    for index, entry in enumerate(declarations):
        if not isinstance(entry, dict) or set(entry) != {"field", "operation", "param"}:
            raise ValueError("supplies 須指定 field、operation 與 param")
        key, target, name = entry["field"], entry["operation"], entry["param"]
        if key not in fields or target not in operations or not any(
            p["name"] == name for p in operations[target]["params"]
        ):
            raise ValueError(f"supplies/{index} 找不到欄位、操作或參數")
        matches[key, target, name] = index

    relations = []
    for (key, target, name), index in sorted(matches.items()):
        identifier = f"supplies:{len(relations)}"
        if index is None:
            source = evidence[fields[key]["evidence_ids"][0]]
            location = {"file": source["file"], "symbol": source["symbol"], "method": "inferred"}
        else:
            location = {"file": config_file, "symbol": f"#/supplies/{index}", "method": "declared"}
        evidence[identifier] = {"id": identifier, **location}
        relations.append({
            "origin": "extracted" if index is None else "declared",
            "kind": "supplies", "source": {"kind": "schema_field", "id": key},
            "target": {"kind": "operation", "id": target}, "field_path": name,
            "evidence_ids": [identifier],
        })
    return relations
