# Requirements traceability matrix

Generated from executed evidence by `python -m verification.report`. ASPICE-*inspired* layout (requirement -> implementation -> test -> observed outcome); no compliance is claimed. Simulation only.

| Req | Title | Status | Implementation (file: symbol) | Evidence executed | Declared but not executed |
|---|---|---|---|---|---|
| R-01 | Reproducible build | **PASS** | `CMakeLists.txt`: motor_controller, test_controller<br>`firmware/src/motor_controller.c`: mc_get_abi_info | 1 unit, 0 SIL, 1 pytest, 1 checks | none |
| R-02 | Safe initial and disabled state | **PASS** | `firmware/src/motor_controller.c`: mc_init, mc_validate_config, mc_step (IDLE branch) | 7 unit, 1 SIL, 3 pytest, 0 checks | none |
| R-03 | Nominal speed tracking | **PASS** | `firmware/src/motor_controller.c`: mc_step (PI law)<br>`firmware/src/motor_controller.c`: mc_default_config (kp, ki) | 2 unit, 1 SIL, 2 pytest, 0 checks | none |
| R-04 | Second speed command | **PASS** | `firmware/src/motor_controller.c`: mc_step (PI law) | 0 unit, 1 SIL, 1 pytest, 0 checks | none |
| R-05 | Step response | **PASS** | `firmware/src/motor_controller.c`: mc_default_config (kp, ki)<br>`simulator/metrics.py`: compute_metrics (settling, overshoot) | 0 unit, 2 SIL, 2 pytest, 0 checks | none |
| R-06 | PWM saturation and command bounds | **PASS** | `firmware/src/motor_controller.c`: mc_condition_command, mc_clampf | 7 unit, 2 SIL, 5 pytest, 0 checks | none |
| R-07 | Anti-windup | **PASS** | `firmware/src/motor_controller.c`: mc_step (section 6c, PI with conditional integration) | 4 unit, 0 SIL, 0 pytest, 0 checks | none |
| R-08 | Soft current limit | **PASS** | `firmware/src/motor_controller.c`: mc_step (section 6b, duty ceiling) | 3 unit, 2 SIL, 1 pytest, 0 checks | none |
| R-09 | Hard overcurrent | **PASS** | `firmware/src/motor_controller.c`: mc_detect_faults | 2 unit, 1 SIL, 7 pytest, 0 checks | none |
| R-10 | Sensor validity | **PASS** | `firmware/src/motor_controller.c`: mc_detect_faults | 5 unit, 2 SIL, 5 pytest, 0 checks | none |
| R-11 | Overspeed | **PASS** | `firmware/src/motor_controller.c`: mc_detect_faults | 2 unit, 1 SIL, 5 pytest, 0 checks | none |
| R-12 | Fault latching and reset | **PASS** | `firmware/src/motor_controller.c`: mc_step (section 3), mc_reset_eligible | 6 unit, 1 SIL, 1 pytest, 0 checks | none |
| R-13 | Load disturbance and stall | **PASS** | `firmware/src/motor_controller.c`: mc_step (section 6a) | 2 unit, 3 SIL, 1 pytest, 0 checks | none |
| R-14 | Numerical reproducibility | **PASS** | `firmware/src/motor_controller.c`: mc_step (no globals)<br>`simulator/plant.py`: MotorPlant.step | 1 unit, 2 SIL, 17 pytest, 0 checks | none |
| R-15 | Traceability and reporting | **PASS** | `verification/report.py`: build_traceability<br>`verification/runner.py`: run_negative_controls | 0 unit, 0 SIL, 8 pytest, 2 checks | none |
| R-16 | MCP integration | **PASS** | `agent/mcp_server.py`: MCPServer tools<br>`agent/mcp_smoke.py`: run_smoke | 0 unit, 0 SIL, 4 pytest, 1 checks | none |
| R-17 | AI verification contract | **PASS** | `agent/workflow.py`: propose, approve, run_approved, diagnose<br>`simulator/scenarios.py`: validate_scenario | 0 unit, 0 SIL, 41 pytest, 1 checks | none |

