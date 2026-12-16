from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest

from dogstack.access import ReaderIdentity
from dogstack.deployment import record_deployment, resolve_deployment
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


def test_dr_a1_replays_cross_service_paths_in_each_selected_version(db_dsn, knowledge):
    (api, staff, _), publish = knowledge
    search, detail, note, field = api["entities"]
    api["relations"].append({
        "kind": "call",
        "source": {"kind": "operation", "id": detail["id"]},
        "target": {"kind": "operation", "id": search["id"]},
        "evidence_ids": ["claim-detail"],
    })
    with publish(audiences=["policyholder", "staff"]) as connection:
        second_commit = "a" * 40
        instant = datetime(2026, 1, 1, tzinfo=UTC)
        with psycopg.connect(db_dsn) as admin:
            import_snapshot(admin, api | {"commit": second_commit})
            promote_snapshot(admin, api["service"], second_commit)
            latest = import_snapshot(admin, api | {
                "commit": "b" * 40, "entities": [search, note], "relations": [],
            })
            promote_snapshot(admin, latest.service, latest.commit)
            for commit in (api["commit"], second_commit):
                record_deployment(
                    admin, service=api["service"], environment="demo-stage", artifact=commit,
                    commit=commit, started_at=instant,
                )

        request = {"service": staff["service"], "kind": "operation", "entity_id": staff["entities"][0]["id"],
                   "relation_kinds": ("call",), "max_depth": 2}
        default = graph(connection, READER, **request)
        assert default.status == "no_dependency"
        versions = {staff["service"]: staff["commit"], api["service"]: [api["commit"], second_commit]}
        replay = graph(connection, READER, **request, versions=versions)
        assert replay.status == "complete"
        assert len(replay.paths) == 2
        assert {path.relations[0].target.snapshot.commit for path in replay.paths} == set(versions[api["service"]])
        for first, second in (path.relations for path in replay.paths):
            assert first.snapshot.commit == staff["commit"]
            assert first.evidence[0]["line"] == 21
            assert first.target == second.source
            assert second.snapshot == second.source.snapshot == second.target.snapshot
            assert second.evidence[0]["line"] == 27

        deployment = resolve_deployment(
            connection, READER, service=api["service"], environment="demo-stage", at=instant,
        )
        assert deployment.status == "ambiguous_version"
        detail_request = {"service": api["service"], "kind": "operation", "entity_id": detail["id"]}
        roots = graph(connection, READER, **detail_request, versions=deployment)
        assert {root.snapshot.commit for root in roots.roots} == set(versions[api["service"]])
        assert len(roots.paths) == 2
        field_replay = graph(
            connection, READER, **detail_request, versions=versions, field_path=field["path"],
            relation_kinds=("forward",),
        )
        assert [root.id for root in field_replay.roots] == [field["id"], field["id"]]
        assert {path.relations[0].source.snapshot.commit for path in field_replay.paths} == set(versions[api["service"]])
        assert graph(connection, READER, **request, versions={staff["service"]: staff["commit"]}) == default
        assert graph(connection, READER, **request) == default

        with psycopg.connect(db_dsn) as admin:
            admin.execute("DELETE FROM dataset_reader WHERE dataset_id = %s", (api["service"],))
        assert graph(connection, READER, **request, versions=versions) == GraphResult("no_version")
        assert graph(connection, READER, **request, versions=versions | {api["service"]: "c" * 40}) == GraphResult(
            "no_version",
        )


def test_dr_a9_selected_error_snapshot_rechecks_access(db_dsn, knowledge):
    (_, staff, _), publish = knowledge
    request = {"service": staff["service"], "kind": "error_code", "entity_id": staff["entities"][3]["id"],
               "direction": "incoming", "relation_kinds": ("raises",)}
    with publish(audiences=["staff"]) as connection:
        versions = {staff["service"]: staff["commit"]}
        result = graph(connection, READER, **request, versions=versions)
        assert result.paths[0].relations[0].evidence[0]["line"] == 23
        missing = graph(connection, READER, **request, versions={staff["service"]: "a" * 40})
        with psycopg.connect(db_dsn) as admin:
            admin.execute("DELETE FROM dataset_reader WHERE dataset_id = %s", (staff["service"],))
        assert graph(connection, READER, **request, versions=versions) == missing == GraphResult("no_version")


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


def test_dr_a18_supplies(knowledge, db_dsn):
    from dogstack.catalog import export_catalog
    from extractors.spring.supplies import supplies

    (api, _, _), publish = knowledge
    search, detail, _, status = api["entities"]
    other = dict(detail, id="demo-claims-api:GET /demo/other", route="/demo/other")
    field = dict(status, id="search-id", operation_id=search["id"], path="items[].claimId")
    api["entities"].extend([field, other])
    evidence = {e["id"]: e for e in api["evidence"]}
    evidence["claim-detail"]["symbol"] = "demo"
    api["relations"] = supplies([field, detail, other], [
        {"field": field["id"], "operation": detail["id"], "param": "claimId"},
    ], evidence, "config.json")
    api["evidence"] = list(evidence.values())
    with publish(audiences=["policyholder"]) as connection:
        result = graph(connection, READER, service=api["service"], kind="schema_field",
                       entity_id=field["id"], relation_kinds=("supplies",), direction="outgoing")
        assert {p.relations[0].evidence[0]["method"] for p in result.paths} == {"declared", "inferred"}
        ids = {o["id"] for o in export_catalog(connection, READER)["operations"]}
        assert detail["id"] in ids and other["id"] not in ids
        with psycopg.connect(db_dsn) as admin:
            admin.execute("""INSERT INTO supply_confirmation
                             SELECT %s, snapshot_id, ordinal FROM relation
                             WHERE kind = 'supplies' AND target_id = %s""", (READER.consumer, other["id"]))
        assert other["id"] in {o["id"] for o in export_catalog(connection, READER)["operations"]}


def test_ai_supply_cannot_bind_even_with_confirmation(knowledge, db_dsn):
    from dogstack.catalog import export_catalog

    (api, _, _), publish = knowledge
    search, detail, _, status = api["entities"]
    field = dict(status, id="search-id", operation_id=search["id"], path="items[].claimId")
    api["entities"].append(field)
    api["evidence"].append({"id": "proposal", "file": "demo.java", "line": 1, "method": "ai-extracted"})
    api["relations"].append({
        "kind": "supplies", "source": {"kind": "schema_field", "id": field["id"]},
        "target": {"kind": "operation", "id": detail["id"]}, "origin": "ai_proposed",
        "field_path": "claimId", "evidence_ids": ["proposal"],
    })
    with publish(audiences=["policyholder"]) as connection:
        with psycopg.connect(db_dsn) as admin:
            admin.execute("""INSERT INTO supply_confirmation
                             SELECT %s, snapshot_id, ordinal FROM relation WHERE kind = 'supplies'""",
                          (READER.consumer,))
        assert detail["id"] not in {o["id"] for o in export_catalog(connection, READER)["operations"]}
        result = graph(connection, READER, service=api["service"], kind="schema_field",
                       entity_id=field["id"], relation_kinds=("supplies",))
        assert all(not path.relations for path in result.paths)
