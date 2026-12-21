"""Verification runner: executes registered scenarios and stores evidence.

Each invocation creates artifacts/runs/<run_id>/ with one CSV per scenario
execution and results.json holding metrics, assertion verdicts, conditions
and the SHA-256 of the exact shared library that was exercised. Verdicts are
computed only from simulated data produced in this run.

CLI:
  python -m verification.runner --suite curated
  python -m verification.runner --scenario nominal_step_1500
  python -m verification.runner --negative-controls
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
from pathlib import Path
from typing import Any

from simulator.bridge import FirmwareLibrary, read_build_manifest
from simulator.metrics import evaluate_assertion
from simulator.paths import RUNS_DIR, rel
from simulator.run import log_digest, simulate, write_csv
from verification.registry import get_registered, load_negative_controls, registry, strip_private

RUN_ID_RE = re.compile(r"^run-\d{8}T\d{6}Z-[0-9a-f]{6}$")
MAX_RUNS_KEPT = 40


def new_run_id() -> str:
    stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"run-{stamp}-{secrets.token_hex(3)}"


def utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def run_dir_for(run_id: str) -> Path:
    if not RUN_ID_RE.match(run_id or ""):
        raise ValueError("invalid run_id format")
    path = (RUNS_DIR / run_id).resolve()
    if path.parent != RUNS_DIR.resolve():
        raise ValueError("run_id escapes runs directory")
    return path


def execute_scenario(scenario: dict, firmware: FirmwareLibrary, out_dir: Path | None) -> dict[str, Any]:
    """Run one scenario (repeat_runs times) and evaluate its assertions."""
    scn = strip_private(scenario)
    repeats = int(scn.get("repeat_runs", 1))
    t0 = time.perf_counter()
    digests: list[str] = []
    try:
        result: dict[str, Any] = {}
        log = None
        for i in range(repeats):
            log_i, result_i = simulate(scn, firmware)
            digests.append(log_digest(log_i))
            if i == 0:
                log, result = log_i, result_i
        metrics = result["metrics"]
        if repeats > 1:
            metrics["repeat_identical"] = len(set(digests)) == 1
        assertions = [evaluate_assertion(metrics, a) for a in scn["assertions"]]
        status = "PASS" if all(a["passed"] for a in assertions) else "FAIL"
        csv_name = None
        if out_dir is not None and log is not None:
            csv_name = f"{scn['id']}.csv"
            write_csv(log, out_dir / csv_name)
        error = None
    except Exception as exc:  # noqa: BLE001 - reported as an ERROR verdict, never a pass
        metrics, assertions, status, csv_name = {}, [], "ERROR", None
        result = {"conditions": {}}
        error = f"{type(exc).__name__}: {exc}"[:500]
    return {
        "id": scn["id"],
        "title": scn.get("title", ""),
        "source": scenario.get("_source", "curated"),
        "requirement_ids": scn["requirement_ids"],
        "status": status,
        "error": error,
        "assertions": assertions,
        "metrics": metrics,
        "conditions": result.get("conditions", {}),
        "log_sha256": digests[0] if digests else None,
        "repeat_digests": digests if repeats > 1 else None,
        "csv": csv_name,
        "host_runtime_s": round(time.perf_counter() - t0, 3),
    }


def _prune_runs() -> None:
    if not RUNS_DIR.is_dir():
        return
    runs = sorted(p for p in RUNS_DIR.iterdir() if p.is_dir() and RUN_ID_RE.match(p.name))
    for old in runs[:-MAX_RUNS_KEPT]:
        shutil.rmtree(old, ignore_errors=True)


def run_scenarios(scenarios: list[dict], *, kind: str, firmware: FirmwareLibrary | None = None) -> dict:
    firmware = firmware or FirmwareLibrary()
    run_id = new_run_id()
    out_dir = run_dir_for(run_id)
    out_dir.mkdir(parents=True, exist_ok=False)
    started = utc_now()
    results = [execute_scenario(s, firmware, out_dir) for s in scenarios]
    try:
        manifest = read_build_manifest(firmware.path.parent.parent)
    except Exception:  # noqa: BLE001 - manifest is informative only
        manifest = {}
    summary = {
        "scenarios": len(results),
        "passed": sum(r["status"] == "PASS" for r in results),
        "failed": sum(r["status"] == "FAIL" for r in results),
        "errors": sum(r["status"] == "ERROR" for r in results),
        "assertions": sum(len(r["assertions"]) for r in results),
        "assertions_failed": sum(1 for r in results for a in r["assertions"] if not a["passed"]),
    }
    doc = {
        "run_id": run_id,
        "kind": kind,
        "started_utc": started,
        "finished_utc": utc_now(),
        "simulation_only": True,
        "firmware": {
            "library": rel(firmware.path),
            "library_sha256": firmware.sha256,
            "abi": firmware.abi,
            "compiler": f"{manifest.get('c_compiler_id', '?')} {manifest.get('c_compiler_version', '?')}",
        },
        "summary": summary,
        "results": results,
    }
    (out_dir / "results.json").write_text(json.dumps(doc, indent=2), encoding="utf-8")
    _prune_runs()
    return doc


def run_suite(firmware: FirmwareLibrary | None = None) -> dict:
    curated = [s for s in registry().values() if s["_source"] == "curated"]
    return run_scenarios(curated, kind="curated_suite", firmware=firmware)


def run_registered(scenario_id: str, firmware: FirmwareLibrary | None = None) -> dict:
    scenario = get_registered(scenario_id)
    if scenario is None:
        raise KeyError(f"scenario '{scenario_id}' is not a registered curated or approved scenario")
    return run_scenarios([scenario], kind=f"single:{scenario['_source']}", firmware=firmware)


def run_negative_controls(firmware: FirmwareLibrary | None = None) -> dict:
    """Execute scenarios with intentionally wrong expectations; each must FAIL."""
    firmware = firmware or FirmwareLibrary()
    controls = []
    for scn in load_negative_controls():
        res = execute_scenario(scn, firmware, None)
        controls.append({
            "id": scn["id"],
            "description": scn.get("description", ""),
            "verdict": res["status"],
            "failed_assertions": [a for a in res["assertions"] if not a["passed"]],
            "correctly_rejected": res["status"] == "FAIL",
        })
    return {
        "checked_utc": utc_now(),
        "controls": controls,
        "all_rejected": bool(controls) and all(c["correctly_rejected"] for c in controls),
    }


def load_results(run_id: str) -> dict:
    path = run_dir_for(run_id) / "results.json"
    if not path.is_file():
        raise FileNotFoundError(f"no results for {run_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def _print_summary(doc: dict) -> None:
    print(f"run_id: {doc['run_id']}  ({doc['kind']}, simulation only)")
    for r in doc["results"]:
        failed = [f"{a['metric']} obs={a['observed']} {a['op']} {a['expected']}"
                  for a in r["assertions"] if not a["passed"]]
        print(f"  {r['status']:5s} {r['id']:28s} reqs={','.join(r['requirement_ids'])}"
              + (f"  -> {'; '.join(failed)}" if failed else "") + (f"  ERROR {r['error']}" if r["error"] else ""))
    s = doc["summary"]
    print(f"scenarios: {s['passed']}/{s['scenarios']} passed, {s['failed']} failed, {s['errors']} errors; "
          f"assertions failed: {s['assertions_failed']}/{s['assertions']}")
    print(f"evidence: {rel(RUNS_DIR / doc['run_id'])}/results.json")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run registered SIL scenarios (simulation only).")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--suite", choices=["curated"])
    group.add_argument("--scenario")
    group.add_argument("--negative-controls", action="store_true")
    args = ap.parse_args(argv)
    if args.negative_controls:
        res = run_negative_controls()
        for c in res["controls"]:
            print(f"  {'REJECTED' if c['correctly_rejected'] else 'NOT REJECTED':12s} {c['id']} (verdict {c['verdict']})")
        print("negative controls:", "all rejected" if res["all_rejected"] else "PROBLEM: some passed")
        return 0 if res["all_rejected"] else 1
    try:
        doc = run_suite() if args.suite else run_registered(args.scenario)
    except KeyError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    _print_summary(doc)
    return 0 if doc["summary"]["passed"] == doc["summary"]["scenarios"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
