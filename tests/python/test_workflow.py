"""AI-workflow contract tests: parsing, approval gate, tamper detection, diagnosis, grounding."""
from __future__ import annotations

import json
import shutil

import anyio
import pytest

from agent import workflow
from agent.llm import OllamaClient
from agent.validate import ProposalFormatError, extract_proposals
from simulator.paths import ARTIFACTS_DIR
from verification.registry import load_approved, scenario_sha256

pytestmark = pytest.mark.req("R-17")

SCN = {
    "schema_version": 1, "id": "prop_unit_case", "title": "Unit case", "duration_s": 2.0,
    "commands": [{"time_s": 0.0, "rpm": 1000}], "events": [{"time_s": 0.0, "type": "enable"}],
    "assertions": [{"metric": "fault_samples", "op": "==", "value": 0}], "requirement_ids": ["R-03"],
}


def test_extract_proposals_handles_reasoning_and_fences():
    text = "<think>plan</think>\n```json\n" + json.dumps({"proposals": [SCN]}) + "\n```"
    assert extract_proposals(text) == [SCN]


@pytest.mark.parametrize("text", ["no json here", json.dumps({"proposals": [SCN] * 9}),
                                  '{"proposals": [{"x": NaN}]}', json.dumps({"proposals": [], "exec": "ls"})])
def test_extract_proposals_rejects_bad_batches(text):
    with pytest.raises(ProposalFormatError):
        extract_proposals(text)


def test_llm_adapter_refuses_non_loopback_hosts():
    with pytest.raises(ValueError):
        OllamaClient(host="https://api.example.com")


@pytest.fixture()
def temp_workspace(tmp_path_factory):
    root = ARTIFACTS_DIR / "test_tmp" / tmp_path_factory.mktemp("ws").name
    ws = workflow.Workspace("demo", root, root / "approved")
    ws.pending.mkdir(parents=True)
    ws.registry.mkdir(parents=True)
    wrapper = {"proposal": {"batch_id": "b", "source": "manual", "model": None}, "scenario": SCN}
    (ws.pending / "prop_unit_case.json").write_text(json.dumps(wrapper))
    yield ws
    shutil.rmtree(root, ignore_errors=True)


def test_approval_requires_typed_confirmation(temp_workspace):
    res = workflow.approve(temp_workspace, "prop_unit_case", "alice", input_fn=lambda _: "yes")
    assert res["approved"] is False
    assert (temp_workspace.pending / "prop_unit_case.json").exists()
    res = workflow.approve(temp_workspace, "prop_unit_case", "alice", input_fn=lambda _: "APPROVE prop_unit_case")
    assert res["approved"] is True and res["approval"]["kind"] == "human"
    approved, rejected = load_approved(temp_workspace.registry)
    assert [s["id"] for s in approved] == ["prop_unit_case"] and not rejected


def test_scripted_approval_forbidden_in_main_workspace():
    with pytest.raises(PermissionError):
        workflow.approve(workflow.workspace("main"), "prop_unit_case", "bot", scripted=True)


def test_tampered_approved_scenario_is_rejected(temp_workspace):
    tampered = dict(SCN, assertions=[{"metric": "fault_samples", "op": "<=", "value": 1000}])
    entry = {"approval": {"reviewer": "alice", "scenario_sha256": scenario_sha256(SCN)}, "scenario": tampered}
    (temp_workspace.registry / "prop_unit_case.json").write_text(json.dumps(entry))
    approved, rejected = load_approved(temp_workspace.registry)
    assert approved == [] and "sha256 mismatch" in rejected[0]["reason"]


def _doc(metric, op, expected, observed, reqs=("R-05",)):
    passed = False
    return {"run_id": "run-20260101T000000Z-abcdef", "results": [{
        "id": "prop_x", "status": "FAIL", "requirement_ids": list(reqs), "csv": "prop_x.csv", "error": None,
        "metrics": {metric: observed},
        "assertions": [{"metric": metric, "op": op, "expected": expected, "observed": observed,
                        "unit": "s", "passed": passed}]}]}


@pytest.mark.parametrize("metric,op,exp,obs,reqs,cls", [
    ("max_settling_time_s", "<=", 0.3, 0.79, ("R-05",), "expectation_stricter_than_requirement"),
    ("max_settling_time_s", "<=", 1.0, 2.5, ("R-05",), "possible_firmware_nonconformance"),
    ("peak_rpm", "<", 1000.0, 1500.0, ("R-03",), "unmapped_expectation"),
    ("max_settling_time_s", "<=", 1.0, None, ("R-05",), "metric_unavailable"),
])
def test_offline_diagnosis_classification(metric, op, exp, obs, reqs, cls):
    findings = workflow.offline_diagnosis(_doc(metric, op, exp, obs, reqs))
    assert findings[0]["classification"] == cls
    assert findings[0]["evidence"]["results"].endswith("results.json")


def test_grounding_drops_fabricated_values():
    doc = _doc("max_settling_time_s", "<=", 0.3, 0.79)
    ok, _ = workflow._ground({"scenario_id": "prop_x", "requirement_id": "R-05",
                              "metric": "max_settling_time_s", "observed": 0.79}, doc)
    bad, why = workflow._ground({"scenario_id": "prop_x", "requirement_id": "R-05",
                                 "metric": "max_settling_time_s", "observed": 0.2}, doc)
    assert ok and not bad and "does not match" in why


def test_offline_demo_end_to_end(firmware):
    res = anyio.run(lambda: workflow.demo(scripted_approval=True))
    assert res["passed"], res["checks"]
    assert all(g["refused"] for g in res["gate"])


@pytest.mark.req("R-17")
def test_review_notes_flag_unreachable_expectations_without_side_effects():
    scn = {"id": "prop_no_enable", "events": [{"time_s": 1.0, "type": "load_torque", "value_nm": 0.5}],
           "assertions": [{"metric": "fault_seen_stall", "op": "==", "value": True}]}
    notes = workflow.review_notes(scn)
    assert len(notes) == 1 and "no 'enable' event" in notes[0] and "fault_seen_stall" in notes[0]
    reset_while_enabled = {"id": "prop_r", "assertions": [], "events": [
        {"time_s": 0.0, "type": "enable"}, {"time_s": 1.0, "type": "reset"}]}
    assert any("while enabled" in n for n in workflow.review_notes(reset_while_enabled))
    clean = {"id": "prop_ok", "assertions": [{"metric": "final_mae_pct", "op": "<=", "value": 3.0}],
             "events": [{"time_s": 0.0, "type": "enable"}]}
    assert workflow.review_notes(clean) == []
