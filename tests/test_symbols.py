import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest

from raggle import cli, graph as graph_module
from raggle.access import ReaderIdentity
from raggle.analyze import analyze
from raggle.codegraph import _sources, codegraph
from raggle.deployment import record_deployment
from raggle.graph import graph, locate_error
from raggle.prune import prune_symbols
from raggle.read import get
from raggle.snapshot import read_json, validate_snapshot
from raggle.store import import_snapshot, promote_snapshot
from raggle.symbols import Link, ProviderUnavailable, Symbol, SymbolGraph

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
CHAIN = FIXTURES / "call-chain"
READER = ReaderIdentity("demo-agent", "analysis", "demo-user", "demo-project", "demo-workspace", "demo-task")
STOCK = "src/main/java/StockService.java"
CONTROLLER = "src/main/java/StockController.java"
needs_codegraph = pytest.mark.skipif(shutil.which("codegraph") is None, reason="requires the codegraph command")


def snapshot(name, revision, provider):
    return analyze(root=CHAIN / name, commit=revision * 40, service=f"demo-{name}",
                   repo=f"https://example.invalid/demo-{name}", symbols=provider)


def method(key, name, file, start, end, parent=None, owner="StockService"):
    return Symbol(key, "method", name, f"demo.stock.{owner}#{name}", "java", f"{name}()", file, start, end, parent)


def recorded(root, commit):
    """What a provider finds in the fixture, without needing one installed."""
    return SymbolGraph("recorded", "1", (
        Symbol("module", "module", "StockService.java", STOCK, "java", "", STOCK, 1, 25),
        Symbol("class", "class", "StockService", "demo.stock.StockService", "java", "", STOCK, 3, 24, "module"),
        method("load", "load", STOCK, 7, 9, "class"),
        method("unused", "unused", STOCK, 23, 23, "class"),
        method("helper", "helper", STOCK, 24, 24, "class"),
        method("inventory", "inventory", CONTROLLER, 7, 10, owner="StockController"),
    ), (
        Link("invokes", "inventory", "load", CONTROLLER, 9),
        Link("invokes", "load", "helper", STOCK, 8),
        Link("invokes", "load", "helper", STOCK, 9),
        Link("implements", "unused", "GET /stock", CONTROLLER, 7),
        Link("implements", "unused", "GET /unknown", CONTROLLER, 7),
    ))


def unavailable(root, commit):
    raise ProviderUnavailable("測試")


