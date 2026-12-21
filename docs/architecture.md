# Architecture

MotorPilot AI is a **software-in-the-loop (SIL) simulation** project. A C11 motor speed
controller is compiled as a shared library and driven, one sample at a time, by a
Python model of a motor. Around that loop sit a verification runner, a requirements
traceability report, an MCP server that exposes a small set of safe engineering
tools, and an AI-assisted test-proposal workflow with a human approval gate.

Nothing here runs on, or has been validated against, real hardware.

```
                 ┌──────────────────────────────── human ───────────────────────────────┐
                 │  reviews pending proposals, approves with a typed command            │
                 ▼                                                                      │
 ┌───────────────────────────┐  MCP over stdio   ┌───────────────────────────────────┐   │
 │ agent/workflow.py         │ ────────────────► │ agent/mcp_server.py               │   │
 │  propose → validate →     │  typed tools only │  get_requirements  build_firmware │   │
 │  pending → (approve) →    │ ◄──────────────── │  run_unit_tests    list_scenarios │   │
 │  run approved → diagnose  │  structured JSON  │  run_scenario      run_curated_suite  │
 │ agent/llm.py (Ollama,     │                   │  get_verification_results         │   │
 │  loopback only, optional) │                   │  validate_proposed_scenario       │   │
 └───────────────────────────┘                   └──────────────┬────────────────────┘   │
                                                                │ function calls          │
 ┌──────────────────────────────────────────────────────────────▼────────────────────┐  │
 │ verification/                                                                      │  │
 │  toolchain.py  fixed CMake / unit-test / coverage commands (shell=False, timeouts) │  │
 │  registry.py   curated + human-approved scenarios (sha256-pinned)  ◄───────────────┼──┘
 │  runner.py     run scenarios → artifacts/runs/<run_id>/{*.csv, results.json}       │
 │  report.py     evidence → verification_report.md / summary.json / traceability.md  │
 │  pipeline.py   one-command baseline        mutation.py  seeded-defect check (P1)   │
 └──────────────────────────────┬─────────────────────────────────────────────────────┘
                                │
 ┌──────────────────────────────▼──────────────────────────────┐
 │ simulator/                                                   │
 │  scenarios.py  strict JSON, schema + semantic validation     │
 │  run.py        closed loop: events → plant → mc_step → log   │
 │  plant.py      averaged DC-equivalent motor (RK4)            │
 │  metrics.py    settling, overshoot, MAE, fault latency, ...  │
 │  bridge.py     ctypes mirror of the C ABI, ABI size check    │
 └──────────────────────────────┬───────────────────────────────┘
                                │ ctypes (shared library, loaded by content hash)
 ┌──────────────────────────────▼───────────────────────────────┐
 │ firmware/  motor_controller.h / motor_controller.c (C11)     │
 │  no heap, no globals, no I/O, no Python, no time source       │
 └───────────────────────────────────────────────────────────────┘
```

## Firmware boundary

`firmware/` is the only code that would be a candidate for a microcontroller. It
contains no Python, LLM calls, dynamic memory, file I/O, timers or knowledge of the
simulated plant. The only plant-related numbers in it are project-defined operating
limits in `MotorConfig` (max speed, current limits, etc.).

| API | Purpose |
|---|---|
| `mc_default_config(MotorConfig*)` | fill the project defaults |
| `mc_validate_config(const MotorConfig*)` | reject non-finite / inconsistent limits (24 bad configs are tested) |
| `mc_init(MotorController*, const MotorConfig*)` | validate + reset state; IDLE |
| `mc_step(MotorController*, const MotorInput*, MotorOutput*)` | one control period (dt = 1 ms) |
| `mc_get_abi_info(MotorAbiInfo*)` | ABI version + struct sizes; the Python bridge refuses a mismatch |

All functions return `MC_OK` (0) or a negative status (`MC_ERR_NULL`, `MC_ERR_CONFIG`,
`MC_ERR_NOT_INIT`). `mc_step` on an uninitialised controller returns
`MC_ERR_NOT_INIT` and leaves the output untouched.

### State machine

```mermaid
stateDiagram-v2
    [*] --> IDLE: mc_init
    IDLE --> RUNNING: enabled and target >= min_rpm and no fault
    RUNNING --> IDLE: disabled, or target 0 / below min_rpm
    IDLE --> FAULT: fault detected (any state)
    RUNNING --> FAULT: fault detected, or stall timeout
    FAULT --> FAULT: reset rejected / no reset
    FAULT --> IDLE: reset requested AND disabled AND sensors valid\nAND no new fault AND |rpm| <= 10 AND |I| <= 0.2 A
```

`FAULT` is latched. Fault bits accumulate (OR) and are only cleared by an accepted
reset. Even then the controller goes to `IDLE`, not `RUNNING`: a fresh enable is
needed. Duty is forced to zero (and the integrator cleared) in the **same** call that
detects a fault.

