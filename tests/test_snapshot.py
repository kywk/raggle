import json
from importlib.resources import files
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from dogstack.snapshot import ContractError, read_json, validate_snapshot

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def test_packaged_schema_is_valid():
    schema = files("dogstack").joinpath("snapshot-v3.schema.json")
    Draft202012Validator.check_schema(json.loads(schema.read_text(encoding="utf-8")))


@pytest.mark.parametrize("service", ["demo-policyholder-web", "demo-claims-api", "demo-claims-review"])
def test_synthetic_snapshot_is_valid(service):
    validate_snapshot(read_json(FIXTURES / f"{service}.snapshot.json"))


@pytest.mark.parametrize(
    "service, path, value, expected",
    [
        ("demo-policyholder-web", ("entities", 0, "audiences"), None, "required property"),
        ("demo-claims-api", ("entities", 0, "audiences"), None, "required property"),
        ("demo-claims-api", ("entities", 0, "effect"), None, "required property"),
        ("demo-claims-api", ("entities", 0, "kind"), "unknown", "not one of"),
        ("demo-policyholder-web", ("relations", 0, "kind"), "unknown", "not one of"),
        ("demo-policyholder-web", ("relations", 2, "target", "id"),
         "demo-policyholder-web:feature/missing", "unknown local feature ID"),
        ("demo-policyholder-web", ("relations", 0, "target", "id"),
         "demo-other-service:POST /demo/claims/search", "must identify service"),
        ("demo-claims-api", ("entities", 0, "evidence_ids", 0), "missing", "unknown local evidence ID"),
        ("demo-claims-api", ("entities", 1, "params", 0, "source"),
         "user_select:demo-claims-api:POST /demo/claims/search#items[].missing", "unknown response field"),
        ("demo-claims-api", ("entities", 0, "response_fields", 0, "llm_visible"), True, "False was expected"),
        ("demo-claims-api", ("entities", 0, "id"),
         "demo-claims-api:GET /demo/claims/search", "must match the service, method and route"),
    ],
)
def test_invalid_snapshot_locates_the_field(service, path, value, expected):
    snapshot = read_json(FIXTURES / f"{service}.snapshot.json")
    item = snapshot
    for key in path[:-1]:
        item = item[key]
    if value is None:
        del item[path[-1]]
    else:
        item[path[-1]] = value

    with pytest.raises(ContractError, match=expected) as error:
        validate_snapshot(snapshot)

    assert error.value.pointer == "/" + "/".join(map(str, path))


def test_explicit_empty_audiences_and_omitted_llm_visibility_are_valid():
    snapshot = read_json(FIXTURES / "demo-claims-api.snapshot.json")
    operation = snapshot["entities"][0]
    operation["audiences"] = []
    field = operation["response_fields"][0]
    del field["llm_visible"]

    validate_snapshot(snapshot)

    assert operation["audiences"] == []
    assert "llm_visible" not in field
