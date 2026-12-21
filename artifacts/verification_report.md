# MotorPilot AI - verification report

Generated 2026-12-21T23:16:40+00:00 from executed evidence. **Simulation only** (software-in-the-loop: compiled C controller + synthetic Python motor model). No hardware, MCU or motor was used.

**Overall: PASS**

| Gate | Result | Evidence |
|---|---|---|
| Strict C11 build (-Werror) | PASS | AppleClang 15.0.0.15000309, exit 0, 0 warnings, library `a7303cb912ff` |
| C unit tests | PASS | 39/39 tests, 105362 checks |
| SIL curated suite | PASS | 14/14 scenarios, 74/74 assertions, run `run-20261221T231553Z-86bb5a` |
| Verifier negative controls | PASS | 3 wrong expectations rejected |
| Python tests (pytest) | PASS | 89/89 passed, 0 failed |
| MCP protocol smoke (stdio) | PASS | 14 checks, mcp SDK 2.4.0 |
| AI workflow, offline | PASS | fixture proposals -> validation -> gate -> approval -> MCP run -> diagnosis |
| Requirements | PASS | 17/17 PASS, 0 FAIL, 0 GAP, 0 not verified |

## Code coverage (tool-measured)

Tool: llvm source-based coverage (Apple LLVM version 15.0.0). Scope: firmware/src/motor_controller.c exercised by the native unit-test binary only.

| Kind | Covered | Total | % |
|---|---|---|---|
| line | 296 | 296 | 100 |
| branch | 159 | 160 | 99.38 |
| function | 12 | 12 | 100 |
| region | 268 | 268 | 100 |

Requirement coverage (distinct from code coverage) is in `artifacts/traceability.md`.

## SIL scenarios

| Scenario | Requirements | Status | Key observed values |
|---|---|---|---|
| `nominal_step_1500` | R-03, R-05, R-06, R-14 | PASS | final_mae_pct = 0.001 % of target, max_settling_time_s = 0.798 s, max_overshoot_pct = 0.000 % of step, peak_current_a = 3.726 A (plant) |
| `two_step_1500_3000` | R-04, R-05 | PASS | final_mae_pct = 0.001 % of target, max_settling_time_s = 0.798 s, max_overshoot_pct = 0.000 % of step, peak_current_a = 5.034 A (plant), peak_rpm = 2999.980 RPM (plant) |
| `disable_during_operation` | R-02 | PASS | max_settling_time_s = 0.798 s, peak_current_a = 3.726 A (plant) |
| `command_bounds` | R-06 | PASS | final_mae_pct = 0.176 % of target, peak_current_a = 6.553 A (plant), peak_rpm = 2999.784 RPM (plant) |
| `soft_current_limit` | R-08 | PASS | final_mae_pct = 0.213 % of target, peak_current_a = 3.829 A (plant), current_limit_samples = 50 samples |
| `hard_overcurrent` | R-09 | PASS | peak_current_a = 3.726 A (plant), fault_latency_samples = 0 samples, first_fault_time_s = 2.000 s |
| `sensor_dropout` | R-10 | PASS | peak_current_a = 3.726 A (plant), fault_latency_samples = 0 samples |
| `sensor_nan_speed` | R-10 | PASS | peak_current_a = 3.726 A (plant), fault_latency_samples = 0 samples |
| `overspeed_override` | R-11 | PASS | peak_current_a = 3.726 A (plant), fault_latency_samples = 0 samples |
| `load_disturbance` | R-13 | PASS | final_mae_pct = 0.001 % of target, peak_current_a = 3.726 A (plant), disturbance_dip_rpm = 132.795 RPM, disturbance_recovery_s = 0.381 s |
| `locked_rotor_stall` | R-13, R-08 | PASS | peak_current_a = 6.228 A (plant), first_fault_time_s = 2.560 s |
| `stalled_feedback` | R-13 | PASS | peak_current_a = 5.901 A (plant), first_fault_time_s = 2.499 s |
| `fault_latch_reset` | R-12 | PASS | peak_current_a = 3.726 A (plant), fault_latency_samples = 0 samples, reset_rejected_count = 2 count, reset_accepted_count = 1 count |
| `repeat_determinism` | R-14 | PASS | peak_current_a = 5.034 A (plant), repeat_identical = true |

### Step response (R-03, R-04, R-05)

| Scenario | Step | Settling time (5 % band) | Overshoot (% of step) |
|---|---|---|---|
| `nominal_step_1500` | 0 -> 1500 RPM at 0.000 s | 0.798 s | 0.00 |
| `two_step_1500_3000` | 0 -> 1500 RPM at 0.000 s | 0.798 s | 0.00 |
| `two_step_1500_3000` | 1500 -> 3000 RPM at 3.500 s | 0.592 s | 0.00 |

Final-window (last 0.5 s) mean absolute error: nominal 0.0007 %, two-step 0.0007 % of target (limit 3 %).

## Verifier negative controls (R-15)

- `neg_impossible_accuracy`: verdict FAIL -> correctly rejected
- `neg_nominal_expects_fault`: verdict FAIL -> correctly rejected
- `neg_overcurrent_expects_running`: verdict FAIL -> correctly rejected

## MCP integration (R-16)

- [PASS] initialize
- [PASS] tools_list_contains_required
- [PASS] no_generic_shell_or_file_tools
- [PASS] all_tools_have_input_and_output_schemas
- [PASS] get_requirements
- [PASS] build_firmware
- [PASS] run_unit_tests
- [PASS] list_scenarios
- [PASS] run_scenario_nominal
- [PASS] get_verification_results
- [PASS] validate_rejects_malformed_proposal
- [PASS] run_scenario_rejects_unsafe_id
- [PASS] run_scenario_rejects_unregistered
- [PASS] get_results_unknown_run_is_error

