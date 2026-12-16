import json
import shutil
from pathlib import Path

import pytest

from dogstack import cli
from dogstack.snapshot import ContractError, read_json, validate_snapshot

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@pytest.mark.parametrize("stack", ["nuxt", "spring"])
def test_dr_a19_analyze(stack, tmp_path, capsys):
    shutil.copytree(FIXTURES / stack, tmp_path, dirs_exist_ok=True)
    expected = read_json(tmp_path / "expected.snapshot.json")
    first = expected["entities"][0]
    entry = {"id": first["id"], "kind": first["kind"], "status": "reviewed",
             "file": "config.json", "line": 1}
    entries = [dict(entry, field="audiences", value=["policyholder"])]
    if stack == "spring":
        entries.append(dict(entry, field="summary", value="合成說明"))
    (tmp_path / ".dogstack").mkdir()
    (tmp_path / ".dogstack/metadata.yaml").write_text(json.dumps({"entries": entries}))
    args = ["analyze", "--root", str(tmp_path), "--commit", expected["commit"],
            "--service", expected["service"], "--repo", expected["repo"]]
    assert cli.main(args) == 0
    result = capsys.readouterr()
    snapshot = json.loads(result.out)
    validate_snapshot(snapshot)
    assert json.loads(result.err)["coverage_gaps"] == snapshot["coverage_gaps"]
    assert snapshot["entities"][0]["audiences"] == first["audiences"] == ["staff"]
    if stack == "spring":
        assert snapshot["entities"][0]["summary"] == "合成說明"
    assert cli.main(args) == 0
    assert capsys.readouterr().out == result.out
    with pytest.raises(ContractError):
        validate_snapshot(dict(snapshot, schema_version=2))


def test_symbol_edges():
    snapshot = read_json(FIXTURES / "demo-claims-review.snapshot.json")
    symbol = next(e for e in snapshot["entities"] if e["kind"] == "symbol")
    ref = {"kind": "symbol", "id": symbol["id"]}
    edge = {"kind": "invokes", "source": ref, "target": ref, "evidence_ids": symbol["evidence_ids"]}
    snapshot["relations"].append(edge)
    validate_snapshot(snapshot)
    edge["kind"] = "imports"
    with pytest.raises(ContractError, match="module"):
        validate_snapshot(snapshot)
    symbol["symbol_kind"] = "module"
    validate_snapshot(snapshot)


def test_full_ai_requires_line_and_proposed_sources():
    snapshot = read_json(FIXTURES / "demo-claims-api.snapshot.json")
    snapshot["extractor"]["name"] = "ai-extracted"
    for evidence in snapshot["evidence"]:
        evidence["method"] = "ai-extracted"
    with pytest.raises(ContractError, match="ai_proposed"):
        validate_snapshot(snapshot)
    for entity in snapshot["entities"]:
        fields = {"title", "summary", "keywords", "effect", "required_roles", "audiences"}
        entity["field_sources"] = dict.fromkeys(fields & entity.keys(), "ai_proposed")
    validate_snapshot(snapshot)
    snapshot["evidence"][0].pop("line")
    snapshot["evidence"][0]["symbol"] = "test"
    with pytest.raises(ContractError, match="line evidence"):
        validate_snapshot(snapshot)
