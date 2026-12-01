#!/usr/bin/env python3
"""Run the 'must' tests and grade them with the production harness.

Usage: grade.py <tests.json> <app dir> <logs dir> [metadata tests.json]

tests.json says how to run each test (class, method, kind). The metadata file
(schema: metadata/schema/tests.schema.json) gives each test's tier under the same
id. By default it is found with production.inventory_path(): metadata/tests.json in
the task checkout, or tests/inventory.json (its copy) inside the verifier image.

The metadata is validated with production.validate_metadata, and the two files
must list exactly the same ids. Only tests whose tier is 'must' are run. 'nice'
tests are excluded from the Maven run and are recorded as not passed.

Writes to <logs>: results.json and reward.json (production format, checked with
production.validate_outputs after writing), reward.txt, and test-details.json
(per-test status and the Maven exit code). If grading is invalid, those files are
removed and the script exits non-zero.
"""
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import production  # noqa: E402
from verifier import check, read_json, write_json  # noqa: E402

OUTPUTS = ("results.json", "reward.json", "reward.txt", "test-details.json")


def load_metadata(spec_entries, metadata_path):
    """Validate the metadata and check that it lists the same ids as tests.json."""
    metadata = production.validate_metadata(read_json(metadata_path))
    spec_ids = [e["id"] for e in spec_entries]
    check(len(spec_ids) == len(set(spec_ids)), "duplicate ids in tests.json")
    meta_ids = {t["id"] for t in metadata["tests"]}
    check(set(spec_ids) == meta_ids,
          "tests.json and metadata ids differ; only in tests.json: %s; only in metadata: %s"
          % (sorted(set(spec_ids) - meta_ids) or "none", sorted(meta_ids - set(spec_ids)) or "none"))
    return metadata


def test_filter(entries):
    """Build the surefire -Dtest value. A class with any whole-class entry runs in
    full; otherwise only the listed methods run (Class#m1+m2)."""
    by_class = {}
    for e in entries:
        by_class.setdefault(e["class"].rsplit(".", 1)[1], set()).add(e["method"])
    parts = []
    for simple in sorted(by_class):
        methods = by_class[simple]
        parts.append(simple if None in methods else simple + "#" + "+".join(sorted(methods)))
    return ",".join(parts)


def run_maven(entries, app, logs):
    cmd = ["mvn", "-B", "-ntp", "-Dspotbugs.skip=true", "-Djenkins.test.timeout=900",
           "-Dsurefire.failIfNoSpecifiedTests=false", "-Dmaven.test.failure.ignore=true",
           "-Dtest=" + test_filter(entries), "test"]
    with open(logs / "mvn-test.log", "w") as log:
        proc = subprocess.run(cmd, cwd=app, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        log.write(proc.stdout)
    sys.stdout.write(proc.stdout[-20000:])
    return proc.returncode


def surefire_status(entries, app):
    """Return {id: status} from the surefire reports."""
    results = {}
    reports = Path(app) / "target" / "surefire-reports"
    for cls in {e["class"] for e in entries}:
        path = reports / ("TEST-%s.xml" % cls)
        cases = {}
        if path.exists():
            for tc in ET.parse(path).getroot().iter("testcase"):
                status = "passed"
                if tc.find("failure") is not None or tc.find("error") is not None:
                    status = "failed"
                elif tc.find("skipped") is not None:
                    status = "skipped"
                cases[tc.get("name")] = status
        results[cls] = cases

    statuses = {}
    for e in entries:
        cases = results.get(e["class"], {})
        if e["method"]:
            status = cases.get(e["method"], "not_run")
        elif not cases:
            status = "not_run"
        elif all(s == "passed" for s in cases.values()):
            status = "passed"
        else:
            status = "failed: " + ", ".join(sorted(m for m, s in cases.items() if s != "passed"))
        statuses[e["id"]] = status
    return statuses


def main():
    spec_path, app, logs = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    metadata_path = Path(sys.argv[4]) if len(sys.argv) > 4 else production.inventory_path()
    logs.mkdir(parents=True, exist_ok=True)
    for name in OUTPUTS:
        (logs / name).unlink(missing_ok=True)
    try:
        entries = read_json(spec_path)["tests"]
        metadata = load_metadata(entries, metadata_path)
        tiers = {t["id"]: t["tier"] for t in metadata["tests"]}
        must = [e for e in entries if tiers[e["id"]] == "must"]

        mvn_exit = run_maven(must, app, logs)
        statuses = surefire_status(must, app)
        for e in entries:
            statuses.setdefault(e["id"], "excluded")

        # Production results: one entry per metadata test, in metadata order.
        # A must test passes only if surefire reports it passed and Maven exited 0;
        # excluded 'nice' tests did not run, so they are recorded as not passed.
        results = [{"id": t["id"], "kind": "test", "tier": t["tier"],
                    "passed": mvn_exit == 0 and statuses[t["id"]] == "passed"}
                   for t in metadata["tests"]]
        summary = production.summarize(results, metadata)
        write_json(logs / "results.json", results)
        write_json(logs / "reward.json", summary["rewards"])
        (logs / "reward.txt").write_text("%d\n" % summary["rewards"]["reward"])
        write_json(logs / "test-details.json", {
            "mvn_exit": mvn_exit,
            "metadata": str(metadata_path),
            "tests": [{"id": e["id"], "kind": e["kind"], "tier": tiers[e["id"]],
                       "status": statuses[e["id"]]} for e in entries],
        })
        production.validate_outputs(logs, metadata)
    except BaseException:
        for name in OUTPUTS:
            (logs / name).unlink(missing_ok=True)
        raise

    for e in entries:
        print("%-75s %-5s %s" % (e["id"], tiers[e["id"]], statuses[e["id"]]))
    print("rewards:", summary["rewards"])


if __name__ == "__main__":
    main()
