import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from dogstack.corgi import (
    CorgiConsumer, CorgiError, CorgiProtocolError, CorgiUnavailable, task_idempotency_key,
)
from dogstack.index import OperationIdentity, QueryResult, QueryStatus, SnapshotIndex, SnapshotSelector
from dogstack.knowledge import Dataset, EvidencePin, KnowledgeMatrix, ReaderScope, TenantBinding
from dogstack.knowledge import evidence_is_readable, knowledge_access
from dogstack.skills import SkillCatalog, SkillPin, SkillRelease
from dogstack.snapshot import build_snapshot, read_json


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
PURPOSE = "evidence.replay"
SKILL = "dogstack.evidence"
OPERATION = OperationIdentity(
    "customer-directory", "http", "v1", "GET", "/customers/{customerId}"
)
FIELD = ("profile", "email")
NO_VERSION = QueryResult(QueryStatus.NO_VERSION)


def scope_for(product):
    return ReaderScope(product["tenant_id"], product["project_id"], product["workspace_id"], "qa-reader")


class Reply(io.BytesIO):
    def __init__(self, status, body):
        super().__init__(json.dumps(body).encode("utf-8"))
        self.status = status


class SyntheticCorgi:
    """In-process HTTP v1 double. All credentials and replies are synthetic."""

    def __init__(self, products, skills):
        self.products = {product["project_id"]: product for product in products}
        self.keys = {f"Bearer stub-{project}": project for project in self.products}
        self.skills = {project: tuple(skills) for project in self.products}
        self.requests = {}
        self.tasks = {}
        self.task_skills = {}
        self.calls = 0
        self.drop_next_acceptance = False
        self.offline = False

    def client(self, project):
        return CorgiConsumer(
            "https://gateway.example.test/synthetic/", project_id=project,
            project_key=f"stub-{project}", opener=self.open,
        )

    def open(self, request, *, timeout):
        def reject(status, code):
            body = Reply(status, {"error": {"code": code, "message": "synthetic"}})
            raise HTTPError(request.full_url, status, "rejected", {}, body)

        self.calls += 1
        if self.offline:
            raise ConnectionError("offline")
        project = self.keys.get(request.get_header("Authorization"))
        user = request.get_header("X-gateway-user-id")
        if not project or not user:
            reject(401, "unauthenticated")
        product = self.products[project]
        workspace = product["workspace_id"]
        url = urlsplit(request.full_url)
        method = request.get_method()
        path = url.path
        if (method, path) == ("GET", "/synthetic/v1/agents"):
            if parse_qs(url.query) != {"workspace_id": [workspace]}:
                reject(404, "not_found")
            return Reply(200, {"agents": [{"id": product["agent_id"], "name": product["name"]}]})

        if (method, path) == ("POST", "/synthetic/v1/tasks"):
            body = json.loads(request.data)
            if (
                request.get_header("Content-type") != "application/json" or url.query
                or set(body) != {"workspace_id", "agent_id", "input", "idempotency_key"}
            ):
                reject(400, "invalid_request")
            if body["workspace_id"] != workspace or body["agent_id"] != product["agent_id"]:
                reject(404, "not_found")
            key = (project, body["idempotency_key"])
            previous = self.requests.get(key)
            if previous is not None:
                previous_user, previous_body, task_id = previous
                if previous_user != user or previous_body != body:
                    reject(409, "idempotency_conflict")
                return Reply(202, {"task_id": task_id})

            task_id = f"task-{len(self.tasks) + 1}"
            self.tasks[task_id] = {
                "task_id": task_id, "project_id": project, "workspace_id": workspace,
                "user_id": user, "agent_id": product["agent_id"], "status": "queued",
            }
            self.requests[key] = (user, body, task_id)
            self.task_skills[task_id] = self.skills[project]
            if self.drop_next_acceptance:
                self.drop_next_acceptance = False
                raise TimeoutError("response lost after acceptance")
            return Reply(202, {"task_id": task_id})

        if method == "GET" and path.startswith("/synthetic/v1/tasks/"):
            task = self.tasks.get(path.rsplit("/", 1)[-1])
            if task and (task["project_id"], task["workspace_id"], task["user_id"]) == (
                project, workspace, user,
            ):
                return Reply(200, task)
        reject(404, "not_found")