## Evidence per requirement

### R-01 Reproducible build -- PASS

Acceptance: CMake configure and build exit 0 with -Werror and zero compiler warnings; build manifest lists an existing shared library and unit-test binary; bridge ABI sizes match the library.

- [PASS] unit `UT-ABI-01` -- abi_info_matches_struct_sizes
- [PASS] pytest `test_sil::test_abi_layout_matches_library` -- passed
- [PASS] check `CHK-BUILD` -- exit 0, 0 warnings

### R-02 Safe initial and disabled state -- PASS

Acceptance: duty == 0 and integrator == 0 whenever disabled; RUNNING only with enable == 1 and a positive conditioned target; invalid configuration is rejected.

- [PASS] unit `UT-CFG-01` -- default_config_valid_and_init_idle
- [PASS] unit `UT-CFG-02` -- invalid_configs_rejected
- [PASS] unit `UT-API-01` -- null_and_uninitialized_rejected
- [PASS] unit `UT-EN-01` -- disabled_stays_idle_zero_duty
- [PASS] unit `UT-EN-02` -- explicit_enable_starts_running
- [PASS] unit `UT-EN-03` -- disable_clears_duty_and_integrator
- [PASS] unit `UT-EN-04` -- zero_command_idles_and_resets
- [PASS] sil `disable_during_operation` -- 5 assertions passed
- [PASS] pytest `test_sil::test_invalid_config_rejected_through_bridge` -- passed
- [PASS] pytest `test_sil::test_timestamp_convention_and_zero_order_hold` -- passed
- [PASS] pytest `test_sil::test_curated_suite_passes` -- passed

### R-03 Nominal speed tracking -- PASS

Acceptance: Mean absolute error over the final 0.5 s of a 4 s simulation <= 3 % of target.

- [PASS] unit `UT-PI-01` -- proportional_term_exact
- [PASS] unit `UT-PI-02` -- integral_term_accumulates
- [PASS] sil `nominal_step_1500` -- 7 assertions passed
- [PASS] pytest `test_sil::test_nominal_step_meets_tracking_and_step_targets` -- passed
- [PASS] pytest `test_sil::test_curated_suite_passes` -- passed

### R-04 Second speed command -- PASS

Acceptance: Mean absolute error over the final 0.5 s of a 7 s simulation <= 3 % of the 3000 RPM target.

- [PASS] sil `two_step_1500_3000` -- 6 assertions passed
- [PASS] pytest `test_sil::test_curated_suite_passes` -- passed

### R-05 Step response -- PASS

Acceptance: Settling time into +/-5 % band <= 2 s after each step and overshoot <= 15 % of step amplitude; actual values reported.

- [PASS] sil `nominal_step_1500` -- 7 assertions passed
- [PASS] sil `two_step_1500_3000` -- 6 assertions passed
- [PASS] pytest `test_sil::test_nominal_step_meets_tracking_and_step_targets` -- passed
- [PASS] pytest `test_sil::test_curated_suite_passes` -- passed

### R-06 PWM saturation and command bounds -- PASS

Acceptance: Every logged duty finite and in [0, 1]; effective target never exceeds 3000 RPM; duty == 0 while the conditioned target is zero.

- [PASS] unit `UT-EN-04` -- zero_command_idles_and_resets
- [PASS] unit `UT-CMD-01` -- negative_command_clamped_to_zero
- [PASS] unit `UT-CMD-02` -- excessive_command_clamped_to_max
- [PASS] unit `UT-CMD-03` -- nonfinite_command_faults
- [PASS] unit `UT-CMD-04` -- below_min_command_stops
- [PASS] unit `UT-SAT-01` -- duty_finite_and_bounded_sweep
- [PASS] unit `UT-SAT-02` -- negative_output_saturates_low
- [PASS] sil `nominal_step_1500` -- 7 assertions passed
- [PASS] sil `command_bounds` -- 7 assertions passed
- [PASS] pytest `01]` -- passed
- [PASS] pytest `01]` -- passed
- [PASS] pytest `test_plant::test_plant_rejects_out_of_range_duty[nan]` -- passed
- [PASS] pytest `test_plant::test_plant_rejects_out_of_range_duty[inf]` -- passed
- [PASS] pytest `test_sil::test_curated_suite_passes` -- passed

