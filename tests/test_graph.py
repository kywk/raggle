from dataclasses import replace
from pathlib import Path

import psycopg
import pytest

from dogstack.access import ReaderIdentity
from dogstack.graph import GraphResult, graph, locate_error
from dogstack.read import EntitySelection, get
from dogstack.snapshot import read_json
from dogstack.store import import_snapshot, promote_snapshot

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
READER = ReaderIdentity("demo-agent", "analysis", "demo-user", "demo-project", "demo-workspace", "demo-task")


@pytest.fixture
def knowledge(db_dsn, role_connection):
    snapshots = tuple(read_json(FIXTURES / f"demo-{name}.snapshot.json") for name in (
        "claims-api", "claims-review", "policyholder-web",
    ))

    def publish(*, audiences, grant=None):
        with psycopg.connect(db_dsn) as admin:
            for snapshot in snapshots:
                service = snapshot["service"]
                admin.execute("INSERT INTO dataset VALUES (%s, 'demo-owner')", (service,))
                admin.execute("INSERT INTO service (id, dataset_id) VALUES (%s, %s)", (service, service))
                ref = import_snapshot(admin, snapshot)
                promote_snapshot(admin, ref.service, ref.commit)

        def register(admin, role):
            admin.execute(
                "INSERT INTO consumer VALUES (%s, %s, %s, %s, %s)",
                (READER.consumer, READER.project, READER.workspace, audiences, role),
            )
            services = grant if grant is not None else [snapshot["service"] for snapshot in snapshots]
            for service in services:
                admin.execute("INSERT INTO dataset_reader VALUES (%s, %s, %s)", (service, READER.consumer, READER.purpose))

        return role_connection("dogstack_app", register)

    return snapshots, publish


def test_dr_a1_find_features_and_operations_using_an_operation(db_dsn, knowledge):
    (api, staff, web), publish = knowledge
    caller, operation = api["entities"][0], api["entities"][1]
    api["relations"].append({
        "kind": "call",
        "source": {"kind": "operation", "id": caller["id"]},
        "target": {"kind": "operation", "id": operation["id"]},
        "evidence_ids": ["claim-search"],
    })
    web["relations"][0]["target"]["id"] = operation["id"]
    request = {"service": api["service"], "kind": "operation", "entity_id": operation["id"]}
    scopes = {"relation_kinds": ("uses", "call"), "direction": "incoming"}
    with publish(audiences=["policyholder"]) as connection:
        result = graph(connection, READER, **request, **scopes)
        assert result.status == "complete"
        assert {path.stop_reason for path in result.paths} == {"leaf"}
        edges = {path.relations[0].kind: path.relations[0] for path in result.paths}
        assert edges["uses"].source.kind == "feature"
        assert edges["uses"].evidence[0]["line"] == 19
        assert edges["call"].source.id == caller["id"]
        assert edges["call"].evidence[0]["file"] == "demo/ClaimsController.java"
        assert all(node.ref.snapshot.service != staff["service"] for node in result.nodes)
        selected = get(connection, READER, **request)
        assert selected.entities[0]["attributes"]["effect"] == "read"
        assert selected.entities[0]["evidence"][0]["line"] == 27
        assert get(connection, READER, service=staff["service"], kind="operation",
                   entity_id=staff["entities"][0]["id"]) == EntitySelection("no_version")

        with psycopg.connect(db_dsn) as admin:
            preview = import_snapshot(admin, api | {"commit": "a" * 40})
            assert admin.execute(
                "SELECT snapshot_ids FROM access_audit WHERE action = 'graph' ORDER BY id LIMIT 1",
            ).fetchone()[0] == sorted({edge.snapshot.snapshot_id for edge in edges.values()})

        preview_result = graph(connection, READER, **request, **scopes, commit=preview.commit)
        assert [path.relations[0].kind for path in preview_result.paths] == ["call"]

        with psycopg.connect(db_dsn) as admin:
            admin.execute("DELETE FROM dataset_reader WHERE dataset_id = %s", (web["service"],))
        rechecked = graph(connection, READER, **request, **scopes, commit=selected.snapshot.commit)
        assert [path.relations[0].kind for path in rechecked.paths] == ["call"]
        with psycopg.connect(db_dsn) as admin:
            admin.execute("DELETE FROM dataset_reader WHERE dataset_id = %s", (api["service"],))
        assert graph(connection, READER, **request, **scopes, commit=selected.snapshot.commit) == GraphResult("no_version")


