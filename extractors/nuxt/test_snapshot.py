import json
import subprocess
from pathlib import Path

from dogstack.snapshot import read_json, validate_snapshot

EXTRACTOR = Path(__file__).resolve().parent
FIXTURE = EXTRACTOR.parents[1] / "fixtures" / "nuxt"
COMMIT = "1111111111111111111111111111111111111111"


def extract(config_path):
    result = subprocess.run(
        ["node", str(EXTRACTOR / "cli.mjs"), "--root", str(FIXTURE), "--config", str(config_path),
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
