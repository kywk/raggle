"""Merge a call graph provider's symbols into a framework extractor's snapshot."""

import hashlib
import json
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Symbol:
    """One declaration. `key` only has to be unique within its graph."""

    key: str
    kind: str
    name: str
    symbol: str
    language: str
    signature: str
    file: str
    start: int
    end: int
    parent: str | None = None


@dataclass(frozen=True, slots=True)
class Link:
    """A candidate relation. `target` is "METHOD /route" when `kind` is implements."""

    kind: str
    source: str
    target: str
    file: str
    line: int
    inferred: bool = False


@dataclass(frozen=True, slots=True)
class SymbolGraph:
    provider: str
    version: str
    symbols: tuple[Symbol, ...]
    links: tuple[Link, ...]


class ProviderUnavailable(Exception):
    """The provider cannot describe this checkout. The message goes into the snapshot."""


# A provider reads one checkout at one commit and leaves the checkout unchanged.
SymbolProvider = Callable[[Path, str], SymbolGraph]


def _match(symbol, known):
    """Find the same declaration among the extractor's own symbols."""
    same = [item for item in known[symbol.file] if item["title"] == symbol.name
            and item["range"][0] <= symbol.end and symbol.start <= item["range"][1]]
    exact = [item for item in same if item["range"] == [symbol.start, symbol.end]]
    candidates = exact or same
    return candidates[0] if len(candidates) == 1 else None


def _add_entities(snapshot, graph, evidence):
    known = defaultdict(list)
    taken = set()
    for item in snapshot["entities"]:
        if item["kind"] == "symbol":
            known[item["file"]].append(item)
            taken.add(item["id"])
    entities = {}
    for symbol in graph.symbols:
        entity = _match(symbol, known) if symbol.kind != "module" else None
        if entity is None:
            identifier = symbol.symbol if symbol.symbol.startswith(symbol.file) else f"{symbol.file}:{symbol.symbol}"
            identifier += symbol.signature.removeprefix(symbol.name)
            if identifier in taken:
                identifier += f"@{symbol.start}"
            if identifier in taken:
                continue
            taken.add(identifier)
            entity = {
                "id": identifier, "kind": "symbol", "symbol": symbol.symbol, "language": symbol.language,
                "symbol_kind": symbol.kind, "signature": symbol.signature, "file": symbol.file,
                "range": [symbol.start, symbol.end], "title": symbol.name, "summary": "", "keywords": [],
                "audiences": [],
                "field_sources": dict.fromkeys(("title", "summary", "keywords", "audiences"), "extracted"),
                "evidence_ids": [evidence(symbol.file, symbol.start)],
            }
            snapshot["entities"].append(entity)
        entities[symbol.key] = entity
    return entities


def _add_relations(snapshot, graph, entities, evidence):
    relations = snapshot["relations"]
    seen = {(r["kind"], r["source"]["id"], r["target"]["id"]) for r in relations}
    implemented = {r["target"]["id"] for r in relations if r["kind"] == "implements"}
    operations = {f"{e['method']} {e['route']}": e["id"] for e in snapshot["entities"] if e["kind"] == "operation"}
    sites = defaultdict(list)
    handlers = defaultdict(set)
    for link in graph.links:
        source = entities.get(link.source)
        if link.kind == "implements":
            target = operations.get(link.target)
            if source is None or target is None or target in implemented:
                continue
            handlers[target].add(source["id"])
        else:
            entity = entities.get(link.target)
            target = entity and entity["id"]
            if source is None or target is None or (link.kind == "imports" and source is entity):
                continue
        key = link.kind, source["id"], target
        if key not in seen:
            identifier = evidence(link.file, link.line, link.inferred)
            if identifier not in sites[key]:
                sites[key].append(identifier)
    for (kind, source, target), evidence_ids in sites.items():
        # Two handlers for one operation are not evidence of either.
        if kind == "implements" and len(handlers[target]) > 1:
            continue
        relations.append({
            "kind": kind, "source": {"kind": "symbol", "id": source},
            "target": {"kind": "operation" if kind == "implements" else "symbol", "id": target},
            "evidence_ids": evidence_ids,
        })


