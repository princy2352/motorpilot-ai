"""Single verification-agent workflow with explicit human approval gates.

    1. retrieve requirements + registered scenarios through MCP
    2. obtain proposals: local LLM (Ollama), a manually supplied JSON file
       (any model, using the exported prompt), or the labelled offline fixture
    3. validate each proposal through the MCP validate_proposed_scenario tool;
       valid ones go to a PENDING review area (not executable)
    4. a human approves with an explicit command (`approve ID --reviewer NAME`,
       typed confirmation); only then does the scenario enter the approved registry
    5. approved scenarios run through MCP run_scenario on the compiled firmware
    6. failures are diagnosed from the stored evidence (deterministic rules
       offline, or a local LLM whose claims are grounding-checked); nothing is
       ever patched or loosened automatically
    7. every step is recorded in artifacts/audit.jsonl and artifacts/ai_workflow/

Workspaces: "main" (pending -> verification/cases/approved), "demo" and "live"
(isolated registries under artifacts/ai_workflow/<name>/ so demonstrations
can never alter the real approved registry).

Run `python -m agent.workflow --help` for commands.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import secrets
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import anyio

from agent import audit
from agent.llm import DEFAULT_MODEL, LlmUnavailable, OllamaClient
from agent.mcp_client import McpTools, connect
from agent.validate import MAX_PROPOSALS, ProposalFormatError, extract_proposals
from simulator.metrics import METRIC_TYPES, evaluate_assertion
from simulator.paths import AI_DIR, APPROVED_DIR, EVIDENCE_DIR, REPO_ROOT, REQUIREMENTS_FILE, rel
from simulator.scenarios import load_curated, strict_json_loads, validate_scenario
from verification.registry import SAFE_ID, scenario_sha256

ACTOR = "workflow"
FIXTURE = REPO_ROOT / "agent" / "fixtures" / "offline_proposals.json"
PROMPTS = REPO_ROOT / "agent" / "prompts"
WRAPPER_SCHEMA = {
    "type": "object",
    "properties": {"proposals": {"type": "array", "items": {"type": "object"}}},
    "required": ["proposals"],
}


def utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def stamp() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(2)


@dataclass(frozen=True)
class Workspace:
    name: str
    root: Path
    registry: Path

    @property
    def pending(self) -> Path:
        return self.root / "pending"

    @property
    def mcp_env(self) -> dict[str, str] | None:
        return None if self.name == "main" else {"MOTORPILOT_APPROVED_DIR": rel(self.registry)}

    def sub(self, name: str) -> Path:
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        return path


def workspace(name: str) -> Workspace:
    if name == "main":
        return Workspace("main", AI_DIR, APPROVED_DIR)
    if name in {"demo", "live"}:
        return Workspace(name, AI_DIR / name, AI_DIR / name / "approved")
    raise ValueError(f"unknown workspace {name!r}")


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")


def _requirements() -> list[dict]:
    return json.loads(REQUIREMENTS_FILE.read_text(encoding="utf-8"))["requirements"]


# --------------------------------------------------------------------------- propose
def render_generation_prompt(reqs: list[dict], scenarios: list[dict], max_proposals: int) -> str:
    template = (PROMPTS / "generate_tests.txt").read_text(encoding="utf-8")
    req_lines = "\n".join(f"- {r['id']}: {r['title']} -- {r['acceptance']}" for r in reqs)
    scn_lines = "\n".join(f"- {s['id']} ({', '.join(s['requirement_ids'])}): {s['title']}" for s in scenarios)
    return template.format(requirements=req_lines, curated=scn_lines, max_proposals=max_proposals,
                           metrics=", ".join(sorted(METRIC_TYPES)))


async def _context(tools: McpTools) -> tuple[list[dict], list[dict]]:
    reqs = (await tools.call_ok("get_requirements"))["requirements"]
    scenarios = (await tools.call_ok("list_scenarios"))["scenarios"]
    return reqs, scenarios


async def propose(ws: Workspace, source: str, *, model: str = DEFAULT_MODEL, input_path: Path | None = None,
                  max_proposals: int = 4) -> dict:
    batch_id = f"batch-{stamp()}"
    max_proposals = max(1, min(max_proposals, MAX_PROPOSALS))
    record: dict[str, Any] = {"batch_id": batch_id, "workspace": ws.name, "created_utc": utc_now(),
                              "source": source, "model": None, "latency_s": None, "llm_error": None,
                              "accepted_as_valid": [], "rejected": [], "format_error": None}
    async with connect(ws.mcp_env) as tools:
        reqs, scenarios = await _context(tools)
        prompt = render_generation_prompt(reqs, scenarios, max_proposals)
        prompt_path = ws.sub("prompts") / f"generate_tests_{batch_id}.txt"
        prompt_path.write_text(prompt, encoding="utf-8")
        record["prompt_file"] = rel(prompt_path)

        raw: str | None = None
        if source == "offline":
            raw = FIXTURE.read_text(encoding="utf-8")
            record["label"] = json.loads(raw)["label"]
        elif source == "manual":
            if input_path is None:
                record["status"] = "awaiting_manual_input"
                record["instructions"] = (f"Give {rel(prompt_path)} to any model or write proposals by hand, "
                                          "then rerun: propose --source manual --input FILE")
            else:
                raw = input_path.read_text(encoding="utf-8")
        elif source == "ollama":
            client = OllamaClient(model=model)
            try:
                client.check()
                system = "You output only strict JSON. You never execute code."
                resp = client.chat_json(system, prompt, json_schema=WRAPPER_SCHEMA)
                raw = resp.content
                record.update(model=resp.model, latency_s=resp.latency_s, prompt_tokens=resp.prompt_tokens,
                              completion_tokens=resp.completion_tokens, llm_options=resp.options)
                (ws.sub("batches") / f"{batch_id}.raw.txt").write_text(raw[:200_000], encoding="utf-8")
            except LlmUnavailable as exc:
                record["llm_error"] = str(exc)
                record["status"] = "llm_unavailable"
        else:
            raise ValueError(f"unknown source {source!r}")

        if raw is not None:
            try:
                candidates = extract_proposals(raw)[:max_proposals] if source == "ollama" else extract_proposals(raw)
            except ProposalFormatError as exc:
                candidates = []
                record["format_error"] = str(exc)
            seen: set[str] = set()
            for idx, cand in enumerate(candidates):
                cid = cand.get("id") if isinstance(cand, dict) else None
                val = await tools.call_ok("validate_proposed_scenario", {"candidate_json": json.dumps(cand)})
                diags = list(val["diagnostics"])
                if isinstance(cid, str) and cid in seen:
                    diags.append({"path": "$.id", "message": "duplicate id within batch", "code": "id_collision"})
                if isinstance(cid, str) and SAFE_ID.match(cid) and (ws.pending / f"{cid}.json").exists():
                    diags.append({"path": "$.id", "message": "a proposal with this id is already pending review",
                                  "code": "id_collision"})
                if isinstance(cid, str):
                    seen.add(cid)
                if val["valid"] and not diags:
                    wrapper = {"proposal": {"batch_id": batch_id, "source": source, "model": record["model"],
                                            "created_utc": utc_now(), "validated_by": "mcp:validate_proposed_scenario",
                                            "validation_audit_event": val["audit_event"], "status": "pending_review"},
                               "scenario": cand}
                    _write_json(ws.pending / f"{cid}.json", wrapper)
                    record["accepted_as_valid"].append({"id": cid, "pending_file": rel(ws.pending / f"{cid}.json")})
                else:
                    record["rejected"].append({"index": idx, "id": cid if isinstance(cid, str) else None,
                                               "diagnostics": diags[:20]})
            record["status"] = "validated"
    _write_json(ws.sub("batches") / f"{batch_id}.json", record)
    audit.record(ACTOR, "propose", args={"source": source, "workspace": ws.name, "model": record["model"]},
                 ok=record.get("status") == "validated", exit_status=record.get("status"),
                 detail=f"valid={len(record['accepted_as_valid'])} rejected={len(record['rejected'])}")
    return record


# --------------------------------------------------------------------------- review / approve
def pending_proposals(ws: Workspace) -> list[dict]:
    if not ws.pending.is_dir():
        return []
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(ws.pending.glob("*.json"))]


def describe(scenario: dict) -> str:
    lines = [f"  id: {scenario['id']}  ({', '.join(scenario['requirement_ids'])})", f"  title: {scenario['title']}",
             f"  duration: {scenario['duration_s']} s"]
    lines += [f"  command t={c['time_s']} s -> {c['rpm']} RPM" for c in scenario["commands"]]
    lines += ["  event   t={time_s} s {type} ".format(**e) + json.dumps({k: v for k, v in e.items()
                                                                       if k not in {'time_s', 'type'}})
              for e in scenario["events"]]
    lines += [f"  EXPECT  {a['metric']} {a['op']} {json.dumps(a['value'])}" for a in scenario["assertions"]]
    lines += [f"  NOTE    {n}" for n in review_notes(scenario)]
    return "\n".join(lines)


# Metrics that can only become non-trivial while the controller is RUNNING.
RUNNING_ONLY_EXPECTATIONS = {"fault_seen_stall", "max_settling_time_s", "max_overshoot_pct", "final_mae_pct",
                             "disturbance_dip_rpm", "disturbance_recovery_s", "current_limit_samples"}


def review_notes(scenario: dict) -> list[str]:
    """Static, non-blocking hints for the human reviewer. They never approve,
    reject or execute anything; they point at expectations worth a second look."""
    notes: list[str] = []
    events = scenario.get("events", [])
    enables = sorted(e["time_s"] for e in events if e["type"] == "enable")
    disables = sorted(e["time_s"] for e in events if e["type"] == "disable")
    asserted = {a["metric"] for a in scenario.get("assertions", [])}
    if not enables:
        hit = sorted(asserted & RUNNING_ONLY_EXPECTATIONS)
        notes.append("no 'enable' event: the controller stays IDLE for the whole run"
                     + (f"; expectations on {', '.join(hit)} need RUNNING operation" if hit else ""))
    for e in events:
        if e["type"] == "reset":
            last_en = max((t for t in enables if t <= e["time_s"]), default=None)
            last_dis = max((t for t in disables if t <= e["time_s"]), default=None)
            if last_en is not None and (last_dis is None or last_dis < last_en):
                notes.append(f"reset at t={e['time_s']} s while enabled: R-12 requires disable first, "
                             "so this reset is expected to be rejected")
    injections = {"measured_current_override", "measured_speed_override", "sensor_invalid", "sensor_nonfinite"}
    for e in events:
        if e["type"] != "enable":
            continue
        earlier = [f["time_s"] for f in events if f["type"] in injections and f["time_s"] < e["time_s"]]
        if earlier and not any(f["type"] == "reset" and max(earlier) < f["time_s"] <= e["time_s"] for f in events):
            notes.append(f"enable at t={e['time_s']} s follows a fault injection with no reset in between: "
                         "a latched fault keeps the drive in FAULT")
            break
    return notes


def approve(ws: Workspace, scenario_id: str, reviewer: str, *, assume_yes: bool = False,
            scripted: bool = False, input_fn: Callable[[str], str] = input) -> dict:
    if not SAFE_ID.match(scenario_id or ""):
        raise ValueError("invalid scenario id")
    reviewer = (reviewer or "").strip()
    if not reviewer:
        raise ValueError("--reviewer is required")
    if scripted and ws.name == "main":
        raise PermissionError("scripted approvals are only allowed in the isolated demo workspace")
    path = ws.pending / f"{scenario_id}.json"
    if not path.is_file():
        raise FileNotFoundError(f"no pending proposal {scenario_id!r} in workspace {ws.name}")
    wrapper = json.loads(path.read_text(encoding="utf-8"))
    scenario = wrapper["scenario"]
    reserved = {s["id"] for s in load_curated()} | {p.stem for p in ws.registry.glob("*.json")}
    diags = validate_scenario(scenario, proposal=True, reserved_ids=frozenset(reserved))
    if diags:
        raise ValueError(f"proposal no longer valid: {diags[:3]}")
    if not assume_yes and not scripted:
        print("Review the expected outcomes before approving:\n" + describe(scenario))
        answer = input_fn(f"Type 'APPROVE {scenario_id}' to approve: ")
        if answer.strip() != f"APPROVE {scenario_id}":
            audit.record(f"human:{reviewer}", "approve_proposal", args={"id": scenario_id}, ok=False,
                         exit_status="not_confirmed")
            return {"approved": False, "id": scenario_id, "reason": "confirmation text did not match"}
    approval = {
        "reviewer": reviewer,
        "kind": "scripted_demo" if scripted else "human",
        "statement": ("Scripted approval for the offline demonstration only; no human reviewed these "
                      "expectations. Valid only in the isolated demo registry.") if scripted else
                     ("Human reviewer approved the commands, events and expected predicates."),
        "approved_utc": utc_now(),
        "scenario_sha256": scenario_sha256(scenario),
        "proposal_source": wrapper["proposal"]["source"],
        "batch_id": wrapper["proposal"]["batch_id"],
    }
    _write_json(ws.registry / f"{scenario_id}.json", {"approval": approval, "scenario": scenario})
    path.unlink()
    audit.record("demo-script" if scripted else f"human:{reviewer}", "approve_proposal",
                 args={"id": scenario_id, "workspace": ws.name}, ok=True, exit_status=approval["kind"])
    return {"approved": True, "id": scenario_id, "registry_file": rel(ws.registry / f"{scenario_id}.json"),
            "approval": approval}


def reject(ws: Workspace, scenario_id: str, reviewer: str, reason: str) -> dict:
    if not SAFE_ID.match(scenario_id or ""):
        raise ValueError("invalid scenario id")
    path = ws.pending / f"{scenario_id}.json"
    if not path.is_file():
        raise FileNotFoundError(f"no pending proposal {scenario_id!r}")
    wrapper = json.loads(path.read_text(encoding="utf-8"))
    wrapper["proposal"].update(status="rejected_by_reviewer", reviewer=reviewer, reason=reason[:500],
                               rejected_utc=utc_now())
    _write_json(ws.sub("rejected") / f"{scenario_id}.json", wrapper)
    path.unlink()
    audit.record(f"human:{reviewer}", "reject_proposal", args={"id": scenario_id}, ok=True, exit_status="rejected")
    return {"rejected": True, "id": scenario_id}


# --------------------------------------------------------------------------- execute
async def gate_check(ws: Workspace, ids: list[str]) -> list[dict]:
    """Attempt to execute unapproved proposals through MCP; every attempt must be refused."""
    out = []
    async with connect(ws.mcp_env) as tools:
        for sid in ids:
            call = await tools.call("run_scenario", {"scenario_id": sid})
            out.append({"id": sid, "refused": call.is_error, "message": call.text[:300]})
    audit.record(ACTOR, "gate_check", args={"ids": ids, "workspace": ws.name},
                 ok=all(o["refused"] for o in out), exit_status=f"{sum(o['refused'] for o in out)}/{len(out)} refused")
    return out


async def run_approved(ws: Workspace) -> dict:
    executions = []
    async with connect(ws.mcp_env) as tools:
        listed = (await tools.call_ok("list_scenarios"))
        approved = [s for s in listed["scenarios"] if s["source"] == "approved"]
        for s in approved:
            res = await tools.call_ok("run_scenario", {"scenario_id": s["id"]})
            scen = res["scenario"]
            executions.append({
                "id": s["id"], "run_id": res["run_id"], "status": scen["status"],
                "library_sha256": res["library_sha256"],
                "failed_assertions": [a for a in scen["assertions"] if not a["passed"]],
                "evidence": f"artifacts/runs/{res['run_id']}/results.json",
            })
    doc = {"executed_utc": utc_now(), "workspace": ws.name, "via": "mcp:run_scenario",
           "rejected_registry_files": listed["rejected_approved_files"], "executions": executions}
    _write_json(ws.sub("executions") / f"exec-{stamp()}.json", doc)
    audit.record(ACTOR, "run_approved", args={"workspace": ws.name}, ok=True,
                 exit_status=f"{sum(e['status'] == 'PASS' for e in executions)}/{len(executions)} passed")
    return doc


# --------------------------------------------------------------------------- diagnose
def _predicates_for(requirement_ids: list[str], metric: str) -> list[dict]:
    reqs = {r["id"]: r for r in _requirements()}
    out = []
    for rid in requirement_ids:
        for p in reqs.get(rid, {}).get("predicates", []):
            if p["metric"] == metric:
                out.append({"requirement_id": rid, **p})
    return out


def offline_diagnosis(doc: dict) -> list[dict]:
    """Deterministic, rule-based diagnosis of failing scenarios (no language model)."""
    findings = []
    run_id = doc["run_id"]
    for r in doc["results"]:
        if r["status"] == "PASS":
            continue
        evidence = {"results": f"artifacts/runs/{run_id}/results.json",
                    "csv": f"artifacts/runs/{run_id}/{r['csv']}" if r.get("csv") else None}
        if r["status"] == "ERROR":
            findings.append({"scenario_id": r["id"], "requirement_ids": r["requirement_ids"],
                             "classification": "simulation_error", "observed": r.get("error"),
                             "recommendation": "Inspect the error; the scenario produced no verdict.",
                             "evidence": evidence})
            continue
        for a in r["assertions"]:
            if a["passed"]:
                continue
            preds = _predicates_for(r["requirement_ids"], a["metric"])
            checked = [{**p, "satisfied_by_observed": evaluate_assertion(r["metrics"], p)["passed"]} for p in preds]
            if a["observed"] is None:
                cls = "metric_unavailable"
                rec = ("The metric was not produced for this run (e.g. a step never settled or no target was "
                       "active). Check the scenario timing before drawing conclusions.")
            elif checked and all(p["satisfied_by_observed"] for p in checked):
                cls = "expectation_stricter_than_requirement"
                rec = ("The observed value satisfies the requirement acceptance "
                       + "; ".join(f"{p['requirement_id']}: {p['metric']} {p['op']} {p['value']}" for p in checked)
                       + " but not the proposed predicate. The reviewer should correct or justify the "
                       "proposed expectation. This evidence does not indicate a firmware change.")
            elif checked:
                cls = "possible_firmware_nonconformance"
                rec = ("The observed value also violates the requirement acceptance. Investigate the controller "
                       "behaviour in the CSV around the failing window before changing anything; do not loosen "
                       "the requirement threshold.")
            else:
                cls = "unmapped_expectation"
                rec = ("No requirement predicate covers this metric for the linked requirements. The reviewer "
                       "must justify the expectation or link it to a requirement.")
            context = {}
            if a["metric"] in {"max_settling_time_s", "max_overshoot_pct"}:
                context["steps"] = r.get("steps") or r["metrics"].get("steps")
            findings.append({
                "scenario_id": r["id"], "requirement_ids": r["requirement_ids"], "metric": a["metric"],
                "expected": f"{a['op']} {a['expected']}", "observed": a["observed"], "unit": a["unit"],
                "requirement_predicates": checked, "classification": cls, "recommendation": rec,
                "context": context, "evidence": evidence,
            })
    return findings


def _ground(finding: dict, doc: dict) -> tuple[bool, str]:
    by_id = {r["id"]: r for r in doc["results"]}
    r = by_id.get(finding.get("scenario_id"))
    if r is None or r["status"] == "PASS":
        return False, "scenario_id not among failing evidence"
    if finding.get("requirement_id") not in r["requirement_ids"]:
        return False, "requirement_id not linked to scenario"
    failed = {a["metric"]: a for a in r["assertions"] if not a["passed"]}
    a = failed.get(finding.get("metric"))
    if a is None:
        return False, "metric is not a failed assertion in the evidence"
    obs, ev = finding.get("observed"), a["observed"]
    if isinstance(ev, (int, float)) and not isinstance(ev, bool):
        if not isinstance(obs, (int, float)) or isinstance(obs, bool) or abs(float(obs) - float(ev)) > 1e-6 * max(1.0, abs(ev)):
            return False, f"observed value {obs!r} does not match evidence {ev!r}"
    elif obs != ev:
        return False, f"observed value {obs!r} does not match evidence {ev!r}"
    return True, "grounded"


def llm_diagnosis(doc: dict, model: str) -> dict:
    failing = [{"scenario_id": r["id"], "requirement_ids": r["requirement_ids"], "status": r["status"],
                "failed_assertions": [{k: a[k] for k in ("metric", "op", "expected", "observed", "unit")}
                                      for a in r["assertions"] if not a["passed"]],
                "requirement_predicates": {rid: next((x["predicates"] for x in _requirements() if x["id"] == rid), [])
                                           for rid in r["requirement_ids"]},
                "key_metrics": {k: r["metrics"].get(k) for k in ("max_settling_time_s", "max_overshoot_pct",
                                                                 "final_mae_pct", "peak_current_a", "fault_samples")}}
               for r in doc["results"] if r["status"] != "PASS"]
    evidence = json.dumps({"run_id": doc["run_id"], "simulation_only": True, "failing": failing}, indent=1)[:12000]
    prompt = (PROMPTS / "diagnose_failure.txt").read_text(encoding="utf-8").format(evidence=evidence)
    client = OllamaClient(model=model)
    client.check()
    resp = client.chat_json("You output only strict JSON grounded in the provided evidence.", prompt)
    try:
        parsed = strict_json_loads(resp.content, max_bytes=100_000)
        raw_findings = parsed.get("findings", []) if isinstance(parsed, dict) else []
    except ValueError as exc:
        raw_findings, parse_error = [], str(exc)
    else:
        parse_error = None
    accepted, dropped = [], []
    for f in raw_findings[:20]:
        if not isinstance(f, dict):
            continue
        ok, why = _ground(f, doc)
        (accepted if ok else dropped).append({**f, "grounding": why})
    return {"model": resp.model, "latency_s": resp.latency_s, "parse_error": parse_error,
            "accepted_findings": accepted, "dropped_ungrounded": dropped, "raw_response_chars": len(resp.content)}


def render_diagnosis_md(doc: dict, findings: list[dict], mode: str, llm: dict | None) -> str:
    lines = [f"# Failure diagnosis for {doc['run_id']}", "",
             f"*Mode:* `{mode}` ({'deterministic rules, no language model' if mode == 'offline-rules' else 'local LLM, grounding-checked'}).",
             "*Simulation only.* Advisory: nothing was patched, and no test or threshold was changed.", ""]
    if not findings and not (llm and llm.get("accepted_findings")):
        lines.append("No failing scenarios in this run.")
    for f in findings:
        lines += [f"## {f['scenario_id']} -- {f.get('metric', 'error')}", "",
                  f"- Requirements: {', '.join(f['requirement_ids'])}",
                  f"- Expected (proposal): `{f.get('expected', 'n/a')}`; observed: `{f['observed']}` {f.get('unit', '')}",
                  f"- Classification: **{f['classification']}**"]
        for p in f.get("requirement_predicates", []):
            lines.append(f"- Requirement predicate {p['requirement_id']}: `{p['metric']} {p['op']} {p['value']}` -> "
                         f"{'satisfied' if p['satisfied_by_observed'] else 'VIOLATED'} by observed value")
        if f.get("context", {}).get("steps"):
            for s in f["context"]["steps"]:
                lines.append(f"- Step at {s['t_s']} s: {s['from_rpm']:.0f} -> {s['to_rpm']:.0f} RPM, settling "
                             f"{s['settling_time_s']} s, overshoot {s['overshoot_pct']:.2f} %")
        lines += [f"- Recommendation: {f['recommendation']}",
                  f"- Evidence: `{f['evidence']['results']}`" + (f", `{f['evidence']['csv']}`" if f['evidence'].get('csv') else ""), ""]
    if llm:
        lines += ["## Local LLM diagnosis", "", f"- Model: `{llm['model']}`, measured latency {llm['latency_s']} s",
                  f"- Grounded findings kept: {len(llm['accepted_findings'])}; dropped as ungrounded: {len(llm['dropped_ungrounded'])}", ""]
        for f in llm["accepted_findings"]:
            lines.append(f"- {f.get('scenario_id')} / {f.get('metric')}: {f.get('classification')} -- {f.get('hypothesis', '')[:400]}")
    return "\n".join(lines) + "\n"


async def diagnose(ws: Workspace, run_ids: list[str], *, mode: str = "offline", model: str = DEFAULT_MODEL) -> list[dict]:
    reports = []
    async with connect(ws.mcp_env) as tools:
        docs = [await tools.call_ok("get_verification_results", {"run_id": rid}) for rid in run_ids]
    for doc in docs:
        findings = offline_diagnosis(doc)
        llm = None
        if mode == "ollama":
            try:
                llm = llm_diagnosis(doc, model)
            except LlmUnavailable as exc:
                llm = {"model": model, "error": str(exc), "accepted_findings": [], "dropped_ungrounded": [],
                       "latency_s": None}
        label = "offline-rules" if mode == "offline" else "offline-rules+ollama"
        report = {"run_id": doc["run_id"], "mode": label, "created_utc": utc_now(), "simulation_only": True,
                  "auto_applied_changes": False, "findings": findings, "llm": llm}
        out = ws.sub("diagnoses")
        _write_json(out / f"{doc['run_id']}.json", report)
        (out / f"{doc['run_id']}.md").write_text(render_diagnosis_md(doc, findings, label, llm), encoding="utf-8")
        report["markdown"] = rel(out / f"{doc['run_id']}.md")
        audit.record(ACTOR, "diagnose", args={"run_id": doc["run_id"], "mode": label}, ok=True,
                     run_id=doc["run_id"], exit_status=f"{len(findings)} findings")
        reports.append(report)
    return reports


# --------------------------------------------------------------------------- demo / live comparison
def _reset_workspace(ws: Workspace) -> None:
    if ws.root.exists() and ws.name != "main":
        shutil.rmtree(ws.root)
    ws.root.mkdir(parents=True, exist_ok=True)
    ws.registry.mkdir(parents=True, exist_ok=True)


async def demo(scripted_approval: bool) -> dict:
    ws = workspace("demo")
    _reset_workspace(ws)
    t0 = time.perf_counter()
    batch = await propose(ws, "offline")
    pending_ids = [p["id"] for p in batch["accepted_as_valid"]]
    gate = await gate_check(ws, pending_ids)
    checks = {
        "invalid_proposals_rejected_with_diagnostics": len(batch["rejected"]) == 3 and all(
            r["diagnostics"] for r in batch["rejected"]),
        "valid_proposals_held_pending": len(pending_ids) == 3,
        "gate_refuses_unapproved_execution": bool(gate) and all(g["refused"] for g in gate),
    }
    result: dict[str, Any] = {"workspace": rel(ws.root), "batch": batch["batch_id"], "label": batch.get("label"),
                              "proposals_valid": pending_ids,
                              "proposals_rejected": [{"id": r["id"], "codes": sorted({d["code"] for d in r["diagnostics"]})}
                                                     for r in batch["rejected"]],
                              "gate": gate, "approval": None, "executions": None, "diagnoses": None}
    if not scripted_approval:
        result["stopped_at"] = "approval gate"
        result["next_step"] = ("python -m agent.workflow approve <id> --reviewer <name> --workspace demo "
                               "(or rerun demo with --scripted-approval)")
    else:
        result["approval"] = [approve(ws, sid, "offline-demo-script", scripted=True)["approval"]["kind"]
                              for sid in pending_ids]
        exec_doc = await run_approved(ws)
        result["executions"] = exec_doc["executions"]
        failing = [e["run_id"] for e in exec_doc["executions"] if e["status"] != "PASS"]
        reports = await diagnose(ws, failing, mode="offline") if failing else []
        result["diagnoses"] = [{"run_id": d["run_id"], "markdown": d["markdown"],
                                "classifications": [f["classification"] for f in d["findings"]]} for d in reports]
        statuses = {e["id"]: e["status"] for e in exec_doc["executions"]}
        checks["approved_scenarios_executed_via_mcp"] = len(statuses) == 3 and all(
            e["library_sha256"] for e in exec_doc["executions"])
        checks["expected_pass_fail_pattern"] = statuses == {
            "prop_low_speed_500": "PASS", "prop_load_step_at_3000": "PASS", "prop_fast_settling_2000": "FAIL"}
        checks["failure_diagnosed_from_evidence"] = any(
            "expectation_stricter_than_requirement" in d["classifications"] for d in result["diagnoses"])
    result["checks"] = checks
    result["passed"] = all(checks.values())
    result["live_llm"] = "not used in the offline demo"
    result["duration_s"] = round(time.perf_counter() - t0, 2)
    result["checked_utc"] = utc_now()
    _write_json(EVIDENCE_DIR / "ai_workflow.json", result)
    return result


def _coverage_of(scenarios: list[dict]) -> dict:
    events = sorted({e["type"] for s in scenarios for e in s.get("events", [])})
    metrics = sorted({a["metric"] for s in scenarios for a in s.get("assertions", [])})
    reqs = sorted({r for s in scenarios for r in s.get("requirement_ids", [])})
    return {"requirements": reqs, "event_types": events, "metrics": metrics}


async def compare_live(model: str, max_proposals: int) -> dict:
    """Ask a live local model for proposals and compare them with the curated suite.
    Valid proposals are only held pending; nothing is approved or executed here."""
    ws = workspace("live")
    _reset_workspace(ws)
    batch = await propose(ws, "ollama", model=model, max_proposals=max_proposals)
    raw_path = ws.root / "batches" / f"{batch['batch_id']}.raw.txt"
    proposals: list[Any] = []
    if raw_path.is_file():
        try:
            proposals = extract_proposals(raw_path.read_text(encoding="utf-8"))
        except ProposalFormatError:
            proposals = []
    valid = [p["scenario"] for p in pending_proposals(ws)]
    curated = load_curated()
    cur_cov, live_cov = _coverage_of(curated), _coverage_of(valid)
    req_preds = {r["id"]: r.get("predicates", []) for r in _requirements()}
    threshold_review = []
    for s in valid:
        for a in s["assertions"]:
            for rid in s["requirement_ids"]:
                for p in req_preds.get(rid, []):
                    if p["metric"] == a["metric"] and isinstance(a["value"], (int, float)) and not isinstance(a["value"], bool):
                        relation = "same" if a["value"] == p["value"] else (
                            "stricter" if (a["value"] < p["value"]) == (p["op"] in {"<=", "<"}) else "looser")
                        threshold_review.append({"proposal": s["id"], "metric": a["metric"], "proposed": f"{a['op']} {a['value']}",
                                                 "requirement": f"{rid}: {p['op']} {p['value']}", "relation": relation})
    rejected_codes: dict[str, int] = {}
    for r in batch["rejected"]:
        for d in r["diagnostics"]:
            rejected_codes[d["code"]] = rejected_codes.get(d["code"], 0) + 1
    doc = {
        "created_utc": utc_now(), "model": batch.get("model") or model, "latency_s": batch.get("latency_s"),
        "llm_error": batch.get("llm_error"), "format_error": batch.get("format_error"),
        "proposals_returned": len(proposals), "valid": len(valid), "rejected": len(batch["rejected"]),
        "rejection_codes": rejected_codes, "valid_ids": [s["id"] for s in valid],
        "coverage": {"curated": cur_cov, "live_valid": live_cov,
                     "new_requirements_vs_curated": sorted(set(live_cov["requirements"]) - set(cur_cov["requirements"])),
                     "new_event_types_vs_curated": sorted(set(live_cov["event_types"]) - set(cur_cov["event_types"])),
                     "new_metrics_vs_curated": sorted(set(live_cov["metrics"]) - set(cur_cov["metrics"]))},
        "threshold_review_vs_requirements": threshold_review,
        "review_notes": {sc["id"]: review_notes(sc) for sc in valid},
        "executed": False,
        "note": "Live proposals were validated only. None were approved or executed; approval requires a human.",
        "batch": batch["batch_id"],
    }
    _write_json(ws.root / "comparison.json", doc)
    return doc


# --------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m agent.workflow", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("propose", help="obtain and validate proposals (they are held pending)")
    p.add_argument("--source", choices=["offline", "ollama", "manual"], required=True)
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--input", type=Path)
    p.add_argument("--max", type=int, default=4)
    p.add_argument("--workspace", default="main", choices=["main", "demo", "live"])
    r = sub.add_parser("review", help="list pending proposals and their expected outcomes")
    r.add_argument("--workspace", default="main", choices=["main", "demo", "live"])
    a = sub.add_parser("approve", help="explicit human approval of one pending proposal")
    a.add_argument("scenario_id")
    a.add_argument("--reviewer", required=True)
    a.add_argument("--yes", action="store_true", help="skip the typed confirmation (still a human command)")
    a.add_argument("--workspace", default="main", choices=["main", "demo", "live"])
    j = sub.add_parser("reject", help="reject one pending proposal")
    j.add_argument("scenario_id")
    j.add_argument("--reviewer", required=True)
    j.add_argument("--reason", required=True)
    j.add_argument("--workspace", default="main", choices=["main", "demo", "live"])
    x = sub.add_parser("run-approved", help="run approved scenarios through MCP")
    x.add_argument("--workspace", default="main", choices=["main", "demo", "live"])
    d = sub.add_parser("diagnose", help="diagnose failing runs from stored evidence")
    d.add_argument("run_ids", nargs="+")
    d.add_argument("--mode", choices=["offline", "ollama"], default="offline")
    d.add_argument("--model", default=DEFAULT_MODEL)
    d.add_argument("--workspace", default="main", choices=["main", "demo", "live"])
    m = sub.add_parser("demo", help="deterministic offline end-to-end demonstration")
    m.add_argument("--scripted-approval", action="store_true",
                   help="explicitly allow labelled scripted approval inside the isolated demo registry")
    c = sub.add_parser("compare-live", help="optional: live local-model proposals vs curated suite (no execution)")
    c.add_argument("--model", default=DEFAULT_MODEL)
    c.add_argument("--max", type=int, default=4)
    args = ap.parse_args(argv)

    if args.cmd == "propose":
        res = anyio.run(lambda: propose(workspace(args.workspace), args.source, model=args.model,
                                        input_path=args.input, max_proposals=args.max))
        print(json.dumps({k: res.get(k) for k in ("batch_id", "status", "source", "model", "latency_s", "llm_error",
                                                  "format_error", "accepted_as_valid", "prompt_file")}, indent=2))
        for rj in res["rejected"]:
            print(f"REJECTED {rj['id']}: " + "; ".join(f"{d['path']}: {d['message']}" for d in rj["diagnostics"][:4]))
        return 0 if res.get("status") in {"validated", "awaiting_manual_input"} else 1
    if args.cmd == "review":
        items = pending_proposals(workspace(args.workspace))
        if not items:
            print("no pending proposals")
        for w in items:
            print(f"[{w['proposal']['source']}] batch {w['proposal']['batch_id']}\n{describe(w['scenario'])}\n")
        return 0
    if args.cmd == "approve":
        res = approve(workspace(args.workspace), args.scenario_id, args.reviewer, assume_yes=args.yes)
        print(json.dumps(res, indent=2))
        return 0 if res["approved"] else 1
    if args.cmd == "reject":
        print(json.dumps(reject(workspace(args.workspace), args.scenario_id, args.reviewer, args.reason), indent=2))
        return 0
    if args.cmd == "run-approved":
        res = anyio.run(lambda: run_approved(workspace(args.workspace)))
        for e in res["executions"]:
            print(f"{e['status']:5s} {e['id']} run_id={e['run_id']}")
        if not res["executions"]:
            print("no approved scenarios in this workspace")
        return 0
    if args.cmd == "diagnose":
        if not all(re.match(r"^run-\d{8}T\d{6}Z-[0-9a-f]{6}$", r) for r in args.run_ids):
            print("invalid run id", file=sys.stderr)
            return 2
        reports = anyio.run(lambda: diagnose(workspace(args.workspace), args.run_ids, mode=args.mode, model=args.model))
        for rep in reports:
            print(f"{rep['run_id']}: {len(rep['findings'])} findings -> {rep['markdown']}")
        return 0
    if args.cmd == "demo":
        res = anyio.run(lambda: demo(args.scripted_approval))
        for name, ok in res["checks"].items():
            print(f"  {'PASS' if ok else 'FAIL'}  {name}")
        for e in res.get("executions") or []:
            print(f"  ran {e['id']}: {e['status']} ({e['run_id']})")
        for dg in res.get("diagnoses") or []:
            print(f"  diagnosis: {dg['markdown']} {dg['classifications']}")
        if res.get("stopped_at"):
            print(f"stopped at {res['stopped_at']}: {res['next_step']}")
        print("offline AI workflow demo:", "PASSED" if res["passed"] else "FAILED")
        return 0 if res["passed"] else 1
    if args.cmd == "compare-live":
        res = anyio.run(lambda: compare_live(args.model, args.max))
        print(json.dumps({k: res[k] for k in ("model", "latency_s", "llm_error", "proposals_returned", "valid",
                                              "rejected", "rejection_codes", "valid_ids")}, indent=2))
        print(json.dumps(res["coverage"], indent=2))
        return 0 if not res["llm_error"] else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
