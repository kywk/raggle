"""Read symbols and calls from a CodeGraph index of a disposable copy."""

import json
import os
import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from raggle.symbols import Link, ProviderUnavailable, Symbol, SymbolGraph

_KINDS = {"class": "class", "interface": "interface", "method": "method",
          "function": "function", "component": "component", "file": "module"}
_SOURCES = frozenset((".java", ".kt", ".vue", ".ts", ".tsx", ".mts", ".js", ".jsx", ".mjs", ".cjs"))
# Import aliases are resolved from these files.
_PROJECT_FILES = ("tsconfig*.json", "jsconfig*.json", "package.json")
_SKIPPED = frozenset(("node_modules", "build", "dist", "target", "coverage"))
_MIN_CONFIDENCE = 0.7
_TIMEOUT = 900


def _sources(root):
    """List the checkout's own source files, leaving out what Git ignores."""
    listed = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
    ) if shutil.which("git") else None
    paths = []
    if listed is not None and listed.returncode == 0:
        paths = [Path(os.fsdecode(name)) for name in listed.stdout.split(b"\0") if name]
    # Git lists nothing for a checkout inside a folder that another repository ignores.
    if not paths:
        for folder, folders, names in os.walk(root):
            folders[:] = [name for name in folders if name not in _SKIPPED and not name.startswith(".")]
            paths.extend((Path(folder) / name).relative_to(root) for name in names)
    for path in sorted(set(paths)):
        source = root / path
        if ((path.suffix in _SOURCES or any(path.match(name) for name in _PROJECT_FILES))
                and not source.is_symlink() and source.is_file() and source.resolve().is_relative_to(root)):
            yield path


def _run(command, cwd):
    environment = {key: value for key, value in os.environ.items() if key != "CODEGRAPH_DIR"}
    environment.update(DO_NOT_TRACK="1", CODEGRAPH_TELEMETRY="0", CODEGRAPH_NO_DAEMON="1", CODEGRAPH_NO_DOWNLOAD="1")
    try:
        result = subprocess.run(command, cwd=cwd, env=environment, stdin=subprocess.DEVNULL,
                                capture_output=True, encoding="utf-8", errors="replace", timeout=_TIMEOUT)
    except subprocess.TimeoutExpired as error:
        raise ProviderUnavailable("CodeGraph 逾時") from error
    except OSError as error:
        raise ProviderUnavailable("CodeGraph 無法執行") from error
    if result.returncode:
        raise ProviderUnavailable(f"CodeGraph 執行失敗（結束碼 {result.returncode}）")
    return result.stdout.strip()


def _name(row):
    """Name Java declarations as stack traces do, and others by their file."""
    if row["kind"] == "file":
        return row["file_path"]
    parts = row["qualified_name"].removeprefix(row["file_path"] + "::").split("::")
    if row["language"] in ("java", "kotlin"):
        if row["kind"] == "method" and len(parts) > 1:
            return ".".join(parts[:-1]) + "#" + parts[-1]
        return ".".join(parts)
    return row["file_path"] + "#" + ".".join(parts)


def _read(database, version):
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        nodes = {row["id"]: row for row in connection.execute(
            """SELECT id, kind, name, qualified_name, file_path, language, start_line, end_line, signature
               FROM nodes ORDER BY file_path, start_line, start_column, id""")}
        edges = connection.execute(
            """SELECT source, target, kind, line, metadata, provenance FROM edges
               WHERE kind IN ('contains', 'calls', 'imports', 'references')
               ORDER BY source, line, target, kind""").fetchall()
    parents = {edge["target"]: edge["source"] for edge in edges if edge["kind"] == "contains"}

    def owner(key):
        """Calls in a field or constant belong to the declaration around it."""
        while key is not None and nodes[key]["kind"] not in _KINDS:
            key = parents.get(key)
        return key

    symbols = []
    for key, row in nodes.items():
        if row["kind"] in _KINDS:
            signature = row["signature"] or ""
            start = signature.find("(")
            symbols.append(Symbol(
                key, _KINDS[row["kind"]], row["name"], _name(row), row["language"],
                row["name"] + signature[start:] if start >= 0 else "", row["file_path"],
                row["start_line"], max(row["start_line"], row["end_line"]), owner(parents.get(key)),
            ))

    modules = {row["file_path"]: key for key, row in nodes.items() if row["kind"] == "file"}
    links = []
    for edge in edges:
        if edge["source"] not in nodes or edge["target"] not in nodes or edge["kind"] == "contains":
            continue
        source, target = nodes[edge["source"]], nodes[edge["target"]]
        metadata = json.loads(edge["metadata"] or "{}")
        if metadata.get("resolvedBy") == "fuzzy" or metadata.get("confidence", 1) < _MIN_CONFIDENCE:
            continue
        file, line = source["file_path"], edge["line"] or source["start_line"]
        inferred = edge["provenance"] == "heuristic"
        if inferred:
            # Handlers matched by name alone also link unrelated files.
            if metadata.get("synthesizedBy") != "interface-impl" and source["file_path"] != target["file_path"]:
                continue
            # The recorded line is where the synthesized call starts, not where it was found.
            where, _, number = metadata.get("registeredAt", "").rpartition(":")
            file, line = (where, int(number)) if where in modules and number.isdigit() else (file, source["start_line"])
        if edge["kind"] == "imports":
            origin, destination = modules.get(source["file_path"]), modules.get(target["file_path"])
            if origin and destination:
                links.append(Link("imports", origin, destination, file, line, inferred))
        elif edge["kind"] == "calls" and target["kind"] in _KINDS:
            caller = owner(edge["source"])
            if caller is not None:
                links.append(Link("invokes", caller, edge["target"], file, line, inferred))
        elif source["kind"] == "route" and target["kind"] in ("method", "function"):
            links.append(Link("implements", edge["target"], source["name"], file, line, inferred))
    return SymbolGraph("codegraph", version, tuple(symbols), tuple(links))


def codegraph(root: Path, commit: str) -> SymbolGraph:
    """Index a private copy, so nothing is written to the service's checkout."""
    executable = shutil.which("codegraph")
    if executable is None:
        raise ProviderUnavailable("找不到 codegraph 指令")
    root = root.resolve()
    with TemporaryDirectory(prefix="raggle-symbols-") as folder:
        copy = Path(folder).resolve() / "checkout"
        copy.mkdir()
        found = False
        for path in _sources(root):
            (copy / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / path, copy / path)
            found = found or path.suffix in _SOURCES
        if not found:
            raise ProviderUnavailable("沒有可索引的原始碼")
        version = _run([executable, "--version"], copy)
        _run([executable, "init", "--yes", str(copy)], copy)
        try:
            return _read(copy / ".codegraph/codegraph.db", version)
        except (sqlite3.Error, ValueError) as error:
            raise ProviderUnavailable(f"不支援 CodeGraph {version} 的索引格式") from error
