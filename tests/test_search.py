import os
from dataclasses import replace
from pathlib import Path

import psycopg
import pytest

from raggle.access import ReaderIdentity, authorized_read
from raggle.embeddings import FakeProvider, configured_provider, embed_snapshot
from raggle.search import SearchResult, find, search
from raggle.snapshot import read_json
from raggle.store import import_snapshot, promote_snapshot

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


A8 = {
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


def test_chinese_top_one_for_two_character_terms_synonyms_and_trigrams(search_data):
    connection, refs = search_data
    cases = A8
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
    connection, refs = search_data
    original = read_json(FIXTURES / f"{API}.snapshot.json")
    with psycopg.connect(db_dsn) as admin:
        for provider in (FakeProvider(), FakeProvider("second", 16)):
            result = embed_snapshot(admin, API, original["commit"], provider, batch_size=2)
            assert result["computed"] == len(original["entities"])
            assert import_snapshot(admin, original) == refs[API]
            preview = original | {"commit": "e" * 40}
            import_snapshot(admin, preview)
            assert embed_snapshot(admin, API, preview["commit"], provider)["computed"] == 0
    for provider in (FakeProvider(), FakeProvider("second", 16)):
        result = search(connection, READER, text="任意文字", service=API, mode="semantic", provider=provider)
        assert result.hits[0].snapshot == refs[API]
        assert result.hits[0].sources == ("semantic",)


PARAPHRASES = {
    "我申請的錢現在到哪一步了": "claim-list",
    "所有送出的申請在哪裡看": "claim-list",
    "這筆的具體內容是什麼": "claim-detail",
    "想看單筆申請的完整資料": "claim-detail",
    "我還有話想附上": "claim-note",
    "怎麼加上一段說明": "claim-note",
    "信以後請寄到新居": "contact-address",
    "我換了住處要告訴你們": "contact-address",
}


class IntentProvider(FakeProvider):
    """A fixed semantic oracle for contract tests, independent of SQL ranking."""

    def embed(self, texts):
        titles = {"理賠進度": "claim-list", "理賠案件詳情": "claim-detail",
                  "新增案件備註": "claim-note", "變更通訊地址": "contact-address"}
        intents = [titles.get(t.splitlines()[0], PARAPHRASES.get(t, A8.get(t, t))) for t in texts]
        return super().embed(intents)


def test_batch_timeout_is_independent_of_query_timeout(monkeypatch):
    monkeypatch.setenv("RAGGLE_EMBED_BASE_URL", "http://localhost/v1")
    monkeypatch.delenv("RAGGLE_EMBED_BATCH_TIMEOUT", raising=False)
    assert configured_provider(batch=True).timeout == 10
    monkeypatch.setenv("RAGGLE_EMBED_BATCH_TIMEOUT", "240")
    assert configured_provider(batch=True).timeout == 240
    for invalid in ("0", "-1", "3601", "nan", ""):
        monkeypatch.setenv("RAGGLE_EMBED_BATCH_TIMEOUT", invalid)
        with pytest.raises(ValueError):
            configured_provider(batch=True)
        assert configured_provider().timeout == 10


def test_dr_a13_paraphrases_and_a8(db_dsn, search_data):
    connection, refs = search_data
    real = os.getenv("RAGGLE_EVAL_REAL") == "1"
    provider = configured_provider() if real else IntentProvider()
    assert provider is not None
    with psycopg.connect(db_dsn) as admin:
        embed_snapshot(admin, WEB, refs[WEB].commit, configured_provider(batch=True) if real else provider)

    def scores(cases, mode):
        top1 = top5 = 0
        for text, slug in cases.items():
            result = search(connection, READER, text=text, service=WEB, kind="feature",
                            mode=mode, limit=5, provider=provider)
            assert not result.degraded
            ids = [hit.id.split("/")[-1] for hit in result.hits]
            top1 += slug in ids[:1]
            top5 += slug in ids
        print(f"{provider.model} {mode} Top-1 {top1}/{len(cases)} Top-5 {top5}/{len(cases)}")
        return top1 / len(cases), top5 / len(cases)

    one, five = scores(PARAPHRASES, "hybrid")
    assert one >= .85 and five >= .95
    assert scores(A8, "hybrid")[0] >= scores(A8, "lexical")[0]
    for text in ("理賠進度", f"{WEB}:feature/claim-list"):
        hit = search(connection, READER, text=text, service=WEB, provider=provider).hits[0]
        assert hit.id.endswith("/claim-list")
        assert hit.sources == ("lexical", "semantic")


def test_dr_a14_fallback_and_vector_visibility(db_dsn, search_data):
    connection, refs = search_data

    class Offline(FakeProvider):
        def embed(self, texts):
            raise TimeoutError()

    args = dict(text="搬家", service=WEB)
    lexical = search(connection, READER, **args, mode="lexical")
    for provider in (FakeProvider(), Offline()):
        for mode in ("hybrid", "semantic"):
            result = search(connection, READER, **args, mode=mode, provider=provider)
            assert result == replace(lexical, degraded="lexical_only")
        with psycopg.connect(db_dsn) as admin:
            for service, ref in refs.items():
                embed_snapshot(admin, service, ref.commit, FakeProvider())
    result = search(connection, READER, text="審核", mode="semantic", provider=FakeProvider())
    assert {hit.snapshot.service for hit in result.hits} == {WEB, API}
    assert not result.degraded

    with authorized_read(connection, READER, "search"):
        assert connection.execute("SELECT count(*) FROM entity_embedding WHERE snapshot_id = %s",
                                  (refs[REVIEW].snapshot_id,)).fetchone() == (0,)


def test_dr_a16_find_visible_read_operations_by_response_path(search_data):
    connection, refs = search_data

    def operations(**filters):
        return find(connection, READER, kind="operation", filters=filters).hits

    hits = operations(effect="read", response_path="items[].claimId")
    assert [(h.snapshot, h.title) for h in hits] == [(refs[API], "查詢案件清單")]
    assert operations(method="POST", param_name="limit", param_in="query") == hits
    assert not operations(param_name="limit", param_in="body")
    assert not operations(effect="write", response_path="items[].claimId")
    assert not operations(response_path="caseState")
    assert not operations(response_path="$.items[*].claimId")
    assert find(connection, READER, kind="feature", filters={"kind": "navigate"},
                text="搬家", commit=refs[WEB].commit).hits[0].title == "變更通訊地址"
    for bad in ({"jsonpath": "$"}, {"audiences": "staff"}, {"method": {"$ne": "GET"}}, {"code": "x"}):
        with pytest.raises(ValueError):
            operations(**bad)