### R-07 Anti-windup -- PASS

Acceptance: Integrator bounded and frozen during sustained saturation; output leaves saturation on the first sample after the target drops below the measurement; integrator then decreases.

- [PASS] unit `UT-SAT-02` -- negative_output_saturates_low
- [PASS] unit `UT-AW-01` -- antiwindup_integrator_bounded
- [PASS] unit `UT-AW-02` -- antiwindup_recovers_after_target_change
- [PASS] unit `UT-AW-03` -- conditional_integration_rule

### R-08 Soft current limit -- PASS

Acceptance: Under injected measured current between the soft limit and the trip threshold, the current-limit flag is set, duty does not exceed the foldback bound, the integrator does not increase and no fault is latched.

- [PASS] unit `UT-CL-01` -- soft_current_limit_foldback
- [PASS] unit `UT-CL-02` -- soft_current_limit_boundary
- [PASS] unit `UT-CL-03` -- soft_current_limit_release
- [PASS] sil `soft_current_limit` -- 5 assertions passed
- [PASS] sil `locked_rotor_stall` -- 7 assertions passed
- [PASS] pytest `test_sil::test_curated_suite_passes` -- passed

### R-09 Hard overcurrent -- PASS

Acceptance: Fault latency 0 samples after the injected overcurrent; duty == 0 while faulted; current just below the threshold does not trip.

- [PASS] unit `UT-OC-01` -- hard_overcurrent_same_sample
- [PASS] unit `UT-OC-02` -- below_trip_no_fault
- [PASS] sil `hard_overcurrent` -- 6 assertions passed
- [PASS] pytest `test_plant::test_plant_does_not_clamp_current_to_controller_thresholds` -- passed
- [PASS] pytest `test_sil::test_fault_injection_latches_in_same_sample[hard_overcurrent-overcurrent]` -- passed
- [PASS] pytest `test_sil::test_fault_injection_latches_in_same_sample[sensor_dropout-sensor_invalid]` -- passed
- [PASS] pytest `test_sil::test_fault_injection_latches_in_same_sample[sensor_nan_speed-sensor_range]` -- passed
- [PASS] pytest `test_sil::test_fault_injection_latches_in_same_sample[overspeed_override-overspeed]` -- passed
- [PASS] pytest `test_sil::test_measurement_override_does_not_touch_plant_current` -- passed
- [PASS] pytest `test_sil::test_curated_suite_passes` -- passed

### R-10 Sensor validity -- PASS

Acceptance: Fault latency 0 samples for sensor_invalid and non-finite injections; duty == 0 while faulted.

- [PASS] unit `UT-CMD-03` -- nonfinite_command_faults
- [PASS] unit `UT-SNS-01` -- sensor_invalid_flag_faults
- [PASS] unit `UT-SNS-02` -- sensor_nonfinite_faults
- [PASS] unit `UT-SNS-03` -- sensor_implausible_faults
- [PASS] unit `UT-SNS-04` -- faults_detected_while_idle
- [PASS] sil `sensor_dropout` -- 4 assertions passed
- [PASS] sil `sensor_nan_speed` -- 4 assertions passed
- [PASS] pytest `test_sil::test_fault_injection_latches_in_same_sample[hard_overcurrent-overcurrent]` -- passed
- [PASS] pytest `test_sil::test_fault_injection_latches_in_same_sample[sensor_dropout-sensor_invalid]` -- passed
- [PASS] pytest `test_sil::test_fault_injection_latches_in_same_sample[sensor_nan_speed-sensor_range]` -- passed
- [PASS] pytest `test_sil::test_fault_injection_latches_in_same_sample[overspeed_override-overspeed]` -- passed
- [PASS] pytest `test_sil::test_curated_suite_passes` -- passed

