# MotorPilot AI

A portfolio and learning project:

- a **C11 closed-loop motor speed controller** (PI with anti-windup, current
  limiting, latched fault handling);
- verified in **software-in-the-loop simulation** against a synthetic Python motor
  model;
- requirements traceability built from executed evidence;
- an **MCP server** exposing safe, typed engineering tools;
- an **AI-assisted test-proposal workflow** in which a human approves every
  expectation before it can run.

> **Simulation only.** The controller is compiled for and run on a desktop host and
> driven by an averaged DC-equivalent motor model with synthetic parameters. No
> hardware, motor, MCU, HIL rig or real-time target was used. Field-oriented control,
> three-phase switching and MCU peripherals are not implemented. Nothing here is
> production-ready or compliant with any standard.

## Status (from the recorded `make verify` run)

| Check | Result |
|---|---|
| Strict C11 build (`-Wall -Wextra -Wpedantic -Wconversion … -Werror`) | exit 0, 0 warnings (AppleClang 15.0.0) |
| C unit tests | 39/39 passed, 105,362 checks |
| Code coverage of `motor_controller.c` (llvm, unit tests only) | line 100 % (296/296), branch 99.38 % (159/160), function 100 %, region 100 % |
| SIL curated suite | 14/14 scenarios, 74/74 assertions |
| Verifier negative controls | 3/3 intentionally wrong expectations rejected |
| Python tests (pytest) | 89/89 passed |
| MCP stdio protocol smoke test | 14/14 checks (mcp SDK 2.4.0) |
| Offline AI workflow demo | 6/6 checks |
| Seeded-defect check (P1) | 10/10 defects detected (2 only by the unit tests) |
| Requirements | 17/17 PASS, 0 FAIL, 0 GAP, 0 not verified |
| Linux CI (GitHub Actions, GCC 15.2, `verify-baseline`) | all 10 steps passed; gcov coverage line 100 %, branch 99.38 % |
| Live local model (P1, optional) | `qwen3:8b`: 4 proposals, 2 schema-valid (held pending, not run), 2 rejected |

The full report is `artifacts/verification_report.md`. The machine-readable
version is `artifacts/verification_summary.json`.

## Quick start

Requirements: a C11 compiler, CMake ≥ 3.16 and Python 3.13. Exercised on macOS
(AppleClang 15) locally and on Linux (GCC 15.2) in GitHub Actions CI; other
platforms and Python versions were not tested. No API keys and no network access are needed
after installing the packages.

```bash
make setup     # python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt
```

```bash
make verify    # clean build → unit tests → coverage → SIL suite → negative controls → pytest → MCP smoke → AI demo → plots → seeded defects → report
```

`make verify` runs `.venv/bin/python -m verification.pipeline`. It exits non-zero
if any gate fails. The recorded run printed:

```
[ 1/11] PASS  build                 2.55s  AppleClang 15.0.0.15000309, exit 0, 0 warnings, library a7303cb912ff
[ 2/11] PASS  unit_tests            0.27s  39/39 tests, 105362 checks, exit 0
[ 3/11] PASS  coverage              1.92s  line 100%, branch 99.38% (llvm source-based coverage (Apple LLVM version 15.0.0))
[ 4/11] PASS  sil_suite             1.23s  14/14 scenarios, 74/74 assertions, run run-20261221T231553Z-86bb5a
[ 5/11] PASS  negative_controls     0.09s  3/3 intentionally wrong expectations rejected
[ 6/11] PASS  pytest                6.87s  89 passed in 6.56s
[ 7/11] PASS  mcp_smoke             2.99s  14/14 protocol checks
[ 8/11] PASS  ai_workflow_demo      3.01s  6/6 workflow checks (offline fixture, demo registry)
[ 9/11] PASS  plots                 1.36s  8 PNG files in artifacts/plots
[10/11] PASS  mutation             31.12s  10/10 seeded defects detected
[11/11] PASS  report             requirements 17/17 PASS, 0 FAIL, 0 GAP, 0 not verified

OVERALL: PASS in 51.43 s (simulation only)
```

Use `make verify-baseline` to skip the seeded-defect step (about 30 s).

## Individual commands

