import json
import subprocess
import sys
from pathlib import Path

from dogstack.snapshot import read_json, validate_snapshot

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "spring"


def extract(config: Path) -> dict:
    result = subprocess.run(
        [
            sys.executable, "-m", "extractors.spring",
            "--root", str(FIXTURE), "--openapi", "openapi.json", "--config", str(config),
            "--service", "demo-widgets", "--repo", "https://example.invalid/demo-widgets",
            "--commit", "4" * 40,
        ],
        cwd=ROOT, capture_output=True, encoding="utf-8", check=True,
    )
    return json.loads(result.stdout)


def test_spring_fixture_matches_validated_snapshot():
    snapshot = extract(FIXTURE / "config.json")

    validate_snapshot(snapshot)
    assert snapshot == read_json(FIXTURE / "expected.snapshot.json")


def test_write_markers_and_post_override_are_configurable(tmp_path):
    config = read_json(FIXTURE / "config.json")
    config["write_annotations"].remove("RecordChange")
    config["overrides"].clear()
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")

    snapshot = extract(config_path)
    operations = {entity["id"]: entity for entity in snapshot["entities"] if entity["kind"] == "operation"}
    search = operations["demo-widgets:POST /demo/widgets/search"]
    assert search["effect"] == "write"
    assert search["audiences"] == ["policyholder", "staff"]
    assert search["keywords"] == []
    assert operations["demo-widgets:GET /demo/widgets/refresh"]["effect"] == "read"
