from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
from psycopg.errors import InsufficientPrivilege

from dogstack.access import ReaderIdentity
from dogstack.deployment import end_deployment, record_deployment, resolve_deployment
from dogstack.read import EntitySelection, read_entity, select_catalog_source
from dogstack.snapshot import read_json
from dogstack.store import import_snapshot, promote_snapshot

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
POLICYHOLDER = ReaderIdentity(
    "demo-portal", "assist", "demo-user", "demo-project", "demo-workspace", "demo-task",
)
STAFF = ReaderIdentity(
    "demo-review", "assist", "demo-staff", "demo-staff-project", "demo-staff-workspace",
)


def _register_consumer(identity, audiences, datasets):
    def register(admin, role):
        with admin.transaction():
            admin.execute(
                """INSERT INTO consumer (id, project_id, workspace_id, audiences, db_role)
                   VALUES (%s, %s, %s, %s, %s)""",
                (identity.consumer, identity.project, identity.workspace, audiences, role),
            )
            for dataset in datasets:
                admin.execute(
                    "INSERT INTO dataset_reader VALUES (%s, %s, %s)",
                    (dataset, identity.consumer, identity.purpose),
                )
    return register


def _set_direct_context(connection, identity, audiences):
    connection.execute(
        """SELECT set_config('dogstack.consumer', %s, true), set_config('dogstack.purpose', %s, true),
                  set_config('dogstack.project', %s, true), set_config('dogstack.workspace', %s, true),
                  set_config('dogstack.user_id', %s, true), set_config('dogstack.audiences', %s, true)""",
        (identity.consumer, identity.purpose, identity.project, identity.workspace, identity.user_id, audiences),
    )


@pytest.fixture
def snapshots(db_dsn):
    api = read_json(FIXTURES / "demo-claims-api.snapshot.json")
    staff = read_json(FIXTURES / "demo-claims-review.snapshot.json")
    web = read_json(FIXTURES / "demo-policyholder-web.snapshot.json")
    with psycopg.connect(db_dsn) as admin:
        for dataset, snapshot in (("api", api), ("staff", staff), ("web", web)):
            admin.execute("INSERT INTO dataset VALUES (%s, 'demo-owner')", (dataset,))
            admin.execute("INSERT INTO service (id, dataset_id) VALUES (%s, %s)", (snapshot["service"], dataset))
    return api, staff, web


def test_audience_and_dataset_limits_apply_in_library_and_direct_sql(db_dsn, role_connection, snapshots):
    api, staff, web = snapshots
    hidden = staff["entities"][0]
    staff_service = staff["service"]
    with psycopg.connect(db_dsn) as admin:
        selected_ids = []
        for snapshot in snapshots:
            ref = import_snapshot(admin, snapshot)
            promote_snapshot(admin, ref.service, ref.commit)
            selected_ids.append(ref.snapshot_id)
        api["commit"] = "a" * 40
        preview = import_snapshot(admin, api)

    portal_config = _register_consumer(POLICYHOLDER, ["policyholder"], ["api", "staff"])
    review_config = _register_consumer(STAFF, ["staff"], ["staff"])
    with role_connection("dogstack_app", portal_config) as portal, role_connection("dogstack_app", review_config) as review:
        request = {"service": staff_service, "kind": "operation"}
        assert read_entity(portal, POLICYHOLDER, **request, entity_id=hidden["id"]) == EntitySelection("no_version")
        assert read_entity(portal, POLICYHOLDER, **request, entity_id="demo-absent") == EntitySelection("no_version")
        assert read_entity(review, STAFF, **request, entity_id=hidden["id"]).status == "complete"
        assert select_catalog_source(portal, POLICYHOLDER, service=staff_service).entities == ()
        assert select_catalog_source(
            portal, POLICYHOLDER, service=api["service"], commit=preview.commit,
        ) == EntitySelection("no_version")
        catalog = select_catalog_source(portal, POLICYHOLDER, service=api["service"])
        assert catalog.status == "complete"
        assert catalog.snapshot != preview
        assert catalog.entities and all(row["attributes"]["effect"] == "read" for row in catalog.entities)
        assert select_catalog_source(portal, POLICYHOLDER, service=web["service"]) == EntitySelection("no_version")

        with portal.transaction():
            assert portal.execute("SELECT count(*) FROM entity").fetchone() == (0,)
            _set_direct_context(portal, POLICYHOLDER, "policyholder,staff")
            portal.execute(
                "SELECT set_config('dogstack.graph_snapshots', %s::bigint[]::text, true)", (selected_ids,),
            )
            assert portal.execute("SELECT count(*) FROM entity WHERE id = %s", (hidden["id"],)).fetchone() == (0,)
            assert portal.execute("SELECT count(*) FROM relation WHERE source_id = %s", (hidden["id"],)).fetchone() == (0,)
            assert portal.execute("SELECT count(*) FROM evidence WHERE id = %s", (hidden["evidence_ids"][0],)).fetchone() == (0,)
            assert portal.execute("SELECT count(*) FROM snapshot WHERE service_id = %s", (web["service"],)).fetchone() == (0,)
            assert portal.execute(
                "SELECT count(*) FROM entity WHERE 'policyholder' = ANY(audiences)"
            ).fetchone()[0] > 0
            _set_direct_context(portal, STAFF, "staff")
            assert portal.execute("SELECT count(*) FROM entity").fetchone() == (0,)

        with review.transaction():
            _set_direct_context(review, STAFF, "staff")
            assert review.execute("SELECT count(*) FROM entity WHERE id = %s", (hidden["id"],)).fetchone() == (1,)
            assert review.execute("SELECT count(*) FROM snapshot WHERE service_id = %s", (api["service"],)).fetchone() == (0,)
            review.execute(
                "SELECT set_config('dogstack.graph_snapshots', %s::bigint[]::text, true)", (selected_ids,),
            )
            assert review.execute("SELECT kind FROM relation ORDER BY kind").fetchall() == [
                ("implements",), ("raises",),
            ]