| Fault bit | Condition (checked every call, in every state) |
|---|---|
| `SENSOR_INVALID` (bit 0) | `sensor_valid == 0` |
| `SENSOR_RANGE` (bit 1) | NaN/Inf, rpm outside [-100, 20000], current outside [-5, 200] A |
| `OVERCURRENT` (bit 2) | measured current >= `trip_current_a` (10 A) |
| `OVERSPEED` (bit 3) | measured speed > `overspeed_rpm` (3300 RPM) |
| `COMMAND_INVALID` (bit 4) | non-finite target |
| `STALL` (bit 5) | RUNNING and measured speed < 50 RPM for 0.5 s (500 consecutive samples) |

Status flags (per call, not latched): `CMD_CLAMPED`, `DUTY_SATURATED`,
`INTEGRATOR_HOLD`, `CURRENT_LIMIT`, `RESET_ACCEPTED`, `RESET_REJECTED`, `CMD_BELOW_MIN`.

### `mc_step` order of operations

1. **Detect faults** from this sample's inputs (independent of state).
2. **Condition the command**: negative → 0 (clamped), > 3000 → 3000 (clamped),
   0 < target < 200 → 0 (below minimum, means stop).
3. **Reset**: only if in FAULT and `reset_requested`; accepted only when eligible
   (see diagram). Accepted reset returns immediately in IDLE with zero duty.
4. **Latch** new faults → FAULT → zero duty, clear integrator, return.
5. **Disabled or zero target** → IDLE, zero duty, integrator reset.
6. **RUNNING**:
   - 6a. stall supervision counter;
   - 6b. soft current limit (duty ceiling);
   - 6c. PI with conditional-integration anti-windup, output clamped to [0, ceiling].

### Soft current limit (6b)

A **duty ceiling** with fast attack and slow release:

- while measured current > `current_limit_a` (6 A):
  `ceiling = min(ceiling, duty_prev × 6 A / I_measured)` and the `CURRENT_LIMIT` flag is set;
- otherwise the ceiling recovers toward `max_duty` (0.95) at 2.0 per second
  (= 0.002 per 1 ms sample).

The integrator is **held, not dumped**, while the limit is active (no upward
integration). Beyond 10 A the hard trip (fault) takes over.

**Observed behaviour worth knowing.** The foldback assumes current responds to duty.
In `soft_current_limit` the *injected* reading stays at 7.5 A whatever the duty does,
so the ceiling compounds by ×0.8 every sample. Duty went from 0.30 to 0.098 in 5 ms
and to 0.0035 in 20 ms. The plant slowed to a minimum of 1104 RPM (at t = 1.694 s)
before the ceiling released and tracking recovered (final error 0.21 %). A stuck-high
reading therefore drives the duty toward zero, which is conservative. With a real
current that falls as duty falls, the foldback would settle near the limit instead.
A real design would need to choose between ratio foldback and a current PI loop on
purpose.

**Design history (kept on purpose).** The first implementation used integrator
back-calculation: when the current limit bound, the integrator was pulled down to
match the limited output. In the `soft_current_limit` scenario (a 7.5 A measured
current held for 50 ms) this drained the integrator to zero and the speed fell to
about 865 RPM. The final-window error was then 3.14 % against a 3 % requirement, so
the scenario failed. The threshold was **not** loosened. The limiter was redesigned
into the ceiling above, and the same scenario now ends at 0.21 % error.

### Anti-windup (6c)

`p = kp·e`, candidate `I' = I + ki·e·dt`. When integrating upward, `I` may rise only
until `p + I` reaches the ceiling (it stops exactly at the boundary, then holds). If
`p` alone already exceeds the ceiling, or the current limit is active, `I` is held.
When integrating downward, `I` may fall only until `p + I` reaches 0. `I` is always
clamped to [0, max_duty] and `duty = clamp(p + I, 0, ceiling)`.

An earlier variant that refused *any* integration if the output would saturate left
the duty stuck just below `max_duty` and failed four unit tests (UT-SAT-01,
UT-AW-01/02/03). That led to the "integrate up to the boundary" rule.

## SIL loop and timestamp convention

`simulator/run.py`, for sample `k` at `t_k = k·dt` (dt = 0.001 s exactly):

1. apply scheduled commands and events for sample `k`;
2. sample the plant at `t_k`, then apply any measurement override;
3. call `mc_step` once → `duty_k`;
4. log row `k` (plant state at `t_k`, controller inputs and outputs at `t_k`);
5. integrate the plant from `t_k` to `t_{k+1}` with `duty_k` held (zero-order hold).

So a fault injected at `t = 2.000 s` is detected by the call at `t = 2.000 s`, and
"fault latency 0 samples" means duty is already zero in that same row.

### Scenario events

| Event | Fields | Effect |
|---|---|---|
| `enable` / `disable` | – | sets the enable input from this sample on |
| `reset` | optional `duration_s` | `reset_requested = 1` for the window |
| `sensor_invalid` | optional `duration_s` | `sensor_valid = 0` for the window |
| `sensor_nonfinite` | `channel` (speed/current), `kind` (nan/inf/-inf), optional `duration_s` | replaces the measured value |
| `measured_current_override` | `value_a`, optional `duration_s` | replaces measured current (plant unchanged) |
| `measured_speed_override` | `value_rpm`, optional `duration_s` | replaces measured speed (plant unchanged) |
| `load_torque` | `value_nm` | sets plant load torque from this sample on |

