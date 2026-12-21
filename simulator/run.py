"""Closed-loop SIL execution: Python plant <-> compiled C controller.

Timestamp convention for sample k (t_k = k * dt):
  1. apply scheduled commands/events for sample k;
  2. sample plant state at t_k (then apply any measurement overrides);
  3. call the C mc_step() once -> duty_k;
  4. log row k (plant state at t_k, controller inputs/outputs at t_k);
  5. integrate the plant from t_k to t_{k+1} with duty_k held (ZOH).
Every call builds a fresh controller instance and a fresh plant.

CLI:  python -m simulator.run --scenario nominal_step_1500 [--out DIR]
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

from .bridge import FirmwareController, FirmwareLibrary
from .metrics import compute_metrics
from .plant import MotorParams, MotorPlant
from .scenarios import DT_S, compile_schedule, load_curated

CSV_COLUMNS = [
    "t_s", "target_cmd_rpm", "target_eff_rpm", "enabled", "load_torque_nm",
    "rpm_actual", "current_actual_a", "rpm_measured", "current_measured_a",
    "sensor_valid", "reset_requested", "injection_active", "duty", "integrator", "duty_ceiling",
    "state", "fault_flags", "status_flags",
]


def simulate(scenario: dict, firmware: FirmwareLibrary, params: MotorParams | None = None,
             controller_overrides: dict | None = None) -> tuple[dict[str, np.ndarray], dict]:
    params = params or MotorParams()
    ctl = FirmwareController(firmware, controller_overrides)
    if abs(ctl.config["dt_s"] - DT_S) > 1e-9:
        raise ValueError("controller dt_s must equal the SIL sample period")
    dt = DT_S
    sched = compile_schedule(scenario, dt=dt, nominal_load_nm=params.load_torque_nm)
    plant = MotorPlant(params, rpm=float(sched.initial["rpm"]), current_a=float(sched.initial["current_a"]),
                       load_torque_nm=float(sched.initial["load_torque_nm"]))
    n = sched.n
    log = {name: np.zeros(n) for name in CSV_COLUMNS}
    tgt, en, load = sched.target_cmd, sched.enabled, sched.load_nm
    sv, rst = sched.sensor_valid, sched.reset
    rpm_m, rpm_ov = sched.rpm_override_mask, sched.rpm_override
    cur_m, cur_ov = sched.current_override_mask, sched.current_override
    for k in range(n):
        plant.set_load(float(load[k]))
        rpm_true, cur_true = plant.rpm, plant.current
        rpm_meas = float(rpm_ov[k]) if rpm_m[k] else rpm_true
        cur_meas = float(cur_ov[k]) if cur_m[k] else cur_true
        out = ctl.step(float(tgt[k]), rpm_meas, cur_meas, bool(en[k]), bool(sv[k]), bool(rst[k]))
        row = (round(k * dt, 9), tgt[k], out.target_rpm, en[k], load[k], rpm_true, cur_true, rpm_meas,
               cur_meas, sv[k], rst[k], sched.injection_active[k], out.duty, out.integrator, out.duty_ceiling,
               out.state, out.fault_flags, out.status_flags)
        for name, value in zip(CSV_COLUMNS, row):
            log[name][k] = value
        # The plant receives exactly the duty the controller produced (float32
        # from C, widened). The plant rejects anything non-finite or outside
        # [0, 1], so a controller defect cannot be silently corrected here.
        plant.step(float(out.duty), dt)
    metrics = compute_metrics(log, dt, injection_k=sched.injection_k, load_event_k=sched.load_event_k)
    conditions = {
        "dt_s": dt,
        "samples": n,
        "initial": sched.initial,
        "plant_params": params.to_dict(),
        "controller_config": ctl.config,
        "injection_start_s": None if sched.injection_k is None else sched.injection_k * dt,
        "load_event_s": None if sched.load_event_k is None else sched.load_event_k * dt,
    }
    return log, {"metrics": metrics, "conditions": conditions}


def log_digest(log: dict[str, np.ndarray]) -> str:
    h = hashlib.sha256()
    for name in CSV_COLUMNS:
        h.update(name.encode())
        h.update(np.ascontiguousarray(log[name], dtype=np.float64).tobytes())
    return h.hexdigest()


def write_csv(log: dict[str, np.ndarray], path: Path) -> None:
    int_cols = {"enabled", "sensor_valid", "reset_requested", "injection_active", "state",
                "fault_flags", "status_flags"}
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(CSV_COLUMNS)
        cols = [log[c] for c in CSV_COLUMNS]
        for k in range(len(cols[0])):
            writer.writerow([
                str(int(col[k])) if name in int_cols else f"{col[k]:.9g}"
                for name, col in zip(CSV_COLUMNS, cols)
            ])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run one curated SIL scenario (simulation only).")
    ap.add_argument("--scenario", required=True, help="curated scenario id")
    ap.add_argument("--csv", type=Path, help="optional CSV output path")
    args = ap.parse_args(argv)
    curated = {s["id"]: s for s in load_curated()}
    if args.scenario not in curated:
        print(f"unknown scenario {args.scenario!r}; known: {sorted(curated)}", file=sys.stderr)
        return 2
    fw = FirmwareLibrary()
    t0 = time.perf_counter()
    log, result = simulate(curated[args.scenario], fw)
    result["host_runtime_s"] = round(time.perf_counter() - t0, 3)
    if args.csv:
        write_csv(log, args.csv)
    printable: dict[str, Any] = {k: v for k, v in result["metrics"].items()}
    print(json.dumps({"scenario": args.scenario, "metrics": printable,
                      "host_runtime_s": result["host_runtime_s"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