### R-11 Overspeed -- PASS

Acceptance: Fault latency 0 samples after the injected overspeed reading; fault remains latched after the reading returns to normal; exactly 3300 RPM does not trip.

- [PASS] unit `UT-OS-01` -- overspeed_trip_latched
- [PASS] unit `UT-OS-02` -- overspeed_boundary_no_trip
- [PASS] sil `overspeed_override` -- 4 assertions passed
- [PASS] pytest `test_sil::test_fault_injection_latches_in_same_sample[hard_overcurrent-overcurrent]` -- passed
- [PASS] pytest `test_sil::test_fault_injection_latches_in_same_sample[sensor_dropout-sensor_invalid]` -- passed
- [PASS] pytest `test_sil::test_fault_injection_latches_in_same_sample[sensor_nan_speed-sensor_range]` -- passed
- [PASS] pytest `test_sil::test_fault_injection_latches_in_same_sample[overspeed_override-overspeed]` -- passed
- [PASS] pytest `test_sil::test_curated_suite_passes` -- passed

### R-12 Fault latching and reset -- PASS

Acceptance: No RUNNING sample between a fault and an accepted reset; ineligible resets are rejected; after an accepted reset RUNNING only follows a new enable rising edge.

- [PASS] unit `UT-LAT-01` -- fault_latched_against_valid_readings
- [PASS] unit `UT-LAT-02` -- reset_rejected_while_enabled
- [PASS] unit `UT-LAT-03` -- reset_rejected_conditions
- [PASS] unit `UT-LAT-04` -- reset_accepted_then_separate_enable
- [PASS] unit `UT-LAT-05` -- reset_ignored_when_not_faulted
- [PASS] unit `UT-LAT-06` -- fault_bits_accumulate_and_clear
- [PASS] sil `fault_latch_reset` -- 7 assertions passed
- [PASS] pytest `test_sil::test_curated_suite_passes` -- passed

### R-13 Load disturbance and stall -- PASS

Acceptance: Moderate load step: no fault, recovery into 5 % band <= 2 s, dip <= 300 RPM. Locked rotor and stalled feedback: stall fault latched, duty within bounds, plant current < 10 A.

- [PASS] unit `UT-STALL-01` -- stall_detection_timing
- [PASS] unit `UT-STALL-02` -- stall_counter_resets_and_disable
- [PASS] sil `load_disturbance` -- 5 assertions passed
- [PASS] sil `locked_rotor_stall` -- 7 assertions passed
- [PASS] sil `stalled_feedback` -- 5 assertions passed
- [PASS] pytest `test_sil::test_curated_suite_passes` -- passed

### R-14 Numerical reproducibility -- PASS

Acceptance: Repeated runs bit-identical (log digest equal); all logged values finite on valid runs; plant RK4 converged (10 vs 100 substeps within tolerance).

- [PASS] unit `UT-DET-01` -- deterministic_replay_bit_identical
- [PASS] sil `nominal_step_1500` -- 7 assertions passed
- [PASS] sil `repeat_determinism` -- 2 assertions passed
- [PASS] pytest `test_plant::test_default_parameters_valid_and_documented_time_constants` -- passed
- [PASS] pytest `test_plant::test_rejects_nonfinite_or_nonphysical_parameters[vbus_v-nan]` -- passed
- [PASS] pytest `0]` -- passed
- [PASS] pytest `001]` -- passed
- [PASS] pytest `test_plant::test_rejects_nonfinite_or_nonphysical_parameters[ke_v_per_rad_s-inf]` -- passed
- [PASS] pytest `0]` -- passed
- [PASS] pytest `1]` -- passed
- [PASS] pytest `01]` -- passed
- [PASS] pytest `test_plant::test_rejects_nonfinite_or_nonphysical_parameters[substeps-0]` -- passed
- [PASS] pytest `test_plant::test_rejects_nonfinite_or_nonphysical_parameters[substeps-5000]` -- passed
- [PASS] pytest `025]` -- passed
- [PASS] pytest `test_plant::test_steady_state_matches_analytic_solution` -- passed
- [PASS] pytest `test_plant::test_rk4_substeps_converged` -- passed
- [PASS] pytest `test_plant::test_projection_prevents_reverse_rotation_and_current` -- passed
- [PASS] pytest `test_plant::test_deterministic_integration` -- passed
- [PASS] pytest `test_sil::test_repeated_runs_bit_identical_and_fresh_state` -- passed
- [PASS] pytest `test_sil::test_curated_suite_passes` -- passed

