"""SIL integration tests: compiled C controller + Python plant via ctypes."""
from __future__ import annotations

import copy
import ctypes

import numpy as np
import pytest

from simulator import bridge
from simulator.run import log_digest, simulate
from simulator.scenarios import load_curated
from verification import runner

CURATED = {s["id"]: s for s in load_curated()}


@pytest.mark.req("R-01")
def test_abi_layout_matches_library(firmware):
    assert firmware.abi == {
        "abi_version": bridge.ABI_VERSION,
        "sizeof_config": ctypes.sizeof(bridge.MotorConfig),
        "sizeof_controller": ctypes.sizeof(bridge.MotorController),
        "sizeof_input": ctypes.sizeof(bridge.MotorInput),
        "sizeof_output": ctypes.sizeof(bridge.MotorOutput),
    }
    assert len(firmware.sha256) == 64 and firmware.loaded_path.is_file()


@pytest.mark.req("R-02")
def test_invalid_config_rejected_through_bridge(firmware):
    assert firmware.validate_config(firmware.default_config()) == bridge.MC_OK
    with pytest.raises(bridge.BridgeError):
        bridge.FirmwareController(firmware, {"max_duty": 1.5})
    with pytest.raises(bridge.BridgeError):
        bridge.FirmwareController(firmware, {"not_a_field": 1.0})


@pytest.mark.req("R-03", "R-05")
def test_nominal_step_meets_tracking_and_step_targets(firmware):
    _, res = simulate(CURATED["nominal_step_1500"], firmware)
    m = res["metrics"]
    assert m["final_mae_pct"] <= 3.0
    assert m["max_settling_time_s"] <= 2.0
    assert m["max_overshoot_pct"] <= 15.0
    assert m["fault_samples"] == 0 and m["all_finite"]


@pytest.mark.req("R-02")
def test_timestamp_convention_and_zero_order_hold(firmware):
    log, _ = simulate(CURATED["nominal_step_1500"], firmware)
    t = log["t_s"]
    assert t[0] == 0.0 and np.allclose(np.diff(t), 0.001)
    # Row 0 logs the plant at t=0 (at rest) and the duty computed from it;
    # that duty moves the plant only from row 1 onward.
    assert log["rpm_actual"][0] == 0.0 and log["duty"][0] > 0.0
    assert log["current_actual_a"][1] > 0.0


@pytest.mark.req("R-09", "R-10", "R-11")
@pytest.mark.parametrize("scenario_id,fault", [
    ("hard_overcurrent", "overcurrent"), ("sensor_dropout", "sensor_invalid"),
    ("sensor_nan_speed", "sensor_range"), ("overspeed_override", "overspeed"),
])
def test_fault_injection_latches_in_same_sample(firmware, scenario_id, fault):
    log, res = simulate(CURATED[scenario_id], firmware)
    m = res["metrics"]
    k = int(round(res["conditions"]["injection_start_s"] / 0.001))
    assert m["fault_latency_samples"] == 0
    assert m[f"fault_seen_{fault}"]
    assert log["duty"][k] == 0.0 and log["duty"][k - 1] > 0.0
    assert np.all(log["duty"][k:] == 0.0) and m["final_state"] == "FAULT"


@pytest.mark.req("R-09")
def test_measurement_override_does_not_touch_plant_current(firmware):
    log, res = simulate(CURATED["hard_overcurrent"], firmware)
    k = int(round(res["conditions"]["injection_start_s"] / 0.001))
    assert log["current_measured_a"][k] == pytest.approx(10.5)
    assert log["current_actual_a"][k] < 6.0


@pytest.mark.req("R-14")
def test_repeated_runs_bit_identical_and_fresh_state(firmware):
    first, _ = simulate(CURATED["two_step_1500_3000"], firmware)
    simulate(CURATED["fault_latch_reset"], firmware)  # must not leak state into the next run
    second, _ = simulate(CURATED["two_step_1500_3000"], firmware)
    assert log_digest(first) == log_digest(second)


@pytest.mark.req("R-02", "R-03", "R-04", "R-05", "R-06", "R-08", "R-09", "R-10", "R-11", "R-12", "R-13", "R-14")
def test_curated_suite_passes(firmware):
    doc = runner.run_suite(firmware=firmware)
    failed = {r["id"]: [a for a in r["assertions"] if not a["passed"]] or r["error"]
              for r in doc["results"] if r["status"] != "PASS"}
    assert not failed, failed
    assert doc["summary"]["scenarios"] >= 10


@pytest.mark.req("R-15")
def test_verifier_rejects_incorrect_expectation(firmware):
    wrong = copy.deepcopy(CURATED["nominal_step_1500"])
    wrong["assertions"] = [{"metric": "final_mae_pct", "op": "<=", "value": 1e-6}]
    res = runner.execute_scenario(wrong, firmware, None)
    assert res["status"] == "FAIL"
    assert res["assertions"][0]["passed"] is False and "observed" in res["assertions"][0]["reason"]


@pytest.mark.req("R-15")
def test_negative_controls_all_rejected(firmware):
    res = runner.run_negative_controls(firmware)
    assert res["all_rejected"] and len(res["controls"]) >= 3


@pytest.mark.req("R-17")
def test_runner_refuses_unregistered_scenarios(firmware):
    with pytest.raises(KeyError):
        runner.run_registered("prop_never_approved", firmware=firmware)
    with pytest.raises(ValueError):
        runner.run_dir_for("../../etc")