| Target | Command it runs | What you get |
|---|---|---|
| `make build` | `cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DMP_WERROR=ON` then `cmake --build build --clean-first` | `build/lib/libmotor_controller.{dylib,so}`, `build/bin/test_controller` |
| `make test-c` | `./build/bin/test_controller` | one JSON line per test + summary; exit 0 iff all pass |
| `make test-py` | `.venv/bin/python -m pytest -q -p no:cacheprovider` | 89 tests |
| `make suite` | `.venv/bin/python -m verification.runner --suite curated` | `artifacts/runs/<run_id>/` with one CSV per scenario + `results.json` |
| `make negative` | `.venv/bin/python -m verification.runner --negative-controls` | each wrong expectation must be REJECTED |
| `make mcp-smoke` | `.venv/bin/python -m agent.mcp_smoke` | `artifacts/evidence/mcp_smoke.json` |
| `make demo` | `.venv/bin/python -m agent.workflow demo --scripted-approval` | offline proposal → validation → gate → approval → run → diagnosis |
| `make mutation` | `.venv/bin/python -m verification.mutation` | seeded-defect results |
| `make report` | `.venv/bin/python -m verification.report` | regenerate reports from the existing evidence |
| `make live-llm` | `.venv/bin/python -m agent.workflow compare-live --model qwen3:8b` | optional; needs a local Ollama |
| `make clean` | `rm -rf build build-coverage artifacts/test_tmp` | |

### Reproduce tracking and fault tests

```bash
.venv/bin/python -m verification.runner --scenario nominal_step_1500
```

```bash
.venv/bin/python -m verification.runner --scenario hard_overcurrent
```

Each run prints the verdict per scenario and the evidence path. The scenario
definitions, with their expectations, are in `verification/cases/curated.json`:

| Scenario | What it checks | Recorded values |
|---|---|---|
| `nominal_step_1500` | tracking, step response | settling 0.798 s, overshoot 0.00 %, final error 0.0007 % |
| `two_step_1500_3000` | second command | 1500→3000 RPM settles in 0.592 s, overshoot 0.00 %, peak 5.03 A |
| `disable_during_operation` | disable → duty and integrator 0 | max duty while disabled 0 |
| `command_bounds` | −1000, 5000, 0, 150, 1500 RPM commands | effective target ≤ 3000, 0 duty at stop |
| `soft_current_limit` | 7.5 A measured for 50 ms | 50 limited samples, no fault, final error 0.21 % |
| `hard_overcurrent` | 10.5 A measured for 1 sample | fault at 2.000 s, latency 0 samples, duty 0 |
| `sensor_dropout` / `sensor_nan_speed` | invalid flag / NaN speed | latency 0 samples, duty 0 |
| `overspeed_override` | 3400 RPM measured | latency 0 samples, duty 0 |
| `load_disturbance` | load 0.02 → 0.06 N·m | dip 132.8 RPM, recovery 0.381 s |
| `locked_rotor_stall` | 0.5 N·m load | stall fault at 2.560 s, peak 6.23 A, no overcurrent |
| `stalled_feedback` | speed sensor stuck at 0 | stall fault at 2.499 s; plant reached 3895 RPM first (see limitations) |
| `fault_latch_reset` | reset while enabled, disable, reset, enable | 2 resets rejected, 1 accepted, no restart before enable |
| `repeat_determinism` | two identical runs | identical log hashes |

Plots are in `artifacts/plots/`: `nominal_step`, `two_step`, `fault_overcurrent`,
`soft_current_limit`, `load_disturbance`, `fault_latch_reset`, `stalled_feedback`,
and the `fault_grid` small multiples.

### Inspect the traceability matrix

- `artifacts/traceability.md`: requirement → implementation (file: symbol) → tests
  → observed outcome, with every executed piece of evidence listed.
- `docs/traceability.md`: how status is computed (PASS / FAIL / GAP / NOT
  VERIFIED) and the declared links.
- `verification/requirements.json`: the 17 requirements with acceptance text and
  machine-checkable predicates.

## Output structure