### R-15 Traceability and reporting -- PASS

Acceptance: Traceability matrix has at least one executed test per requirement or reports the gap; negative-control scenarios with intentionally wrong expectations are reported as failing.

- [PASS] pytest `test_report::test_no_evidence_means_not_verified` -- passed
- [PASS] pytest `test_report::test_failing_scenario_fails_its_requirement` -- passed
- [PASS] pytest `test_report::test_failing_unit_test_fails_requirement_even_if_scenario_passes` -- passed
- [PASS] pytest `test_report::test_implementation_symbol_lookup` -- passed
- [PASS] pytest `test_schema::test_every_requirement_has_tests_and_known_predicate_metrics` -- passed
- [PASS] pytest `test_schema::test_curated_thresholds_not_looser_than_requirement_predicates` -- passed
- [PASS] pytest `test_sil::test_verifier_rejects_incorrect_expectation` -- passed
- [PASS] pytest `test_sil::test_negative_controls_all_rejected` -- passed
- [PASS] check `CHK-NEG-CONTROL` -- 3 of 3 wrong expectations rejected
- [PASS] check `CHK-TRACE` -- every requirement has executed evidence

### R-16 MCP integration -- PASS

Acceptance: Protocol-level smoke test passes: tools/list includes all required tools; build_firmware, run_unit_tests, run_scenario, get_verification_results and validate_proposed_scenario return structured content; invalid arguments return errors.

- [PASS] pytest `test_mcp::test_tools_listed_with_typed_schemas` -- passed
- [PASS] pytest `test_mcp::test_scenario_round_trip_and_results` -- passed
- [PASS] pytest `test_mcp::test_errors_are_typed_and_nothing_unregistered_runs` -- passed
- [PASS] pytest `test_mcp::test_requirements_tool_returns_versioned_set` -- passed
- [PASS] check `CHK-MCP-SMOKE` -- 14 protocol checks passed

### R-17 AI verification contract -- PASS

Acceptance: Offline workflow: invalid proposals rejected with diagnostics; unapproved proposal execution refused by the MCP tool; approved scenarios executed with evidence; failures diagnosed with cited evidence.

