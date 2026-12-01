#!/bin/bash
# Verifier for scoped-script-security-plugin.
# Restores the pristine pom.xml and test tree (so agent edits cannot weaken checks), adds the hidden
# test, runs every class named in tests.json and grades each entry. Reward is in /logs/verifier/reward.txt.
set -uo pipefail
APP=/app
LOGS=/logs/verifier
mkdir -p "$LOGS"
echo 0 > "$LOGS/reward.txt"

cp /tests/baseline/pom.xml "$APP/pom.xml"
rm -rf "$APP/src/test"
cp -r /tests/baseline/test "$APP/src/test"
cp /tests/ScopedSignatureApprovalTest.java \
   "$APP/src/test/java/org/jenkinsci/plugins/scriptsecurity/scripts/ScopedSignatureApprovalTest.java"
rm -rf "$APP/target/surefire-reports"

# /tests/inventory.json is the copy of metadata/tests.json (make inventory). grade.py validates it
# and its outputs with production.py; on invalid grading it removes the reward files and exits non-zero.
python3 /tests/grade.py /tests/tests.json "$APP" "$LOGS" /tests/inventory.json
status=$?
cp -r "$APP/target/surefire-reports" "$LOGS/" 2>/dev/null || true
exit $status