```
artifacts/
  verification_report.md        human-readable report (gates, coverage, scenarios, MCP, AI, seeded defects, limitations)
  verification_summary.json     machine-readable status, key metrics, full traceability
  traceability.md               requirement → implementation → test → outcome
  audit.jsonl                   MCP/tool call audit trail (timestamp, tool, args, exit status, run id)
  plots/*.png                   SIMULATION ONLY figures
  evidence/                     build.json, unit_tests.json, coverage.json, suite_run.json, negative_controls.json,
                                pytest.xml, mcp_smoke.json, ai_workflow.json, mutation.json, pipeline.json
  runs/<run_id>/                results.json + one CSV per scenario (18 columns, 1 row per ms; gitignored, regenerate)
  ai_workflow/demo|live/        isolated proposal workspaces (pending/, approved/, batches/, diagnoses/)
```

## MCP server

```bash
.venv/bin/python -m agent.mcp_server
```

This is a stdio server, so it waits for a client. It has 8 typed tools:

- `get_requirements`, `build_firmware`, `run_unit_tests`, `list_scenarios`;
- `run_scenario`, which runs only registered ids;
- `run_curated_suite`;
- `get_verification_results`, which accepts only a pattern-checked run id;
- `validate_proposed_scenario`, which validates only and never runs.

There is no shell, file-write, network or flashing tool. Every call is appended to
`artifacts/audit.jsonl`.

To use it from an MCP client, copy `examples/mcp_client_config.json` and replace
`/ABSOLUTE/PATH/TO` with this folder's path. Launching the server as a script from
another working directory was tested and works. A specific desktop client was
**not** tested; `make mcp-smoke` uses the official SDK client over stdio.

## AI-assisted workflow

```bash
.venv/bin/python -m agent.workflow demo
```

This runs the offline demo and **stops at the approval gate**. It uses the labelled
fixture in `agent/fixtures/offline_proposals.json`, which was written by the project
author and is not model output. `--scripted-approval` continues past the gate in the
isolated demo registry.

**The real flow** (main registry `verification/cases/approved/`):

```bash
.venv/bin/python -m agent.workflow propose --source offline        # or --source ollama / --source manual --input FILE
```

```bash
.venv/bin/python -m agent.workflow review                          # read each pending scenario and its EXPECT lines
```

```bash
.venv/bin/python -m agent.workflow approve prop_low_speed_500 --reviewer "your name"   # type: APPROVE prop_low_speed_500
```

```bash
.venv/bin/python -m agent.workflow run-approved
```

```bash
.venv/bin/python -m agent.workflow diagnose <run_id>
```

Model output is treated as untrusted data. It is schema-validated through MCP and
held pending until a human approves each expectation. Curated expectations are never
edited, and failing tests are never loosened automatically.

