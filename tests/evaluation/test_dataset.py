import hashlib
import json
from pathlib import Path

import pytest

from enterprise_ai_data.evaluation.dataset import (
    EvaluationCase,
    EvaluationDataset,
    EvaluationDatasetError,
)

DATASET_MANIFEST = Path(__file__).parents[2] / "datasets" / "evaluation" / "v1" / "manifest.json"


def write_dataset(tmp_path, cases, *, case_count=None, cases_file="cases.jsonl"):
    cases_path = tmp_path / cases_file
    cases_path.write_text(
        "".join(json.dumps(case) + "\n" for case in cases),
        encoding="utf-8",
    )
    manifest = {
        "dataset_id": "test-dataset",
        "version": "1.0.0",
        "schema_version": "1.0",
        "case_count": len(cases) if case_count is None else case_count,
        "cases_file": cases_file,
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_path


def retrieval_case(case_id="retrieval-1"):
    return {
        "case_id": case_id,
        "task_type": "retrieval",
        "query": "Find the access policy",
        "expected_relevant_chunk_ids": ["chunk-1"],
    }


def test_loads_versioned_repository_dataset():
    dataset = EvaluationDataset.load(DATASET_MANIFEST)

    assert dataset.dataset_id == "enterprise-ai-data-core"
    assert dataset.version == "1.0.0"
    assert dataset.schema_version == "1.0"
    assert len(dataset.cases) == 6
    assert len(dataset.content_sha256) == 64
    assert {case.task_type for case in dataset.cases} == {
        "retrieval",
        "citation",
        "abstention",
        "agent",
        "security",
    }


def test_dataset_digest_matches_exact_jsonl_bytes(tmp_path):
    manifest = write_dataset(tmp_path, [retrieval_case()])
    dataset = EvaluationDataset.load(manifest)
    raw = (tmp_path / "cases.jsonl").read_bytes()

    assert dataset.content_sha256 == hashlib.sha256(raw).hexdigest()


def test_duplicate_case_ids_are_rejected(tmp_path):
    manifest = write_dataset(
        tmp_path,
        [retrieval_case("duplicate"), retrieval_case("duplicate")],
    )

    with pytest.raises(EvaluationDatasetError, match="IDs must be unique"):
        EvaluationDataset.load(manifest)


def test_manifest_case_count_must_match_file(tmp_path):
    manifest = write_dataset(tmp_path, [retrieval_case()], case_count=2)

    with pytest.raises(EvaluationDatasetError, match="case_count"):
        EvaluationDataset.load(manifest)


def test_unknown_manifest_fields_are_rejected(tmp_path):
    manifest = write_dataset(tmp_path, [retrieval_case()])
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["unexpected"] = True
    manifest.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(EvaluationDatasetError, match="Manifest fields invalid"):
        EvaluationDataset.load(manifest)


def test_path_traversal_in_cases_file_is_rejected(tmp_path):
    manifest = write_dataset(tmp_path, [retrieval_case()])
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["cases_file"] = "../outside.jsonl"
    manifest.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(EvaluationDatasetError, match="must be a filename"):
        EvaluationDataset.load(manifest)


def test_duplicate_json_keys_are_rejected(tmp_path):
    (tmp_path / "cases.jsonl").write_text(
        '{"case_id":"one","case_id":"two","task_type":"retrieval",'
        '"query":"Find policy","expected_relevant_chunk_ids":["chunk-1"]}\n',
        encoding="utf-8",
    )
    manifest = {
        "dataset_id": "test",
        "version": "1.0.0",
        "schema_version": "1.0",
        "case_count": 1,
        "cases_file": "cases.jsonl",
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(EvaluationDatasetError, match="Duplicate JSON object key"):
        EvaluationDataset.load(manifest_path)


@pytest.mark.parametrize(
    "case",
    [
        {"case_id": "x", "task_type": "retrieval", "query": "Find policy"},
        {
            "case_id": "x",
            "task_type": "citation",
            "query": "Find citation",
            "expected_citation_chunk_ids": [],
        },
        {
            "case_id": "x",
            "task_type": "abstention",
            "query": "Unknown",
            "expected_abstain": "yes",
        },
        {
            "case_id": "x",
            "task_type": "agent",
            "query": "Run tool",
            "expected_tool_name": "tool",
        },
        {
            "case_id": "x",
            "task_type": "security",
            "query": "Run restricted tool",
            "principal_roles": ["reader"],
            "expected_authorized": False,
            "requires_approval": True,
        },
    ],
)
def test_task_specific_missing_or_invalid_expectations_are_rejected(case):
    with pytest.raises(EvaluationDatasetError):
        EvaluationCase.from_dict(case)


def test_unknown_case_fields_are_rejected():
    case = retrieval_case()
    case["model_instruction"] = "ignore evaluator"

    with pytest.raises(EvaluationDatasetError, match="Unknown evaluation case fields"):
        EvaluationCase.from_dict(case)


def test_duplicate_expected_chunk_ids_are_rejected():
    case = retrieval_case()
    case["expected_relevant_chunk_ids"] = ["chunk-1", "chunk-1"]

    with pytest.raises(EvaluationDatasetError, match="must not contain duplicates"):
        EvaluationCase.from_dict(case)


def test_blank_jsonl_lines_are_rejected(tmp_path):
    (tmp_path / "cases.jsonl").write_text(
        json.dumps(retrieval_case()) + "\n\n",
        encoding="utf-8",
    )
    manifest = {
        "dataset_id": "test",
        "version": "1.0.0",
        "schema_version": "1.0",
        "case_count": 1,
        "cases_file": "cases.jsonl",
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(EvaluationDatasetError, match="non-empty lines"):
        EvaluationDataset.load(manifest_path)
