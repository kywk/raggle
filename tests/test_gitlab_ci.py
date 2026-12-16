"""Replay the GitLab script block against the synthetic Spring checkout."""

import json
import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import psycopg

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / "fixtures/spring"


def test_dr_a21_gitlab_preview_and_release(db_dsn, role_dsn):
    template = (ROOT / "ci/gitlab/dogstack.gitlab-ci.yml").read_text()
    script = dedent(template.split("  script:\n    - |\n", 1)[1])
    fixture = json.loads((SERVICE / "expected.snapshot.json").read_text())

    def register(admin, role):
        admin.execute("INSERT INTO dataset VALUES ('demo-ci', 'demo-owner')")
        admin.execute("INSERT INTO service VALUES (%s, 'demo-ci', %s)", (fixture["service"], role))

    def run(source, commit):
        env = {
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
            "DOGSTACK_DSN": ci_dsn,
            "DOGSTACK_SERVICE": fixture["service"],
            "CI_PROJECT_URL": fixture["repo"],
            "CI_PROJECT_DIR": str(SERVICE),
            "CI_PIPELINE_SOURCE": source,
            "CI_COMMIT_SHA": commit,
        }
        job = subprocess.run(["sh", "-c", script], env=env, cwd=SERVICE,
                             capture_output=True, text=True, timeout=60)
        assert job.returncode == 0, job.stderr
        results = [json.loads(line) for line in job.stdout.splitlines()]
        ref = results[0]["snapshot"]
        assert (ref["service"], ref["commit"]) == (fixture["service"], commit)
        with psycopg.connect(db_dsn) as admin:
            released, vectors = admin.execute(
                """SELECT EXISTS (SELECT FROM snapshot_release WHERE snapshot_id = %s),
                          (SELECT count(*) FROM entity_embedding WHERE snapshot_id = %s)""",
                (ref["snapshot_id"], ref["snapshot_id"]),
            ).fetchone()
        print(f"{source} {commit[:8]} released={released} vectors={vectors}")
        if source == "merge_request_event":
            assert len(results) == 1 and not released and vectors == 0
        else:
            imported, promoted, embedded = results
            assert released and promoted == imported
            assert embedded["model"] == "fake"
            assert vectors == len(fixture["entities"]) > 0
            assert embedded["computed"] + embedded["reused"] == vectors

    with role_dsn("dogstack_ci", register) as ci_dsn:
        run("merge_request_event", fixture["commit"])
        run("push", "5" * 40)  # merge commit
        run("push", fixture["commit"])  # fast-forward
