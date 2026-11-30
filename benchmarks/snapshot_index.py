"""Measure Dogstack import and scoped lookups using published synthetic fixtures."""

import argparse
import json
import math
import os
import platform
import resource
import sqlite3
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter

from dogstack.index import OperationIdentity, SnapshotIndex, SnapshotSelector
from dogstack.knowledge import Dataset, KnowledgeMatrix, ReaderScope, TenantBinding, knowledge_access
from dogstack.snapshot import build_snapshot, read_json


ROOT = Path(__file__).resolve().parents[1]


def timings(samples: list[float]) -> dict:
    ordered = sorted(samples)
    p95 = ordered[math.ceil(len(ordered) * 0.95) - 1]
    return {"count": len(samples), "p50_ms": round(median(ordered) * 1000, 3), "p95_ms": round(p95 * 1000, 3)}


def benchmark(versions: int, queries: int) -> dict:
    scope = ReaderScope("synthetic-tenant", "synthetic-project", "qa", "qa-reader")
    selectors = [[] for _ in range(versions)]
    publications = []
    datasets = []
    for name in ("orders", "support"):
        source = read_json(ROOT / "fixtures" / f"{name}.snapshot.json")
        source.pop("content_digest")
        refs = []
        for number in range(versions):
            ref = f"synthetic/{name}/{number + 1}"
            commit = f"{number + 1:040x}"
            snapshot = build_snapshot({**source, "commit": commit})
            publications.append((ref, snapshot))
            refs.append(ref)
            selectors[number].append(SnapshotSelector(source["service"], commit=commit))
        datasets.append(Dataset(name, "qa-maintainers", source["service"], source["repo"], tuple(refs), (
            (scope.tenant_id, "benchmark"),
        )))

    matrix = KnowledgeMatrix([TenantBinding(scope.tenant_id, scope.project_id, (scope.workspace_id,))], datasets)
    access = knowledge_access(scope, "benchmark", current_matrix=lambda: matrix, authorize_reader=lambda *_: True)
    operation = OperationIdentity("customer-directory", "http", "v1", "GET", "/customers/{customerId}")
    local = ROOT / "local"
    local.mkdir(exist_ok=True)
    imports, lookups = [], []
    with tempfile.TemporaryDirectory(dir=local) as directory:
        database = Path(directory) / "benchmark.sqlite3"
        with SnapshotIndex(database) as index:
            for ref, snapshot in publications:
                start = perf_counter()
                index.import_snapshot(ref, snapshot)
                imports.append(perf_counter() - start)
        with SnapshotIndex(database) as index:
            for number in range(queries):
                start = perf_counter()
                results = index.query(
                    selectors[number % versions], access=access, operation=operation,
                    direction="output", path=("profile", "email"),
                )
                lookups.append(perf_counter() - start)
                if [len(result.matches) for result in results] != [1, 1]:
                    raise RuntimeError("unexpected fixture lookup result")
        database_bytes = database.stat().st_size

    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "runtime": {
            "os": platform.system(), "release": platform.release(), "machine": platform.machine(),
            "logical_cpus": os.cpu_count(), "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
        },
        "workload": {
            "versions_per_service": versions, "snapshots": len(publications),
            "relations": sum(len(snapshot["relations"]) for _, snapshot in publications),
        },
        "import": timings(imports), "scoped_query": timings(lookups), "database_bytes": database_bytes,
        "process_peak_rss_kib": rss // 1024 if platform.system() == "Darwin" else rss,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--versions", type=int, default=50, help="versions per synthetic service")
    parser.add_argument("--queries", type=int, default=500, help="two-source queries")
    args = parser.parse_args()
    if args.versions < 1 or args.queries < 1:
        parser.error("versions and queries must be positive")
    print(json.dumps(benchmark(args.versions, args.queries), indent=2))


if __name__ == "__main__":
    main()
