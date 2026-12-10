import json
import os
import subprocess
import sys
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from secrets import token_urlsafe

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from dogstack.deployment import record_deployment
from dogstack.snapshot import read_json
from dogstack.store import import_snapshot, promote_snapshot

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
API = FIXTURES / "demo-claims-api.snapshot.json"
WEB = FIXTURES / "demo-policyholder-web.snapshot.json"
READER_ENV = {
    "DOGSTACK_CONSUMER": "demo-portal",
    "DOGSTACK_PURPOSE": "assist",
    "DOGSTACK_USER_ID": "demo-reader",
    "DOGSTACK_PROJECT": "demo-project",
    "DOGSTACK_WORKSPACE": "demo-workspace",
    "DOGSTACK_TASK_ID": "demo-task",
}


@pytest.fixture
def role_dsn(db_dsn, role_connection):
    @contextmanager
    def login(group, register):
        password = token_urlsafe()

        def enable_login(admin, role):
            register(admin, role)
            admin.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password),
            ))

        with role_connection(group, enable_login) as connection:
            role = connection.execute("SELECT session_user").fetchone()[0]
            yield make_conninfo(db_dsn, user=role, password=password)

    return login


def run_cli(dsn, *args, reader=None, exit_code=0):
    env = {key: value for key, value in os.environ.items() if not key.startswith("DOGSTACK_")}
    env.update(reader or {}, DOGSTACK_DSN=dsn)
    result = subprocess.run(
        [sys.executable, "-m", "dogstack", *args], env=env, capture_output=True,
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
    with psycopg.connect(db_dsn) as admin:
        admin.execute("INSERT INTO dataset VALUES ('demo-knowledge', 'demo-owner')")
        for snapshot in (api, web):
            admin.execute("INSERT INTO service VALUES (%s, 'demo-knowledge')", (snapshot["service"],))
        web_ref = import_snapshot(admin, web)
        promote_snapshot(admin, web_ref.service, web_ref.commit)
        record_deployment(
            admin, environment="demo-stage", service=service, artifact="demo-build",
            commit=commit, started_at=started, instance="demo-instance",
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
                         "--relation-kind", "uses", "--relation-kind", "call", "--max-depth", "2", reader=READER_ENV)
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
            "candidates": [{"commit": commit, "artifacts": ["demo-build"], "snapshot": snapshot}],
        }

    with psycopg.connect(db_dsn) as admin:
        audit = admin.execute(
            "SELECT purpose, user_id, task_id, snapshot_ids FROM access_audit WHERE action = 'get' ORDER BY id",
        ).fetchall()
    assert audit == [
        ("assist", "demo-reader", None, [snapshot["snapshot_id"]]),
        ("other", "demo-reader", "demo-task", []),
    ]
