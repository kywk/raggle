import json
from pathlib import Path

import psycopg

from dogstack.access import ReaderIdentity
from dogstack.analyze import analyze
from dogstack.graph import graph
from dogstack.store import import_snapshot, promote_snapshot

ROOT = Path(__file__).resolve().parents[1] / "fixtures/call-chain"
READER = ReaderIdentity("demo-agent", "analysis", "demo-user", "demo-project", "demo-workspace", "demo-task")


def snapshot(name, revision, config=None):
    return analyze(root=ROOT / name, commit=revision * 40, service=f"demo-{name}",
                   repo=f"https://example.invalid/demo-{name}", config=config)


def test_spring_call_depth(tmp_path):
    config = json.loads((ROOT / "a/config.json").read_text())
    config["max_call_depth"] = 1
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    result = snapshot("a", "a", path)
    assert not any(r["kind"] == "call" for r in result["relations"])
    assert {g["scope"]["id"] for g in result["coverage_gaps"] if g["kind"] == "call_depth"} == {
        "demo-a:GET /stock", "demo-a:POST /forecast",
    }


def test_dr_a17_reverse_call_chain(db_dsn, role_connection):
    refs = {}
    with psycopg.connect(db_dsn) as admin:
        # Import callers before their upstream targets.
        for name, revision in [("web", "1"), ("c", "c"), ("a", "a"), ("upstream", "2")]:
            data = snapshot(name, revision)
            service = data["service"]
            admin.execute("INSERT INTO dataset VALUES (%s, 'demo-owner')", (service,))
            admin.execute("INSERT INTO service (id, dataset_id) VALUES (%s, %s)", (service, service))
            refs[service] = import_snapshot(admin, data)
            promote_snapshot(admin, service, data["commit"])
            if name == "a":
                symbols = {e["id"]: e["symbol"] for e in data["entities"] if e["kind"] == "symbol"}
                assert {symbols[r["source"]["id"]] for r in data["relations"] if r["kind"] == "implements"} == {
                    "demo.stock.StockController#inventory", "demo.stock.StockController#forecast",
                }
                assert {symbols[r["target"]["id"]] for r in data["relations"] if r["kind"] == "invokes"} == {
                    "demo.stock.StockService#load", "demo.stock.StockService#lookup",
                    "demo.stock.StockService#notifyClients",
                }
                assert sum(r["kind"] == "call" for r in data["relations"]) == 2

    def register(admin, role):
        admin.execute("INSERT INTO consumer VALUES (%s, %s, %s, %s, %s)",
                      (READER.consumer, READER.project, READER.workspace, ["staff"], role))
        for service in refs:
            admin.execute("INSERT INTO dataset_reader VALUES (%s, %s, %s)", (service, READER.consumer, READER.purpose))

    with role_connection("dogstack_app", register) as connection:
        result = graph(connection, READER, service="demo-upstream", kind="operation",
                       entity_id="demo-upstream:GET /parts/{id}", direction="incoming",
                       relation_kinds=("call", "uses"), max_depth=3)

    assert result.status == "partial_coverage"
    paths = [p for p in result.paths if p.stop_reason == "leaf"]
    assert len(paths) == 2
    assert {tuple(e.source.id for e in p.relations) for p in paths} == {
        (op, "demo-c:GET /dashboard", "demo-web:feature/stock")
        for op in ("demo-a:GET /stock", "demo-a:POST /forecast")
    }
    for path in paths:
        assert path.start.snapshot == refs["demo-upstream"]
        assert [e.kind for e in path.relations] == ["call", "call", "uses"]
        previous = path.start
        for edge in path.relations:
            assert edge.target == previous
            assert edge.snapshot == edge.source.snapshot == refs[edge.source.id.split(":")[0]]
            assert edge.evidence and all(ev["file"] and ev["line"] > 0 for ev in edge.evidence)
            previous = edge.source
        assert [ev["line"] for ev in path.relations[0].evidence] == [
            9 if path.relations[0].source.id.endswith("/stock") else 14, 8, 12,
        ]

    stops = {p.stop_reason: p for p in result.paths if p.stop_reason != "leaf"}
    assert set(stops) == {"dynamic_url", "non_http", "unmapped_service"}
    assert {g.evidence[-1]["line"] for g in result.coverage_gaps} == {17, 18, 19, 20}
    for gap in result.coverage_gaps:
        assert gap.scope.id == "demo-a:POST /forecast"
        assert gap.scope == stops[gap.kind].relations[-1].source
        assert gap.evidence[-1]["file"] == "src/main/java/StockService.java"
        assert gap.snapshot == refs["demo-a"]