def test_rechecks_cached_commit_binding_purpose_expiry_and_audits(db_dsn, role_connection, snapshots):
    api, _, _ = snapshots
    service = api["service"]
    started = datetime(2025, 1, 1, tzinfo=UTC)
    with psycopg.connect(db_dsn) as admin:
        ref = import_snapshot(admin, api)
        promote_snapshot(admin, service, ref.commit)
        record_deployment(
            admin, environment="demo-stage", service=service, artifact="demo", commit=ref.commit, started_at=started,
        )

    config = _register_consumer(POLICYHOLDER, ["policyholder"], ["api"])
    request = {"service": service, "kind": "operation", "entity_id": api["entities"][0]["id"]}
    deployment = {"environment": "demo-stage", "service": service, "at": started}
    denied = EntitySelection("no_version")
    with role_connection("dogstack_app", config) as reader:
        cached = read_entity(reader, POLICYHOLDER, **request)
        assert cached.snapshot == ref
        assert resolve_deployment(reader, POLICYHOLDER, **deployment).status == "complete"
        assert read_entity(reader, replace(POLICYHOLDER, purpose="audit"), **request) == denied
        assert read_entity(reader, replace(POLICYHOLDER, workspace="demo-other"), **request) == denied
        assert read_entity(reader, replace(POLICYHOLDER, user_id=""), **request) == denied
        assert read_entity(reader, replace(POLICYHOLDER, expires_at=started), **request) == denied
        with psycopg.connect(db_dsn) as admin:
            admin.execute("UPDATE consumer SET audiences = ARRAY['sales_agent'] WHERE id = %s", (POLICYHOLDER.consumer,))
        assert read_entity(reader, POLICYHOLDER, **request, commit=cached.snapshot.commit) == denied
        with psycopg.connect(db_dsn) as admin:
            admin.execute("UPDATE consumer SET audiences = ARRAY['policyholder'] WHERE id = %s", (POLICYHOLDER.consumer,))
            admin.execute("DELETE FROM dataset_reader WHERE consumer_id = %s", (POLICYHOLDER.consumer,))
        assert read_entity(reader, POLICYHOLDER, **request, commit=cached.snapshot.commit) == denied
        assert resolve_deployment(reader, POLICYHOLDER, **deployment) == resolve_deployment(
            reader, POLICYHOLDER, **(deployment | {"service": "demo-absent"}),
        )

    with psycopg.connect(db_dsn) as admin:
        audit = admin.execute(
            """SELECT action, consumer_id, purpose, user_id, task_id, snapshot_ids
               FROM access_audit ORDER BY id"""
        ).fetchall()
    assert audit[0] == ("get", "demo-portal", "assist", "demo-user", "demo-task", [ref.snapshot_id])
    assert audit[1] == ("resolve_deployment", "demo-portal", "assist", "demo-user", "demo-task", [ref.snapshot_id])
    assert len(audit) == 10
    assert all(row[-1] == [] for row in audit[2:])


