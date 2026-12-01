# Harbor task: scoped-script-security-plugin
#
#   make build      build the task environment image
#   make test       run the verifier locally in Docker against the oracle solution (expects reward 1)
#   make test-nop   run the verifier locally in Docker on the untouched source (expects reward 0)
#   make oracle     harbor run with the oracle agent (applies solution/solve.sh)
#   make nop        harbor run with the nop agent (does nothing)
#   make check      offline sanity checks (patch applies, scripts parse, layout is complete)

TASK_NAME ?= scoped-script-security-plugin
TASK_DIR  ?= $(CURDIR)
IMAGE_NAME ?= $(TASK_NAME)
IMAGE     ?= $(IMAGE_NAME):latest
HARBOR    ?= harbor
JOBS_DIR  ?= jobs
RUN_DIR   := $(CURDIR)/.local-run
OUTPUT_DIR ?= $(CURDIR)/dist

# Container engine: docker if it is on PATH, otherwise podman. Override with
# `make CONTAINER=podman ...`. DOCKER is still honoured for backwards compatibility.
CONTAINER_ENGINE ?= $(shell if command -v docker >/dev/null 2>&1; then echo docker; elif command -v podman >/dev/null 2>&1; then echo podman; else echo none; fi)
HARBOR_ENV ?= $(CONTAINER_ENGINE)

.PHONY: help build test test-nop oracle nop check inventory shell clean

help:
	@sed -n '3,9p' Makefile

build:
	$(CONTAINER_ENGINE) build -t $(IMAGE) $(TASK_DIR)/environment

# Local verifier run that mimics Harbor: /solution and /tests mounted, reward in /logs/verifier.
test: build
	@rm -rf $(RUN_DIR)/oracle && mkdir -p $(RUN_DIR)/oracle
	$(CONTAINER_ENGINE) run --rm \
		-v $(CURDIR)/solution:/solution:ro \
		-v $(CURDIR)/tests:/tests:ro \
		-v $(RUN_DIR)/oracle:/logs/verifier \
		-w /app $(IMAGE) \
		bash -c "bash /solution/solve.sh && bash /tests/test.sh"
	@echo "reward (oracle): $$(cat $(RUN_DIR)/oracle/reward.txt)"
	@test "$$(cat $(RUN_DIR)/oracle/reward.txt)" = "1"

test-nop: build
	@rm -rf $(RUN_DIR)/nop && mkdir -p $(RUN_DIR)/nop
	$(CONTAINER_ENGINE) run --rm \
		-v $(CURDIR)/tests:/tests:ro \
		-v $(RUN_DIR)/nop:/logs/verifier \
		-w /app $(IMAGE) \
		bash /tests/test.sh
	@echo "reward (nop): $$(cat $(RUN_DIR)/nop/reward.txt)"
	@test "$$(cat $(RUN_DIR)/nop/reward.txt)" = "0"

oracle:
	$(HARBOR) run -p $(TASK_DIR) -a oracle -o $(JOBS_DIR) --job-name $(TASK_NAME)-oracle -n 1 -e "$(HARBOR_ENV)"

nop:
	$(HARBOR) run -p $(TASK_DIR) -a nop -o $(JOBS_DIR) --job-name $(TASK_NAME)-nop -n 1 -e "$(HARBOR_ENV)"

# tests/inventory.json is the verifier's copy of metadata/tests.json (the verifier only sees tests/).
inventory:
	cp $(TASK_DIR)/metadata/tests.json $(TASK_DIR)/tests/inventory.json

check:
	@for f in instruction.md task.toml environment/Dockerfile solution/solve.sh tests/test.sh \
	          tests/ScopedSignatureApprovalTest.java tests/tests.json tests/grade.py tests/baseline/pom.xml \
	          tests/production.py tests/verifier.py tests/inventory.json metadata/tests.json; do \
		test -f $(TASK_DIR)/$$f || { echo "missing $$f"; exit 1; }; done
	@bash -n $(TASK_DIR)/solution/solve.sh && bash -n $(TASK_DIR)/tests/test.sh
	@python3 -c "import json,sys; a=json.load(open('$(TASK_DIR)/metadata/tests.json')); b=json.load(open('$(TASK_DIR)/tests/inventory.json')); sys.exit(0 if a==b else 'tests/inventory.json is out of date: run make inventory')"
	@cd $(TASK_DIR)/tests && python3 -c "import json,sys,production; m=production.validate_metadata(production.read_json('inventory.json')); t={e['id'] for e in json.load(open('tests.json'))['tests']}; i={e['id'] for e in m['tests']}; sys.exit(0 if t==i else 'tests.json and metadata ids differ: %s' % sorted(t ^ i))"
	@python3 -c "import json,re,sys; d=json.load(open('$(TASK_DIR)/tests/tests.json')); src=open('$(TASK_DIR)/tests/ScopedSignatureApprovalTest.java').read(); n=set(re.findall(r'@Test public void (\\w+)',src)); m={t['method'] for t in d['tests'] if t['kind']=='must'}; sys.exit(0 if n==m else 'tests.json and test methods differ: %s' % (n ^ m))"
	@rm -rf $(RUN_DIR)/check && mkdir -p $(RUN_DIR)/check 
	@echo "check: OK"

shell: build
	$(CONTAINER_ENGINE) run --rm -it -w /app $(IMAGE) bash

package-golden-solution:
	@command -v zip >/dev/null 2>&1 || { echo "zip is required to package the golden solution." >&2; exit 1; }
	@mkdir -p $(OUTPUT_DIR)
	@rm -f $(OUTPUT_DIR)/$(TASK_NAME)-golden-solution.zip
	zip -q -r $(OUTPUT_DIR)/$(TASK_NAME)-golden-solution.zip \
		environment solution metadata tests instruction.md Makefile README.md task.toml \
		-x 'target' 'target/*' '*/target' '*/target/*' \
		-x '__pycache__' '__pycache__/*' '*/__pycache__' '*/__pycache__/*'

clean:
	rm -rf $(RUN_DIR) $(JOBS_DIR)
	-$(CONTAINER_ENGINE) rmi $(IMAGE)
