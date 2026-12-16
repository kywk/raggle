import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import psycopg

from dogstack import cli
from dogstack.access import ReaderIdentity
from dogstack.catalog import export_catalog
from dogstack.snapshot import read_json
from dogstack.store import import_snapshot, promote_snapshot

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
READER = ReaderIdentity("demo-portal", "assist", "demo-user", "demo-project", "demo-workspace")


def test_catalog_dr_a7(db_dsn, role_connection, monkeypatch, capsys):
    api = read_json(FIXTURES / "demo-claims-api.snapshot.json")
    web = read_json(FIXTURES / "demo-policyholder-web.snapshot.json")
    staff = read_json(FIXTURES / "demo-claims-review.snapshot.json")
    search, detail, write, _ = api["entities"]
    search["response_fields"][0].pop("llm_visible")

    def extra_operation(name, **overrides):
        route = f"/demo/{name}"
        return {**search, "id": f'{api["service"]}:POST {route}', "route": route, **overrides}

    unmarked = extra_operation("unmarked", audiences=[])
    unbound = extra_operation("unbound", params=[{"name": "input", "in": "body"}])
    dependent = extra_operation("dependent", params=[
        {"name": "id", "in": "query", "source": f'user_select:{unbound["id"]}#items[].claimId'},
    ])
    api["entities"].extend([unmarked, unbound, dependent])
    web["cards"].extend([
        {"id": "write-card", "operation_id": write["id"], "template": {}},
        {"id": "unbound-card", "operation_id": unbound["id"], "template": {}},
        {"id": "staff-card", "operation_id": staff["entities"][0]["id"], "template": {}},
    ])
    unshared = {
        **web, "service": "demo-unshared", "entities": [
            {**web["entities"][0], "id": "demo-unshared:feature/list"},
        ], "relations": [], "coverage_gaps": [], "cards": [],
    }
    old = {**api, "commit": "a" * 40, "entities": [extra_operation("older-release")]}
    preview = {**api, "commit": "b" * 40, "entities": [extra_operation("unpublished")]}
    # Explicitly declare the field binding in the active release.
    from extractors.spring.supplies import supplies
    field = dict(api["entities"][-1], id="search-id", operation_id=search["id"], path="items[].claimId")
    api["entities"].append(field)
    evidence = {}
    api["relations"] = supplies([field, detail], [
        {"field": field["id"], "operation": detail["id"], "param": "claimId"},
    ], evidence, "config.json")
    api["evidence"].extend(evidence.values())
    with psycopg.connect(db_dsn) as admin:
        for snapshot in (api, web, staff, unshared):
            service = snapshot["service"]
            admin.execute("INSERT INTO dataset VALUES (%s, 'demo-owner')", (service,))
            admin.execute("INSERT INTO service (id, dataset_id) VALUES (%s, %s)", (service, service))
        refs = {}
        for snapshot in (old, api, web, staff, unshared):
            ref = import_snapshot(admin, snapshot)
            refs[ref.service] = ref
            promote_snapshot(admin, ref.service, ref.commit)
        import_snapshot(admin, preview)

    def register(admin, role):
        with admin.transaction():
            admin.execute(
                "INSERT INTO consumer (id, project_id, workspace_id, audiences, db_role) VALUES (%s, %s, %s, %s, %s)",
                (READER.consumer, READER.project, READER.workspace, ["policyholder"], role),
            )
            for snapshot in (api, web, staff):
                admin.execute("INSERT INTO dataset_reader VALUES (%s, %s, %s)",
                              (snapshot["service"], READER.consumer, READER.purpose))

    with role_connection("dogstack_app", register) as connection:
        bundle = export_catalog(connection, READER)
        assert bundle["digest"] == export_catalog(connection, READER)["digest"]
        assert bundle["bundle_version"] == 1
        assert bundle["consumer"] == READER.consumer
        assert bundle["audiences"] == ["policyholder"]
        assert datetime.fromisoformat(bundle["generated_at"]).utcoffset() == timedelta(0)
        payload = {key: value for key, value in bundle.items() if key not in {"generated_at", "digest"}}
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        assert bundle["digest"] == f"sha256:{hashlib.sha256(encoded).hexdigest()}"
        assert bundle["source_snapshots"] == [
            {"service": ref.service, "snapshot_ref": ref.commit, "content_digest": ref.content_digest}
            for ref in (refs[api["service"]], refs[web["service"]])
        ]
        assert [feature["id"] for feature in bundle["features"]] == sorted(
            feature["id"] for feature in web["entities"]
        )
        assert [feature["kind"] for feature in bundle["features"]] == ["navigate", "navigate", "transactional_entry"]
        assert bundle["cards"] == web["cards"][:1]
        assert [operation["id"] for operation in bundle["operations"]] == [detail["id"], search["id"]]
        detail_entry, search_entry = bundle["operations"]
        assert detail_entry["detail_feature_id"] == detail["detail_feature_id"]
        assert search_entry == {
            "id": search["id"], "service": api["service"], "method": "POST", "route": search["route"],
            "effect": "read", "summary": search["summary"], "keywords": search["keywords"],
            "params": [{"name": "accountContext", "in": "body", "source": "session"},
                       {"name": "limit", "in": "query", "source": "fixed:10"}],
            "response_fields": [{**search["response_fields"][0], "llm_visible": False}],
            "detail_feature_id": None,
        }
        assert export_catalog(connection, replace(READER, purpose="demo-unknown")) == {"status": "no_version"}

        with psycopg.connect(db_dsn) as admin:
            admin.execute("DELETE FROM dataset_reader WHERE dataset_id = %s", (web["service"],))
        restricted = export_catalog(connection, READER)
        assert restricted["features"] == restricted["cards"] == []
        assert restricted["operations"][0]["detail_feature_id"] is None
        assert restricted["source_snapshots"] == bundle["source_snapshots"][:1]

        monkeypatch.setenv("DOGSTACK_DSN", db_dsn)
        monkeypatch.setattr(cli, "connect", lambda _: connection)
        assert cli.main([
            "export-catalog", "--consumer", READER.consumer, "--purpose", READER.purpose,
            "--user-id", READER.user_id, "--project", READER.project, "--workspace", READER.workspace,
        ]) == 0
        assert json.loads(capsys.readouterr().out)["digest"] == restricted["digest"]

    with psycopg.connect(db_dsn) as admin:
        audit = admin.execute(
            "SELECT action, snapshot_ids FROM access_audit ORDER BY id"
        ).fetchall()
    all_ids = sorted([refs[api["service"]].snapshot_id, refs[web["service"]].snapshot_id])
    api_ids = [refs[api["service"]].snapshot_id]
    assert audit == [("export_catalog", ids) for ids in (all_ids, all_ids, [], api_ids, api_ids)]
