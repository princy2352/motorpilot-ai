# Traceability

This project uses an ASPICE-*inspired* traceability chain. No process or compliance
claim is made:

```
requirement (verification/requirements.json)
   → implementation (file + symbol)
   → test (C unit test UT-*, SIL scenario, pytest with @pytest.mark.req, pipeline check CHK-*)
   → observed outcome (executed evidence)
```

## Where to look

| What | File |
|---|---|
| Requirement records: description, acceptance, machine-checkable predicates, links | `verification/requirements.json` |
| **Executed status per requirement** (PASS / FAIL / GAP / NOT VERIFIED) with every piece of evidence | `artifacts/traceability.md` (generated) |
| Same, machine-readable | `artifacts/verification_summary.json` → `traceability` |
| Per-scenario metrics and assertion verdicts | `artifacts/runs/<run_id>/results.json` |

## How status is computed (`verification/report.py`)

Evidence comes from four sources:

1. C unit tests. Each test prints its requirement ids in its JSON result line.
2. SIL scenarios, through each scenario's `requirement_ids`.
3. pytest. `@pytest.mark.req("R-xx")` is written into `artifacts/evidence/pytest.xml`
   as a property, so only tests that actually ran count.
4. Pipeline checks:
   - `CHK-BUILD`: strict build with 0 warnings;
   - `CHK-NEG-CONTROL`: every wrong expectation rejected;
   - `CHK-MCP-SMOKE`: the protocol smoke test passed;
   - `CHK-AI-OFFLINE`: the offline workflow demo passed;
   - `CHK-TRACE`: every requirement has executed evidence.

| Status | Rule |
|---|---|
| FAIL | any executed evidence for the requirement failed |
| NOT VERIFIED | no executed evidence |
| GAP | evidence passed, but a declared test did not execute or an implementation symbol was not found in its file |
| PASS | otherwise |

`tests/python/test_report.py` checks these rules: missing evidence never becomes
PASS, and a single failing unit test fails its requirement even if a scenario passes.

## Declared links (this version)

The table below lists the *declared* links from `verification/requirements.json`.
It is not evidence; see `artifacts/traceability.md` for what was executed.

