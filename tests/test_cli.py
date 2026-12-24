import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import psycopg

from raggle.deployment import record_deployment
from raggle.snapshot import read_json
from raggle.store import import_snapshot, promote_snapshot

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
API = FIXTURES / "demo-claims-api.snapshot.json"
WEB = FIXTURES / "demo-policyholder-web.snapshot.json"
READER_ENV = {
    "RAGGLE_CONSUMER": "demo-portal",
    "RAGGLE_PURPOSE": "assist",
    "RAGGLE_USER_ID": "demo-reader",
    "RAGGLE_PROJECT": "demo-project",
    "RAGGLE_WORKSPACE": "demo-workspace",
    "RAGGLE_TASK_ID": "demo-task",
}


def run_cli(dsn, *args, reader=None, exit_code=0):
    env = {key: value for key, value in os.environ.items() if not key.startswith("RAGGLE_")}
    env.update(reader or {}, RAGGLE_DSN=dsn)
    result = subprocess.run(
        [sys.executable, "-m", "raggle", *args], env=env, capture_output=True,
        text=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == exit_code, result.stderr
    if exit_code:
        assert result.stdout == ""
        return json.loads(result.stderr)
    assert result.stderr == ""
    return json.loads(result.stdout)


def test_cli_publishes_and_queries_with_database_roles(db_dsn, role_dsn):
    api, web = read_json(API), read_json(WEB)
    service, commit = api["service"], api["commit"]
    started = datetime(2025, 1, 1, tzinfo=UTC)
    ended = started.replace(day=2)
    with psycopg.connect(db_dsn) as admin:
        admin.execute("INSERT INTO dataset VALUES ('demo-knowledge', 'demo-owner')")
        for snapshot in (api, web):
            admin.execute("INSERT INTO service VALUES (%s, 'demo-knowledge')", (snapshot["service"],))
        web_ref = import_snapshot(admin, web)
        promote_snapshot(admin, web_ref.service, web_ref.commit)
        record_deployment(
            admin, environment="demo-stage", service=service, artifact="demo-build",
            commit=commit, started_at=started, ended_at=ended, instance="demo-instance", release="demo-v1",
        )

    def register_ci(admin, role):
        admin.execute("UPDATE service SET ci_role = %s WHERE id = %s", (role, service))

    def register_reader(admin, role):
        admin.execute(
            """INSERT INTO consumer VALUES
                ('demo-portal', 'demo-project', 'demo-workspace', ARRAY['policyholder'], %s)""",
            (role,),
        )
        admin.execute("INSERT INTO dataset_reader VALUES ('demo-knowledge', 'demo-portal', 'assist')")

    with role_dsn("dogstack_ci", register_ci) as ci_dsn:
        assert run_cli(ci_dsn, "import", str(WEB), exit_code=1)["error"] == "permission_denied"
        imported = run_cli(ci_dsn, "import", str(API))
        assert imported["status"] == "complete"
        snapshot = imported["snapshot"]
        assert (snapshot["service"], snapshot["commit"]) == (service, commit)
        assert run_cli(ci_dsn, "import", str(API)) == imported
        embed = ("embed", "--fake", "--batch-size", "2", "--service")
        assert run_cli(ci_dsn, *embed, web_ref.service, "--commit", web_ref.commit)["status"] == "no_version"
        assert run_cli(ci_dsn, *embed, service, "--commit", commit)["computed"] == len(api["entities"])
        assert run_cli(ci_dsn, *embed, service, "--commit", commit)["computed"] == 0
        assert run_cli(ci_dsn, "promote", "--service", service, "--commit", commit) == imported
        assert run_cli(ci_dsn, "promote", "--service", web_ref.service, "--commit", web_ref.commit) == {
            "status": "no_version", "snapshot": None,
        }

    operation = api["entities"][0]
    operation_args = ("--service", service, "--kind", "operation", "--id", operation["id"])
    with role_dsn("dogstack_app", register_reader) as reader_dsn:
        found = run_cli(reader_dsn, "search", "理賠", "--kind", "operation", "--service", service,
                        "--limit", "1", reader=READER_ENV)
        assert found["status"] == "complete"
        assert [(hit["id"], hit["snapshot"]) for hit in found["hits"]] == [(operation["id"], snapshot)]
        filtered = run_cli(reader_dsn, "find", "--kind", "operation", "--filters",
                           json.dumps({"effect": "read", "response_path": "items[].claimId"}), reader=READER_ENV)
        assert [hit["id"] for hit in filtered["hits"]] == [operation["id"]]
        selected = run_cli(
            reader_dsn, "get", *operation_args, "--commit", commit,
            "--consumer", "demo-portal", "--purpose", "assist", "--user-id", "demo-reader",
            "--project", "demo-project", "--workspace", "demo-workspace",
        )
        assert selected["snapshot"] == snapshot
        assert selected["entities"][0]["evidence"][0]["id"] == "claim-search"
        denied = run_cli(reader_dsn, "get", *operation_args, "--purpose", "other", reader=READER_ENV)
        assert denied == {"status": "no_version", "snapshot": None, "entities": []}

        impact = run_cli(reader_dsn, "graph", *operation_args, "--direction", "incoming",
                         "--relation-kind", "uses", "--relation-kind", "call", "--max-depth", "2",
                         "--versions", json.dumps({service: commit, web_ref.service: [web_ref.commit]}),
                         reader=READER_ENV)
        assert impact["status"] == "complete"
        edge = impact["paths"][0]["relations"][0]
        assert (edge["kind"], edge["source"]["kind"], edge["evidence"][0]["line"]) == ("uses", "feature", 19)

        deployment = run_cli(
            reader_dsn, "resolve-deployment", "--environment", "demo-stage", "--service", service,
            "--at", "2025-01-01T08:00:00+08:00", "--instance", "demo-instance",
            "--artifact", "demo-build", reader=READER_ENV,
        )
        assert deployment == {
            "status": "complete", "reason": "one_active_version",
            "candidates": [{
                "commit": commit, "artifacts": ["demo-build"], "snapshot": snapshot,
                "started_at": started.isoformat(), "ended_at": ended.isoformat(), "instance": "demo-instance",
                "artifact": "demo-build", "release": "demo-v1",
                "snapshot_metadata": {
                    "service": service, "repo": api["repo"], "commit": commit, "snapshot_ref": commit,
                    "content_digest": snapshot["content_digest"], "extractor": api["extractor"],
                },
            }],
        }

    with psycopg.connect(db_dsn) as admin:
        audit = admin.execute(
            "SELECT purpose, user_id, task_id, snapshot_ids FROM access_audit WHERE action = 'get' ORDER BY id",
        ).fetchall()
    assert audit == [
        ("assist", "demo-reader", None, [snapshot["snapshot_id"]]),
        ("other", "demo-reader", "demo-task", []),
    ]


def test_installed_reader_release_and_revocation(db_dsn, role_dsn, tmp_path):
    """Run the installed entry point outside the checkout with an isolated reader."""
    api = read_json(API)
    service, commit = api["service"], api["commit"]
    with psycopg.connect(db_dsn) as admin:
        admin.execute("INSERT INTO dataset VALUES ('demo-data', 'demo-owner')")
        admin.execute("INSERT INTO service VALUES (%s, 'demo-data')", (service,))
        original = import_snapshot(admin, api)
        promote_snapshot(admin, service, commit)

    def reader(admin, role):
        admin.execute("INSERT INTO consumer VALUES ('demo-portal', 'demo-project', 'demo-workspace', "
                      "ARRAY['policyholder'], %s)", (role,))
        admin.execute("INSERT INTO dataset_reader VALUES ('demo-data', 'demo-portal', 'assist')")

    def writer(admin, role):
        admin.execute("UPDATE service SET ci_role = %s WHERE id = %s", (role, service))

    def cli(dsn, *args, settings=None, timeout=30):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("RAGGLE_", "DOGSTACK_")) and k != "PYTHONPATH"}
        env.update(PATH=str(Path(sys.executable).parent), RAGGLE_DSN=dsn)
        result = subprocess.run(["raggle", *args], env={**env, **(settings or {})}, cwd=tmp_path,
                                capture_output=True, text=True, timeout=timeout, check=True)
        return json.loads(result.stdout)

    search = ("search", "理賠", "--service", service, "--kind", "operation")
    with role_dsn("dogstack_app", reader) as dsn:
        if os.getenv("RAGGLE_EVAL_REAL") == "1":
            vector = {k: v for k, v in os.environ.items() if k.startswith("RAGGLE_EMBED_")}
            with role_dsn("dogstack_ci", writer) as ci:
                result = cli(ci, "embed", "--service", service, "--commit", commit,
                             settings=vector, timeout=300)
                assert result["computed"] > 0
            live = cli(dsn, *search, settings={**READER_ENV, **vector})
            assert live["degraded"] is None
            assert live["hits"][0]["sources"] == ["lexical", "semantic"]

        offline = cli(dsn, *search, settings=READER_ENV)
        assert offline["degraded"] == "lexical_only"
        first = offline["hits"][0]
        assert first["sources"] == ["lexical"]
        assert first["snapshot"]["content_digest"] == original.content_digest
        with psycopg.connect(db_dsn) as admin:
            updated = import_snapshot(admin, dict(api, commit="3" * 40))
            promote_snapshot(admin, service, updated.commit)
        latest = cli(dsn, *search, settings=READER_ENV)
        assert latest["hits"]
        assert all(hit["snapshot"]["commit"] == updated.commit and
                   hit["snapshot"]["content_digest"] == updated.content_digest for hit in latest["hits"])
        pinned = (*search, "--mode", "lexical", "--commit", commit)
        assert cli(dsn, *pinned, settings=READER_ENV)["hits"] == offline["hits"]
        for key in ("RAGGLE_CONSUMER", "RAGGLE_PROJECT", "RAGGLE_WORKSPACE", "RAGGLE_PURPOSE"):
            assert not cli(dsn, *pinned, settings={**READER_ENV, key: "other"})["hits"]
        with psycopg.connect(db_dsn) as admin:
            admin.execute("DELETE FROM dataset_reader WHERE dataset_id = 'demo-data'")
        assert not cli(dsn, *pinned, settings=READER_ENV)["hits"]