def test_ci_own_writes_succeed_and_direct_sql_cannot_write_elsewhere(db_dsn, role_connection, snapshots):
    api, staff, _ = snapshots
    with psycopg.connect(db_dsn) as admin:
        staff_ref = import_snapshot(admin, staff)

    def register(admin, role):
        admin.execute("UPDATE service SET ci_role = %s WHERE id = %s", (role, api["service"]))

    with role_connection("dogstack_ci", register) as ci:
        own = import_snapshot(ci, api)
        assert import_snapshot(ci, api) == own
        assert promote_snapshot(ci, own.service, own.commit) == own
        assert promote_snapshot(ci, staff_ref.service, staff_ref.commit) is None
        with pytest.raises(InsufficientPrivilege):
            import_snapshot(ci, staff)
        with pytest.raises(InsufficientPrivilege):
            ci.execute("INSERT INTO snapshot_release (snapshot_id) VALUES (%s)", (staff_ref.snapshot_id,))
        with pytest.raises(InsufficientPrivilege):
            ci.execute(
                "INSERT INTO evidence (snapshot_id, id, location) VALUES (%s, 'demo-extra', '{}')",
                (staff_ref.snapshot_id,),
            )
        with pytest.raises(InsufficientPrivilege):
            ci.execute(
                "INSERT INTO evidence (snapshot_id, id, location) VALUES (%s, 'demo-extra', '{}')",
                (own.snapshot_id,),
            )

        started = datetime(2025, 1, 1, tzinfo=UTC)
        end = started.replace(day=2)
        own_deployment = record_deployment(
            ci, environment="demo-stage", service=own.service, artifact="demo", commit=own.commit, started_at=started,
            release="demo-v1",
        )
        assert end_deployment(ci, own_deployment, end)
        assert end_deployment(ci, own_deployment, end)
        with pytest.raises(InsufficientPrivilege):
            ci.execute(
                """INSERT INTO deployment (service_id, environment, artifact, commit_sha, started_at)
                   VALUES (%s, 'demo-stage', 'demo', %s, %s)""",
                (staff_ref.service, staff_ref.commit, started),
            )


def test_dr_a20_review_gate(db_dsn, role_connection, tmp_path, capsys):
    import json
    import shutil

    from dogstack import cli
    from dogstack.analyze import analyze
    from dogstack.catalog import export_catalog
    from dogstack.read import get

    shutil.copytree(FIXTURES / "spring", tmp_path, dirs_exist_ok=True)
    service = "demo-widgets"
    target = f"{service}:GET /demo/widgets/runtime"
    item = {"id": target, "kind": "operation", "status": "ai_proposed",
            "file": "openapi.json", "line": 60}
    entries = [dict(item, field=field, value=value) for field, value in (
        ("summary", "合成執行狀態"), ("audiences", ["policyholder"]),
        ("effect", "read"), ("required_roles", ["demo-reader"]),
    )]
    proposals = tmp_path / "proposals.json"
    proposals.write_text(json.dumps({"entries": entries}))
    repo = "https://example.invalid/demo-widgets"
    assert cli.main(["analyze", "--root", str(tmp_path), "--service", service, "--repo", repo,
                     "--commit", "a" * 40, "--enrich", str(proposals)]) == 0
    snapshot = json.loads(capsys.readouterr().out)
    overlay = tmp_path / ".dogstack/metadata.yaml"
    assert read_json(overlay)["entries"] == entries
    operation = next(e for e in snapshot["entities"] if e["id"] == target)
    assert operation["audiences"] == [] and operation["effect"] == "write"
    # Raw snapshots from a different producer must be normalized on import too.
    operation.update(audiences=["policyholder"], effect="read", required_roles=["demo-reader"])
    with psycopg.connect(db_dsn) as admin:
        admin.execute("INSERT INTO dataset VALUES ('widgets', 'demo-owner')")
        admin.execute("INSERT INTO service (id, dataset_id) VALUES (%s, 'widgets')", (service,))
        ref = import_snapshot(admin, snapshot)
        promote_snapshot(admin, service, ref.commit)
        assert admin.execute("""SELECT audiences, required_roles, attributes->>'effect' FROM entity
                                WHERE id = %s""", (target,)).fetchone() == ([], [], "write")
        # Simulate a writer bypassing application normalization.
        admin.execute("UPDATE entity SET audiences = ARRAY['policyholder'] WHERE id = %s", (target,))

    register = _register_consumer(POLICYHOLDER, ["policyholder"], ["widgets"])
    request = dict(service=service, kind="operation", entity_id=target)
    with role_connection("dogstack_app", register) as connection:
        assert get(connection, POLICYHOLDER, **request).status == "no_version"
        assert target not in {o["id"] for o in export_catalog(connection, POLICYHOLDER)["operations"]}
        with connection.transaction():
            _set_direct_context(connection, POLICYHOLDER, "policyholder")
            assert not connection.execute("SELECT id FROM entity WHERE id = %s", (target,)).fetchall()

        for entry in entries:
            if entry["field"] != "summary":
                entry["status"] = "reviewed"
        overlay.write_text(json.dumps({"entries": entries}))
        reviewed = analyze(root=tmp_path, service=service, repo=repo, commit="b" * 40)
        with psycopg.connect(db_dsn) as admin:
            ref = import_snapshot(admin, reviewed)
            promote_snapshot(admin, service, ref.commit)
        entity = get(connection, POLICYHOLDER, **request).entities[0]
        assert entity["field_sources"]["effect"] == "reviewed"
        assert entity["field_sources"]["summary"] == "ai_proposed"
        assert entity["summary"] == "合成執行狀態"
        assert target in {o["id"] for o in export_catalog(connection, POLICYHOLDER)["operations"]}
        with pytest.raises(ValueError, match="reviewed"):
            analyze(root=tmp_path, service=service, repo=repo, commit="b" * 40, proposals=read_json(proposals))