| Req | Title | SIL predicates | Implementation | Declared tests / checks |
|---|---|---|---|---|
| R-01 | Reproducible build | – | `CMakeLists.txt`: motor_controller, test_controller<br>`firmware/src/motor_controller.c`: mc_get_abi_info | `CHK-BUILD`, `UT-ABI-01` |
| R-02 | Safe initial and disabled state | `max_duty_while_disabled == 0`<br>`max_integrator_while_disabled == 0` | `firmware/src/motor_controller.c`: mc_init, mc_validate_config, mc_step (IDLE branch) | `UT-CFG-01`, `UT-CFG-02`, `UT-API-01`, `UT-EN-01`, `UT-EN-02`, `UT-EN-03`, `UT-EN-04`, `disable_during_operation` |
| R-03 | Nominal speed tracking | `final_mae_pct <= 3.0` | `firmware/src/motor_controller.c`: mc_step (PI law)<br>`firmware/src/motor_controller.c`: mc_default_config (kp, ki) | `UT-PI-01`, `UT-PI-02`, `nominal_step_1500` |
| R-04 | Second speed command | `final_mae_pct <= 3.0` | `firmware/src/motor_controller.c`: mc_step (PI law) | `two_step_1500_3000` |
| R-05 | Step response | `max_settling_time_s <= 2.0`<br>`max_overshoot_pct <= 15.0` | `firmware/src/motor_controller.c`: mc_default_config (kp, ki)<br>`simulator/metrics.py`: compute_metrics (settling, overshoot) | `nominal_step_1500`, `two_step_1500_3000` |
| R-06 | PWM saturation and command bounds | `duty_bounds_ok == true`<br>`max_target_eff_rpm <= 3000.0`<br>`max_duty_while_target_zero == 0` | `firmware/src/motor_controller.c`: mc_condition_command, mc_clampf | `UT-CMD-01`, `UT-CMD-02`, `UT-CMD-03`, `UT-CMD-04`, `UT-SAT-01`, `UT-SAT-02`, `UT-EN-04`, `command_bounds` |
| R-07 | Anti-windup | – | `firmware/src/motor_controller.c`: mc_step (section 6c, PI with conditional integration) | `UT-AW-01`, `UT-AW-02`, `UT-AW-03`, `UT-SAT-02` |
| R-08 | Soft current limit | `fault_samples == 0` | `firmware/src/motor_controller.c`: mc_step (section 6b, duty ceiling) | `UT-CL-01`, `UT-CL-02`, `UT-CL-03`, `UT-OC-02`, `soft_current_limit` |
| R-09 | Hard overcurrent | `fault_latency_samples == 0`<br>`max_duty_while_faulted == 0` | `firmware/src/motor_controller.c`: mc_detect_faults | `UT-OC-01`, `UT-OC-02`, `hard_overcurrent` |
| R-10 | Sensor validity | `fault_latency_samples == 0`<br>`max_duty_while_faulted == 0` | `firmware/src/motor_controller.c`: mc_detect_faults | `UT-SNS-01`, `UT-SNS-02`, `UT-SNS-03`, `UT-SNS-04`, `UT-CMD-03`, `sensor_dropout`, `sensor_nan_speed` |
| R-11 | Overspeed | `fault_latency_samples == 0`<br>`max_duty_while_faulted == 0` | `firmware/src/motor_controller.c`: mc_detect_faults | `UT-OS-01`, `UT-OS-02`, `overspeed_override` |
| R-12 | Fault latching and reset | `running_after_fault_before_reset == false`<br>`running_after_reset_before_enable == false` | `firmware/src/motor_controller.c`: mc_step (section 3), mc_reset_eligible | `UT-LAT-01`, `UT-LAT-02`, `UT-LAT-03`, `UT-LAT-04`, `UT-LAT-05`, `UT-LAT-06`, `fault_latch_reset` |
| R-13 | Load disturbance and stall | `disturbance_recovery_s <= 2.0`<br>`disturbance_dip_rpm <= 300.0`<br>`peak_current_a < 10.0`<br>`duty_bounds_ok == true` | `firmware/src/motor_controller.c`: mc_step (section 6a) | `UT-STALL-01`, `UT-STALL-02`, `load_disturbance`, `locked_rotor_stall`, `stalled_feedback` |
| R-14 | Numerical reproducibility | `repeat_identical == true`<br>`all_finite == true` | `firmware/src/motor_controller.c`: mc_step (no globals)<br>`simulator/plant.py`: MotorPlant.step | `UT-DET-01`, `repeat_determinism`, `nominal_step_1500` |
| R-15 | Traceability and reporting | – | `verification/report.py`: build_traceability<br>`verification/runner.py`: run_negative_controls | `CHK-NEG-CONTROL`, `CHK-TRACE` |
| R-16 | MCP integration | – | `agent/mcp_server.py`: MCPServer tools<br>`agent/mcp_smoke.py`: run_smoke | `CHK-MCP-SMOKE` |
| R-17 | AI verification contract | – | `agent/workflow.py`: propose, approve, run_approved, diagnose<br>`simulator/scenarios.py`: validate_scenario | `CHK-AI-OFFLINE` |

## Known traceability limits

- R-07 (anti-windup) has no SIL scenario of its own. It is verified by four unit
  tests. The seeded-defect check confirmed that removing the upward integrator clamp
  is caught by the unit tests but **not** by the SIL suite alone. The same holds for
  accepting a reset while still enabled (R-12).
- R-01 "reproducible build" means: the same commands, a clean strict build with 0
  warnings, and the ABI check. Bit-for-bit reproducibility across machines was not
  tested.
- Implementation links are checked only for the presence of the symbol in the file,
  not for semantic correctness. Correctness is what the tests are for.
