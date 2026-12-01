"""Taskbench single-file verifier. Authors write labeled assertion tests; this file handles scoring."""

from __future__ import annotations

import json
import math
import os
import pwd
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

REQUIREMENTS = """
aiohappyeyeballs==2.7.1
aiohttp==3.14.5
aiosignal==1.4.0
annotated-types==0.8.0
anyio==4.15.1
attrs==26.1.0
boto3==1.43.121
botocore==1.43.121
certifi==2026.10.23
charset-normalizer==3.5.2
click==8.5.0
distro==1.9.0
fastuuid==0.14.0
filelock==3.32.7
frozenlist==1.8.0
fsspec==2026.9.0
h11==0.16.0
h2==4.4.1
harbor-rewardkit==0.2.1
hf-xet==1.7.1
hpack==4.2.0
httpcore==1.0.9
httpx==0.28.1
huggingface-hub==1.33.0
hyperframe==6.1.0
idna==3.20
importlib-metadata==8.9.0
jinja2==3.1.6
jiter==0.18.0
jmespath==1.1.0
jsonschema==4.26.0
jsonschema-specifications==2025.9.1
litellm==1.106.6
markupsafe==3.0.4
multidict==7.2.1
openai==2.54.0
packaging==26.3
propcache==0.5.4
pydantic==2.14.1
pydantic-core==2.50.1
pydantic-settings==2.16.2
python-dateutil==2.9.0.post0
python-dotenv==1.2.4
pyyaml==6.0.3
referencing==0.37.0
regex==2026.9.29
requests==2.34.2
rpds-py==2026.9.1
s3transfer==0.19.3
six==1.17.0
sniffio==1.3.1
tiktoken==0.14.0
tokenizers==0.23.3
tqdm==4.70.1
typing-extensions==4.16.0
typing-inspection==0.4.4
urllib3==2.8.0
yarl==1.25.1
zipp==4.1.2
"""

_TESTS = {}
_GATE_CHECKS = {}
_FILES = ("reward.json", "reward.txt", "reward-details.json", "verdict.json")
_GATES = ("verifier_is_root", "hidden_tests_private", "inventory_matches")
_ID = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*\Z")


def run_candidate(script, *, files=(), input=b"", timeout=10, env=None):
    """Run submitted files in a scratch directory as a configured non-root user.

    TASKBENCH_RUN_USER accepts an account name or UID, defaulting to nobody.
    This is Taskbench's subprocess convention, not RewardKit's native Worker.
    """
    check(
        sys.platform == "linux" and os.geteuid() == 0,
        "candidate execution requires a root Linux verifier",
    )
    identity = os.environ.get("TASKBENCH_RUN_USER", "nobody")
    account = (
        pwd.getpwuid(int(identity)) if identity.isdecimal() else pwd.getpwnam(identity)
    )
    check(
        account.pw_uid != 0 and account.pw_gid != 0,
        "TASKBENCH_RUN_USER must have a non-root UID and group",
    )
    launcher = shutil.which("setpriv")
    check(launcher is not None, "install util-linux in the verifier image for setpriv")
    privilege_args = [
        launcher,
        f"--reuid={account.pw_uid}",
        f"--regid={account.pw_gid}",
        "--clear-groups",
        "--no-new-privs",
        "--bounding-set=-all",
        "--",
    ]
    # Only author-supplied values enter the child. Toolchain locations and
    # offline caches differ across languages and images.
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", **(env or {})}
    check(
        all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()),
        "candidate environment must contain string keys and values",
    )
    subprocess.run(
        [*privilege_args, "/bin/true"], env=env, check=True, capture_output=True
    )
    with tempfile.TemporaryDirectory(prefix="taskbench-") as temporary:
        scratch = Path(temporary)
        for item in files:
            source = Path(item).absolute()
            assert source.is_relative_to("/app") and ".." not in source.parts, (
                "submitted files must be under /app"
            )
            ancestors = (source, *source.parents)
            assert not any(member.is_symlink() for member in ancestors), (
                "submission contains a symlink"
            )
            assert source.exists(), f"missing submission: {source}"
            members = [source, *source.rglob("*")] if source.is_dir() else [source]
            assert all(
                stat.S_ISREG(member.lstat().st_mode)
                or stat.S_ISDIR(member.lstat().st_mode)
                for member in members
            ), "submission contains links or special files"
            destination = scratch / source.name
            assert not destination.exists(), (
                f"duplicate submitted basename: {source.name}"
            )
            if source.is_dir():
                shutil.copytree(source, destination)
            else:
                shutil.copyfile(source, destination)
                destination.chmod(source.stat().st_mode & 0o777)
        for member in (scratch, *scratch.rglob("*")):
            os.chown(member, account.pw_uid, account.pw_gid)
            member.chmod(
                0o700 if member.is_dir() else 0o600 | (member.stat().st_mode & 0o111)
            )
        env.update(HOME=temporary, TMPDIR=temporary)
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            process = subprocess.Popen(
                [*privilege_args, "/bin/sh", "-c", "set -eu\n" + script],
                cwd=scratch,
                env=env,
                stdin=subprocess.PIPE,
                stdout=stdout,
                stderr=stderr,
                start_new_session=True,
            )
            try:
                try:
                    process.communicate(input=input, timeout=timeout)
                except subprocess.TimeoutExpired as error:
                    raise AssertionError(
                        f"candidate exceeded {timeout} seconds"
                    ) from error
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
            stdout.seek(0)
            stderr.seek(0)
            return subprocess.CompletedProcess(
                script, process.returncode, stdout.read(), stderr.read()
            )


