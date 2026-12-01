"""Standalone test results, rewards and rubric aggregation."""

from __future__ import annotations

import re
from pathlib import Path

from verifier import _isolation, check, read_json, write_json

ITEM_ID = r"^[a-z][a-z0-9]*(?:[_-][a-z0-9]+)*$"
_TESTS = {}


def validate_metadata(data):
    check(
        isinstance(data, dict) and set(data) == {"tests", "rubrics"},
        "invalid production metadata",
    )
    seen = set()
    for kind in ("tests", "rubrics"):
        check(isinstance(data[kind], list), f"{kind} must be a list")
        for item in data[kind]:
            fields = {"id", "checks", "tier", "implicit", "evidence"}
            if kind == "rubrics":
                fields |= {
                    "criterion",
                    "pass_condition",
                    "fail_condition",
                    "evidence_scope",
                }
            check(
                isinstance(item, dict) and set(item) == fields, f"invalid {kind} fields"
            )
            ident = item["id"]
            check(
                isinstance(ident, str)
                and re.fullmatch(ITEM_ID, ident)
                and ident not in seen,
                "invalid or duplicate item id",
            )
            seen.add(ident)
            check(item["tier"] in ("must", "nice"), "tier must be must or nice")
            check(type(item["implicit"]) is bool, "implicit must be boolean")
            for key in fields - {"implicit", "tier", "id"}:
                check(
                    isinstance(item[key], str)
                    and item[key].strip()
                    and "TODO" not in item[key],
                    f"unfinished {key}",
                )
            if kind == "rubrics":
                check(
                    item["evidence_scope"] in ("final_message", "final_repository"),
                    "invalid evidence_scope",
                )
                check(
                    item["tier"] != "must" or not item["implicit"],
                    "must rubrics must be explicit",
                )
    check(
        any(item["tier"] == "must" for item in data["tests"]),
        "production requires must-have tests",
    )
    return data


def test(*, id):
    def decorate(fn):
        check(
            isinstance(id, str) and re.fullmatch(ITEM_ID, id) and id not in _TESTS,
            "invalid or duplicate test id",
        )
        _TESTS[id] = fn
        return fn

    return decorate


def validate_results(results, metadata, *, complete=False):
    validate_metadata(metadata)
    check(isinstance(results, list), "results must be a list")
    declared = {
        i["id"]: (kind[:-1], i["tier"])
        for kind in ("tests", "rubrics")
        for i in metadata[kind]
    }
    seen = set()
    for result in results:
        check(
            isinstance(result, dict)
            and set(result) == {"id", "kind", "tier", "passed"},
            "invalid result fields",
        )
        ident = result["id"]
        check(
            isinstance(ident, str) and ident in declared and ident not in seen,
            "unknown or duplicate result id",
        )
        check(
            (result["kind"], result["tier"]) == declared[ident],
            "result metadata mismatch",
        )
        check(type(result["passed"]) is bool, "passed must be boolean")
        seen.add(ident)
    tests = {i["id"] for i in metadata["tests"]}
    rubrics = {i["id"] for i in metadata["rubrics"]}
    check(tests <= seen, "missing test results")
    check(not (seen & rubrics) or rubrics <= seen, "partial rubric results")
    check(not complete or seen == set(declared), "missing rubric results")
    return seen


def summarize(results, metadata):
    seen = validate_results(results, metadata)
    rewards = {}
    for kind in ("test", "rubric"):
        for tier in ("must", "nice"):
            values = [
                r["passed"] for r in results if r["kind"] == kind and r["tier"] == tier
            ]
            if values:
                rewards[f"{tier}_{kind}s"] = (
                    int(all(values)) if tier == "must" else sum(values) / len(values)
                )
    rewards["reward"] = rewards["must_tests"]
    pending = [i["id"] for i in metadata["rubrics"] if i["id"] not in seen]
    must_pending = any(
        i["tier"] == "must" and i["id"] in pending for i in metadata["rubrics"]
    )
    resolved = (
        0
        if rewards["must_tests"] == 0
        else None
        if must_pending
        else int(rewards.get("must_rubrics", 1) == 1)
    )
    return {
        "rewards": rewards,
        "pending_rubrics": pending,
        "resolved": resolved,
        "status": "pending-rubrics" if pending else "complete",
    }