def publish(admin, data, promote=True):
    service = data["service"]
    admin.execute("INSERT INTO dataset VALUES (%s, 'demo-owner') ON CONFLICT DO NOTHING", (service,))
    admin.execute("INSERT INTO service (id, dataset_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (service, service))
    ref = import_snapshot(admin, data)
    if promote:
        promote_snapshot(admin, service, ref.commit)
    return ref


def reader(role_connection, *services):
    def register(admin, role):
        admin.execute("INSERT INTO consumer VALUES (%s, %s, %s, %s, %s)",
                      (READER.consumer, READER.project, READER.workspace, ["staff"], role))
        for service in services:
            admin.execute("INSERT INTO dataset_reader VALUES (%s, %s, %s)", (service, READER.consumer, READER.purpose))

    return role_connection("dogstack_app", register)


def test_provider_extends_the_extractor():
    before, after = snapshot("a", "a", None), snapshot("a", "a", recorded)
    symbols = {e["symbol"]: e for e in after["entities"] if e["kind"] == "symbol"}
    known = {e["id"] for e in before["entities"]}
    # The extractor's own symbols keep their identity.
    assert known <= {e["id"] for e in after["entities"]}
    assert symbols["demo.stock.StockService#load"]["id"] in known
    assert len(symbols) == len([e for e in after["entities"] if e["kind"] == "symbol"])

    # One relation per pair, with every call site as evidence. Known relations are not repeated.
    pairs = [(r["kind"], r["source"]["id"], r["target"]["id"]) for r in after["relations"]]
    assert [r for r in after["relations"] if r not in before["relations"]] == [{
        "kind": "invokes", "source": {"kind": "symbol", "id": symbols["demo.stock.StockService#load"]["id"]},
        "target": {"kind": "symbol", "id": symbols["demo.stock.StockService#helper"]["id"]},
        "evidence_ids": [f"recorded:{STOCK}:8", f"recorded:{STOCK}:9"],
    }]
    assert len(pairs) == len(set(pairs))

    # Only what an operation reaches is visible.
    assert symbols["demo.stock.StockService#helper"]["audiences"] == ["staff"]
    assert symbols["demo.stock.StockService"]["audiences"] == symbols[STOCK]["audiences"] == ["staff"]
    assert symbols["demo.stock.StockService#unused"]["audiences"] == []
    assert before["config_digest"] != after["config_digest"]
    assert snapshot("a", "a", recorded) == after


def test_shared_helpers_do_not_widen_audiences(tmp_path):
    shutil.copytree(CHAIN / "a", tmp_path, dirs_exist_ok=True)
    source = tmp_path / CONTROLLER
    source.write_text(source.read_text().replace("@RestController @Staff", "@RestController")
                      .replace('@GetMapping("/stock")', '@Staff @GetMapping("/stock")'))
    result = analyze(root=tmp_path, commit="a" * 40, service="demo-a",
                     repo="https://example.invalid/demo-a", symbols=recorded)
    audiences = {e.get("symbol", e["id"]): e["audiences"] for e in result["entities"] if e["kind"] in ("operation", "symbol")}
    assert audiences["demo-a:GET /stock"] == audiences["demo.stock.StockController#inventory"] == ["staff"]
    # The other operation has no declared audience and reaches the same helper.
    assert audiences["demo-a:POST /forecast"] == audiences["demo.stock.StockService#helper"] == []


def test_analyze_reports_a_missing_provider(capsys, monkeypatch):
    monkeypatch.setattr("raggle.codegraph.shutil.which", lambda name: None)
    arguments = ["analyze", "--root", str(CHAIN / "a"), "--commit", "a" * 40, "--service", "demo-a",
                 "--repo", "https://example.invalid/demo-a"]
    for extra, reason in (([], "找不到 codegraph"), (["--symbols", "none"], "未啟用")):
        assert cli.main(arguments + extra) == 0
        output = capsys.readouterr()
        gap = json.loads(output.out)["coverage_gaps"][-1]
        assert gap["kind"] == "symbols_unavailable" and "scope" not in gap
        assert gap["reason"].startswith("無符號層級：") and reason in gap["reason"]
        proof = next(item for item in json.loads(output.out)["evidence"] if item["id"] == gap["evidence_ids"][0])
        assert (CHAIN / "a" / proof["file"]).is_file()
        assert json.loads(output.err)["symbol_coverage"] is False


@pytest.mark.parametrize("script", ["exit 3", "exit 0", "mkdir -p .codegraph; echo broken > .codegraph/codegraph.db"])
def test_failing_codegraph_is_unavailable(tmp_path, monkeypatch, script):
    command = tmp_path / "codegraph"
    command.write_text(f"#!/bin/sh\n{script}\n")
    command.chmod(0o755)
    monkeypatch.setattr("raggle.codegraph.shutil.which", lambda name: str(command) if name == "codegraph" else None)
    with pytest.raises(ProviderUnavailable):
        codegraph(CHAIN / "a", "a" * 40)


def test_codegraph_reads_only_tracked_sources(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    shutil.copytree(CHAIN / "a", checkout)
    (checkout / ".env").write_text("SYNTHETIC=1\n")
    (checkout / "ignored.ts").write_text("export const a = 1\n")
    (checkout / ".gitignore").write_text("ignored.ts\n")
    (tmp_path / "outside.ts").write_text("export const b = 1\n")
    (checkout / "linked.ts").symlink_to(tmp_path / "outside.ts")
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    before = sorted(checkout.rglob("*"))
    listing = tmp_path / "listing"
    command = tmp_path / "codegraph"
    command.write_text(f"#!/bin/sh\nfind . -type f > '{listing}'\necho \"$PWD\" >> '{listing}'\nexit 3\n")
    command.chmod(0o755)
    which = shutil.which
    monkeypatch.setattr("raggle.codegraph.shutil.which", lambda name: str(command) if name == "codegraph" else which(name))
    with pytest.raises(ProviderUnavailable, match="3"):
        codegraph(checkout, "a" * 40)
    *files, copy = listing.read_text().splitlines()
    assert sorted(files) == [f"./{CONTROLLER}", f"./{STOCK}"]
    assert not Path(copy).exists()
    assert [p for p in sorted(checkout.rglob("*")) if ".git/" not in str(p)] == [p for p in before if ".git/" not in str(p)]


def test_checkout_inside_an_ignored_folder(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("/work/\n")
    shutil.copytree(CHAIN / "a", tmp_path / "work/a")
    assert {path.as_posix() for path in _sources(tmp_path / "work/a")} == {CONTROLLER, STOCK}


@needs_codegraph
def test_codegraph_on_nuxt():
    before = sorted((FIXTURES / "nuxt").rglob("*"))
    result = analyze(root=FIXTURES / "nuxt", commit="a" * 40)
    validate_snapshot(result)
    assert sorted((FIXTURES / "nuxt").rglob("*")) == before
    symbols = {e["id"]: e for e in result["entities"] if e["kind"] == "symbol"}
    assert {"app/pages/claims/note.vue#note", "app/pages/claims/note.vue#save()"} <= symbols.keys()
    assert symbols["app/pages/claims/note.vue#save()"]["audiences"] == ["policyholder"]
    edges = {(r["kind"], r["source"]["id"], r["target"]["id"]) for r in result["relations"]}
    assert ("imports", "indirect/app/api/details.ts", "indirect/app/api/detail/deep.ts") in edges
    # A handler name shared by two pages does not connect them.
    assert not any(source.startswith("indirect/") and target.startswith("app/pages/") for _, source, target in edges)


@needs_codegraph
def test_dr_a22_mixed_reverse_path(db_dsn, role_connection):
    with psycopg.connect(db_dsn) as admin:
        for name, revision in (("a", "a"), ("upstream", "2")):
            publish(admin, snapshot(name, revision, codegraph))
        missing = publish(admin, snapshot("a", "b", unavailable), promote=False)

    request = {"service": "demo-upstream", "kind": "operation", "entity_id": "demo-upstream:GET /parts/{id}",
               "relation_kinds": ("call", "implements", "invokes"), "direction": "both", "max_depth": 4}
    with reader(role_connection, "demo-a", "demo-upstream") as connection:
        result = graph(connection, READER, **request)
        chains = [[edge.kind for edge in path.relations] for path in result.paths]
        assert ["call", "implements", "invokes", "invokes"] in chains
        for path in result.paths:
            for edge in path.relations:
                assert edge.evidence and all(item["file"] and item["line"] for item in edge.evidence)
        assert not any(gap.kind == "symbols_unavailable" for gap in result.coverage_gaps)

        partial = graph(connection, READER, service="demo-a", kind="operation", entity_id="demo-a:GET /stock",
                        commit=missing.commit, relation_kinds=("call",), direction="incoming")
        assert partial.status == "no_dependency" and not partial.coverage_gaps
        partial = graph(connection, READER, service="demo-a", kind="operation", entity_id="demo-a:GET /stock",
                        commit=missing.commit, relation_kinds=("implements", "invokes"), direction="both", max_depth=8)
        assert partial.status == "partial_coverage"
        assert [gap.kind for gap in partial.coverage_gaps].count("symbols_unavailable") == 1
        assert {path.stop_reason for path in partial.paths} == {"symbols_unavailable"}


def test_dr_a23_prune(db_dsn, role_connection, capsys):
    review = read_json(FIXTURES / "demo-claims-review.snapshot.json")
    # Its call and field relations point at a service this test leaves out.
    review["relations"] = [r for r in review["relations"] if r["kind"] in ("implements", "raises")]
    with psycopg.connect(db_dsn) as admin:
        old, deployed, preview, latest = (
            publish(admin, snapshot("a", revision, recorded), promote=revision != "c") for revision in "abcd"
        )
        old_review = publish(admin, review)
        publish(admin, review | {"commit": "e" * 40})
        record_deployment(admin, environment="demo", service="demo-a", artifact="demo", commit=deployed.commit,
                          started_at=datetime(2026, 1, 1, tzinfo=UTC), ended_at=datetime(2026, 1, 2, tzinfo=UTC))
        kept = """SELECT 'entity', kind, id FROM entity WHERE snapshot_id = %(id)s AND kind <> 'symbol'
                  UNION ALL SELECT 'relation', kind, target_id FROM relation
                  WHERE snapshot_id = %(id)s AND kind NOT IN ('invokes', 'imports', 'implements') ORDER BY 1, 2, 3"""
        before = admin.execute(kept, {"id": old.snapshot_id}).fetchall()
        admin.commit()

        assert cli.main(["--dsn", db_dsn, "prune", "--dry-run", "--service", "demo-a"]) == 0
        planned = json.loads(capsys.readouterr().out)
        assert [item["snapshot"]["commit"] for item in planned["snapshots"]] == [old.commit]
        assert admin.execute("SELECT count(*) FROM coverage_gap WHERE kind = 'symbols_pruned'").fetchone() == (0,)
        admin.commit()
        assert cli.main(["--dsn", db_dsn, "prune", "--service", "demo-a"]) == 0
        assert json.loads(capsys.readouterr().out)["snapshots"] == planned["snapshots"]
        assert [item.snapshot for item in prune_symbols(admin)] == [old_review]
        assert prune_symbols(admin) == ()

        assert admin.execute(kept, {"id": old.snapshot_id}).fetchall() == before
        assert admin.execute(
            """SELECT count(*) FROM (
                   SELECT unnest(evidence_ids) AS id FROM entity WHERE snapshot_id = %(id)s
                   UNION SELECT unnest(evidence_ids) FROM relation WHERE snapshot_id = %(id)s
                   UNION SELECT unnest(evidence_ids) FROM coverage_gap WHERE snapshot_id = %(id)s
               ) AS used FULL JOIN (SELECT id FROM evidence WHERE snapshot_id = %(id)s) AS stored USING (id)
               WHERE used.id IS NULL OR stored.id IS NULL""", {"id": old.snapshot_id},
        ).fetchone() == (0,)
        load = admin.execute("SELECT id FROM entity WHERE snapshot_id = %s AND attributes->>'symbol' = %s",
                             (latest.snapshot_id, "demo.stock.StockService#load")).fetchone()[0]

    operation = {"service": "demo-a", "kind": "operation", "entity_id": "demo-a:GET /stock"}
    symbol = {"service": "demo-a", "kind": "symbol", "entity_id": load}
    layer = {"relation_kinds": ("implements", "invokes"), "direction": "both", "max_depth": 3}
    with reader(role_connection, "demo-a", "demo-claims-review") as connection:
        assert get(connection, READER, **operation, commit=old.commit).status == "complete"
        cleared = graph(connection, READER, **operation, **layer, commit=old.commit)
        assert cleared.status == "partial_coverage"
        assert [path.stop_reason for path in cleared.paths] == ["symbols_pruned"]
        assert cleared.coverage_gaps[0].reason.startswith("符號層級已清除")
        cleared = graph(connection, READER, **symbol, **layer, commit=old.commit)
        assert (cleared.status, cleared.paths[0].stop_reason) == ("partial_coverage", "symbols_pruned")
        error = {"service": "demo-claims-review", "code": "DEMO_CLAIM_NOT_FOUND"}
        cleared = locate_error(connection, READER, **error, commit=old_review.commit)
        assert (cleared.status, cleared.paths[0].stop_reason) == ("partial_coverage", "symbols_pruned")
        assert locate_error(connection, READER, **error).status == "complete"
        # Relations that never needed symbols stay complete.
        assert not graph(connection, READER, **operation, relation_kinds=("uses",), direction="incoming",
                         commit=old.commit).coverage_gaps
        for ref in (deployed, preview, latest):
            result = graph(connection, READER, **symbol, **layer, commit=ref.commit)
            assert result.status in ("complete", "partial_coverage")
            assert {edge.kind for path in result.paths for edge in path.relations} == {"implements", "invokes"}
            assert not any(gap.kind == "symbols_pruned" for gap in result.coverage_gaps)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            prune_symbols(connection)


def test_paths_are_bounded(db_dsn, role_connection, monkeypatch):
    monkeypatch.setattr(graph_module, "MAX_PATHS", 2)
    with psycopg.connect(db_dsn) as admin:
        publish(admin, snapshot("a", "a", recorded))
    with reader(role_connection, "demo-a") as connection:
        result = graph(connection, READER, service="demo-a", kind="operation", entity_id="demo-a:POST /forecast",
                       relation_kinds=("implements", "invokes"), direction="both", max_depth=8)
        assert result.status == "partial_coverage"
        assert [path.stop_reason for path in result.paths].count("path_limit") == 1
        assert len(result.paths) == 3
