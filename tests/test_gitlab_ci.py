"""Replay the GitLab script block against the synthetic Spring checkout."""

import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from textwrap import dedent
from threading import Thread

import psycopg

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / "fixtures/spring"


def test_dr_a21_gitlab_preview_and_release(db_dsn, role_dsn):
    template = (ROOT / "ci/gitlab/raggle.gitlab-ci.yml").read_text()
    script = dedent(template.split("  script:\n    - |\n", 1)[1])
    fixture = json.loads((SERVICE / "expected.snapshot.json").read_text())

    def register(admin, role):
        admin.execute("INSERT INTO dataset VALUES ('demo-ci', 'demo-owner')")
        admin.execute("INSERT INTO service VALUES (%s, 'demo-ci', %s)", (fixture["service"], role))

    def run(source, commit, **settings):
        env = {
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
            "RAGGLE_DSN": ci_dsn,
            "RAGGLE_SERVICE": fixture["service"],
            "CI_PROJECT_URL": fixture["repo"],
            "CI_PROJECT_DIR": str(SERVICE),
            "CI_PIPELINE_SOURCE": source,
            "CI_COMMIT_SHA": commit,
            **settings,
        }
        job = subprocess.run(["sh", "-c", script], env=env, cwd=SERVICE,
                             capture_output=True, text=True, timeout=60)
        if source == "push" and not settings:
            assert job.returncode != 0 and "RAGGLE_EMBED_BASE_URL" in job.stderr
        else:
            assert job.returncode == 0, job.stderr
        results = [json.loads(line) for line in job.stdout.splitlines()]
        ref = results[0]["snapshot"]
        assert (ref["service"], ref["commit"]) == (fixture["service"], commit)
        with psycopg.connect(db_dsn) as admin:
            released, vectors, entities = admin.execute(
                """SELECT EXISTS (SELECT FROM snapshot_release WHERE snapshot_id = %s),
                          (SELECT count(*) FROM entity_embedding WHERE snapshot_id = %s),
                          (SELECT count(*) FROM entity WHERE snapshot_id = %s)""",
                (ref["snapshot_id"],) * 3,
            ).fetchone()
        print(f"{source} {commit[:8]} released={released} vectors={vectors}")
        if not settings:
            assert len(results) == 1 and not released and vectors == 0
        else:
            imported, promoted, embedded = results
            assert released and promoted == imported
            assert embedded["model"] == settings.get("RAGGLE_EMBED_MODEL", "fake")
            print(f"model={embedded['model']}")
            assert vectors == entities >= len(fixture["entities"]) > 0
            assert embedded["computed"] + embedded["reused"] == vectors

    class Embeddings(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path != "/v1/embeddings" or request["model"] != "demo-vector":
                self.send_error(400)
                return
            rows = [{"index": i, "embedding": [1, 0]} for i, _ in enumerate(request["input"])]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"data": rows}).encode())

    with role_dsn("dogstack_ci", register) as ci_dsn:
        run("merge_request_event", fixture["commit"])
        run("push", "5" * 40)  # missing settings must leave the import unreleased
        with HTTPServer(("127.0.0.1", 0), Embeddings) as server:
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                run("push", "5" * 40, RAGGLE_EMBED_MODEL="demo-vector",
                    RAGGLE_EMBED_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1",
                    RAGGLE_EMBED_DIMENSIONS="2")
            finally:
                server.shutdown()
                thread.join()
        run("push", fixture["commit"], RAGGLE_EMBED_FAKE="1")  # fast-forward
