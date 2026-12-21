"""Metric definitions and computation for SIL logs.

Definitions (all computed from the logged simulation, never from model text):

* Active reference r[k] = effective controller target (conditioned by the C
  code) while enabled and not FAULT, else 0. A "step" starts at every sample
  where r changes; its window runs until the next change or the run end.
* Settling time of a step with r > 0: time from the step until the plant RPM
  enters, and then stays within, +/-5 % of r for the rest of the window.
  If the last sample of the window is outside the band, the step is
  unsettled (None).
* Overshoot of a step: peak excursion beyond r in the step direction as a
  percentage of the step amplitude |r - rpm_at_step|.
* final_mae_*: mean |r - rpm| over the final 0.5 s; None unless r is constant
  and > 0 throughout that window. Zero targets are excluded from % metrics.
* Tracking MAE/RMSE: over samples with r > 0.
* Fault latency: first FAULT sample index minus first fault-injection sample
  index (0 means the fault was latched in the same controller invocation).
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from .bridge import FAULT_BITS, STATE_FAULT, STATE_NAMES, STATE_RUNNING, STATUS_BITS

SETTLING_BAND = 0.05
FINAL_WINDOW_S = 0.5

# Allowlisted metrics and their value types (mirrored in the scenario schema).
METRIC_TYPES: dict[str, str] = {
    "mae_rpm": "number",
    "rmse_rpm": "number",
    "final_mae_rpm": "number",
    "final_mae_pct": "number",
    "max_overshoot_pct": "number",
    "max_settling_time_s": "number",
    "unsettled_steps": "number",
    "peak_current_a": "number",
    "peak_rpm": "number",
    "final_rpm": "number",
    "final_duty": "number",
    "max_duty": "number",
    "fault_samples": "number",
    "first_fault_time_s": "number",
    "fault_latency_samples": "number",
    "current_limit_samples": "number",
    "cmd_clamped_samples": "number",
    "max_target_eff_rpm": "number",
    "reset_accepted_count": "number",
    "reset_rejected_count": "number",
    "max_duty_while_faulted": "number",
    "max_duty_while_disabled": "number",
    "max_integrator_while_disabled": "number",
    "max_duty_while_target_zero": "number",
    "disturbance_dip_rpm": "number",
    "disturbance_recovery_s": "number",
    "nonfinite_samples": "number",
    "duty_bounds_ok": "bool",
    "all_finite": "bool",
    "repeat_identical": "bool",
    "fault_seen_sensor_invalid": "bool",
    "fault_seen_sensor_range": "bool",
    "fault_seen_overcurrent": "bool",
    "fault_seen_overspeed": "bool",
    "fault_seen_command_invalid": "bool",
    "fault_seen_stall": "bool",
    "running_after_fault_before_reset": "bool",
    "running_after_reset_before_enable": "bool",
    "final_state": "string",
}

METRIC_UNITS: dict[str, str] = {
    "mae_rpm": "RPM", "rmse_rpm": "RPM", "final_mae_rpm": "RPM", "final_mae_pct": "% of target",
    "max_overshoot_pct": "% of step", "max_settling_time_s": "s", "unsettled_steps": "steps",
    "peak_current_a": "A (plant)", "peak_rpm": "RPM (plant)", "final_rpm": "RPM (plant)",
    "final_duty": "fraction", "max_duty": "fraction", "fault_samples": "samples",
    "first_fault_time_s": "s", "fault_latency_samples": "samples",
    "current_limit_samples": "samples", "cmd_clamped_samples": "samples",
    "max_target_eff_rpm": "RPM", "reset_accepted_count": "count", "reset_rejected_count": "count",
    "max_duty_while_faulted": "fraction", "max_duty_while_disabled": "fraction",
    "max_integrator_while_disabled": "fraction", "max_duty_while_target_zero": "fraction",
    "disturbance_dip_rpm": "RPM", "disturbance_recovery_s": "s", "nonfinite_samples": "samples",
}

STATE_VALUES = set(STATE_NAMES.values())


def _f(x: Any) -> float | None:
    """JSON-safe float (None for missing/non-finite)."""
    if x is None:
        return None
    x = float(x)
    return x if math.isfinite(x) else None


def _settle_index(err_ok: np.ndarray) -> int | None:
    """Index (relative) from which err_ok stays True to the end, else None."""
    if err_ok.size == 0 or not err_ok[-1]:
        return None
    bad = np.flatnonzero(~err_ok)
    return 0 if bad.size == 0 else int(bad[-1]) + 1


def step_windows(ref: np.ndarray) -> list[tuple[int, int]]:
    n = ref.size
    if n == 0:
        return []
    changes = [0] + [int(k) for k in np.flatnonzero(np.diff(ref) != 0.0) + 1]
    bounds = changes + [n]
    return [(bounds[i], bounds[i + 1]) for i in range(len(changes))]


def compute_metrics(log: dict[str, np.ndarray], dt: float, *, injection_k: int | None,
                    load_event_k: int | None) -> dict[str, Any]:
    t = log["t_s"]
    n = t.size
    rpm, cur, duty = log["rpm_actual"], log["current_actual_a"], log["duty"]
    integ, state = log["integrator"], log["state"].astype(np.int64)
    faults, status = log["fault_flags"].astype(np.int64), log["status_flags"].astype(np.int64)
    enabled, target_eff = log["enabled"].astype(bool), log["target_eff_rpm"]
    ref = np.where(enabled & (state != STATE_FAULT), target_eff, 0.0)

    m: dict[str, Any] = {}
    active = ref > 0.0
    if active.any():
        err = ref[active] - rpm[active]
        m["mae_rpm"] = _f(np.mean(np.abs(err)))
        m["rmse_rpm"] = _f(np.sqrt(np.mean(err ** 2)))
    else:
        m["mae_rpm"] = m["rmse_rpm"] = None

    w = max(1, int(round(FINAL_WINDOW_S / dt)))
    final_ref = ref[-w:]
    if final_ref.size == w and final_ref[0] > 0.0 and np.all(final_ref == final_ref[0]):
        mae = float(np.mean(np.abs(final_ref - rpm[-w:])))
        m["final_mae_rpm"] = _f(mae)
        m["final_mae_pct"] = _f(100.0 * mae / float(final_ref[0]))
    else:
        m["final_mae_rpm"] = m["final_mae_pct"] = None

    steps = []
    for ks, ke in step_windows(ref):
        target = float(ref[ks])
        if target <= 0.0:
            continue
        seg = rpm[ks:ke]
        start = float(rpm[ks])
        if target > start:
            over = max(0.0, float(seg.max()) - target) / (target - start) * 100.0
        elif target < start:
            over = max(0.0, target - float(seg.min())) / (start - target) * 100.0
        else:
            over = 0.0
        idx = _settle_index(np.abs(seg - target) <= SETTLING_BAND * target)
        steps.append({
            "t_s": _f(t[ks]), "from_rpm": _f(start), "to_rpm": _f(target),
            "window_s": _f((ke - ks) * dt), "overshoot_pct": _f(over),
            "settling_time_s": None if idx is None else _f(idx * dt),
        })
    m["steps"] = steps
    m["max_overshoot_pct"] = _f(max(s["overshoot_pct"] for s in steps)) if steps else None
    unsettled = sum(1 for s in steps if s["settling_time_s"] is None)
    m["unsettled_steps"] = unsettled
    m["max_settling_time_s"] = (
        _f(max(s["settling_time_s"] for s in steps)) if steps and unsettled == 0 else None)

    m["peak_current_a"] = _f(np.max(cur)) if n else None
    m["peak_rpm"] = _f(np.max(rpm)) if n else None
    m["final_rpm"] = _f(rpm[-1]) if n else None
    m["final_duty"] = _f(duty[-1]) if n else None
    m["max_duty"] = _f(np.nanmax(duty)) if n else None

    is_fault = state == STATE_FAULT
    m["fault_samples"] = int(is_fault.sum())
    fault_idx = np.flatnonzero(is_fault)
    first_fault = int(fault_idx[0]) if fault_idx.size else None
    m["first_fault_time_s"] = _f(t[first_fault]) if first_fault is not None else None
    m["fault_latency_samples"] = (
        first_fault - injection_k if first_fault is not None and injection_k is not None else None)

    m["current_limit_samples"] = int(((status & STATUS_BITS["current_limit"]) != 0).sum())
    m["cmd_clamped_samples"] = int(((status & STATUS_BITS["cmd_clamped"]) != 0).sum())
    m["max_target_eff_rpm"] = _f(np.max(target_eff)) if n else None
    accepted = np.flatnonzero((status & STATUS_BITS["reset_accepted"]) != 0)
    m["reset_accepted_count"] = int(accepted.size)
    m["reset_rejected_count"] = int(((status & STATUS_BITS["reset_rejected"]) != 0).sum())

    def masked_max(values: np.ndarray, mask: np.ndarray) -> float | None:
        return _f(np.max(values[mask])) if mask.any() else None

    m["max_duty_while_faulted"] = masked_max(duty, is_fault)
    m["max_duty_while_disabled"] = masked_max(duty, ~enabled)
    m["max_integrator_while_disabled"] = masked_max(integ, ~enabled)
    m["max_duty_while_target_zero"] = masked_max(duty, target_eff == 0.0)

    m["disturbance_dip_rpm"] = m["disturbance_recovery_s"] = None
    if load_event_k is not None and ref[load_event_k] > 0.0:
        ke = next((e for s, e in step_windows(ref) if s <= load_event_k < e), n)
        target = float(ref[load_event_k])
        seg = rpm[load_event_k:ke]
        m["disturbance_dip_rpm"] = _f(max(0.0, float(np.max(target - seg))))
        idx = _settle_index(np.abs(seg - target) <= SETTLING_BAND * target)
        m["disturbance_recovery_s"] = None if idx is None else _f(idx * dt)

    stacked = np.vstack([rpm, cur, duty, integ, target_eff])
    nonfinite = ~np.all(np.isfinite(stacked), axis=0)
    m["nonfinite_samples"] = int(nonfinite.sum())
    m["all_finite"] = bool(m["nonfinite_samples"] == 0)
    m["duty_bounds_ok"] = bool(np.all(np.isfinite(duty) & (duty >= 0.0) & (duty <= 1.0)))

    for name, bit in FAULT_BITS.items():
        m[f"fault_seen_{name}"] = bool(np.any((faults & bit) != 0))

    if first_fault is not None:
        later_resets = accepted[accepted > first_fault]
        end = int(later_resets[0]) if later_resets.size else n
        m["running_after_fault_before_reset"] = bool(np.any(state[first_fault:end] == STATE_RUNNING))
    else:
        m["running_after_fault_before_reset"] = False

    restarted_without_enable = False
    en_int = enabled.astype(np.int8)
    for r in accepted:
        running_after = np.flatnonzero(state[r + 1:] == STATE_RUNNING)
        if running_after.size == 0:
            continue
        q = int(r) + 1 + int(running_after[0])
        rising = np.flatnonzero(np.diff(en_int[r:q + 1]) == 1)
        if enabled[r] or rising.size == 0:
            restarted_without_enable = True
    m["running_after_reset_before_enable"] = restarted_without_enable
    m["final_state"] = STATE_NAMES.get(int(state[-1]), "UNKNOWN") if n else None
    m["repeat_identical"] = None  # filled by the runner when repeat_runs > 1
    return m


def evaluate_assertion(metrics: dict[str, Any], assertion: dict[str, Any]) -> dict[str, Any]:
    name, op, expected = assertion["metric"], assertion["op"], assertion["value"]
    observed = metrics.get(name)
    passed = False
    reason = ""
    if observed is None:
        reason = "metric unavailable (null) for this run"
    elif METRIC_TYPES.get(name) == "number":
        if isinstance(expected, bool) or not isinstance(expected, (int, float)):
            reason = "numeric metric compared with non-number"
        else:
            o, e = float(observed), float(expected)
            passed = {"<=": o <= e, "<": o < e, ">=": o >= e, ">": o > e,
                      "==": math.isclose(o, e, rel_tol=0.0, abs_tol=1e-9)}[op]
    else:
        if op != "==":
            reason = f"operator {op} not valid for {METRIC_TYPES.get(name)} metric"
        else:
            passed = observed == expected and type(observed) is type(expected)
    if not passed and not reason:
        reason = f"observed {observed!r} does not satisfy {op} {expected!r}"
    return {"metric": name, "op": op, "expected": expected, "observed": observed,
            "unit": METRIC_UNITS.get(name, ""), "passed": bool(passed),
            **({"reason": reason} if not passed else {}),
            **({"note": assertion["note"]} if "note" in assertion else {})}
