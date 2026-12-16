"""Trace statically identifiable Java calls from unique Spring handlers."""

import re
from collections import defaultdict, deque

from .java import HTTP_METHODS, IDENTIFIER, LITERAL_ROUTE, Method, _after_group, _split_arguments


def _settings(config):
    wrappers = config.get("client_wrappers", {})
    limit = config.get("max_call_depth", 8)
    if type(limit) is not int or limit < 0:
        raise ValueError("max_call_depth 須為非負整數")
    if not isinstance(wrappers, dict):
        raise ValueError("client_wrappers 須為物件")
    for key, rule in wrappers.items():
        parts = key.split(".")
        if len(parts) != 2 or not all(IDENTIFIER.fullmatch(p) for p in parts):
            raise ValueError(f"client_wrappers 須指定 Class.method：{key}")
        if not isinstance(rule, dict) or rule.keys() - {"protocol", "service", "method", "route_arg"}:
            raise ValueError(f"無效的 client_wrappers 設定：{key}")
        protocol = rule.get("protocol", "http")
        if not isinstance(protocol, str) or not protocol.strip():
            raise ValueError(f"{key} 須指定協定名稱")
        if protocol.lower() in ("http", "https"):
            if rule.get("method") not in HTTP_METHODS or type(rule.get("route_arg")) is not int or rule["route_arg"] < 0:
                raise ValueError(f"{key} 須指定 HTTP method 與非負整數 route_arg")
            if rule.get("service") is not None and not re.fullmatch(r"[A-Za-z0-9_.-]+", rule["service"]):
                raise ValueError(f"{key} 的 service 無效")
    return wrappers, limit


def _calls(method: Method):
    tokens = method.body
    names = [t[0] for t in tokens]
    types = {p[-1]: p[-2] for p in method.parameters if len(p) >= 2}
    owner = method.owner.split(".")[-1]
    for i, name in enumerate(names[:-1]):
        if not IDENTIFIER.fullmatch(name):
            continue
        if i and names[i + 1] in ("=", ";") and IDENTIFIER.fullmatch(names[i - 1]):
            if names[i - 1] != "return":
                types[name] = names[i - 1]
        if names[i + 1] != "(" or (i and names[i - 1] == "new"):
            continue
        receiver = owner
        if i >= 2 and names[i - 1] == ".":
            obj = names[i - 2]
            if obj != "this":
                if i >= 4 and names[i - 3] == ".":
                    if names[i - 4] != "this":
                        continue
                    receiver = method.fields.get(obj)
                else:
                    receiver = types.get(obj, method.fields.get(obj, obj))
        end = _after_group(tokens, i + 1, ")")
        args = list(_split_arguments(names[i + 2:end - 1]))
        yield receiver, name, args, tokens[i].start()


def _outbound(rule, args, scope, ids, relations, gaps):
    protocol = rule.get("protocol", "http")
    service = rule.get("service")
    index = rule.get("route_arg", 0)
    if protocol.lower() not in ("http", "https"):
        gaps.append({"kind": "non_http", "scope": scope, "reason": f"非 HTTP 協定：{protocol}", "evidence_ids": ids})
        return
    arg = args[index] if index < len(args) else []
    if not service:
        kind, reason = "unmapped_service", "未對照的目標服務"
    elif (len(arg) != 1 or not re.fullmatch(r'"[^"\\]*"', arg[0])
          or "${" in arg[0] or not LITERAL_ROUTE.fullmatch(arg[0][1:-1])):
        kind, reason = "dynamic_url", "動態網址或無法辨識的路由樣板"
    else:
        target = f"{service}:{rule['method']} {arg[0][1:-1]}"
        relations.append({"kind": "call", "source": scope, "evidence_ids": ids,
                          "target": {"kind": "operation", "service": service, "id": target}})
        return
    gaps.append({"kind": kind, "scope": scope, "reason": reason, "evidence_ids": ids})


def trace_calls(config, handlers, methods, entities, relations, evidence, gaps):
    wrappers, limit = _settings(config)
    candidates = defaultdict(list)
    for method in methods.values():
        candidates[method.owner.split(".")[-1], method.name, len(method.parameters)].append(method)
    symbols = {}
    invokes = set()
    calls = {}

    def location(method, offset):
        key = f"java-call:{method.file}:{offset}"
        evidence[key] = {
            "id": key, "file": method.file, "line": method.source.count("\n", 0, offset) + 1,
            "symbol": f"{method.owner}#{method.name}", "method": "source-call",
        }
        return key

    def symbol(method, audiences):
        key = method.identifier
        if key not in symbols:
            start = location(method, method.start)
            symbols[key] = {
                "id": key, "kind": "symbol", "symbol": evidence[start]["symbol"],
                "language": "java", "symbol_kind": "method", "file": method.file,
                "signature": method.name + "(" + ", ".join(" ".join(p) for p in method.parameters) + ")",
                "range": [evidence[start]["line"], method.source.count("\n", 0, method.end) + 1],
                "title": method.name, "summary": "", "keywords": [], "audiences": audiences,
                "field_sources": dict.fromkeys(("title", "summary", "keywords", "audiences"), "extracted"),
                "evidence_ids": [start],
            }
        else:
            # Shared helpers must not widen visibility across entry points.
            symbols[key]["audiences"] = sorted(set(symbols[key]["audiences"]).intersection(audiences))
        return {"kind": "symbol", "id": key}

    for operation in entities:
        if operation["kind"] != "operation":
            continue
        matches = handlers.get((operation["method"], operation["route"]), [])
        if len(matches) != 1:
            continue
        entry = methods[matches[0].method_id]
        scope = {"kind": "operation", "id": operation["id"]}
        audiences = operation["audiences"]
        relations.append({"kind": "implements", "source": symbol(entry, audiences), "target": scope,
                          "evidence_ids": [location(entry, entry.start)]})
        # Breadth first keeps the shortest witness for shared helpers and stops recursion.
        pending = deque([(entry, [])])
        seen = {entry.identifier}
        while pending:
            current, path = pending.popleft()
            if current.identifier not in calls:
                calls[current.identifier] = list(_calls(current))
            for receiver, name, args, offset in calls[current.identifier]:
                rule = wrappers.get(f"{receiver}.{name}")
                targets = candidates.get((receiver, name, len(args)), [])
                if not rule and not targets:
                    continue
                site = location(current, offset)
                ids = [*path, site]
                if rule:
                    _outbound(rule, args, scope, ids, relations, gaps)
                elif len(targets) > 1:
                    gaps.append({"kind": "ambiguous_method", "reason": "無法唯一判定方法",
                                 "scope": scope, "evidence_ids": ids})
                elif len(path) >= limit and targets[0].identifier not in seen:
                    gaps.append({"kind": "call_depth", "reason": "達同服務方法追蹤深度上限",
                                 "scope": scope, "evidence_ids": ids})
                else:
                    target = targets[0]
                    ref = symbol(target, audiences)
                    if site not in invokes:
                        invokes.add(site)
                        relations.append({"kind": "invokes", "source": symbol(current, audiences),
                                          "target": ref, "evidence_ids": [site]})
                    if target.identifier not in seen:
                        seen.add(target.identifier)
                        pending.append((target, ids))
    entities.extend(symbols.values())