class CorgiAcceptanceTests(unittest.TestCase):
    def setUp(self):
        fixture = read_json(FIXTURES / "corgi-tenants.json")
        self.products = fixture["products"]
        self.datasets = {data["dataset_id"]: Dataset(**data) for data in fixture["datasets"]}
        self.tenants = [TenantBinding(
            row["tenant_id"], row["project_id"], (row["workspace_id"],),
        ) for row in self.products]
        self.matrix = KnowledgeMatrix(self.tenants, self.datasets.values())
        self.releases = tuple(SkillRelease(**skill) for skill in fixture["skills"])
        self.catalog = SkillCatalog(self.releases)
        self.initial = fixture["initial_assignment"]
        self.changes = fixture["assignment_changes"]
        self.revoked = set()

        self.index = SnapshotIndex(":memory:")
        self.addCleanup(self.index.close)
        self.versions = {}
        for dataset_id, dataset in self.datasets.items():
            if dataset_id == "shared-contract":
                snapshot = read_json(FIXTURES / "orders.snapshot.json")
            else:
                snapshot = read_json(FIXTURES / "support.snapshot.json")
                snapshot.pop("content_digest")
                snapshot["repo"] = dataset.repo
                snapshot = build_snapshot(snapshot)
            self.versions[dataset_id] = self.index.import_snapshot(dataset.snapshot_refs[0], snapshot)

    def access(self, scope, purpose=PURPOSE):
        return knowledge_access(
            scope, purpose, current_matrix=lambda: self.matrix,
            authorize_reader=lambda actor, use, version: (actor, version.snapshot_ref) not in self.revoked,
        )

    def query(self, selectors, access):
        return self.index.query(selectors, access=access, operation=OPERATION, direction="output", path=FIELD)

    def test_a7_same_search_exact_follow_up_and_warm_references_obey_revocation(self):
        shared = self.versions["shared-contract"]
        private = [self.versions[product["dataset_id"]] for product in self.products]
        selectors = (
            SnapshotSelector(shared.service, commit=shared.commit),
            SnapshotSelector(private[0].service, commit=private[0].commit),
            *(SnapshotSelector(version.service, snapshot_ref=version.snapshot_ref) for version in private),
            SnapshotSelector(private[0].service, snapshot_ref="synthetic/missing"),
        )
        for number, product in enumerate(self.products):
            with self.subTest(product=product["name"]):
                scope = scope_for(product)
                access = self.access(scope)
                shared_read, private_read, *exact = self.query(selectors, access)
                self.assertEqual(shared_read.status, QueryStatus.COMPLETE)
                self.assertEqual(shared_read.snapshots, (shared,))
                self.assertEqual([m.relation["evidence"]["line"] for m in shared_read.matches], [19])
                self.assertEqual(private_read.status, QueryStatus.PARTIAL_COVERAGE)
                self.assertEqual(private_read.snapshots, (private[number],))
                self.assertEqual([m.relation["evidence"]["line"] for m in private_read.matches], [43])
                self.assertEqual(exact, [private_read if i == number else NO_VERSION for i in range(4)])

                cached = EvidencePin.from_version(private_read.snapshots[0])
                self.assertTrue(evidence_is_readable(self.index, (cached,), access=access))
                self.revoked.add((scope, cached.snapshot_ref))
                self.assertFalse(evidence_is_readable(self.index, (cached,), access=access))
                self.assertEqual(self.query(selectors[1:], access), (NO_VERSION,) * 5)

    def test_a7_missing_matrix_unapproved_ref_scope_and_purpose_deny_by_default(self):
        scope = scope_for(self.products[0])
        shared = self.versions["shared-contract"]
        self.index.import_snapshot("synthetic/not-approved", read_json(FIXTURES / "orders.snapshot.json"))
        ref = SnapshotSelector(shared.service, snapshot_ref=shared.snapshot_ref)
        unpublished = SnapshotSelector(shared.service, snapshot_ref="synthetic/not-approved")
        for unauthorized in (
            self.access(replace(scope, tenant_id="unknown")),
            self.access(replace(scope, project_id=self.products[1]["project_id"])),
            self.access(replace(scope, workspace_id="other")),
            self.access(replace(scope, user_id="")),
            self.access(scope, "another-purpose"),
        ):
            self.assertEqual(self.query((ref,), unauthorized), (NO_VERSION,))
        access = self.access(scope)
        self.assertEqual(self.query((unpublished,), access), (NO_VERSION,))
        self.assertEqual(self.query((ref,), access)[0].snapshots, (shared,))
        self.matrix = KnowledgeMatrix(self.tenants, ())
        self.assertEqual(self.query((ref,), access), (NO_VERSION,))
        self.matrix = None
        self.assertEqual(self.query((ref,), access), (NO_VERSION,))

    def test_a7_ambiguous_source_or_project_config_is_rejected(self):
        duplicate = replace(self.tenants[0], tenant_id="duplicate")
        with self.assertRaisesRegex(ValueError, "one-to-one"):
            KnowledgeMatrix([*self.tenants, duplicate], self.datasets.values())
        alias = replace(self.datasets["shared-contract"], dataset_id="duplicate")
        with self.assertRaisesRegex(ValueError, "unique dataset binding"):
            KnowledgeMatrix(self.tenants, [*self.datasets.values(), alias])

    def test_a8_charlotte_upgrade_and_restore_keep_other_assignments_and_access(self):
        active = {product["project_id"]: self.initial for product in self.products}
        evidence = EvidencePin.from_version(self.versions["shared-contract"])
        v1, v2 = self.releases
        self.assertEqual(self.changes[-1]["restored_from_revision"], self.initial["revision"])
        for change, expected in zip(self.changes, (v2, v1)):
            active[change["project_id"]] = change
            for product in self.products:
                with self.subTest(product=product["name"], revision=change["revision"]):
                    scope = scope_for(product)
                    assignment = active[scope.project_id]
                    release = self.catalog.assigned(SKILL, assignment["skills"])
                    self.assertEqual(release.pin, (expected if product["name"] == "Charlotte" else v1).pin)
                    self.assertEqual(assignment["revision"], change["revision"] if product["name"] == "Charlotte" else 1)
                    access = self.access(scope)
                    self.assertTrue(evidence_is_readable(self.index, (evidence,), access=access))
                    for other in self.products:
                        version = self.versions[other["dataset_id"]]
                        self.assertEqual(
                            evidence_is_readable(self.index, (EvidencePin.from_version(version),), access=access),
                            other == product,
                        )

        self.assertEqual(self.catalog.assigned(SKILL, [v2.skill_id], expected=v2.pin), v2)
        with self.assertRaisesRegex(ValueError, "persisted release pin"):
            self.catalog.assigned(SKILL, [v1.skill_id], expected=v2.pin)
        altered = SkillCatalog([replace(v2, instructions="changed in place")])
        with self.assertRaisesRegex(ValueError, "persisted release pin"):
            altered.assigned(SKILL, [v2.skill_id], expected=v2.pin)
        with self.assertRaisesRegex(ValueError, "exactly one"):
            self.catalog.assigned(SKILL, [v1.skill_id, "dogstack.evidence.v99"])
        self.assertFalse(evidence_is_readable(
            self.index, (replace(evidence, content_digest="sha256:wrong"),),
            access=self.access(scope_for(self.products[0])),
        ))

    def test_a9_each_product_recovers_the_same_task_and_checks_current_result_access(self):
        local = ROOT / "local"
        local.mkdir(exist_ok=True)
        for product in self.products:
            with self.subTest(product=product["name"]), tempfile.TemporaryDirectory(dir=local) as directory:
                self.replay_product(product, Path(directory) / "host.sqlite3")

    def replay_product(self, product, database):
        scope = scope_for(product)
        gateway = SyntheticCorgi(self.products, self.initial["skills"])
        client = gateway.client(scope.project_id)
        agent, = client.agents(scope)
        self.assertEqual(agent, (product["agent_id"], product["name"]))
        evidence = EvidencePin.from_version(self.versions[product["dataset_id"]])
        access = self.access(scope)
        release = self.catalog.assigned(SKILL, self.initial["skills"])

        def intent(revision, skill):
            key = task_idempotency_key(
                scope, source_id=product["source_id"], source_revision=revision, operation_id="generate-1",
            )
            body = {
                "source_id": product["source_id"], "source_revision": revision,
                "evidence": asdict(evidence), "skill": asdict(skill.pin),
            }
            return key, agent[0], json.dumps(body), json.dumps(asdict(scope))

        original = intent("r1", release)
        with closing(sqlite3.connect(database)) as host:
            host.execute("""CREATE TABLE intent (
                key TEXT PRIMARY KEY, agent TEXT, input TEXT, scope TEXT, task_id TEXT
            )""")
            host.execute("CREATE TABLE source (revision TEXT, result_ref TEXT)")
            host.execute("INSERT INTO source VALUES ('r1', NULL)")
            host.execute("INSERT INTO intent VALUES (?, ?, ?, ?, NULL)", original)
            host.commit()
            gateway.drop_next_acceptance = True
            with self.assertRaises(CorgiUnavailable):
                client.submit(scope, agent_id=original[1], input=json.loads(original[2]), idempotency_key=original[0])
        self.assertEqual(len(gateway.tasks), 1)
        accepted_id, = gateway.tasks
        gateway.skills[scope.project_id] = (self.releases[1].skill_id,)

        with closing(sqlite3.connect(database)) as host:
            key, agent_id, encoded, saved_scope, task_id = host.execute("SELECT * FROM intent").fetchone()
            self.assertIsNone(task_id)
            restored_scope = ReaderScope(**json.loads(saved_scope))
            client = gateway.client(restored_scope.project_id)
            body = json.loads(encoded)
            recovered = client.submit(restored_scope, agent_id=agent_id, input=body, idempotency_key=key)
            self.assertEqual(recovered, accepted_id)
            host.execute("UPDATE intent SET task_id = ? WHERE key = ?", (recovered, key))
            host.commit()
            self.assertEqual(host.execute("SELECT task_id FROM intent").fetchone(), (accepted_id,))
            self.assertEqual(len(gateway.tasks), 1)
            executed = self.catalog.assigned(SKILL, gateway.task_skills[recovered], expected=SkillPin(**body["skill"]))
            self.assertEqual(executed.pin, release.pin)
            self.assertEqual(client.task(scope, recovered).status, "queued")
            with self.assertRaises(CorgiError) as conflict:
                client.submit(scope, agent_id=agent_id, input={**body, "source_revision": "other"}, idempotency_key=key)
            self.assertEqual((conflict.exception.status, conflict.exception.code), (409, "idempotency_conflict"))

        for other_scope in [replace(scope, user_id="different-user"), *(
            scope_for(other) for other in self.products if other != product
        )]:
            with self.assertRaises(CorgiError) as denied:
                gateway.client(other_scope.project_id).task(other_scope, recovered)
            self.assertEqual((denied.exception.status, denied.exception.code), (404, "not_found"))

        def live_access():
            return evidence_is_readable(self.index, (evidence,), access=access)

        with closing(sqlite3.connect(database)) as host:
            latest_intent = intent("r2", self.releases[1])
            key, agent_id, encoded, _ = latest_intent
            self.assertNotEqual(key, original[0])
            host.execute("UPDATE source SET revision = 'r2'")
            host.execute("INSERT INTO intent VALUES (?, ?, ?, ?, NULL)", latest_intent)
            host.commit()
            latest = client.submit(scope, agent_id=agent_id, input=json.loads(encoded), idempotency_key=key)
            host.execute("UPDATE intent SET task_id = ? WHERE key = ?", (latest, key))

            def available_result(task_id):
                encoded, = host.execute("SELECT input FROM intent WHERE task_id = ?", (task_id,)).fetchone()
                source_revision = json.loads(encoded)["source_revision"]
                current_revision, = host.execute("SELECT revision FROM source").fetchone()
                return client.task(scope, task_id).usable_result_ref(
                    source_revision=source_revision, current_revision=current_revision, authorize=live_access,
                )

            current = f"{product['source_id']}-r2"
            gateway.tasks[latest].update(status="succeeded", result_ref=current)
            self.assertEqual(available_result(latest), current)
            host.execute("UPDATE source SET result_ref = ? WHERE revision = 'r2'", (current,))
            host.commit()

            gateway.tasks[recovered].update(status="succeeded", result_ref=f"{product['source_id']}-r1")
            self.assertIsNone(available_result(recovered))
            self.assertEqual(host.execute("SELECT revision, result_ref FROM source").fetchone(), ("r2", current))
            self.revoked.add((scope, evidence.snapshot_ref))
            self.assertIsNone(available_result(latest))
        del gateway.keys[f"Bearer stub-{scope.project_id}"]
        with self.assertRaises(CorgiError) as revoked:
            client.task(scope, latest)
        self.assertEqual((revoked.exception.status, revoked.exception.code), (401, "unauthenticated"))

        # The deterministic evidence path still runs while the AI gateway is offline.
        gateway.offline = True
        self.revoked.remove((scope, evidence.snapshot_ref))
        with self.assertRaises(CorgiUnavailable):
            client.task(scope, latest)
        calls = gateway.calls
        selector = SnapshotSelector(evidence.service, snapshot_ref=evidence.snapshot_ref)
        replay, = self.query((selector,), access)
        self.assertEqual(replay.status, QueryStatus.PARTIAL_COVERAGE)
        self.assertEqual([m.relation["evidence"]["line"] for m in replay.matches], [43])
        self.assertEqual(gateway.calls, calls)

    def test_task_response_scope_mismatch_is_rejected_before_exposing_a_result(self):
        scope = scope_for(self.products[0])
        client = CorgiConsumer(
            "https://gateway.example.test", project_id=scope.project_id, project_key="fake-key",
            opener=lambda *args, **kwargs: Reply(200, {
                "task_id": "task-1", "project_id": scope.project_id, "workspace_id": "other",
                "user_id": scope.user_id, "status": "succeeded", "result_ref": "synthetic-private",
            }),
        )
        with self.assertRaises(CorgiProtocolError):
            client.task(scope, "task-1")