A windowed event without `duration_s` lasts one sample; a window covers samples `[k, k + round(duration_s/dt))`. The plant itself is **never**
clamped to controller thresholds, so a controller defect cannot be hidden by the
model.

## Verification flow

```
curated.json / approved/*.json ──► schema (draft 2020-12) + semantic checks
        │                                   │ reject with coded diagnostics
        ▼                                   ▼
   runner.execute_scenario ──► simulate ──► compute_metrics ──► evaluate assertions
        │                                                           │
        ▼                                                           ▼
 artifacts/runs/<run_id>/<scenario>.csv             results.json (metrics, verdicts,
                                                    library sha256, ABI, compiler)
        │
        ▼
 report.py: requirements.json × executed evidence ──► traceability + report + summary
```

A requirement is **PASS** only if at least one linked check actually executed and
every executed linked check passed. Missing evidence gives **NOT VERIFIED**. A
declared but unexecuted test, or an implementation symbol not found in its file,
gives **GAP**. `tests/python/test_report.py` checks that missing or failing evidence
can never come out as PASS.

**Negative controls** (`verification/cases/negative_controls.json`) are scenarios
with deliberately wrong expectations, for example "nominal run expects a fault".
The pipeline requires all of them to FAIL, which shows the verifier can say no.

**Seeded defects** (`verification/mutation.py`) build 10 mutated copies of the
controller under `build/mutation/` and re-run the unchanged unit tests and SIL suite
against each copy.

## MCP server

`agent/mcp_server.py` uses the official MCP Python SDK (`mcp` 2.4.0, `MCPServer`,
stdio transport). Each tool has a typed input and a Pydantic output model, so
clients receive `structuredContent` plus an output schema.

| Tool | Notes |
|---|---|
| `get_requirements` | requirement records from `verification/requirements.json` |
| `build_firmware` | fixed CMake commands; returns exit code, warnings, artifact id |
| `run_unit_tests` | runs the compiled C unit-test binary only |
| `list_scenarios` | curated + approved scenarios with steps and expectations |
| `run_scenario(scenario_id)` | id must match `^[a-z][a-z0-9_]{2,63}$` **and** be registered |
| `run_curated_suite` | whole curated suite |
| `get_verification_results(run_id)` | id must match `^run-\d{8}T\d{6}Z-[0-9a-f]{6}$`; bounded output |
| `validate_proposed_scenario(candidate_json)` | ≤ 32 KB, strict JSON; validates only, never runs or approves |

There is no shell, file-write, network or flashing tool. Every call is appended to
`artifacts/audit.jsonl` with timestamp, tool, sanitised arguments, outcome, exit
status, run id and duration (bounded to 5000 lines). `agent/mcp_smoke.py` checks the
protocol end to end: it launches the server as a subprocess, uses the SDK client
over stdio, and calls the tools.

## AI-assisted workflow

`agent/workflow.py` is a single, deterministic agent loop (no multi-agent
framework):

1. **Retrieve** requirements and scenarios through MCP.
2. **Propose** additional scenarios as strict JSON:
   - from a local Ollama model (`agent/llm.py`: loopback only, temperature 0, seed 7, JSON-schema output);
   - or from a manually supplied file, using the exported prompt;
   - or from the clearly labelled offline fixture (`agent/fixtures/offline_proposals.json`, *not* model output).
3. **Validate** through the MCP `validate_proposed_scenario` tool. Valid proposals go
   to `pending/`, which is not executable. Invalid ones are rejected with coded
   diagnostics. Static `review_notes` flag expectations that look unreachable,
   e.g. a stall expected with no `enable` event.
4. **Approve**: a human runs `approve <id> --reviewer NAME` and types
   `APPROVE <id>`. The approved file records the reviewer and a sha256. The registry
   rejects tampered files.
5. **Run** approved scenarios through MCP `run_scenario`.
6. **Diagnose** failures from stored evidence: requirement ids, assertions,
   observed vs expected, evidence paths. The offline diagnosis uses deterministic
   rules and is labelled as such. An optional LLM diagnosis is grounding-checked
   against the evidence. Nothing is patched or loosened automatically.

Workspaces `demo` and `live` have their own registries under
`artifacts/ai_workflow/<name>/`, so demonstrations cannot alter
`verification/cases/approved/`. Scripted approval (`--scripted-approval`) is refused
in the `main` workspace.

## Evidence and reproducibility

`python -m verification.pipeline` (or `make verify`) deletes `artifacts/evidence/`
and regenerates everything in this order:

1. clean strict build
2. unit tests
3. coverage
4. curated suite
5. negative controls
6. pytest
7. MCP smoke
8. offline AI demo
9. plots
10. seeded defects
11. report

Each step writes JSON evidence; the report reads only those files. Every SIL run
records the sha256 of the exact shared library it loaded. The bridge loads a
content-addressed copy of the library, so a long-running MCP server never executes
a stale build.