def test_dr_a9_locate_exact_error_and_stack_symbol(knowledge):
    (_, staff, _), publish = knowledge
    code = staff["entities"][3]["code"]
    staff["entities"][3]["id"] = "demo-error-record"
    staff["relations"][1]["target"]["id"] = "demo-error-record"
    with publish(audiences=["staff"]) as connection:
        request = {"service": staff["service"], "code": code}
        result = locate_error(connection, READER, **request)
        assert result.status == "complete"
        assert len(result.paths) == 1
        raises, implements = result.paths[0].relations
        assert (raises.kind, implements.kind) == ("raises", "implements")
        assert raises.source == implements.source
        assert (raises.evidence[0]["file"], raises.evidence[0]["line"]) == ("demo/ReviewController.java", 23)
        assert implements.target.id == staff["entities"][0]["id"]
        symbol = next(node for node in result.nodes if node.ref.kind == "symbol")
        assert symbol.entity["attributes"]["symbol"] == "demo.ReviewController#getSummary"
        assert get(
            connection, READER, service=staff["service"], kind="symbol", symbol="demo.ReviewController#getSummary",
        ).entities[0]["id"] == symbol.ref.id
        missing = locate_error(connection, READER, **(request | {"code": "DEMO_UNKNOWN"}))
        assert missing == GraphResult("no_version")
        assert locate_error(connection, replace(READER, purpose="unknown"), **request) == missing


def test_dr_a10_field_paths_stop_on_cycles_and_report_coverage(knowledge):
    (api, staff, _), publish = knowledge
    operation, field = api["entities"][1], api["entities"][3]
    mirror = field | {"id": "demo-mirrored-status", "path": "mirroredStatus"}
    api["entities"].append(mirror)
    staff["relations"].append({
        "kind": "derive",
        "source": {"kind": "schema_field", "id": "review-case-state"},
        "target": {"kind": "schema_field", "id": mirror["id"], "service": api["service"]},
        "field_path": "caseState",
        "evidence_ids": ["review-call"],
    })
    api["relations"].append({
        "kind": "validate",
        "source": {"kind": "schema_field", "id": mirror["id"]},
        "target": {"kind": "schema_field", "id": field["id"]},
        "field_path": mirror["path"],
        "evidence_ids": ["claim-detail"],
    })
    staff["coverage_gaps"] += [
        {"kind": "dynamic_mapping", "reason": "示範欄位投影待補", "evidence_ids": ["review-call"],
         "scope": {"kind": "schema_field", "id": "review-case-state"}},
        {"kind": "dynamic_call", "reason": "操作層擷取缺口", "evidence_ids": ["review-handler"],
         "scope": {"kind": "operation", "id": staff["entities"][0]["id"]}},
    ]

    with publish(audiences=["policyholder", "staff"]) as connection:
        request = {"service": api["service"], "kind": "operation", "entity_id": operation["id"], "field_path": "status"}
        result = graph(connection, READER, **request, max_depth=6)
        assert result.status == "partial_coverage"
        assert len(result.paths) == 1
        path = result.paths[0]
        assert path.stop_reason == "cycle"
        assert [edge.kind for edge in path.relations] == ["forward", "derive", "validate"]
        assert path.relations[-1].target == path.start
        assert path.relations[0].evidence[0]["aliases"] == [{"alias": "caseState", "path": "status"}]
        assert {node.entity["attributes"]["type"] for node in result.nodes} == {"string"}
        assert [gap.scope.id for gap in result.coverage_gaps] == ["review-case-state"]
        assert result.coverage_gaps[0].evidence[0]["line"] == 21

        truncated = graph(connection, READER, **request, max_depth=0)
        assert truncated.status == "partial_coverage"
        assert truncated.paths[0].stop_reason == "depth_limit"
        assert truncated.paths[0].relations == ()
        assert truncated.coverage_gaps == ()
        empty = graph(connection, READER, **request, direction="incoming", relation_kinds=("read",), max_depth=6)
        assert empty.status == "no_dependency"
        assert empty.paths[0].stop_reason == "leaf"
        with pytest.raises(ValueError, match="max_depth"):
            graph(connection, READER, **request, max_depth=100)
