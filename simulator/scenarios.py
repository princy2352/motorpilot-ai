"""Scenario parsing, strict validation and deterministic schedule compilation.

Event semantics (documented in docs/architecture.md):

* Times are quantized to controller samples: k = round(time_s / dt).
* Commands, enable/disable and load_torque are persistent: they take effect
  at their sample and hold until superseded. Before the first command the
  target is 0 RPM; the drive starts DISABLED until an explicit enable event.
* reset, sensor_invalid, sensor_nonfinite, measured_current_override and
  measured_speed_override are windows: active for samples
  [k, k + max(1, round(duration_s / dt))). Default duration is one sample.
  They expire on their own; nothing persists after the window.
* Simultaneous events are applied in list order (stable sort by time), so a
  later entry wins when two entries set the same input at the same sample.
* Overrides change only what the controller *measures*; the plant state is
  untouched, so injected current is distinguished from plant current.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

import jsonschema
import numpy as np

from .metrics import METRIC_TYPES, STATE_VALUES
from .paths import CURATED_FILE, REQUIREMENTS_FILE, SCHEMA_FILE

DT_S = 0.001
MAX_SCENARIO_BYTES = 32 * 1024
PERSISTENT_EVENTS = {"enable", "disable", "load_torque"}
WINDOW_EVENTS = {"reset", "sensor_invalid", "sensor_nonfinite",
                 "measured_current_override", "measured_speed_override"}
INJECTION_EVENTS = {"sensor_invalid", "sensor_nonfinite",
                    "measured_current_override", "measured_speed_override"}
PROPOSAL_ID_PREFIX = "prop_"
NUMERIC_OPS = {"<=", "<", ">=", ">", "=="}


class ScenarioError(ValueError):
    def __init__(self, diagnostics: list[dict[str, str]]):
        self.diagnostics = diagnostics
        super().__init__("; ".join(f"{d['path']}: {d['message']}" for d in diagnostics))


def _reject_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON number {token!r} is not allowed")


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r}")
        out[key] = value
    return out


def strict_json_loads(text: str, *, max_bytes: int = MAX_SCENARIO_BYTES) -> Any:
    """Parse JSON rejecting NaN/Infinity tokens, duplicate keys and oversize input."""
    if not isinstance(text, str):
        raise ValueError("input must be a JSON string")
    if len(text.encode("utf-8")) > max_bytes:
        raise ValueError(f"input exceeds {max_bytes} bytes")
    return json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_no_duplicates)


@lru_cache(maxsize=1)
def load_schema() -> dict:
    schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    return schema


@lru_cache(maxsize=1)
def known_requirement_ids() -> frozenset[str]:
    data = json.loads(REQUIREMENTS_FILE.read_text(encoding="utf-8"))
    return frozenset(r["id"] for r in data["requirements"])


def _diag(path: str, message: str, code: str) -> dict[str, str]:
    return {"path": path, "message": message, "code": code}


def _all_numbers_finite(node: Any, path: str, out: list[dict[str, str]]) -> None:
    if isinstance(node, float) and not math.isfinite(node):
        out.append(_diag(path, "non-finite number", "nonfinite"))
    elif isinstance(node, dict):
        for k, v in node.items():
            _all_numbers_finite(v, f"{path}.{k}", out)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _all_numbers_finite(v, f"{path}[{i}]", out)


def validate_scenario(obj: Any, *, proposal: bool = False,
                      reserved_ids: set[str] | frozenset[str] = frozenset()) -> list[dict[str, str]]:
    """Return a list of diagnostics; empty means valid. Never executes anything."""
    diags: list[dict[str, str]] = []
    _all_numbers_finite(obj, "$", diags)
    validator = jsonschema.Draft202012Validator(load_schema())
    for err in sorted(validator.iter_errors(obj), key=lambda e: list(e.absolute_path)):
        path = "$" + "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in err.absolute_path)
        diags.append(_diag(path, err.message[:300], "schema"))
    if diags or not isinstance(obj, dict):
        return diags

    sid, duration = obj["id"], float(obj["duration_s"])
    if proposal and not sid.startswith(PROPOSAL_ID_PREFIX):
        diags.append(_diag("$.id", f"proposal ids must start with '{PROPOSAL_ID_PREFIX}'", "id_namespace"))
    if not proposal and sid.startswith(PROPOSAL_ID_PREFIX):
        diags.append(_diag("$.id", f"curated ids must not start with '{PROPOSAL_ID_PREFIX}'", "id_namespace"))
    if sid in reserved_ids:
        diags.append(_diag("$.id", f"id '{sid}' is already registered; existing cases cannot be overwritten",
                           "id_collision"))

    prev = -1.0
    for i, cmd in enumerate(obj["commands"]):
        if cmd["time_s"] >= duration:
            diags.append(_diag(f"$.commands[{i}].time_s", "command time must be < duration_s", "time"))
        if cmd["time_s"] < prev:
            diags.append(_diag(f"$.commands[{i}].time_s", "commands must be in non-decreasing time order",
                               "time_order"))
        prev = cmd["time_s"]
    for i, ev in enumerate(obj["events"]):
        if ev["time_s"] >= duration:
            diags.append(_diag(f"$.events[{i}].time_s", "event time must be < duration_s", "time"))
        if ev["type"] in WINDOW_EVENTS and ev["time_s"] + ev.get("duration_s", DT_S) > duration + 1e-9:
            diags.append(_diag(f"$.events[{i}].duration_s", "event window extends past duration_s", "time"))

    unknown = [r for r in obj["requirement_ids"] if r not in known_requirement_ids()]
    for r in unknown:
        diags.append(_diag("$.requirement_ids", f"unknown requirement id {r}", "requirement"))

    for i, a in enumerate(obj["assertions"]):
        kind, value, op = METRIC_TYPES[a["metric"]], a["value"], a["op"]
        path = f"$.assertions[{i}]"
        if kind == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                diags.append(_diag(path, f"metric {a['metric']} needs a numeric value", "assertion_type"))
            elif op not in NUMERIC_OPS:
                diags.append(_diag(path, f"operator {op} invalid", "assertion_op"))
        elif kind == "bool":
            if not isinstance(value, bool) or op != "==":
                diags.append(_diag(path, f"metric {a['metric']} needs '==' with true/false", "assertion_type"))
        else:
            if op != "==" or value not in STATE_VALUES:
                diags.append(_diag(path, f"final_state needs '==' with one of {sorted(STATE_VALUES)}",
                                   "assertion_type"))
        if a["metric"] == "repeat_identical" and obj.get("repeat_runs", 1) < 2:
            diags.append(_diag(path, "repeat_identical requires repeat_runs >= 2", "assertion_type"))
    return diags


def validate_or_raise(obj: Any, **kwargs: Any) -> dict:
    diags = validate_scenario(obj, **kwargs)
    if diags:
        raise ScenarioError(diags)
    return obj


@dataclass
class Schedule:
    """Per-sample input arrays compiled from a scenario."""

    n: int
    dt: float
    target_cmd: np.ndarray
    enabled: np.ndarray
    load_nm: np.ndarray
    sensor_valid: np.ndarray
    reset: np.ndarray
    rpm_override: np.ndarray  # NaN where no override; use mask arrays below
    rpm_override_mask: np.ndarray
    current_override: np.ndarray
    current_override_mask: np.ndarray
    injection_active: np.ndarray
    injection_k: int | None
    load_event_k: int | None
    initial: dict = field(default_factory=dict)


def _k(time_s: float, dt: float) -> int:
    return int(round(time_s / dt))


def compile_schedule(scn: dict, *, dt: float = DT_S, nominal_load_nm: float = 0.02) -> Schedule:
    n = _k(float(scn["duration_s"]), dt)
    initial = {"rpm": 0.0, "current_a": 0.0, "load_torque_nm": nominal_load_nm}
    initial.update(scn.get("initial", {}))

    target = np.zeros(n)
    for cmd in sorted(scn["commands"], key=lambda c: c["time_s"]):
        target[_k(cmd["time_s"], dt):] = float(cmd["rpm"])

    enabled = np.zeros(n, dtype=bool)
    load = np.full(n, float(initial["load_torque_nm"]))
    sensor_valid = np.ones(n, dtype=bool)
    reset = np.zeros(n, dtype=bool)
    rpm_ovr, rpm_mask = np.zeros(n), np.zeros(n, dtype=bool)
    cur_ovr, cur_mask = np.zeros(n), np.zeros(n, dtype=bool)
    injection = np.zeros(n, dtype=bool)
    injection_k: int | None = None
    load_event_k: int | None = None
    current_load = float(initial["load_torque_nm"])

    events = sorted(enumerate(scn["events"]), key=lambda p: (p[1]["time_s"], p[0]))
    for _, ev in events:
        k = _k(ev["time_s"], dt)
        typ = ev["type"]
        if typ == "enable":
            enabled[k:] = True
        elif typ == "disable":
            enabled[k:] = False
        elif typ == "load_torque":
            load[k:] = float(ev["value_nm"])
            if load_event_k is None and float(ev["value_nm"]) > current_load:
                load_event_k = k
            current_load = float(ev["value_nm"])
        else:
            end = min(n, k + max(1, _k(ev.get("duration_s", dt), dt)))
            sl = slice(k, end)
            if typ == "reset":
                reset[sl] = True
                continue
            if typ == "sensor_invalid":
                sensor_valid[sl] = False
            elif typ == "sensor_nonfinite":
                value = {"nan": math.nan, "inf": math.inf, "-inf": -math.inf}[ev["kind"]]
                if ev["channel"] == "speed":
                    rpm_ovr[sl], rpm_mask[sl] = value, True
                else:
                    cur_ovr[sl], cur_mask[sl] = value, True
            elif typ == "measured_current_override":
                cur_ovr[sl], cur_mask[sl] = float(ev["value_a"]), True
            elif typ == "measured_speed_override":
                rpm_ovr[sl], rpm_mask[sl] = float(ev["value_rpm"]), True
            injection[sl] = True
            if injection_k is None or k < injection_k:
                injection_k = k
    return Schedule(n=n, dt=dt, target_cmd=target, enabled=enabled, load_nm=load,
                    sensor_valid=sensor_valid, reset=reset, rpm_override=rpm_ovr,
                    rpm_override_mask=rpm_mask, current_override=cur_ovr,
                    current_override_mask=cur_mask, injection_active=injection,
                    injection_k=injection_k, load_event_k=load_event_k, initial=initial)


def load_curated() -> list[dict]:
    data = strict_json_loads(CURATED_FILE.read_text(encoding="utf-8"), max_bytes=1024 * 1024)
    scenarios = data["scenarios"]
    seen: set[str] = set()
    for scn in scenarios:
        validate_or_raise(scn)
        if scn["id"] in seen:
            raise ScenarioError([_diag("$.id", f"duplicate curated id {scn['id']}", "id_collision")])
        seen.add(scn["id"])
    return scenarios
