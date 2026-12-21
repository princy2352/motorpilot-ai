# MotorPilot AI - convenience targets. Every target runs inside the project's
# .venv; nothing is installed system-wide. Simulation only.
PY ?= .venv/bin/python
BUILD_DIR ?= build
MODEL ?= qwen3:8b

.PHONY: help setup build test-c test-py coverage suite negative mcp-smoke demo plots report mutation \
        verify verify-baseline live-llm clean

help:
	@echo "setup build test-c test-py coverage suite negative mcp-smoke demo plots report mutation"
	@echo "verify (full pipeline)  verify-baseline (no mutation)  live-llm (optional, local Ollama)  clean"

setup:
	python3 -m venv .venv
	$(PY) -m pip install -r requirements.txt

build:
	cmake -S . -B $(BUILD_DIR) -DCMAKE_BUILD_TYPE=Release -DMP_WERROR=ON
	cmake --build $(BUILD_DIR) --clean-first

test-c: build
	./$(BUILD_DIR)/bin/test_controller

test-py: build
	$(PY) -m pytest -q -p no:cacheprovider

coverage:
	$(PY) -c "import json; from verification.toolchain import measure_coverage as m; r=m(); r.pop('annotated_source', None); print(json.dumps(r, indent=2))"

suite: build
	$(PY) -m verification.runner --suite curated

negative: build
	$(PY) -m verification.runner --negative-controls

mcp-smoke: build
	$(PY) -m agent.mcp_smoke

demo: build
	$(PY) -m agent.workflow demo --scripted-approval

mutation:
	$(PY) -m verification.mutation

report:
	$(PY) -m verification.report

verify:
	$(PY) -m verification.pipeline

verify-baseline:
	$(PY) -m verification.pipeline --skip-mutation

live-llm: build
	$(PY) -m agent.workflow compare-live --model $(MODEL)

clean:
	rm -rf build build-coverage artifacts/test_tmp
