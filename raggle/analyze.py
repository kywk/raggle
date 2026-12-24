"""Run reference extractors against a fixed checkout without database access."""

import json
import subprocess
import sys
from pathlib import Path

from raggle.codegraph import codegraph
from raggle.metadata import apply_metadata
from raggle.symbols import SymbolProvider, add_symbols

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


def analyze(*, root: Path, commit: str, config=None, service=None, repo=None,
            openapi="openapi.json", java_root="src/main/java", proposals=None,
            symbols: SymbolProvider | None = codegraph):
    root = root.resolve()
    if config is None:
        config = next((p for p in (root / ".dogstack/config.json", root / "config.json") if p.is_file()), None)
    snapshot = _extract(root, config and config.resolve(), commit, service, repo, openapi, java_root)
    add_symbols(snapshot, root, symbols)
    apply_metadata(snapshot, root, proposals)
    return snapshot
