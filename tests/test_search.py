from dataclasses import replace
from pathlib import Path

import psycopg
import pytest

from dogstack.access import ReaderIdentity
from dogstack.search import SearchResult, search
from dogstack.snapshot import read_json
from dogstack.store import import_snapshot, promote_snapshot

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
WEB = "demo-policyholder-web"
API = "demo-claims-api"
REVIEW = "demo-claims-review"
READER = ReaderIdentity("demo-portal", "assist", "demo-user", "demo-project", "demo-workspace", "demo-task")


@pytest.fixture
def search_data(db_dsn, role_connection):
    with psycopg.connect(db_dsn) as admin:
        refs = {}
        for service in (WEB, API, REVIEW):
            snapshot = read_json(FIXTURES / f"{service}.snapshot.json")
            if service == WEB:
                snapshot["evidence"].append({
                    "id": "contact-address-view", "file": "pages/demo/contact/address.vue", "line": 4,
                    "method": "page-metadata",
                })
                snapshot["entities"].append({
                    "kind": "feature", "id": f"{WEB}:feature/contact-address", "title": "變更通訊地址",
                    "summary": "更新收件資訊以接收通知。", "keywords": ["地址", "改地址", "搬家"],
                    "audiences": ["policyholder"], "evidence_ids": ["contact-address-view"],
                    "url_template": "/demo/contact/address", "feature_kind": "navigate", "params": [],
                })
            admin.execute("INSERT INTO dataset VALUES (%s, 'demo-owner')", (service,))
            admin.execute("INSERT INTO service (id, dataset_id) VALUES (%s, %s)", (service, service))
            refs[service] = import_snapshot(admin, snapshot)
            promote_snapshot(admin, service, refs[service].commit)

    def register(admin, role):
        admin.execute(
            """INSERT INTO consumer (id, project_id, workspace_id, audiences, db_role)
               VALUES (%s, %s, %s, ARRAY['policyholder'], %s)""",
            (READER.consumer, READER.project, READER.workspace, role),
        )
        for dataset in refs:
            admin.execute("INSERT INTO dataset_reader VALUES (%s, %s, %s)", (dataset, READER.consumer, READER.purpose))

    with role_connection("dogstack_app", register) as connection:
        yield connection, refs


def test_chinese_top_one_for_two_character_terms_synonyms_and_trigrams(search_data):
    connection, refs = search_data
    cases = {
        "理賠": "claim-list",
        "案件": "claim-list",
        "補件": "claim-note",
        "理賠詳情": "claim-detail",
        " 進度 ": "claim-detail",
        "理賠進度": "claim-list",
        "查看已送件案件": "claim-list",
        "理賠案件詳": "claim-detail",
        "新增案件備": "claim-note",
        "更新收件資": "contact-address",
        "地址": "contact-address",
        "改地址": "contact-address",
        "搬家": "contact-address",
    }
    top_one = {}
    for query in cases:
        result = search(connection, READER, text=query, kind="feature", service=WEB, limit=1)
        if result.hits:
            assert result.hits[0].snapshot == refs[WEB]
            top_one[query] = result.hits[0].id.removeprefix(f"{WEB}:feature/")

    correct = sum(top_one.get(query) == slug for query, slug in cases.items())
    print(f"DR-A8 Top-1: {correct}/{len(cases)} ({correct / len(cases):.1%})")
    assert correct / len(cases) >= 0.9, top_one
    assert top_one["補件"] == "claim-note"
    assert top_one["搬家"] == "contact-address"


def test_search_filters_kind_service_and_release_before_ranking(db_dsn, search_data):
    connection, refs = search_data
    preview = read_json(FIXTURES / f"{WEB}.snapshot.json")
    preview["commit"] = "f" * 40
    preview["entities"][0]["keywords"] = ["藍鯨索引"]
    with psycopg.connect(db_dsn) as admin:
        preview_ref = import_snapshot(admin, preview)
        assert admin.execute("SELECT count(*) FROM entity_embedding").fetchone() == (0,)

    mixed = search(connection, READER, text="理賠")
    assert {hit.snapshot for hit in mixed.hits} == {refs[API], refs[WEB]}
    operations = search(connection, READER, text="理賠", kind="operation")
    assert [(hit.kind, hit.snapshot) for hit in operations.hits] == [("operation", refs[API])]
    assert search(connection, READER, text="理賠", kind="operation", service=WEB) == SearchResult("no_version")
    assert not search(connection, READER, text="藍鯨索引", service=WEB).hits
    explicit = search(connection, READER, text="藍鯨索引", service=WEB, commit=preview_ref.commit)
    assert [hit.snapshot for hit in explicit.hits] == [preview_ref]

    with psycopg.connect(db_dsn) as admin:
        promote_snapshot(admin, WEB, preview_ref.commit)
    assert search(connection, READER, text="藍鯨索引", service=WEB) == explicit
    assert search(connection, READER, text="搬家", service=WEB) == SearchResult("no_version")
    historical = search(connection, READER, text="搬家", service=WEB, commit=refs[WEB].commit)
    assert [hit.snapshot for hit in historical.hits] == [refs[WEB]]


def test_search_rechecks_access_and_audits_only_returned_snapshots(db_dsn, search_data):
    connection, refs = search_data
    request = {"text": "理賠", "service": WEB, "commit": refs[WEB].commit}
    denied = SearchResult("no_version")
    assert search(connection, READER, **request).status == "complete"
    assert search(connection, READER, text="審核摘要", service=REVIEW) == denied
    assert search(connection, READER, text="審核摘要", service="demo-missing") == denied
    assert search(connection, replace(READER, purpose="audit"), **request) == denied
    assert search(connection, replace(READER, workspace="demo-other"), **request) == denied

    with psycopg.connect(db_dsn) as admin:
        admin.execute("DELETE FROM dataset_reader WHERE dataset_id = %s", (WEB,))
    assert search(connection, READER, **request) == denied

    with psycopg.connect(db_dsn) as admin:
        audit = admin.execute("SELECT action, task_id, snapshot_ids FROM access_audit ORDER BY id").fetchall()
    assert audit == [("search", READER.task_id, ids) for ids in ([refs[WEB].snapshot_id], [], [], [], [], [])]


def test_dr_a15_reuse_and_switch_models_without_changing_snapshots(db_dsn, search_data):
    from dogstack.embeddings import FakeProvider, embed_snapshot

    _, refs = search_data
    original = read_json(FIXTURES / f"{API}.snapshot.json")
    with psycopg.connect(db_dsn) as admin:
        for provider in (FakeProvider(), FakeProvider("second", 16)):
            result = embed_snapshot(admin, API, original["commit"], provider, batch_size=2)
            assert result["computed"] == len(original["entities"])
            assert import_snapshot(admin, original) == refs[API]
            preview = original | {"commit": "e" * 40}
            import_snapshot(admin, preview)
            assert embed_snapshot(admin, API, preview["commit"], provider)["computed"] == 0