def check(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            check(key not in result, f"duplicate JSON key: {key}")
            result[key] = value
        return result

    def invalid(value):
        raise ValueError(f"non-finite JSON number: {value}")

    return json.loads(
        Path(path).read_text(), object_pairs_hook=unique, parse_constant=invalid
    )


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    temporary.replace(path)


def equal(actual, expected):
    if isinstance(expected, dict):
        return (
            isinstance(actual, dict)
            and actual.keys() == expected.keys()
            and all(equal(actual[k], v) for k, v in expected.items())
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(equal(a, b) for a, b in zip(actual, expected))
        )
    if type(expected) in (int, float):
        return (
            type(actual) in (int, float)
            and math.isfinite(actual)
            and math.isclose(actual, expected, rel_tol=0, abs_tol=1e-12)
        )
    return type(actual) is type(expected) and actual == expected


def _valid_difficulty(value):
    return value is None or (
        isinstance(value, str)
        and bool(_ID.fullmatch(value))
        and value not in {"resolved", "reward", "stories", "tests"}
    )


def _categories(entries):
    return sorted(
        {entry["difficulty"] for entry in entries if entry["difficulty"] is not None}
    )


def test(*, story, difficulty=None, id=None, exclusive=False):
    """Label a zero-argument test that uses assertions and returns None."""

    def decorate(fn):
        check(type(exclusive) is bool, "exclusive must be a boolean")
        ident = id if id is not None else fn.__name__.replace("_", "-")
        check(
            isinstance(ident, str) and _ID.fullmatch(ident) and ident not in _TESTS,
            "invalid or duplicate test id",
        )
        check(
            isinstance(story, str)
            and _ID.fullmatch(story)
            and _valid_difficulty(difficulty),
            "invalid story or difficulty",
        )
        _TESTS[ident] = {
            "story": story,
            "difficulty": difficulty,
            "fn": fn,
            "exclusive": exclusive,
        }
        return fn

    return decorate


def gate(*, id, exclusive=False):
    """Register an unscored pass/fail check that a resolved attempt must also pass."""

    def decorate(fn):
        check(type(exclusive) is bool, "exclusive must be a boolean")
        check(
            isinstance(id, str) and _ID.fullmatch(id) and id not in _GATE_CHECKS,
            "invalid or duplicate gate id",
        )
        _GATE_CHECKS[id] = {"fn": fn, "exclusive": exclusive}
        return fn

    return decorate


def inventory():
    stories = {}
    for ident, entry in _TESTS.items():
        story = stories.setdefault(
            entry["story"],
            {
                "id": entry["story"],
                "name": entry["story"].replace("-", " ").title(),
                "tests": [],
            },
        )
        story["tests"].append({"id": ident, "difficulty": entry["difficulty"]})
    data = {"schema_version": 1, "stories": list(stories.values())}
    if _GATE_CHECKS:
        data["gates"] = list(_GATE_CHECKS)
    exclusive = [
        ident
        for entries in (_TESTS, _GATE_CHECKS)
        for ident, entry in entries.items()
        if entry["exclusive"]
    ]
    if exclusive:
        data["exclusive"] = exclusive
    _declared(data)
    return data


def _declared(data):
    check(
        isinstance(data, dict)
        and set(data) - {"gates", "exclusive"} == {"schema_version", "stories"}
        and type(data["schema_version"]) is int
        and data["schema_version"] == 1,
        "invalid inventory",
    )
    check(isinstance(data["stories"], list) and data["stories"], "empty inventory")
    declared, story_ids = {}, set()
    for story in data["stories"]:
        check(
            isinstance(story, dict) and set(story) == {"id", "name", "tests"},
            "invalid story",
        )
        ident = story["id"]
        check(
            isinstance(ident, str) and _ID.fullmatch(ident) and ident not in story_ids,
            "invalid or duplicate story",
        )
        check(
            isinstance(story["name"], str)
            and story["name"].strip()
            and isinstance(story["tests"], list)
            and story["tests"],
            "empty story",
        )
        story_ids.add(ident)
        for entry in story["tests"]:
            check(
                isinstance(entry, dict) and set(entry) == {"id", "difficulty"},
                "invalid test metadata",
            )
            test_id = entry["id"]
            check(
                isinstance(test_id, str)
                and _ID.fullmatch(test_id)
                and test_id not in declared,
                "invalid or duplicate test",
            )
            check(_valid_difficulty(entry["difficulty"]), "invalid difficulty")
            declared[test_id] = entry
    if "gates" in data:
        gates = data["gates"]
        check(
            isinstance(gates, list)
            and gates
            and all(isinstance(g, str) and _ID.fullmatch(g) for g in gates)
            and len(set(gates)) == len(gates)
            and not set(gates) & set(declared),
            "invalid or duplicate gates",
        )
    if "exclusive" in data:
        exclusive = data["exclusive"]
        check(
            isinstance(exclusive, list)
            and exclusive
            and all(isinstance(ident, str) for ident in exclusive)
            and len(set(exclusive)) == len(exclusive)
            and set(exclusive) <= set(declared) | set(data.get("gates", [])),
            "invalid or duplicate exclusive checks",
        )
    return declared


def _isolation(manifest):
    check(__debug__, "Python assertion checks must be enabled")
    root = Path(__file__).resolve().parent
    check(os.geteuid() == 0, "verifier must run as root")
    check(
        root.stat().st_uid == 0 and root.stat().st_mode & 0o077 == 0,
        "hidden tests directory is not private",
    )
    check(
        not manifest.is_symlink()
        and manifest.resolve().parent == root
        and manifest.stat().st_uid == 0
        and manifest.stat().st_mode & 0o022 == 0,
        "inventory is not protected",
    )


def _verdict(data, scores, outcomes, messages):
    stories = []
    for story in data["stories"]:
        entries = []
        for entry in story["tests"]:
            passed = outcomes[entry["id"]]
            result = {
                **entry,
                "verdict": "PASS" if passed else "FAIL",
                "score": int(passed),
            }
            if messages.get(entry["id"]):
                result["message"] = messages[entry["id"]]
            entries.append(result)
        stories.append(
            {
                "id": story["id"],
                "name": story["name"],
                "verdict": "PASS" if all(t["score"] for t in entries) else "FAIL",
                "tests": entries,
            }
        )
    gates = []
    for ident in data.get("gates", []):
        result = {"id": ident, "verdict": "PASS" if outcomes[ident] else "FAIL"}
        if not outcomes[ident] and messages.get(ident):
            result["message"] = messages[ident]
        gates.append(result)
    compatibility = {"status": "NOT_RUN"}
    if gates:
        passed = all(outcomes[g["id"]] for g in gates)
        compatibility = {"status": "PASS" if passed else "FAIL", "gates": gates}
    return {
        "scores": scores,
        "integrity": {"verdict": "PASS", "checks": {gate: "PASS" for gate in _GATES}},
        "compatibility": compatibility,
        "stories": stories,
        "test_errors": [],
    }


def run(*, logs=Path("/logs/verifier"), manifest=None, argv=None):
    """Execute each declared test once and publish native RewardKit scores and details."""
    if (sys.argv[1:] if argv is None else argv) == ["--inventory"]:
        print(json.dumps(inventory()))
        return
    logs = Path(logs)
    manifest = (
        Path(manifest) if manifest else Path(__file__).with_name("inventory.json")
    )
    logs.mkdir(parents=True, exist_ok=True)
    for name in _FILES:
        (logs / name).unlink(missing_ok=True)
    try:
        _isolation(manifest)
        logs.chmod(0o700)
        data = read_json(manifest)
        check(equal(inventory(), data), "registered tests differ from image inventory")
        os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
        from rewardkit import Reward

        messages = {}

        def criterion(ident, fn):
            def evaluate():
                try:
                    result = fn()
                except AssertionError as error:
                    messages[ident] = str(error)
                    return False
                check(result is None, "assertion tests must return None")
                return True

            evaluate.__name__ = ident
            return evaluate

        entries = {**_TESTS, **_GATE_CHECKS}
        outcomes = {}

        def recorded(ident):
            def passed():
                return outcomes[ident]

            passed.__name__ = ident
            return passed

        checks = {
            ident: criterion(ident, entry["fn"]) for ident, entry in entries.items()
        }
        criteria = list(checks.values())
        if data.get("exclusive"):
            batches = [
                [fn for ident, fn in checks.items() if not entries[ident]["exclusive"]]
            ]
            batches.extend([checks[ident]] for ident in data["exclusive"])
            for batch in batches:
                if batch:
                    reward = Reward(criteria=batch)
                    outcomes.update({score.name: score.raw for score in reward.run()})
            criteria = [recorded(ident) for ident in entries]
        resolved = Reward(criteria=criteria, aggregation="all-pass")
        native = resolved.run()
        check(equal(inventory(), data), "test inventory changed during execution")
        outcomes = {score.name: score.raw for score in native}
        scores = {"resolved": int(resolved.score), "reward": int(resolved.score)}
        details = {"resolved": resolved.to_detail_dict(resolved.score)}
        for category in _categories(_TESTS.values()):
            checks = []
            for ident, entry in _TESTS.items():
                if entry["difficulty"] == category:
                    checks.append(recorded(ident))
            reward = Reward(criteria=checks)
            reward.run()
            scores[category] = round(reward.score, 4)
            details[category] = reward.to_detail_dict(scores[category])
        write_json(logs / "reward.json", scores)
        (logs / "reward.txt").write_text(str(scores["reward"]) + "\n")
        write_json(logs / "reward-details.json", details)
        write_json(logs / "verdict.json", _verdict(data, scores, outcomes, messages))
        validate(logs, manifest)
    except BaseException as error:
        for name in _FILES:
            (logs / name).unlink(missing_ok=True)
        write_json(
            logs / "verdict.json",
            {
                "scores": None,
                "integrity": {"verdict": "ERROR"},
                "test_errors": [str(error)],
            },
        )
        raise


def validate(logs, trusted, mode="run"):
    """Check published outputs against a separately exported verifier-image inventory."""
    logs, trusted = Path(logs), Path(trusted)
    check(
        not trusted.resolve().is_relative_to(logs.resolve()),
        "trusted inventory must be outside run logs",
    )
    data = read_json(trusted)
    declared = _declared(data)
    verdict = read_json(logs / "verdict.json")
    check(
        isinstance(verdict, dict)
        and set(verdict)
        == {"scores", "integrity", "compatibility", "stories", "test_errors"},
        "invalid verdict fields",
    )
    check(
        equal(
            verdict["integrity"],
            {"verdict": "PASS", "checks": {gate: "PASS" for gate in _GATES}},
        ),
        "integrity check missing or failed",
    )
    gates = data.get("gates", [])
    compatibility = verdict["compatibility"]
    reported = (
        compatibility.get("gates", []) if isinstance(compatibility, dict) else None
    )
    check(
        isinstance(reported, list)
        and len(reported) == len(gates)
        and verdict["test_errors"] == [],
        "unexpected compatibility status or verifier error",
    )
    check(
        isinstance(verdict["stories"], list)
        and len(verdict["stories"]) == len(data["stories"]),
        "missing or extra stories",
    )
    outcomes, messages = {}, {}
    # The final comparison with _verdict() checks gate verdicts and status.
    for ident, entry in zip(gates, reported):
        check(
            isinstance(entry, dict)
            and {"id", "verdict"} <= set(entry) <= {"id", "verdict", "message"}
            and entry["id"] == ident
            and isinstance(entry.get("message", ""), str),
            "gate differs from trusted inventory",
        )
        outcomes[ident] = entry["verdict"] == "PASS"
        if "message" in entry:
            messages[ident] = entry["message"]
    for expected, story in zip(data["stories"], verdict["stories"]):
        check(
            isinstance(story, dict)
            and set(story) == {"id", "name", "verdict", "tests"}
            and story["id"] == expected["id"]
            and story["name"] == expected["name"],
            "story metadata differs from trusted inventory",
        )
        check(
            isinstance(story["tests"], list)
            and len(story["tests"]) == len(expected["tests"]),
            "missing or extra tests",
        )
        for label, entry in zip(expected["tests"], story["tests"]):
            check(
                isinstance(entry, dict)
                and {"id", "difficulty", "verdict", "score"}
                <= set(entry)
                <= {"id", "difficulty", "verdict", "score", "message"},
                "invalid test fields",
            )
            check(
                entry["id"] == label["id"]
                and entry["difficulty"] == label["difficulty"]
                and entry["verdict"] in ("PASS", "FAIL"),
                "test metadata differs from trusted inventory",
            )
            passed = entry["verdict"] == "PASS"
            check(equal(entry["score"], int(passed)), "test score disagrees")
            if "message" in entry:
                check(
                    not passed
                    and isinstance(entry["message"], str)
                    and entry["message"],
                    "invalid failure message",
                )
                messages[entry["id"]] = entry["message"]
            outcomes[entry["id"]] = passed
    scores = {
        cat: round(
            sum(
                outcomes[ident]
                for ident, entry in declared.items()
                if entry["difficulty"] == cat
            )
            / sum(entry["difficulty"] == cat for entry in declared.values()),
            4,
        )
        for cat in _categories(declared.values())
    }
    scores.update(
        resolved=int(all(outcomes.values())), reward=int(all(outcomes.values()))
    )
    check(
        equal(read_json(logs / "reward.json"), scores),
        "reward values disagree with tests",
    )
    check(
        (logs / "reward.txt").read_text()
        in (str(scores["reward"]), str(scores["reward"]) + "\n"),
        "reward.txt disagrees",
    )
    check(
        equal(verdict, _verdict(data, scores, outcomes, messages)),
        "verdict disagrees with results",
    )
    details = read_json(logs / "reward-details.json")
    check(
        isinstance(details, dict) and set(details) == set(scores) - {"reward"},
        "invalid RewardKit details",
    )
    for category, detail in details.items():
        ids = {
            ident
            for ident, entry in declared.items()
            if category == "resolved" or entry["difficulty"] == category
        }
        if category == "resolved":
            ids |= set(gates)
        check(
            isinstance(detail, dict)
            and detail.get("kind") == "programmatic"
            and equal(detail.get("score"), scores[category])
            and isinstance(detail.get("criteria"), list),
            "invalid RewardKit component",
        )
        seen = set()
        for criterion in detail["criteria"]:
            check(
                isinstance(criterion, dict) and isinstance(criterion.get("name"), str),
                "invalid criterion",
            )
            ident = criterion["name"]
            check(ident in ids and ident not in seen, "duplicate or unknown criterion")
            check(
                equal(criterion.get("value"), int(outcomes[ident]))
                and type(criterion.get("raw")) is bool
                and criterion["raw"] == outcomes[ident]
                and equal(criterion.get("weight"), 1)
                and criterion.get("error") is None,
                "RewardKit criterion disagrees",
            )
            seen.add(ident)
        check(seen == ids, "missing RewardKit criteria")
    check(
        mode != "baseline" or scores["resolved"] == 0, "baseline unexpectedly resolved"
    )
    check(
        mode != "oracle" or scores["resolved"] == 1,
        "oracle did not pass every test and gate",
    )
    return {"stories": len(data["stories"]), "tests": len(declared), **scores}


if __name__ == "__main__":
    if sys.argv[1:] == ["--requirements"]:
        print(REQUIREMENTS.strip())
    elif sys.argv[1:] == ["--export"]:
        manifest = Path(__file__).with_name("inventory.json")
        _isolation(manifest)
        data = read_json(manifest)
        _declared(data)
        print(json.dumps(data))
    else:
        raise SystemExit("Usage: verifier.py --requirements | --export")
