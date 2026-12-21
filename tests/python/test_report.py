"""The report must never turn missing or failing evidence into PASS."""
from __future__ import annotations

import pytest

from verification.report import _symbol_found, build_traceability

EMPTY = {"unit_tests": None, "suite": None, "pytest": {"available": False}, "build": None,
         "negative_controls": None, "mcp_smoke": None, "ai_workflow": None}


@pytest.mark.req("R-15")
def test_no_evidence_means_not_verified():
    rows = {r["id"]: r for r in build_traceability(dict(EMPTY))}
    assert rows["R-03"]["status"] == "NOT VERIFIED"
    assert rows["R-16"]["status"] == "NOT VERIFIED"
    # CHK-TRACE itself executes and must report the gap, so R-15 cannot pass.
    assert rows["R-15"]["status"] == "FAIL"
    assert not any(r["status"] == "PASS" for r in rows.values())


@pytest.mark.req("R-15")
def test_failing_scenario_fails_its_requirement():
    failing = {"id": "nominal_step_1500", "requirement_ids": ["R-03"], "status": "FAIL",
               "assertions": [{"metric": "final_mae_pct", "op": "<=", "expected": 3.0, "observed": 4.2,
                               "passed": False}]}
    ev = dict(EMPTY, suite={"results": [failing]})
    rows = {r["id"]: r for r in build_traceability(ev)}
    assert rows["R-03"]["status"] == "FAIL"
    assert "final_mae_pct=4.2" in rows["R-03"]["evidence"][0]["detail"]


@pytest.mark.req("R-15")
def test_failing_unit_test_fails_requirement_even_if_scenario_passes():
    ev = dict(EMPTY,
              unit_tests={"tests": [{"id": "UT-PI-01", "name": "x", "requirements": ["R-03"], "result": "FAIL"}]},
              suite={"results": [{"id": "nominal_step_1500", "requirement_ids": ["R-03"], "status": "PASS",
                                  "assertions": []}]})
    rows = {r["id"]: r for r in build_traceability(ev)}
    assert rows["R-03"]["status"] == "FAIL"


@pytest.mark.req("R-15")
def test_implementation_symbol_lookup():
    assert _symbol_found({"file": "simulator/plant.py", "symbol": "MotorPlant.step"})
    assert _symbol_found({"file": "firmware/src/motor_controller.c", "symbol": "mc_step (section 3)"})
    assert not _symbol_found({"file": "simulator/plant.py", "symbol": "MotorPlant.does_not_exist"})
    assert not _symbol_found({"file": "no/such/file.c", "symbol": "mc_step"})
