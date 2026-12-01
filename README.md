# Scoped approvals for the Jenkins Script Security plugin

A Harbor task built on [jenkinsci/script-security-plugin](https://github.com/jenkinsci/script-security-plugin) (MIT).

## The task

The plugin's **In-process Script Approval** page lets an administrator approve a method signature that sandboxed Groovy scripts call. Today an approval is all or nothing: once a signature is approved, every sandboxed script on the controller can use it.

The agent must add **scoped approvals**. A scoped approval names one signature and limits it with any mix of three qualifiers:

- **Folders:** the named items and everything beneath them.
- **Groups:** the groups of the identity the script runs as.
- **Expiry:** a UTC instant after which the approval stops working.

Administrators can list, revoke and convert scoped approvals (convert makes one an ordinary global approval). Global approvals must keep working exactly as before, and the agent may not add dependencies or edit `pom.xml`.

The full requirements and HTTP interface are in [instruction.md](instruction.md), which is the prompt the agent receives. The agent works in `/app` with no network access, using the Maven dependencies pre-loaded in the image.

## How it is graded

The verifier runs in its own container, also without network access. [tests/test.sh](tests/test.sh):

1. Restores the original `pom.xml` and test tree, so agent edits can't weaken the checks.
2. Adds the hidden test class [tests/ScopedSignatureApprovalTest.java](tests/ScopedSignatureApprovalTest.java).
3. Runs [tests/grade.py](tests/grade.py).

`grade.py` reads two files that must list the same test ids:

| File | Says |
|---|---|
| [tests/tests.json](tests/tests.json) | How to run each test: the JUnit class and method. 33 entries are methods of the hidden test class; 7 are existing test classes run whole as regression checks. |
| [metadata/tests.json](metadata/tests.json) | Each test's tier (`must` or `nice`), what it checks, and the line of `instruction.md` it comes from. It must follow [metadata/schema/tests.schema.json](metadata/schema/tests.schema.json). |

Only `must` tests are run. `nice` tests are left out of the Maven run and recorded as not passed. Currently 39 tests are `must` and one (`regression_script_approval_note_test`) is `nice`.

The verifier only sees `tests/`, so it reads [tests/inventory.json](tests/inventory.json), a copy of `metadata/tests.json`. Run `make inventory` after every edit to `metadata/tests.json`; `make check` fails if the two differ.

`grade.py` uses [tests/production.py](tests/production.py) (with its helper [tests/verifier.py](tests/verifier.py)) to validate the metadata before the run and its own outputs after it. It writes these files to `/logs/verifier`:

| File | Contents |
|---|---|
| `reward.json` | `must_tests`, `reward`, and `nice_tests` when there are `nice` tests |
| `reward.txt` | `1` only if every `must` test passed, otherwise `0` |
| `results.json` | One `{id, kind, tier, passed}` entry per test |
| `test-details.json` | Each test's Maven status and the Maven exit code |
| `mvn-test.log`, `surefire-reports/` | Raw Maven output |

If the metadata or outputs are invalid, `grade.py` deletes the reward files and exits non-zero instead of reporting a reward.

The reference solution is [solution/solution.patch](solution/solution.patch). [solution/solve.sh](solution/solve.sh) applies it with `git apply`.

## Layout

```text
instruction.md        prompt given to the agent
task.toml             Harbor task config (timeouts, resources, no network)
environment/          agent image: the plugin checked out at /app, Maven cache pre-filled
solution/             reference patch and solve.sh
tests/                verifier image, test.sh, grade.py, hidden test, baseline pom.xml and tests
metadata/             test tiers and evidence, plus JSON schemas for metadata and results
```

## Make targets

Run `make help` for a short list. Docker is used if it is installed, otherwise Podman; set `CONTAINER_ENGINE` to override.

| Target | What it does |
|---|---|
| `make build` | Builds the agent image from `environment/` as `scoped-script-security-plugin:latest`. |
| `make test` | Builds the image, runs `solve.sh` and then `tests/test.sh` in one container, and fails unless the reward is 1. Output goes to `.local-run/oracle/`. |
| `make test-nop` | Runs `tests/test.sh` on the untouched source and fails unless the reward is 0. Output goes to `.local-run/nop/`. |
| `make oracle` | Runs the task through Harbor with the oracle agent. Results go to `jobs/scoped-script-security-plugin-oracle/`. |
| `make nop` | Runs the task through Harbor with the nop agent, which changes nothing. Results go to `jobs/scoped-script-security-plugin-nop/`. |
| `make inventory` | Copies `metadata/tests.json` to `tests/inventory.json`. |
| `make check` | Quick checks that need no containers. Required files exist, the shell scripts parse, `tests/inventory.json` matches `metadata/tests.json`, the metadata passes `production.validate_metadata`, the ids in `tests/tests.json` match the metadata, and the hidden test class has exactly the methods listed in `tests/tests.json`. |
| `make shell` | Builds the image and opens a shell in `/app`. |
| `make package-golden-solution` | Zips `environment/`, `solution/`, `metadata/`, `tests/`, `instruction.md`, `Makefile`, `README.md` and `task.toml` into `dist/scoped-script-security-plugin-golden-solution.zip`, leaving out `target/` and `__pycache__/`. |
| `make clean` | Deletes `.local-run/` and `jobs/` and removes the image. |

`make test` and `make test-nop` differ from a real Harbor run in two ways: they run the verifier in the agent image rather than the image built from `tests/Dockerfile`, and they have network access. A missing dependency in either image therefore only shows up in `make oracle` or on the platform. To test offline locally, add `--network none` to the `run` command.

### Typical workflow

```bash
make check          # after editing tests or metadata
make test-nop       # expect reward 0
make test           # expect reward 1
make oracle         # full Harbor run
```