## AI-assisted workflow (R-17)

Offline demo (Deterministic fixture written by the project author for the offline demonstration. These are NOT outputs of a language model.):

- [PASS] invalid_proposals_rejected_with_diagnostics
- [PASS] valid_proposals_held_pending
- [PASS] gate_refuses_unapproved_execution
- [PASS] approved_scenarios_executed_via_mcp
- [PASS] expected_pass_fail_pattern
- [PASS] failure_diagnosed_from_evidence
- executed approved `prop_fast_settling_2000` via MCP: FAIL (run `run-20261221T231606Z-90542d`)
- executed approved `prop_load_step_at_3000` via MCP: PASS (run `run-20261221T231606Z-2e8326`)
- executed approved `prop_low_speed_500` via MCP: PASS (run `run-20261221T231606Z-f24120`)
- diagnosis `artifacts/ai_workflow/demo/diagnoses/run-20261221T231606Z-90542d.md`: expectation_stricter_than_requirement

Live local model:
- 2026-12-21T22:43:39+00:00: model `qwen3:8b` via local Ollama, measured latency 48.17 s; 4 proposals returned, 2 schema-valid, 2 rejected (codes: {'schema': 2}). Valid proposals were held pending; none were approved or executed.
- details: `artifacts/ai_workflow/live/comparison.json`
- reviewer note for pending `prop_002`: none
- reviewer note for pending `prop_003`: no 'enable' event: the controller stays IDLE for the whole run; expectations on fault_seen_stall need RUNNING operation
- versus curated suite: new requirements none, new event types none, new metrics none.

## Seeded-defect (mutation) check

10/10 seeded controller defects detected by the existing tests (temporary copies only; the real source and expectations were not modified).

| Mutant | Description | Unit tests | SIL suite | Detected |
|---|---|---|---|---|
| `M01_trip_threshold` | overcurrent trip threshold raised by 50 % | 6 failed | 2 failed | yes |
| `M02_reset_while_enabled` | reset accepted while the enable input is still asserted | 1 failed | 0 failed | yes |
| `M03_no_antiwindup` | upward integrator clamp removed (integrator winds up) | 4 failed | 0 failed | yes |
| `M04_duty_unbounded` | duty clamped to 1.0 instead of the ceiling / max_duty | 4 failed | 1 failed | yes |
| `M05_stall_delayed` | stall fault needs twice the configured time | 1 failed | 2 failed | yes |
| `M06_nan_unchecked` | non-finite sensor readings no longer rejected | 1 failed | 1 failed | yes |
| `M07_cmd_clamp_overspeed` | command clamped to overspeed_rpm instead of max_rpm | 1 failed | 1 failed | yes |
| `M08_no_foldback` | soft current-limit foldback disabled | 2 failed | 1 failed | yes |
| `M09_fault_not_zeroed` | duty not forced to zero in the sample that latches a fault | 9 failed | 5 failed | yes |
| `M10_overspeed_off` | overspeed comparator compares against max_rpm * 10 | 2 failed | 1 failed | yes |

Detected by unit tests only (the SIL suite alone would have missed them): `M02_reset_while_enabled`, `M03_no_antiwindup`.

## Plots

- `artifacts/plots/fault_grid.png`
- `artifacts/plots/fault_latch_reset.png`
- `artifacts/plots/fault_overcurrent.png`
- `artifacts/plots/load_disturbance.png`
- `artifacts/plots/nominal_step.png`
- `artifacts/plots/soft_current_limit.png`
- `artifacts/plots/stalled_feedback.png`
- `artifacts/plots/two_step.png`

## Limitations

- Simulation only: an averaged DC-equivalent motor model with synthetic parameters; no phase currents, commutation, PWM ripple, sensor noise, quantisation or delays beyond one sample. Not validated against hardware.
- The controller was compiled and run on a desktop host (ctypes SIL). Timing, real-time behaviour, interrupt latency and MCU numerical behaviour (FPU, compiler, flags) were not verified; host runtimes are not MCU timings.
- Faults are injected into the controller's measured inputs; detection uses the same sensors it supervises. With speed feedback stuck at 0 RPM the simulated rotor reached 3895 RPM before stall supervision tripped (stalled_feedback): a redundant speed/back-EMF plausibility check would be needed in a real drive.
- Unidirectional model: current and speed are projected to >= 0 (no regenerative braking); deceleration is coasting only.
- Thresholds (3 %, 2 s, 15 %, 6 A, 10 A, 3300 RPM, 0.5 s stall) are project targets for this synthetic model, not derived from a safety analysis. No ISO 26262 / ASPICE / MISRA compliance is claimed.
- Not implemented: FOC / dq control, Clarke-Park transforms, SVPWM, three-phase inverter switching, HIL, real MCU peripherals, RTOS, CAN/LIN/UDS.
- Results in this report come from macOS-27.0-x86_64-i386-64bit-Mach-O with Python 3.13.2 (x86_64, translated by Rosetta 2). GitHub Actions CI separately runs the baseline on Linux/GCC; native arm64, Windows and MCU toolchains were not exercised.

## Reproduce

```bash
make setup
make verify
```

Platform: {"os": "macOS-27.0-x86_64-i386-64bit-Mach-O", "machine": "x86_64", "rosetta_translated": true, "python": "3.13.2", "cmake": "cmake version 3.29.3", "numpy": "2.5.5", "matplotlib": "3.11.2", "mcp": "2.4.0", "jsonschema": "4.26.0", "pytest": "9.2.0", "pydantic": "2.14.4"}