def _set_audiences(snapshot, graph, entities):
    """Show a symbol only to audiences allowed at every entry point that reaches it.

    What no entry point reaches keeps an empty audience until a maintainer declares one.
    """
    symbols = {e["id"]: e for e in snapshot["entities"] if e["kind"] == "symbol"}
    others = {e["id"]: e for e in snapshot["entities"] if e["kind"] in ("operation", "feature")}
    files = {item["id"]: item["file"] for item in snapshot["evidence"]}
    calls = defaultdict(set)
    entries = []
    for relation in snapshot["relations"]:
        if relation["kind"] == "invokes":
            calls[relation["source"]["id"]].add(relation["target"]["id"])
        elif relation["kind"] == "implements":
            entries.append((relation["source"]["id"], others[relation["target"]["id"]]["audiences"]))
    for feature in others.values():
        if feature["kind"] == "feature":
            pages = {files[key] for key in feature["evidence_ids"]}
            entries.extend((s["id"], feature["audiences"]) for s in symbols.values()
                           if s["symbol_kind"] in ("component", "function") and s["file"] in pages)

    allowed = {key: set(item["audiences"]) for key, item in symbols.items() if item["audiences"]}
    for entry, audiences in entries:
        pending, reached = [entry], {entry}
        while pending:
            current = pending.pop()
            allowed[current] = allowed.get(current, set(audiences)) & set(audiences)
            for target in calls[current] - reached:
                reached.add(target)
                pending.append(target)

    # A class or module names its members, so it is as restricted as all of them together.
    parents = {s.key: s.parent for s in graph.symbols}
    owned = defaultdict(list)
    for symbol in graph.symbols:
        if symbol.kind in ("method", "function", "component") and entities.get(symbol.key):
            audiences = allowed.get(entities[symbol.key]["id"])
            parent = symbol.parent
            while audiences is not None and parent is not None:
                owned[parent].append(audiences)
                parent = parents.get(parent)
    for symbol in graph.symbols:
        entity = entities.get(symbol.key)
        if entity and symbol.kind in ("class", "interface", "module") and owned[symbol.key]:
            allowed[entity["id"]] = set.intersection(*owned[symbol.key])
    for key, entity in symbols.items():
        entity["audiences"] = sorted(allowed.get(key, ()))


def add_symbols(snapshot: dict, root: Path, provider: SymbolProvider | None) -> bool:
    """Add the symbol layer, or say in the snapshot that it has none."""
    try:
        if provider is None:
            raise ProviderUnavailable("未啟用呼叫圖供應者")
        graph = provider(root, snapshot["commit"])
    except ProviderUnavailable as error:
        # The gap is about the whole checkout, but consumers expect evidence to name a real file.
        files = [item["file"] for item in snapshot["evidence"]] or sorted(
            path.relative_to(root).as_posix() for path in root.iterdir() if path.is_file())
        snapshot["evidence"].append({
            "id": "call-graph", "file": files[0], "symbol": "call-graph", "method": "call-graph",
        })
        snapshot["coverage_gaps"].append({
            "kind": "symbols_unavailable", "reason": f"無符號層級：{error}", "evidence_ids": ["call-graph"],
        })
        return False

    locations = {}

    def evidence(file, line, inferred=False):
        method = graph.provider + ("-inferred" if inferred else "")
        identifier = f"{method}:{file}:{line}"
        locations[identifier] = {"id": identifier, "file": file, "line": line, "method": method}
        return identifier

    entities = _add_entities(snapshot, graph, evidence)
    _add_relations(snapshot, graph, entities, evidence)
    used = {key for item in (*snapshot["entities"], *snapshot["relations"]) for key in item["evidence_ids"]}
    snapshot["evidence"].extend(item for key, item in locations.items() if key in used)
    _set_audiences(snapshot, graph, entities)
    encoded = json.dumps([snapshot["config_digest"], graph.provider, graph.version]).encode()
    snapshot["config_digest"] = "sha256:" + hashlib.sha256(encoded).hexdigest()
    return True
