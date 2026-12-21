"""Scenario schema / semantic validation and requirement-set consistency."""
from __future__ import annotations

import copy
import json

import pytest

from simulator.metrics import METRIC_TYPES, evaluate_assertion
from simulator.scenarios import load_curated, load_schema, strict_json_loads, validate_scenario
from simulator.paths import REQUIREMENTS_FILE

CURATED = load_curated()
CURATED_IDS = frozenset(s["id"] for s in CURATED)
REQS = json.loads(REQUIREMENTS_FILE.read_text())["requirements"]

VALID = {
    "schema_version": 1, "id": "prop_example_case", "title": "Example proposal", "duration_s": 3.0,
    "commands": [{"time_s": 0.0, "rpm": 1200}], "events": [{"time_s": 0.0, "type": "enable"}],
    "assertions": [{"metric": "final_mae_pct", "op": "<=", "value": 3.0}], "requirement_ids": ["R-03"],
}


def codes(obj, **kw):
    return {d["code"] for d in validate_scenario(obj, proposal=True, reserved_ids=CURATED_IDS, **kw)}


def mutate(fn):
    obj = copy.deepcopy(VALID)
    fn(obj)
    return obj


@pytest.mark.req("R-17")
def test_valid_proposal_accepted():
    assert validate_scenario(VALID, proposal=True, reserved_ids=CURATED_IDS) == []


@pytest.mark.req("R-17")
@pytest.mark.parametrize("name,fn,expected", [
    ("unknown top-level field", lambda o: o.update(run_shell="ls"), "schema"),
    ("unknown event type", lambda o: o["events"].append({"time_s": 1, "type": "flash_mcu"}), "schema"),
    ("extra event field", lambda o: o["events"].append({"time_s": 1, "type": "disable", "cmd": "x"}), "schema"),
    ("event at/after end", lambda o: o["events"].append({"time_s": 3.0, "type": "disable"}), "time"),
    ("window past end", lambda o: o["events"].append({"time_s": 2.9, "type": "sensor_invalid", "duration_s": 0.5}), "time"),
    ("duration too long", lambda o: o.update(duration_s=500), "schema"),
    ("too many events", lambda o: o.update(events=[{"time_s": 0.0, "type": "enable"}] * 51), "schema"),
    ("too many commands", lambda o: o.update(commands=[{"time_s": 0.0, "rpm": 1}] * 21), "schema"),
    ("commands out of order", lambda o: o.update(commands=[{"time_s": 1, "rpm": 1}, {"time_s": 0, "rpm": 2}]), "time_order"),
    ("unknown metric", lambda o: o["assertions"].append({"metric": "secret", "op": "<=", "value": 1}), "schema"),
    ("bool metric with <=", lambda o: o["assertions"].append({"metric": "all_finite", "op": "<=", "value": 1}), "assertion_type"),
    ("string state invalid", lambda o: o["assertions"].append({"metric": "final_state", "op": "==", "value": "OK"}), "assertion_type"),
    ("unknown requirement", lambda o: o.update(requirement_ids=["R-99"]), "requirement"),
    ("missing prop_ prefix", lambda o: o.update(id="my_case"), "id_namespace"),
    ("collides with curated id", lambda o: o.update(id="nominal_step_1500"), "id_collision"),
    ("path traversal id", lambda o: o.update(id="../../etc/passwd"), "schema"),
    ("repeat metric without repeats", lambda o: o["assertions"].append({"metric": "repeat_identical", "op": "==", "value": True}), "assertion_type"),
    ("load out of range", lambda o: o["events"].append({"time_s": 1, "type": "load_torque", "value_nm": 5}), "schema"),
])
def test_invalid_proposals_rejected(name, fn, expected):
    assert expected in codes(mutate(fn)), name


@pytest.mark.req("R-17")
@pytest.mark.parametrize("text", [
    '{"duration_s": NaN}', '{"duration_s": Infinity}', '{"a": 1, "a": 2}', "x" * 40000, "[1, 2",
])
def test_strict_json_rejects_nonfinite_duplicates_and_oversize(text):
    with pytest.raises(ValueError):
        strict_json_loads(text)


def test_schema_metric_enum_matches_metric_catalogue():
    enum = set(load_schema()["$defs"]["metric"]["enum"])
    assert enum == set(METRIC_TYPES)


@pytest.mark.req("R-15")
def test_every_requirement_has_tests_and_known_predicate_metrics():
    assert [r["id"] for r in REQS] == [f"R-{i:02d}" for i in range(1, 18)]
    scenario_ids = {s["id"] for s in CURATED}
    for r in REQS:
        assert r["tests"], r["id"]
        for p in r["predicates"]:
            assert p["metric"] in METRIC_TYPES
        for t in r["tests"]:
            assert t.startswith(("UT-", "CHK-")) or t in scenario_ids, (r["id"], t)


@pytest.mark.req("R-15")
def test_curated_thresholds_not_looser_than_requirement_predicates():
    """Guard against silently loosening a curated expectation below its requirement."""
    preds = {r["id"]: r["predicates"] for r in REQS}
    for scn in CURATED:
        for a in scn["assertions"]:
            for rid in scn["requirement_ids"]:
                for p in preds[rid]:
                    if p["metric"] != a["metric"] or isinstance(p["value"], bool):
                        continue
                    if p["op"] in {"<=", "<"} and a["op"] in {"<=", "<"}:
                        assert a["value"] <= p["value"], (scn["id"], a, p)
                    if p["op"] == "==" and a["op"] == "==":
                        assert a["value"] == p["value"], (scn["id"], a, p)


def test_evaluate_assertion_null_metric_fails():
    res = evaluate_assertion({"max_settling_time_s": None}, {"metric": "max_settling_time_s", "op": "<=", "value": 2})
    assert res["passed"] is False and "unavailable" in res["reason"]
