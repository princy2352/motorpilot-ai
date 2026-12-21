"""Generate verification_report.md, verification_summary.json and traceability.md.

Inputs are ONLY evidence files written by executed steps (artifacts/evidence/*
and artifacts/runs/<run_id>/results.json). A requirement is PASS only if at
least one linked test actually executed and every executed linked test
passed; declared-but-not-executed tests are reported as gaps. Nothing is
inferred from model text.

Run:  python -m verification.report
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from simulator.metrics import METRIC_UNITS
from simulator.paths import AI_DIR, ARTIFACTS_DIR, EVIDENCE_DIR, PLOTS_DIR, REPO_ROOT, REQUIREMENTS_FILE, rel
from verification.runner import load_results

LIMITATIONS = [
    "Simulation only: an averaged DC-equivalent motor model with synthetic parameters; no phase currents, "
    "commutation, PWM ripple, sensor noise, quantisation or delays beyond one sample. Not validated against hardware.",
    "The controller was compiled and run on a desktop host (ctypes SIL). Timing, real-time behaviour, interrupt "
    "latency and MCU numerical behaviour (FPU, compiler, flags) were not verified; host runtimes are not MCU timings.",
    "Faults are injected into the controller's measured inputs; detection uses the same sensors it supervises. "
    "With speed feedback stuck at 0 RPM the simulated rotor reached {stalled_peak} RPM before stall supervision "
    "tripped (stalled_feedback): a redundant speed/back-EMF plausibility check would be needed in a real drive.",
    "Unidirectional model: current and speed are projected to >= 0 (no regenerative braking); deceleration is coasting only.",
    "Thresholds (3 %, 2 s, 15 %, 6 A, 10 A, 3300 RPM, 0.5 s stall) are project targets for this synthetic model, "
    "not derived from a safety analysis. No ISO 26262 / ASPICE / MISRA compliance is claimed.",
    "Not implemented: FOC / dq control, Clarke-Park transforms, SVPWM, three-phase inverter switching, HIL, "
    "real MCU peripherals, RTOS, CAN/LIN/UDS.",
]


def _limitations(suite: dict | None, plat: dict | None = None) -> list[str]:
    peak = _scenario(suite, "stalled_feedback")["metrics"].get("peak_rpm")
    text = "n/a (scenario not run)" if peak is None else f"{peak:.0f}"
    out = [x.replace("{stalled_peak}", text) for x in LIMITATIONS]
    if plat:
        out.append(f"Results in this report come from {plat.get('os')} with Python {plat.get('python')} "
                   f"({plat.get('machine')}{', translated by Rosetta 2' if plat.get('rosetta_translated') else ''}). "
                   "GitHub Actions CI separately runs the baseline on Linux/GCC; native arm64, Windows and "
                   "MCU toolchains were not exercised.")
    return out


def _load(name: str) -> Any:
    path = EVIDENCE_DIR / name
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _load_live() -> Any:
    """Optional P1 evidence written by `python -m agent.workflow compare-live`."""
    path = AI_DIR / "live" / "comparison.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def parse_junit(path: Path) -> dict:
    if not path.is_file():
        return {"available": False}
    root = ET.parse(path).getroot()
    cases = []
    for tc in root.iter("testcase"):
        props = {p.get("name"): p.get("value") for p in tc.iter("property")}
        outcome = "passed"
        if tc.find("failure") is not None:
            outcome = "failed"
        elif tc.find("error") is not None:
            outcome = "error"
        elif tc.find("skipped") is not None:
            outcome = "skipped"
        cases.append({"id": f"{tc.get('classname')}::{tc.get('name')}", "outcome": outcome,
                      "time_s": float(tc.get("time", 0)),
                      "requirements": [r for r in (props.get("requirements") or "").split(",") if r]})
    count = lambda o: sum(c["outcome"] == o for c in cases)  # noqa: E731
    return {"available": True, "total": len(cases), "passed": count("passed"), "failed": count("failed"),
            "errors": count("error"), "skipped": count("skipped"), "cases": cases}


def _symbol_found(impl: dict) -> bool:
    path = REPO_ROOT / impl["file"]
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8", errors="replace")
    # First token of the symbol ("mc_step (section 3)" -> "mc_step"); dotted names
    # ("MotorPlant.step") must have every part defined in the file.
    first = re.split(r"[ ,(]", impl["symbol"].strip())[0]
    parts = first.split(".")
    if len(parts) == 1:
        return re.search(rf"\b{re.escape(first)}\b", text) is not None
    return (re.search(rf"\bclass {re.escape(parts[0])}\b", text) is not None
            and all(re.search(rf"\bdef {re.escape(x)}\b", text) for x in parts[1:]))


def build_traceability(evidence: dict) -> list[dict]:
    reqs = json.loads(REQUIREMENTS_FILE.read_text(encoding="utf-8"))["requirements"]
    items: dict[str, list[dict]] = {r["id"]: [] for r in reqs}

    unit = evidence.get("unit_tests") or {}
    unit_by_id = {t["id"]: t for t in unit.get("tests", [])}
    for t in unit.get("tests", []):
        for rid in t.get("requirements", []):
            items.setdefault(rid, []).append({"kind": "unit", "id": t["id"], "passed": t["result"] == "PASS",
                                              "detail": t["name"]})
    suite = evidence.get("suite") or {}
    scen_by_id = {r["id"]: r for r in suite.get("results", [])}
    for r in suite.get("results", []):
        failed = [f"{a['metric']}={a['observed']} (expected {a['op']} {a['expected']})"
                  for a in r["assertions"] if not a["passed"]]
        for rid in r["requirement_ids"]:
            items.setdefault(rid, []).append({"kind": "sil", "id": r["id"], "passed": r["status"] == "PASS",
                                              "detail": "; ".join(failed) or f"{len(r['assertions'])} assertions passed"})
    py = evidence.get("pytest") or {}
    for c in py.get("cases", []):
        for rid in c["requirements"]:
            items.setdefault(rid, []).append({"kind": "pytest", "id": c["id"].split(".")[-1],
                                              "passed": c["outcome"] == "passed", "detail": c["outcome"]})
    build = evidence.get("build") or {}
    checks = {
        "CHK-BUILD": (bool(build.get("success")) and build.get("compiler_warnings") == 0,
                      f"exit {build.get('exit_code')}, {build.get('compiler_warnings')} warnings"),
        "CHK-NEG-CONTROL": (bool((evidence.get("negative_controls") or {}).get("all_rejected")),
                            f"{sum(c['correctly_rejected'] for c in (evidence.get('negative_controls') or {}).get('controls', []))} "
                            f"of {len((evidence.get('negative_controls') or {}).get('controls', []))} wrong expectations rejected"),
        "CHK-MCP-SMOKE": (bool((evidence.get("mcp_smoke") or {}).get("passed")),
                          f"{sum(c['passed'] for c in (evidence.get('mcp_smoke') or {}).get('checks', []))} protocol checks passed"),
        "CHK-AI-OFFLINE": (bool((evidence.get("ai_workflow") or {}).get("passed")),
                           f"{sum((evidence.get('ai_workflow') or {}).get('checks', {}).values())} workflow checks passed"),
    }
    executed_checks = {
        "CHK-BUILD": build != {}, "CHK-NEG-CONTROL": evidence.get("negative_controls") is not None,
        "CHK-MCP-SMOKE": evidence.get("mcp_smoke") is not None, "CHK-AI-OFFLINE": evidence.get("ai_workflow") is not None,
    }
    for r in reqs:
        for t in r["tests"]:
            if t in checks and executed_checks[t]:
                items[r["id"]].append({"kind": "check", "id": t, "passed": checks[t][0], "detail": checks[t][1]})

    # CHK-TRACE: every requirement other than R-15 itself has executed evidence.
    covered = all(any(i["kind"] != "check" or i["id"] != "CHK-TRACE" for i in items[r["id"]])
                  for r in reqs if r["id"] != "R-15")
    rows = []
    for r in reqs:
        if "CHK-TRACE" in r["tests"]:
            items[r["id"]].append({"kind": "check", "id": "CHK-TRACE", "passed": covered,
                                   "detail": "every requirement has executed evidence" if covered else "gap found"})
        executed_ids = {i["id"] for i in items[r["id"]]}
        declared_missing = [t for t in r["tests"] if t not in executed_ids and t not in unit_by_id
                            and t not in scen_by_id]
        ev = items[r["id"]]
        impl_rows = [{**impl, "found": _symbol_found(impl)} for impl in r["implementation"]]
        if any(not i["passed"] for i in ev):
            status = "FAIL"
        elif not ev:
            status = "NOT VERIFIED"
        elif declared_missing or not all(i["found"] for i in impl_rows):
            status = "GAP"
        else:
            status = "PASS"
        rows.append({
            "id": r["id"], "title": r["title"], "acceptance": r["acceptance"], "status": status,
            "implementation": impl_rows,
            "declared_tests": r["tests"], "declared_not_executed": declared_missing,
            "evidence": ev,
            "counts": {k: sum(1 for i in ev if i["kind"] == k) for k in ("unit", "sil", "pytest", "check")},
        })
    return rows


def _fmt(v: Any, digits: int = 3) -> str:
    if v is None:
        return "n/a"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


def collect_evidence() -> dict:
    pipeline = _load("pipeline.json") or {}
    suite_ref = _load("suite_run.json") or {}
    suite = load_results(suite_ref["run_id"]) if suite_ref.get("run_id") else None
    return {
        "pipeline": pipeline, "build": _load("build.json"), "unit_tests": _load("unit_tests.json"),
        "coverage": _load("coverage.json"), "suite": suite, "negative_controls": _load("negative_controls.json"),
        "pytest": parse_junit(EVIDENCE_DIR / "pytest.xml"), "mcp_smoke": _load("mcp_smoke.json"),
        "ai_workflow": _load("ai_workflow.json"), "live_llm": _load_live(), "mutation": _load("mutation.json"),
    }


def _scenario(suite: dict | None, sid: str) -> dict:
    return next((r for r in (suite or {}).get("results", []) if r["id"] == sid), {"metrics": {}})


def build_summary(ev: dict, trace: list[dict]) -> dict:
    suite, unit, cov = ev["suite"] or {}, (ev["unit_tests"] or {}).get("summary") or {}, ev["coverage"] or {}
    py, build = ev["pytest"], ev["build"] or {}
    req_counts = {s: sum(r["status"] == s for r in trace) for s in ("PASS", "FAIL", "GAP", "NOT VERIFIED")}
    gates = {
        "build_strict_warnings": bool(build.get("success")) and build.get("compiler_warnings") == 0,
        "c_unit_tests": bool(unit) and unit.get("failed") == 0 and (ev["unit_tests"] or {}).get("exit_code") == 0,
        "sil_curated_suite": bool(suite) and suite["summary"]["passed"] == suite["summary"]["scenarios"],
        "negative_controls_rejected": bool((ev["negative_controls"] or {}).get("all_rejected")),
        "python_tests": py.get("available", False) and py["failed"] == 0 and py["errors"] == 0 and py["total"] > 0,
        "mcp_protocol_smoke": bool((ev["mcp_smoke"] or {}).get("passed")),
        "ai_workflow_offline": bool((ev["ai_workflow"] or {}).get("passed")),
        "requirements_all_pass": req_counts["PASS"] == len(trace),
    }
    key = {}
    for sid in ("nominal_step_1500", "two_step_1500_3000"):
        m = _scenario(suite, sid)["metrics"]
        key[sid] = {"final_mae_pct": m.get("final_mae_pct"), "max_settling_time_s": m.get("max_settling_time_s"),
                    "max_overshoot_pct": m.get("max_overshoot_pct"), "peak_current_a": m.get("peak_current_a"),
                    "steps": m.get("steps")}
    for sid in ("hard_overcurrent", "sensor_dropout", "sensor_nan_speed", "overspeed_override"):
        m = _scenario(suite, sid)["metrics"]
        key[sid] = {"fault_latency_samples": m.get("fault_latency_samples"), "first_fault_time_s": m.get("first_fault_time_s"),
                    "max_duty_while_faulted": m.get("max_duty_while_faulted")}
    for sid in ("load_disturbance", "locked_rotor_stall", "stalled_feedback", "soft_current_limit"):
        m = _scenario(suite, sid)["metrics"]
        key[sid] = {k: m.get(k) for k in ("disturbance_dip_rpm", "disturbance_recovery_s", "peak_current_a",
                                          "peak_rpm", "first_fault_time_s", "current_limit_samples", "final_mae_pct")}
    live = ev["live_llm"]
    return {
        "generated_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "simulation_only": True,
        "overall": "PASS" if all(gates.values()) else "FAIL",
        "gates": gates,
        "platform": ev["pipeline"].get("platform"),
        "build": {k: build.get(k) for k in ("success", "exit_code", "compiler", "compiler_warnings", "warning_flags",
                                            "artifact_id", "duration_s")},
        "c_unit_tests": {k: unit.get(k) for k in ("tests", "passed", "failed", "checks")},
        "coverage": ({k: cov.get(k) for k in ("tool", "scope", "line", "branch", "function", "region")}
                     if cov.get("available") else {"available": False, "reason": cov.get("reason", "not run")}),
        "sil": {"run_id": suite.get("run_id"), **(suite.get("summary") or {}),
                "library_sha256": (suite.get("firmware") or {}).get("library_sha256"),
                "per_scenario": [{"id": r["id"], "status": r["status"], "requirement_ids": r["requirement_ids"]}
                                 for r in suite.get("results", [])]},
        "negative_controls": ev["negative_controls"],
        "python_tests": {k: py.get(k) for k in ("total", "passed", "failed", "errors", "skipped")},
        "mcp_smoke": {"passed": (ev["mcp_smoke"] or {}).get("passed"),
                      "sdk": (ev["mcp_smoke"] or {}).get("mcp_sdk_version"),
                      "checks": len((ev["mcp_smoke"] or {}).get("checks", []))},
        "ai_workflow": {"offline_demo_passed": (ev["ai_workflow"] or {}).get("passed"),
                        "offline_checks": (ev["ai_workflow"] or {}).get("checks"),
                        "live_llm": live if live else "not run"},
        "mutation_testing": ev["mutation"] or "not run",
        "requirements": {"total": len(trace), **req_counts},
        "key_metrics": key,
        "limitations": _limitations(suite, ev["pipeline"].get("platform")),
    }


def render_traceability(trace: list[dict]) -> str:
    lines = ["# Requirements traceability matrix", "",
             "Generated from executed evidence by `python -m verification.report`. ASPICE-*inspired* layout "
             "(requirement -> implementation -> test -> observed outcome); no compliance is claimed. "
             "Simulation only.", "",
             "| Req | Title | Status | Implementation (file: symbol) | Evidence executed | Declared but not executed |",
             "|---|---|---|---|---|---|"]
    for r in trace:
        impl = "<br>".join(f"`{i['file']}`: {i['symbol']}" + ("" if i["found"] else " (NOT FOUND)")
                           for i in r["implementation"])
        c = r["counts"]
        ev = f"{c['unit']} unit, {c['sil']} SIL, {c['pytest']} pytest, {c['check']} checks"
        lines.append(f"| {r['id']} | {r['title']} | **{r['status']}** | {impl} | {ev} | "
                     f"{', '.join(r['declared_not_executed']) or 'none'} |")
    lines += ["", "## Evidence per requirement", ""]
    for r in trace:
        lines += [f"### {r['id']} {r['title']} -- {r['status']}", "", f"Acceptance: {r['acceptance']}", ""]
        for i in r["evidence"]:
            lines.append(f"- [{'PASS' if i['passed'] else 'FAIL'}] {i['kind']} `{i['id']}` -- {i['detail']}")
        lines.append("")
    return "\n".join(lines)


def render_report(s: dict, ev: dict, trace: list[dict], plots: list[Path]) -> str:
    suite = ev["suite"] or {}
    g = s["gates"]
    L = ["# MotorPilot AI - verification report", "",
         f"Generated {s['generated_utc']} from executed evidence. **Simulation only** (software-in-the-loop: "
         "compiled C controller + synthetic Python motor model). No hardware, MCU or motor was used.", "",
         f"**Overall: {s['overall']}**", "", "| Gate | Result | Evidence |", "|---|---|---|"]
    b, u, cov, py = s["build"], s["c_unit_tests"], s["coverage"], s["python_tests"]
    rows = [
        ("Strict C11 build (-Werror)", g["build_strict_warnings"],
         f"{b['compiler']}, exit {b['exit_code']}, {b['compiler_warnings']} warnings, library `{b['artifact_id']}`"),
        ("C unit tests", g["c_unit_tests"], f"{u.get('passed')}/{u.get('tests')} tests, {u.get('checks')} checks"),
        ("SIL curated suite", g["sil_curated_suite"],
         f"{s['sil'].get('passed')}/{s['sil'].get('scenarios')} scenarios, "
         f"{s['sil'].get('assertions', 0) - s['sil'].get('assertions_failed', 0)}/{s['sil'].get('assertions')} assertions, run `{s['sil'].get('run_id')}`"),
        ("Verifier negative controls", g["negative_controls_rejected"],
         f"{sum(c['correctly_rejected'] for c in (ev['negative_controls'] or {}).get('controls', []))} wrong expectations rejected"),
        ("Python tests (pytest)", g["python_tests"], f"{py.get('passed')}/{py.get('total')} passed, {py.get('failed')} failed"),
        ("MCP protocol smoke (stdio)", g["mcp_protocol_smoke"], f"{s['mcp_smoke']['checks']} checks, mcp SDK {s['mcp_smoke']['sdk']}"),
        ("AI workflow, offline", g["ai_workflow_offline"], "fixture proposals -> validation -> gate -> approval -> MCP run -> diagnosis"),
        ("Requirements", g["requirements_all_pass"],
         f"{s['requirements']['PASS']}/{s['requirements']['total']} PASS, {s['requirements']['FAIL']} FAIL, "
         f"{s['requirements']['GAP']} GAP, {s['requirements']['NOT VERIFIED']} not verified"),
    ]
    L += [f"| {n} | {'PASS' if ok else 'FAIL'} | {e} |" for n, ok, e in rows]
    L += ["", "## Code coverage (tool-measured)", ""]
    if cov.get("available") is False:
        L.append(f"Not available: {cov.get('reason')}.")
    else:
        L += [f"Tool: {cov['tool']}. Scope: {cov['scope']}.", "",
              "| Kind | Covered | Total | % |", "|---|---|---|---|"]
        for k in ("line", "branch", "function", "region"):
            if cov.get(k):
                L.append(f"| {k} | {cov[k]['covered']} | {cov[k]['total']} | {cov[k]['percent']} |")
        L += ["", "Requirement coverage (distinct from code coverage) is in `artifacts/traceability.md`."]
    L += ["", "## SIL scenarios", "", "| Scenario | Requirements | Status | Key observed values |", "|---|---|---|---|"]
    show = ["final_mae_pct", "max_settling_time_s", "max_overshoot_pct", "peak_current_a", "peak_rpm",
            "fault_latency_samples", "first_fault_time_s", "disturbance_dip_rpm", "disturbance_recovery_s",
            "current_limit_samples", "reset_rejected_count", "reset_accepted_count", "repeat_identical"]
    for r in suite.get("results", []):
        asserted = {a["metric"] for a in r["assertions"]}
        vals = ", ".join(f"{k} = {_fmt(r['metrics'].get(k))} {METRIC_UNITS.get(k, '')}".rstrip()
                         for k in show if k in asserted or k in {"peak_current_a"})
        L.append(f"| `{r['id']}` | {', '.join(r['requirement_ids'])} | {r['status']} | {vals} |")
    L += ["", "### Step response (R-03, R-04, R-05)", "",
          "| Scenario | Step | Settling time (5 % band) | Overshoot (% of step) |", "|---|---|---|---|"]
    for sid in ("nominal_step_1500", "two_step_1500_3000"):
        for st in s["key_metrics"][sid]["steps"] or []:
            L.append(f"| `{sid}` | {st['from_rpm']:.0f} -> {st['to_rpm']:.0f} RPM at {st['t_s']:.3f} s | "
                     f"{_fmt(st['settling_time_s'])} s | {_fmt(st['overshoot_pct'], 2)} |")
    L += ["", "Final-window (last 0.5 s) mean absolute error: nominal "
          f"{_fmt(s['key_metrics']['nominal_step_1500']['final_mae_pct'], 4)} %, two-step "
          f"{_fmt(s['key_metrics']['two_step_1500_3000']['final_mae_pct'], 4)} % of target (limit 3 %)."]
    nc = ev["negative_controls"] or {}
    L += ["", "## Verifier negative controls (R-15)", ""]
    for c in nc.get("controls", []):
        L.append(f"- `{c['id']}`: verdict {c['verdict']} -> {'correctly rejected' if c['correctly_rejected'] else 'NOT REJECTED'}")
    L += ["", "## MCP integration (R-16)", ""]
    for c in (ev["mcp_smoke"] or {}).get("checks", []):
        L.append(f"- [{'PASS' if c['passed'] else 'FAIL'}] {c['check']}")
    ai = ev["ai_workflow"] or {}
    L += ["", "## AI-assisted workflow (R-17)", "",
          f"Offline demo ({ai.get('label', 'fixture')}):", ""]
    for name, ok in (ai.get("checks") or {}).items():
        L.append(f"- [{'PASS' if ok else 'FAIL'}] {name}")
    for e in ai.get("executions") or []:
        L.append(f"- executed approved `{e['id']}` via MCP: {e['status']} (run `{e['run_id']}`)")
    for d in ai.get("diagnoses") or []:
        L.append(f"- diagnosis `{d['markdown']}`: {', '.join(d['classifications'])}")
    live = ev["live_llm"]
    L += ["", "Live local model:"]
    if not live:
        L.append("- not run in this verification session (optional; `make live-llm`).")
    elif live.get("llm_error"):
        L.append(f"- attempted, model unavailable: {live['llm_error']}")
    else:
        L += [f"- {live['created_utc']}: model `{live['model']}` via local Ollama, measured latency {live['latency_s']} s; "
              f"{live['proposals_returned']} proposals returned, {live['valid']} schema-valid, {live['rejected']} rejected "
              f"(codes: {live['rejection_codes'] or 'none'}). Valid proposals were held pending; none were approved or executed.",
              f"- details: `artifacts/ai_workflow/live/comparison.json`"]
        for pid, notes in (live.get("review_notes") or {}).items():
            L.append(f"- reviewer note for pending `{pid}`: " + ("; ".join(notes) if notes else "none"))
        cov = live.get("coverage") or {}
        L.append("- versus curated suite: new requirements "
                 f"{cov.get('new_requirements_vs_curated') or 'none'}, new event types "
                 f"{cov.get('new_event_types_vs_curated') or 'none'}, new metrics {cov.get('new_metrics_vs_curated') or 'none'}.")
    mut = ev["mutation"]
    if mut:
        L += ["", "## Seeded-defect (mutation) check", "",
              f"{mut['detected']}/{mut['total']} seeded controller defects detected by the existing tests "
              "(temporary copies only; the real source and expectations were not modified).", "",
              "| Mutant | Description | Unit tests | SIL suite | Detected |", "|---|---|---|---|---|"]
        for m in mut["mutants"]:
            L.append(f"| `{m['id']}` | {m['description']} | {m['unit_failed']} failed | {m['sil_failed']} failed | "
                     f"{'yes' if m['detected'] else 'NO'} |")
        unit_only = [m["id"] for m in mut["mutants"] if m["detected"] and not m["sil_failed"]]
        if unit_only:
            L += ["", "Detected by unit tests only (the SIL suite alone would have missed them): "
                  + ", ".join(f"`{x}`" for x in unit_only) + "."]
        if mut.get("survived"):
            L += ["", "Survived (open test gaps): " + ", ".join(f"`{x}`" for x in mut["survived"]) + "."]
    L += ["", "## Plots", ""] + [f"- `{rel(p)}`" for p in plots]
    L += ["", "## Limitations", ""] + [f"- {x}" for x in s["limitations"]]
    L += ["", "## Reproduce", "", "```bash", "make setup", "make verify", "```", "",
          "Platform: " + json.dumps(s.get("platform") or {}), ""]
    return "\n".join(L)


def generate() -> dict:
    ev = collect_evidence()
    trace = build_traceability(ev)
    summary = build_summary(ev, trace)
    plots = sorted(PLOTS_DIR.glob("*.png")) if PLOTS_DIR.is_dir() else []
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    (ARTIFACTS_DIR / "verification_summary.json").write_text(json.dumps({**summary, "traceability": trace}, indent=2),
                                                             encoding="utf-8")
    (ARTIFACTS_DIR / "traceability.md").write_text(render_traceability(trace), encoding="utf-8")
    (ARTIFACTS_DIR / "verification_report.md").write_text(render_report(summary, ev, trace, plots), encoding="utf-8")
    return summary


def main() -> int:
    s = generate()
    print(f"overall: {s['overall']}  requirements: {s['requirements']}")
    for name, ok in s["gates"].items():
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    print("wrote artifacts/verification_report.md, artifacts/verification_summary.json, artifacts/traceability.md")
    return 0 if s["overall"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
