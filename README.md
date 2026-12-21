# MotorPilot AI

MotorPilot AI is a closed-loop speed controller for a small brushless DC motor,
written in plain C11, along with the tooling to check that it does what its
requirements say. The controller runs against a simulated motor, every test result
is traced back to a requirement, and an MCP server lets an AI assistant propose new
test cases. Those proposals only run after a person has reviewed and approved them.

Everything here runs in simulation. The C code is compiled for a desktop machine
and driven by an averaged motor model in Python with synthetic, physically
reasonable parameters. It hasn't been run on a microcontroller or a real motor, it
doesn't do field-oriented control, and it isn't certified against any standard.

## What's in here

- **Controller** (`firmware/`): a PI speed loop with anti-windup, a soft current
  limit that folds back the duty cycle, a hard overcurrent trip, sensor checks and
  stall detection. Faults stay latched until an explicit reset. No heap, no globals,
  no I/O.
- **Simulator** (`simulator/`): a DC motor model, a ctypes bridge to the compiled
  controller, and a scenario runner that injects faults and load changes.
- **Verification** (`verification/`):
  - 17 requirements and 14 scenarios with pass/fail assertions;
  - a report generator that builds the traceability matrix from what actually ran;
  - a mutation check that plants bugs in copies of the controller to see whether the tests notice.
- **Agent tooling** (`agent/`): an MCP server with eight narrowly scoped tools, and
  a workflow for proposing new scenarios. Proposals can come from a local model
  (Ollama), a JSON file, or a built-in example set.

## Getting started

You need a C compiler, CMake 3.16 or newer, and Python 3.13. It has been run on
macOS (Apple Clang 15) and on Linux with GCC 15.2 in GitHub Actions; other setups
haven't been tried.

```bash
make setup
```

```bash
make verify
```

`make setup` creates a virtualenv in `.venv` and installs the pinned dependencies
from `requirements.txt`. The MCP server needs the 2.x `mcp` package.

`make verify` runs everything else in order:

1. clean build
2. unit tests and coverage
3. the scenario suite and a check that the verifier rejects wrong expectations
4. the Python tests
5. an MCP round trip
6. the AI workflow demo
7. plots
8. the mutation check
9. the reports

It takes under a minute and exits non-zero if anything fails. A recent run:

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

`make verify-baseline` skips the mutation check, which is about half the runtime.

## Results

From the latest local run on macOS and the CI run on Linux:

- The strict build (`-Wall -Wextra -Wpedantic -Wconversion … -Werror`) produces no
  warnings with either Apple Clang 15 or GCC 15.2.
- All 39 C unit tests and all 89 Python tests pass.
- All 14 scenarios pass, covering 74 assertions.
- Unit-test coverage of `motor_controller.c` is 100% of lines and 99.38% of branches
  (159/160). llvm and gcov report the same numbers.
- The mutation check caught all 10 planted bugs. Two of them, removing anti-windup
  and accepting a reset while the drive is still enabled, were caught only by the
  unit tests and not by the scenarios.
- All 17 requirements have passing evidence, and the verifier rejects all 3
  deliberately wrong expectations.

On a 1500 RPM step the speed settles in about 0.8 s with no overshoot. Injected
faults cut the duty cycle to zero in the same 1 ms control period.

The full write-up is in `artifacts/verification_report.md`. The
requirement-by-requirement matrix is in `artifacts/traceability.md`, and the plots
are in `artifacts/plots/`.

## Running pieces on their own

| Command | What it does |
|---|---|
| `make build` | strict CMake build of the controller library and unit-test binary |
| `make test-c` | runs the C unit tests (one JSON line per test) |
| `make test-py` | runs the Python tests |
| `make suite` | runs all 14 scenarios and writes CSVs + `results.json` to `artifacts/runs/` |
| `make negative` | checks that deliberately wrong expectations fail |
| `make coverage` | builds an instrumented binary and prints coverage |
| `make mcp-smoke` | starts the MCP server and exercises it with the SDK client |
| `make demo` | runs the AI proposal workflow with the built-in examples |
| `make mutation` | runs the planted-bug check |
| `make report` | rebuilds the reports from the latest evidence |
| `make live-llm` | asks a local Ollama model for proposals (needs Ollama running) |
| `make clean` | removes the build directories |

To run a single scenario:

```bash
.venv/bin/python -m verification.runner --scenario hard_overcurrent
```

The scenarios and their expectations are in `verification/cases/curated.json`:

| Scenario | What it checks | Result |
|---|---|---|
| `nominal_step_1500` | tracking a 1500 RPM step | settles in 0.798 s, no overshoot, final error 0.0007% |
| `two_step_1500_3000` | a second, larger step | 1500→3000 RPM settles in 0.592 s, peak current 5.03 A |
| `disable_during_operation` | disabling mid-run | duty and integrator go to zero |
| `command_bounds` | commands of −1000, 5000, 0, 150 and 1500 RPM | clamped to 0–3000 RPM, zero duty on stop |
| `soft_current_limit` | 7.5 A reading for 50 ms | limit engages, no fault, final error 0.21% |
| `hard_overcurrent` | one 10.5 A reading | fault at 2.000 s, duty zero in the same sample |
| `sensor_dropout`, `sensor_nan_speed` | invalid flag, NaN speed | fault in the same sample |
| `overspeed_override` | 3400 RPM reading | fault in the same sample |
| `load_disturbance` | load triples from 0.02 to 0.06 N·m | 132.8 RPM dip, back within 0.381 s |
| `locked_rotor_stall` | 0.5 N·m load | stall fault at 2.560 s, current peaks at 6.23 A |
| `stalled_feedback` | speed sensor stuck at 0 | stall fault at 2.499 s, but the rotor reached 3895 RPM first |
| `fault_latch_reset` | reset while enabled, then disable, reset, enable | bad resets rejected, no restart without a new enable |
| `repeat_determinism` | the same run twice | identical logs |

## MCP server

```bash
.venv/bin/python -m agent.mcp_server
```

The server speaks MCP over stdio, so on its own it just waits for a client. It
exposes eight tools:

- `get_requirements`
- `build_firmware`
- `run_unit_tests`
- `list_scenarios`
- `run_scenario`, which only runs registered scenarios
- `run_curated_suite`
- `get_verification_results`
- `validate_proposed_scenario`, which checks a proposal but never runs it

There's deliberately no shell, file-write, network or flashing tool. Every call is
logged to `artifacts/audit.jsonl`.

To connect a client, copy `examples/mcp_client_config.json` and fill in the absolute
path to this folder. `make mcp-smoke` tests the server end to end with the official
Python SDK; it hasn't been tried with a specific desktop client.

## Proposing new tests with an AI model

A model can suggest new scenarios, but it can't run them. Each proposal is checked
against the scenario schema and held in a pending folder until someone reviews the
expected outcomes and approves it by typing a confirmation. Approved scenarios run
through the MCP server. If one fails, the diagnosis step works out from the stored
results whether the test or the controller is at fault. Nothing gets edited or
loosened automatically.

```bash
.venv/bin/python -m agent.workflow propose --source offline
```

```bash
.venv/bin/python -m agent.workflow review
```

```bash
.venv/bin/python -m agent.workflow approve prop_low_speed_500 --reviewer "your name"
```

```bash
.venv/bin/python -m agent.workflow run-approved
```

```bash
.venv/bin/python -m agent.workflow diagnose <run_id>
```

`--source offline` uses a small hand-written example set in
`agent/fixtures/offline_proposals.json`. `--source ollama` asks a model running
locally; it only connects to localhost.

With `qwen3:8b`, the model returned four proposals in about 50 seconds:

- two were rejected because they used metric names that don't exist;
- two passed validation and are waiting for review.

One of the two valid ones expects a stall fault but never enables the motor, so it
could never pass. That's exactly what the review step is for.

If you don't have Ollama, `--source manual` writes the prompt to
`artifacts/ai_workflow/prompts/`. You can paste it into any model and feed the JSON
answer back in with `--input`.

## Known limitations

- **The motor model is simple.** It has no phases, no PWM ripple, no sensor noise or
  delay, and no regenerative braking. The parameters are synthetic; see
  `docs/assumptions.md`.
- **Nothing was tested on target hardware.** Timing, interrupt latency and
  microcontroller peripherals are out of scope. The macOS builds were x86_64,
  running under Rosetta on Apple silicon.
- **Faults are detected with the same sensors being supervised.** With the speed
  feedback stuck at zero, the rotor reached 3895 RPM before the stall check tripped.
  A real drive would need an independent plausibility check, such as back-EMF.
- **The soft current limit is aggressive when the reading is wrong.** If the
  measured current stays high no matter what the duty does, the foldback drives the
  duty close to zero within about 20 ms (see `docs/architecture.md`).
- **Anti-windup has no dedicated scenario.** It is covered by unit tests only.
- **The thresholds are project choices**, not the result of a hazard analysis.
- **CI covers less than the local run.** It runs `make verify-baseline` on Linux, so
  it doesn't include the mutation check or the live-model comparison.

## Layout

```
firmware/       motor_controller.h, motor_controller.c
tests/c/        C unit tests
tests/python/   plant, SIL, schema, MCP, workflow, report and coverage-parser tests
simulator/      motor model, ctypes bridge, scenario compiler, closed-loop runner, metrics
verification/   requirements, scenarios, schema, runner, reports, plots, pipeline, mutation check
agent/          MCP server and client, smoke test, proposal workflow, Ollama adapter
docs/           architecture, assumptions, walkthrough, traceability, demo
examples/       MCP client config
```

## Docs

- `docs/architecture.md`: how the parts fit together, the controller state machine,
  and why the current limit and anti-windup ended up the way they did
- `docs/assumptions.md`: units, motor equations and parameters, tuning, thresholds
- `docs/walkthrough.md`: where to start reading, the control ideas, what each test
  layer catches, and one fault traced end to end
- `docs/traceability.md`: how requirement status is worked out
- `docs/demo.md`: a five-minute tour

## License

No license has been chosen yet.
