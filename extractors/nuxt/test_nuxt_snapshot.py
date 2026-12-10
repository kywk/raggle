import json
import subprocess
from pathlib import Path

from dogstack.snapshot import read_json, validate_snapshot

EXTRACTOR = Path(__file__).resolve().parent
FIXTURE = EXTRACTOR.parents[1] / "fixtures" / "nuxt"
COMMIT = "1111111111111111111111111111111111111111"


def extract(config_path, root=FIXTURE):
    result = subprocess.run(
        ["node", str(EXTRACTOR / "cli.mjs"), "--root", str(root), "--config", str(config_path),
         "--commit", COMMIT],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    snapshot = json.loads(result.stdout)
    validate_snapshot(snapshot)
    return snapshot


def test_nuxt_fixture_matches_expected_snapshot():
    snapshot = extract(FIXTURE / "config.json")

    assert snapshot == read_json(FIXTURE / "expected.snapshot.json")


def test_private_directories_can_be_included(tmp_path):
    config = read_json(FIXTURE / "config.json")
    config["exclude_dir_prefixes"] = []
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")

    snapshot = extract(config_path)
    draft = next(entity for entity in snapshot["entities"] if entity["title"] == "審核草稿")

    assert draft["url_template"] == "/_drafts/review"
    assert draft["audiences"] == []


def test_nuxt_traces_indirect_calls_and_records_wrapper_evidence():
    snapshot = extract(FIXTURE / "config.json", FIXTURE / "indirect")
    evidence = {item["id"]: item for item in snapshot["evidence"]}
    feature = {"kind": "feature", "id": "demo-nuxt-web:feature/indirect"}

    def locations(item):
        return [
            (evidence[key]["file"], evidence[key]["line"], evidence[key]["method"])
            for key in item["evidence_ids"]
        ]

    assert all(relation["kind"] == "uses" and relation["source"] == feature
               for relation in snapshot["relations"])
    assert len(snapshot["relations"]) == 4
    assert {item["target"]["id"]: locations(item) for item in snapshot["relations"]} == {
        "demo-claims-api:GET /demo/claims/badge": [("app/components/ClaimBadge.vue", 2, "call-scan:read")],
        "demo-claims-api:GET /demo/claims/detail": [("app/api/details.ts", 6, "call-scan:read")],
        "demo-claims-api:GET /demo/claims/list": [("app/api/claims/requests.ts", 1, "call-scan:read")],
        "demo-claims-api:PATCH /demo/claims/list": [("app/api/claims/requests.ts", 4, "call-scan:write")],
    }

    assert len(snapshot["coverage_gaps"]) == 2
    depth, dynamic = snapshot["coverage_gaps"]
    assert depth["scope"] == dynamic["scope"] == feature
    assert depth["kind"] == "import_depth_limit"
    assert "app/api/detail/result.ts" in depth["reason"]
    assert locations(depth)[0] == ("app/api/detail/deep.ts", 3, "import-scan")
    assert dynamic["kind"] == "dynamic_call"
    assert locations(dynamic) == [
        ("app/api/claims/requests.ts", 9, "call-scan:read"),
        ("app/pages/indirect.vue", 14, "call-chain"),
        ("app/composables/useClaims.ts", 4, "call-chain"),
        ("app/api/claims/index.ts", 1, "call-chain"),
    ]


def test_nuxt_configures_auto_import_directories_and_depth(tmp_path):
    config = read_json(FIXTURE / "config.json")
    config["auto_import_dirs"] = ["app/composables", "custom"]
    config["max_import_depth"] = 4
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")

    snapshot = extract(config_path, FIXTURE / "indirect")

    assert len(snapshot["relations"]) == 6
    assert {item["target"]["id"] for item in snapshot["relations"]} >= {
        "demo-claims-api:GET /demo/claims/counters",
        "demo-claims-api:POST /demo/claims/deep",
    }
    assert [gap["kind"] for gap in snapshot["coverage_gaps"]] == ["dynamic_call"]