- [PASS] pytest `test_schema::test_valid_proposal_accepted` -- passed
- [PASS] pytest `test_schema::test_invalid_proposals_rejected[unknown top-level field-<lambda>-schema]` -- passed
- [PASS] pytest `test_schema::test_invalid_proposals_rejected[unknown event type-<lambda>-schema]` -- passed
- [PASS] pytest `test_schema::test_invalid_proposals_rejected[extra event field-<lambda>-schema]` -- passed
- [PASS] pytest `test_schema::test_invalid_proposals_rejected[event at/after end-<lambda>-time]` -- passed
- [PASS] pytest `test_schema::test_invalid_proposals_rejected[window past end-<lambda>-time]` -- passed
- [PASS] pytest `test_schema::test_invalid_proposals_rejected[duration too long-<lambda>-schema]` -- passed
- [PASS] pytest `test_schema::test_invalid_proposals_rejected[too many events-<lambda>-schema]` -- passed
- [PASS] pytest `test_schema::test_invalid_proposals_rejected[too many commands-<lambda>-schema]` -- passed
- [PASS] pytest `test_schema::test_invalid_proposals_rejected[commands out of order-<lambda>-time_order]` -- passed
- [PASS] pytest `test_schema::test_invalid_proposals_rejected[unknown metric-<lambda>-schema]` -- passed
- [PASS] pytest `test_schema::test_invalid_proposals_rejected[bool metric with <=-<lambda>-assertion_type]` -- passed
- [PASS] pytest `test_schema::test_invalid_proposals_rejected[string state invalid-<lambda>-assertion_type]` -- passed
- [PASS] pytest `test_schema::test_invalid_proposals_rejected[unknown requirement-<lambda>-requirement]` -- passed
- [PASS] pytest `test_schema::test_invalid_proposals_rejected[missing prop_ prefix-<lambda>-id_namespace]` -- passed
- [PASS] pytest `test_schema::test_invalid_proposals_rejected[collides with curated id-<lambda>-id_collision]` -- passed
- [PASS] pytest `test_schema::test_invalid_proposals_rejected[path traversal id-<lambda>-schema]` -- passed
- [PASS] pytest `test_schema::test_invalid_proposals_rejected[repeat metric without repeats-<lambda>-assertion_type]` -- passed
- [PASS] pytest `test_schema::test_invalid_proposals_rejected[load out of range-<lambda>-schema]` -- passed
- [PASS] pytest `test_schema::test_strict_json_rejects_nonfinite_duplicates_and_oversize[{"duration_s": NaN}]` -- passed
- [PASS] pytest `test_schema::test_strict_json_rejects_nonfinite_duplicates_and_oversize[{"duration_s": Infinity}]` -- passed
- [PASS] pytest `test_schema::test_strict_json_rejects_nonfinite_duplicates_and_oversize[{"a": 1, "a": 2}]` -- passed
- [PASS] pytest `test_schema::test_strict_json_rejects_nonfinite_duplicates_and_oversize[text3]` -- passed
- [PASS] pytest `test_schema::test_strict_json_rejects_nonfinite_duplicates_and_oversize[[1, 2]` -- passed
- [PASS] pytest `test_sil::test_runner_refuses_unregistered_scenarios` -- passed
- [PASS] pytest `test_workflow::test_extract_proposals_handles_reasoning_and_fences` -- passed
- [PASS] pytest `test_workflow::test_extract_proposals_rejects_bad_batches[no json here]` -- passed
- [PASS] pytest `test_workflow::test_extract_proposals_rejects_bad_batches[text1]` -- passed
- [PASS] pytest `test_workflow::test_extract_proposals_rejects_bad_batches[{"proposals": [{"x": NaN}]}]` -- passed
- [PASS] pytest `test_workflow::test_extract_proposals_rejects_bad_batches[{"proposals": [], "exec": "ls"}]` -- passed
- [PASS] pytest `test_workflow::test_llm_adapter_refuses_non_loopback_hosts` -- passed
- [PASS] pytest `test_workflow::test_approval_requires_typed_confirmation` -- passed
- [PASS] pytest `test_workflow::test_scripted_approval_forbidden_in_main_workspace` -- passed
- [PASS] pytest `test_workflow::test_tampered_approved_scenario_is_rejected` -- passed
- [PASS] pytest `79-reqs0-expectation_stricter_than_requirement]` -- passed
- [PASS] pytest `5-reqs1-possible_firmware_nonconformance]` -- passed
- [PASS] pytest `0-reqs2-unmapped_expectation]` -- passed
- [PASS] pytest `0-None-reqs3-metric_unavailable]` -- passed
- [PASS] pytest `test_workflow::test_grounding_drops_fabricated_values` -- passed
- [PASS] pytest `test_workflow::test_offline_demo_end_to_end` -- passed
- [PASS] pytest `test_workflow::test_review_notes_flag_unreachable_expectations_without_side_effects` -- passed
- [PASS] check `CHK-AI-OFFLINE` -- 6 workflow checks passed
