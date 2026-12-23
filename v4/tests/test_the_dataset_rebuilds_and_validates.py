"""The public incident dataset has one source, rebuilds byte for byte, and cannot ship unsafe rows.

Standard library only: no cluster, no model provider, no Hugging Face token (#280).
"""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_DATASET = _REPO / "deploy" / "huggingface-dataset"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"ki_test_{name}", _DATASET / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release = _load("build_release")
validator = release.validator


@pytest.fixture(scope="module")
def good() -> list[dict]:
    return release.build_records()


@pytest.fixture
def records(good) -> list[dict]:
    return copy.deepcopy(good)


def _problems(records: list[dict]) -> str:
    return "\n".join(validator.validate(records))


def test_the_published_rows_are_the_ones_the_space_ships():
    published = (_DATASET / "data" / "incidents.jsonl").read_bytes()
    assert published == (_REPO / "deploy" / "huggingface-space" / "incidents.jsonl").read_bytes()
    assert hashlib.sha256(published).hexdigest() == (
        "4d3bd2bae3485269a47843d02fe1fba87184f48c03e48e591804171c21f7e985"
    )


def test_two_clean_builds_are_identical_and_match_what_is_committed(tmp_path):
    for out in (tmp_path / "a", tmp_path / "b"):
        assert release.main(["--out", str(out)]) == 0
    for name in release.artifacts():
        first = (tmp_path / "a" / name).read_bytes()
        assert first == (tmp_path / "b" / name).read_bytes() == (_DATASET / name).read_bytes()
    assert release.main(["--check"]) == 0


def test_check_fails_on_a_changed_artifact(tmp_path):
    assert release.main(["--out", str(tmp_path)]) == 0
    with (tmp_path / "data" / "incidents-v2.jsonl").open("a", encoding="utf-8") as handle:
        handle.write("{}\n")
    assert release.main(["--out", str(tmp_path), "--check"]) == 1


def test_the_release_records_are_valid(records):
    assert validator.validate(records) == []


def test_an_empty_dataset_is_not_valid():
    assert validator.validate([]) == ["no records"]


@pytest.mark.parametrize("field", ["id", "synthetic", "template_id", "split", "evidence", "proposed_fix"])
def test_a_missing_field_is_reported(records, field):
    del records[0][field]
    assert f"missing {field}" in _problems(records)


def test_a_duplicate_id_is_reported(records):
    records[1]["id"] = records[0]["id"]
    assert "duplicate id" in _problems(records)


@pytest.mark.parametrize(("field", "value"), [("fault_class", "cosmic_rays"), ("split", "holdout")])
def test_an_invalid_label_is_reported(records, field, value):
    records[0][field] = value
    assert "not an allowed value" in _problems(records)


@pytest.mark.parametrize("value", [False, 1, "true"])
def test_a_row_not_flagged_synthetic_is_reported(records, value):
    records[0]["synthetic"] = value
    assert "synthetic: must be True" in _problems(records)


@pytest.mark.parametrize("key", ["requires_approval", "mutating"])
def test_a_fix_that_does_not_demand_approval_is_reported(records, key):
    records[0]["proposed_fix"][key] = False
    assert f"{key}: must be True" in _problems(records)
    del records[0]["proposed_fix"][key]
    assert f"missing {key}" in _problems(records)


def test_one_template_in_two_splits_is_reported(records):
    records[1]["split"] = "test"
    assert "is in both demo and test" in _problems(records)


def test_a_renamed_copy_across_splits_is_reported(records):
    # Same story as row 0 under another template, name and numbers, placed in the test split.
    source, target = records[0], records[3]
    for key in ("question", "root_cause", "evidence"):
        text = json.dumps(source[key]).replace(source["workload"], target["workload"])
        target[key] = json.loads(text.replace("2h", "9h"))
    target["namespace"] = source["namespace"]
    for row in records[3:6]:
        row["split"] = "test"
    found = _problems(records)
    assert "normalized duplicate" in found
    assert "exact duplicate" not in found


def test_an_exact_copy_is_reported(records):
    for key in ("question", "root_cause", "evidence"):
        records[1][key] = copy.deepcopy(records[0][key])
    assert "exact duplicate" in _problems(records)


@pytest.mark.parametrize("query", [
    "kubectl delete pod web-0",
    "kubectl get pods -n web; kubectl delete ns web",
    "kubectl get pods -n web | sh",
    "kubectl get secret db -o yaml",
    "kubectl exec web-0 -- env",
])
def test_unsafe_evidence_is_reported(records, query):
    records[0]["evidence"][0] = {"tool": "kubectl", "query": query, "output": "x"}
    assert "unsafe evidence query" in _problems(records)


@pytest.mark.parametrize("leak", [
    "AKIA" + "A" * 16,
    "ghp_" + "a" * 36,
    "password=hunter2hunter2",
    "postgres://admin:pw123456@db.internal/app",
    "Authorization: Bearer " + "x" * 24,
    "-----BEGIN RSA PRIVATE KEY-----",
    "connect to 10.12.3.4",
    "mail ops@acme.io",
])
def test_secret_or_personal_content_is_reported(records, leak):
    records[0]["evidence"][0]["output"] += f"\n{leak}"
    assert "looks like a" in _problems(records)


def test_demo_templates_are_never_held_out(good):
    assert {r["split"] for r in good} == {"demo"}
    for template in release.load_templates().values():
        assert release.assign_split(template["template_id"], "demo") == "demo"


def test_research_splits_are_stable_and_reach_every_split():
    ids = [f"ki-tpl-new{i}" for i in range(200)]
    first = {i: release.assign_split(i, "research") for i in ids}
    assert first == {i: release.assign_split(i, "research") for i in reversed(ids)}
    assert set(first.values()) == {"train", "validation", "test"}


def test_the_manifest_hashes_what_is_on_disk():
    manifest = json.loads((_DATASET / "manifest.json").read_text(encoding="utf-8"))
    hashes = {**manifest["inputs_sha256"], **{k: v["sha256"] for k, v in manifest["files"].items()}}
    for name, digest in hashes.items():
        assert hashlib.sha256((_DATASET / name).read_bytes()).hexdigest() == digest, name
