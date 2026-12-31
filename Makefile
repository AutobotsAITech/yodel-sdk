.DEFAULT_GOAL := bootstrap
M ?= 1.0
SEED ?= 1729
# LOAD=0 runs functional checks only. Full release qualification stays explicit.
LOAD ?= 1
PY = .venv/bin/python
export PYTHONPATH := $(CURDIR)/python
export PYTHONNOUSERSITE := 1
export CARGO_NET_OFFLINE := true
# The macOS default sits behind the /var symlink, which path checks reject, and
# is too long for Unix sockets. Any other TMPDIR is left alone.
ifneq ($(filter /var/folders/%,$(TMPDIR)),)
export TMPDIR := /private/tmp
endif

.PHONY: qualify bootstrap build lint verify replay test wheel distribution release-cache \
        time-travel load-smoke load-test soak-test

.PHONY: benchmark benchmark-feedback benchmark-staged benchmark-concurrent

benchmark-concurrent: build
	$(PY) -m benchmarks.workflows.feedback_report benchmarks/workflows/concurrent-run --concurrent --out artifacts/workflows/concurrent.json

benchmark-staged: build
	$(PY) -m benchmarks.workflows.feedback_report benchmarks/workflows/staged-run --staged --out artifacts/workflows/staged.json

benchmark-feedback: build
	$(PY) -m benchmarks.workflows.feedback_report benchmarks/workflows/feedback-run --out artifacts/workflows/feedback.json

benchmark: benchmark-concurrent benchmark-staged benchmark-feedback
	$(PY) -m benchmarks.workflows.report benchmarks/workflows/sonnet --out artifacts/workflows/report.json
	$(PY) -m benchmarks.workflows.report benchmarks/workflows/expanded --expanded --legacy --out artifacts/workflows/expanded.json
	$(PY) -m benchmarks.workflows.report benchmarks/workflows/bind-example --bind-example --out artifacts/workflows/bind-example.json

time-travel: build
	$(PY) -m unittest discover -v -s tests -p test_distribution.py -k virtual_time

load-smoke load-test soak-test: build
	$(PY) tests/load_release.py $@

release-cache:
	$(PY) tools/cache.py

distribution: build
	$(PY) tools/distribution.py build

qualify: build
ifeq ($(M),1.0)
	$(PY) tools/distribution.py qualify --profile "$(PROFILE)" --seed "$(SEED)"
else
	$(PY) tests/qualify.py --milestone "$(M)" --profile "$(PROFILE)" --seed "$(SEED)"
endif

wheel: build
	$(PY) tools/wheel.py

bootstrap:
	uv venv --allow-existing --python 3.12.8
	uv pip sync requirements.lock
	CARGO_NET_OFFLINE=false cargo fetch --locked
	$(MAKE) build

build:
	cargo build --locked --release --offline

lint:
	cargo fmt --check
	cargo clippy --locked --offline --all-targets -- -D warnings
	.venv/bin/ruff format --check python tests tools packages evals fixtures/inquiry benchmarks/workflows
	.venv/bin/ruff check python tests tools packages evals fixtures/inquiry benchmarks/workflows
	.venv/bin/mypy python

.PHONY: test-offline test-postgres test-frameworks test-python
test-frameworks: export PYTHONPATH := $(CURDIR)/python:$(CURDIR)/target/frameworks
test-offline test-postgres test-frameworks test-python: build
	$(PY) -m tests.discover $(if $(filter test-python,$@),all,$(patsubst test-%,%,$@))

# Independently owned intent tests plus the matched semantic-fault gate.
.PHONY: test-intent
test-intent: build
	$(PY) -m unittest -v tests.test_intent
	cd benchmarks/airline && PYTHONPATH="$(CURDIR)/python:$(CURDIR)/benchmarks/airline" "$(CURDIR)/$(PY)" -m unittest -v tests.test_intent tests.test_policy_evidence tests.test_matched_gate
	cd benchmarks/airline && PYTHONPATH="$(CURDIR)/python:$(CURDIR)/benchmarks/airline" "$(CURDIR)/$(PY)" matched/run_study.py --repo "$(CURDIR)" --out "$(CURDIR)/artifacts/intent" --suite targeted --jobs 4 --timeout 90 --protected
	$(PY) benchmarks/airline/matched/gate.py artifacts/intent

test: build
	cargo test --offline --locked --release
	$(PY) -m tests.discover all

verify: build lint
	cargo test --locked --offline --release
ifeq ($(M),1.0)
	$(PY) -m unittest -v tests.test_policy_controls tests.test_policy_ledger tests.test_runner
	$(MAKE) test-intent
	$(PY) tools/distribution.py verify --case "$(CASE)" --seed "$(SEED)" $(if $(filter 0,$(LOAD)),--functional)
else ifeq ($(M),0.9)
	$(PY) tests/verify_release.py --case "$(CASE)" --seed "$(SEED)" $(if $(filter 0,$(LOAD)),--functional)
else ifneq ($(filter 0.8 0.8.1 0.8.2,$(M)),)
	$(PY) tools/wheel.py
	$(PY) tests/verify_sdk.py --milestone "$(M)" --case "$(CASE)" --seed "$(SEED)" $(if $(filter 0,$(LOAD)),--functional)
else ifneq ($(filter 0.4 0.5 0.6 0.7,$(M)),)
ifeq ($(CASE),)
	$(PY) tests/verify.py --milestone 0.3 --seed "$(SEED)" $(if $(filter 0,$(LOAD)),--functional)
endif
	$(PY) tests/verify_host.py --milestone "$(M)" --case "$(CASE)" --seed "$(SEED)" $(if $(filter 0,$(LOAD)),--functional)
else
	$(PY) tests/verify.py --milestone "$(M)" --case "$(CASE)" --seed "$(SEED)" $(if $(filter 0,$(LOAD)),--functional)
endif

replay: build
	./yodel replay --run "$(RUN)"

.PHONY: test-production
test-production: build
	PYTHONPATH="$(PYTHONPATH):$(CURDIR)/tests" $(PY) -m unittest -v test_assistant test_production test_hosted test_plan