**Optional local model.** With [Ollama](https://ollama.com) running locally and a
model pulled, run `make live-llm`. It talks only to `127.0.0.1`. The recorded run
used `qwen3:8b`, took 57.5 s and then 48.2 s, and produced byte-identical output
both times (temperature 0, seed 7). Results:

- 4 proposals returned;
- 2 rejected by the schema: the model invented the metric names
  `fault_seen_current_limit` and `fault_seen_sensor_nonfinite`;
- 2 schema-valid, and held pending without being executed.

One of the valid proposals (`prop_003`) expects a stall fault but never sends
`enable`, so the controller would stay IDLE and that expectation could not be met.
The reviewer notes flag it. This is why approval is a human step.

Without Ollama, use `propose --source manual`. It exports the prompt to
`artifacts/ai_workflow/prompts/` so you can paste it into any model and feed
the JSON back in.

## Limitations

- **Plant:** averaged DC-equivalent model with synthetic parameters
  (`docs/assumptions.md`). There are no phases, PWM ripple, noise, quantisation or
  sensor delay, and no regeneration (current and speed ≥ 0).
- **Host only:** compiled and run as x86_64 under Rosetta 2 on Apple-silicon macOS.
  Timing, ISR latency, the MCU FPU and peripherals were not verified, and host
  runtimes are not MCU timings.
- **Fault detection uses the supervised sensors.** With speed feedback stuck at 0,
  the simulated rotor reached 3895 RPM before the stall timer tripped. A real drive
  needs independent plausibility checks.
- **Soft current-limit foldback** compounds when the current reading does not
  respond to duty: duty went to about 0 within 20 ms in `soft_current_limit`. See
  `docs/architecture.md`.
- **Anti-windup (R-07)** has no SIL scenario. The seeded-defect check showed that
  removing it is caught only by the unit tests; the same applies to resetting while
  enabled (R-12).
- **Thresholds are project targets.** They are not derived from a hazard analysis.
  No ISO 26262, ASPICE or MISRA compliance is claimed.
- **CI scope:** `.github/workflows/ci.yml` runs `make verify-baseline` on GitHub's
  Ubuntu runner (GCC 15.2) on every push: no seeded-defect step, no live model.
  Its first run failed at the coverage step (a gcov invocation bug, fixed in
  `0cbd201`); the run on `0cbd201` passed all 10 steps. Native arm64, Windows and
  MCU toolchains were not exercised.

## 3–5 minute demo script

| Time | Do | Say / show |
|---|---|---|
| 0:00 | Open this README, then `firmware/src/motor_controller.c` (`mc_step`) | "Pure C11 controller, no heap or I/O; PI + anti-windup, duty ceiling, latched faults." |
| 0:40 | `make test-c` | 39 tests, JSON per test, exit code 0 |
| 1:10 | `.venv/bin/python -m verification.runner --scenario hard_overcurrent`, open `artifacts/plots/fault_overcurrent.png` | fault at exactly 2.000 s, duty zero in the same sample, simulation only |
| 1:50 | `.venv/bin/python -m verification.runner --negative-controls` | the verifier rejects wrong expectations |
| 2:20 | `make mcp-smoke` | real MCP stdio round trip, tool list, unsafe id rejected |
| 2:50 | `.venv/bin/python -m agent.workflow demo` | malformed proposals rejected; valid ones **stop at the human gate** |
| 3:30 | Open `artifacts/verification_report.md` and `artifacts/traceability.md` | 17/17 requirements with evidence; seeded defects; limitations |
| 4:15 | Open `artifacts/plots/stalled_feedback.png` | honest gap: the stuck sensor let the rotor reach 3895 RPM before the stall trip |

## Repository layout

```
firmware/        include/motor_controller.h, src/motor_controller.c      (the controller; C11)
tests/c/         test_controller.c                                        (39 unit tests)
tests/python/    test_plant, test_sil, test_schema, test_mcp, test_workflow, test_report
simulator/       plant.py, bridge.py (ctypes), scenarios.py, run.py, metrics.py, paths.py
verification/    requirements.json, cases/, schemas/, runner.py, registry.py, toolchain.py,
                 report.py, plots.py, pipeline.py, mutation.py
agent/           mcp_server.py, mcp_client.py, mcp_smoke.py, workflow.py, llm.py, validate.py, audit.py,
                 prompts/, fixtures/
docs/            architecture.md, assumptions.md, learning-guide.md, traceability.md
examples/        mcp_client_config.json
```

## Platform and dependency choices

- Recorded on macOS 27.0, Apple silicon, with an x86_64 toolchain under Rosetta 2:
  AppleClang 15.0.0, CMake 3.29.3, Python 3.13.2.
- `requirements.txt` pins numpy 2.5.5, matplotlib 3.11.2, mcp 2.4.0, jsonschema
  4.26.0 and pytest 9.2.0. The server uses the mcp **2.x** API (`MCPServer`); mcp
  1.x will not work.
- No LLM framework. The Ollama adapter is 77 lines over `urllib` and connects
  to loopback only.

## Further reading in this repository

- `docs/architecture.md`: components, state machine, `mc_step` order, current-limit
  and anti-windup design history, SIL timestamp convention, MCP and workflow design.
- `docs/assumptions.md`: units, plant equations and parameters, derived time
  constants, tuning rationale, thresholds.
- `docs/learning-guide.md`: reading order, concepts, testing layers, a fault traced
  end to end, exercises and interview questions.

No external standards documents were consulted or are cited. The MCP integration
was written against the installed `mcp` 2.4.0 package's own interfaces.

## License

No license has been chosen. Choosing one is up to the repository owner.