def validate_outputs(logs, metadata, mode="run"):
    check(mode in ("run", "baseline", "oracle"), "invalid score mode")
    logs = Path(logs)
    summary = summarize(read_json(logs / "results.json"), metadata)
    rewards = read_json(logs / "reward.json")
    check(
        isinstance(rewards, dict)
        and rewards.keys() == summary["rewards"].keys()
        and all(
            type(value) in (int, float) and value == summary["rewards"][key]
            for key, value in rewards.items()
        ),
        "production rewards disagree with results",
    )
    if metadata["rubrics"] and not summary["pending_rubrics"]:
        expected = aggregate_judgments(
            read_json(logs / "judge-responses.json"), metadata
        )
        actual = [r for r in read_json(logs / "results.json") if r["kind"] == "rubric"]
        check(
            sorted(actual, key=lambda r: r["id"])
            == sorted(expected, key=lambda r: r["id"]),
            "rubric results disagree with judge majority",
        )
    if summary["resolved"] is not None:
        check(
            mode != "baseline" or summary["resolved"] == 0,
            "baseline unexpectedly resolved",
        )
        check(mode != "oracle" or summary["resolved"] == 1, "oracle did not resolve")
    elif mode == "oracle":
        check(summary["rewards"]["must_tests"] == 1, "oracle must-have tests failed")
    return summary


def validate_judge_response(response, metadata):
    validate_metadata(metadata)
    check(
        isinstance(response, dict) and set(response) == {"results"},
        "judge response must contain results",
    )
    results = response["results"]
    check(isinstance(results, list), "judge results must be a list")
    expected = {i["id"] for i in metadata["rubrics"]}
    votes = {}
    for item in results:
        check(
            isinstance(item, dict) and set(item) == {"id", "passed", "evidence"},
            "invalid judge result fields",
        )
        ident = item["id"]
        check(
            isinstance(ident, str) and ident in expected and ident not in votes,
            "unknown or duplicate rubric id",
        )
        check(type(item["passed"]) is bool, "judge passed must be boolean")
        check(
            isinstance(item["evidence"], str) and item["evidence"].strip(),
            "judge evidence is required",
        )
        votes[ident] = item["passed"]
    check(set(votes) == expected, "missing rubric judgments")
    return votes


def aggregate_judgments(responses, metadata):
    check(
        isinstance(responses, list) and len(responses) == 3,
        "exactly three judge responses are required",
    )
    votes = [validate_judge_response(response, metadata) for response in responses]
    return [
        {
            "id": item["id"],
            "kind": "rubric",
            "tier": item["tier"],
            "passed": sum(v[item["id"]] for v in votes) >= 2,
        }
        for item in metadata["rubrics"]
    ]


def merge_judgments(logs, metadata, responses):
    logs = Path(logs)
    validate_outputs(logs, metadata)
    rubrics = aggregate_judgments(responses, metadata)
    results = [
        r for r in read_json(logs / "results.json") if r["kind"] == "test"
    ] + rubrics
    summary = summarize(results, metadata)
    write_json(logs / "judge-responses.json", responses)
    write_json(logs / "results.json", results)
    write_json(logs / "reward.json", summary["rewards"])
    return summary


def inventory_path(tests=None):
    """Use the authored inventory locally, or its generated container copy."""
    tests = Path(tests) if tests is not None else Path(__file__).resolve().parent
    source = tests.parent / "metadata/tests.json"
    return source if source.is_file() else tests / "inventory.json"


def run(*, logs=Path('/logs/verifier'), manifest=None):
    manifest = Path(manifest) if manifest else inventory_path()

    def load_metadata():
        metadata = validate_metadata(read_json(manifest))
        check(set(_TESTS) == {i['id'] for i in metadata['tests']}, 'registered tests differ from metadata')
        return metadata
    logs = Path(logs)
    logs.mkdir(parents=True, exist_ok=True)
    outputs = ('reward.json', 'reward.txt', 'results.json', 'judge-responses.json')
    for name in outputs:
        (logs / name).unlink(missing_ok=True)
    try:
        metadata = load_metadata()
        _isolation(manifest)
        logs.chmod(448)
        results = []
        for item in metadata['tests']:
            try:
                result = _TESTS[item['id']]()
                check(result is None, 'assertion tests must return None')
                passed = True
            except AssertionError:
                passed = False
            results.append({'id': item['id'], 'kind': 'test', 'tier': item['tier'], 'passed': passed})
        write_json(logs / 'results.json', results)
        write_json(logs / 'reward.json', summarize(results, metadata)['rewards'])
    except BaseException:
        for name in outputs:
            (logs / name).unlink(missing_ok=True)
        raise
