"""One-command baseline verification (simulation only).

  python -m verification.pipeline                  # baseline + seeded-defect check
  python -m verification.pipeline --skip-mutation  # P0 baseline only

Steps, in order, each writing evidence under artifacts/evidence/:
  1 clean strict build      5 verifier negative controls   9 plots from the suite run
  2 C unit tests            6 pytest (junit with req IDs)  10 reports + traceability
  3 tool-measured coverage  7 MCP stdio protocol smoke
  4 curated SIL suite       8 offline AI workflow demo (isolated demo registry)
  (P1) seeded-defect mutation check on temporary copies, unless --skip-mutation

Stale evidence is removed first, so every report line comes from this run.
Exit status is 0 only if every gate passed. Subprocesses use fixed argument
arrays (shell=False) with timeouts.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import platform
import shutil
import subprocess
import sys
import time
from importlib import metadata
from pathlib import Path
from typing import Any, Callable

from simulator.paths import ARTIFACTS_DIR, EVIDENCE_DIR, PLOTS_DIR, REPO_ROOT, RUNS_DIR, rel

TEST_TMP = ARTIFACTS_DIR / "test_tmp"


def _portable(text: str) -> str:
    """Evidence is meant to be shareable: replace local absolute paths (tool logs
    echo them) with <repo> / ~ so no machine-specific home path is recorded."""
    text = text.replace(str(REPO_ROOT), "<repo>")
    return text.replace(str(Path.home()), "~")


def _write(name: str, obj: Any) -> None:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    (EVIDENCE_DIR / name).write_text(_portable(json.dumps(obj, indent=2)), encoding="utf-8")


def _subprocess(args: list[str], timeout: float) -> dict:
    t0 = time.perf_counter()
    try:
        proc = subprocess.run([sys.executable, *args], cwd=REPO_ROOT, capture_output=True, text=True,
                              timeout=timeout, shell=False, check=False)
        code, out = proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired:
        code, out = -1, "timeout"
    tail = out if len(out) <= 3000 else "...[truncated]...\n" + out[-3000:]
    return {"cmd": ["python", *args], "exit_code": code, "duration_s": round(time.perf_counter() - t0, 2),
            "output_tail": tail}


def _versions() -> dict:
    def ver(pkg: str) -> str | None:
        try:
            return metadata.version(pkg)
        except metadata.PackageNotFoundError:
            return None
    cmake = shutil.which("cmake")
    cmake_v = None
    if cmake:
        res = subprocess.run([cmake, "--version"], capture_output=True, text=True, timeout=30, shell=False, check=False)
        cmake_v = (res.stdout.splitlines() or [""])[0]
    translated = None
    sysctl = shutil.which("sysctl")
    if platform.system() == "Darwin" and sysctl:
        res = subprocess.run([sysctl, "-n", "sysctl.proc_translated"], capture_output=True, text=True, timeout=10,
                             shell=False, check=False)
        translated = res.stdout.strip() == "1" if res.returncode == 0 else None
    return {"os": platform.platform(), "machine": platform.machine(), "rosetta_translated": translated,
            "python": platform.python_version(),
            "cmake": cmake_v, **{p: ver(p) for p in ("numpy", "matplotlib", "mcp", "jsonschema", "pytest", "pydantic")}}


def step_build() -> tuple[bool, str]:
    from verification.toolchain import build_firmware
    res = build_firmware(clean=True)
    _write("build.json", res)
    return res["success"] and res["compiler_warnings"] == 0, (
        f"{res.get('compiler')}, exit {res['exit_code']}, {res['compiler_warnings']} warnings, "
        f"library {res.get('artifact_id')}")


def step_unit() -> tuple[bool, str]:
    from verification.toolchain import run_unit_tests
    res = run_unit_tests()
    _write("unit_tests.json", res)
    s = res.get("summary") or {}
    return res["success"], f"{s.get('passed')}/{s.get('tests')} tests, {s.get('checks')} checks, exit {res['exit_code']}"


def step_coverage() -> tuple[bool, str]:
    from verification.toolchain import measure_coverage
    res = measure_coverage()
    annotated = res.pop("annotated_source", None)
    if annotated:
        (EVIDENCE_DIR / "coverage_annotated.txt").write_text(annotated, encoding="utf-8")
        res["annotated_source_file"] = rel(EVIDENCE_DIR / "coverage_annotated.txt")
    if res.get("available") and not res.get("line"):
        res = {"available": False, "reason": "coverage tool reported no line summary"}
    _write("coverage.json", res)
    if not res.get("available"):
        # Coverage is informative: unavailability is reported, not a verification failure.
        return True, f"not available: {res.get('reason')}"
    branch = f"{res['branch']['percent']}%" if res.get("branch") else "n/a"
    return True, f"line {res['line']['percent']}%, branch {branch} ({res['tool']})"


_suite_run: dict = {}


def step_suite() -> tuple[bool, str]:
    from verification.runner import run_suite
    doc = run_suite()
    _suite_run.update(doc)
    _write("suite_run.json", {"run_id": doc["run_id"], "summary": doc["summary"],
                              "results": rel(RUNS_DIR / doc["run_id"] / "results.json")})
    s = doc["summary"]
    return s["passed"] == s["scenarios"], (f"{s['passed']}/{s['scenarios']} scenarios, "
                                           f"{s['assertions'] - s['assertions_failed']}/{s['assertions']} assertions, "
                                           f"run {doc['run_id']}")


def step_negative() -> tuple[bool, str]:
    from verification.runner import run_negative_controls
    res = run_negative_controls()
    _write("negative_controls.json", res)
    n = sum(c["correctly_rejected"] for c in res["controls"])
    return res["all_rejected"], f"{n}/{len(res['controls'])} intentionally wrong expectations rejected"


def step_pytest() -> tuple[bool, str]:
    res = _subprocess(["-m", "pytest", "-q", "-p", "no:cacheprovider",
                       f"--junitxml={EVIDENCE_DIR / 'pytest.xml'}"], timeout=900)
    _write("pytest_run.json", res)
    shutil.rmtree(TEST_TMP, ignore_errors=True)
    last = [ln for ln in res["output_tail"].splitlines() if ln.strip()][-1:] or ["no output"]
    return res["exit_code"] == 0, last[0].strip("= ")


def step_mcp() -> tuple[bool, str]:
    res = _subprocess(["-m", "agent.mcp_smoke"], timeout=300)
    path = EVIDENCE_DIR / "mcp_smoke.json"
    doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    ok = res["exit_code"] == 0 and bool(doc.get("passed"))
    return ok, f"{sum(c['passed'] for c in doc.get('checks', []))}/{len(doc.get('checks', []))} protocol checks"


def step_ai_demo() -> tuple[bool, str]:
    res = _subprocess(["-m", "agent.workflow", "demo", "--scripted-approval"], timeout=600)
    path = EVIDENCE_DIR / "ai_workflow.json"
    doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    ok = res["exit_code"] == 0 and bool(doc.get("passed"))
    checks = doc.get("checks", {})
    return ok, f"{sum(checks.values())}/{len(checks)} workflow checks (offline fixture, demo registry)"


def step_plots() -> tuple[bool, str]:
    from verification.plots import plot_run
    if not _suite_run:
        return False, "no suite run to plot"
    if PLOTS_DIR.is_dir():
        for old in PLOTS_DIR.glob("*.png"):
            old.unlink()
    written = plot_run(RUNS_DIR / _suite_run["run_id"], PLOTS_DIR)
    return len(written) > 0, f"{len(written)} PNG files in {rel(PLOTS_DIR)}"


def step_mutation() -> tuple[bool, str]:
    from verification.mutation import run_mutation
    res = run_mutation()
    _write("mutation.json", res)
    return res["detected"] == res["total"], f"{res['detected']}/{res['total']} seeded defects detected"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--skip-mutation", action="store_true", help="skip the seeded-defect check (P1, ~30 s)")
    args = ap.parse_args(argv)

    if EVIDENCE_DIR.is_dir():
        shutil.rmtree(EVIDENCE_DIR)
    EVIDENCE_DIR.mkdir(parents=True)
    started = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
    steps: list[tuple[str, Callable[[], tuple[bool, str]]]] = [
        ("build", step_build), ("unit_tests", step_unit), ("coverage", step_coverage), ("sil_suite", step_suite),
        ("negative_controls", step_negative), ("pytest", step_pytest), ("mcp_smoke", step_mcp),
        ("ai_workflow_demo", step_ai_demo), ("plots", step_plots),
    ]
    if not args.skip_mutation:
        steps.append(("mutation", step_mutation))
    record: dict[str, Any] = {"started_utc": started, "platform": _versions(), "steps": []}
    t_all = time.perf_counter()
    for i, (name, fn) in enumerate(steps, 1):
        t0 = time.perf_counter()
        try:
            ok, detail = fn()
        except Exception as exc:  # noqa: BLE001 - a crashed step is a failed step
            ok, detail = False, f"{type(exc).__name__}: {exc}"[:400]
        dur = round(time.perf_counter() - t0, 2)
        record["steps"].append({"step": name, "passed": ok, "duration_s": dur, "detail": detail})
        print(f"[{i:2d}/{len(steps) + 1}] {'PASS' if ok else 'FAIL'}  {name:18s} {dur:7.2f}s  {detail}", flush=True)
        _write("pipeline.json", record)
        if name == "build" and not ok:
            print("build failed; later steps would test a stale or missing library - stopping.")
            break

    from verification.report import generate
    summary = generate()
    record["report"] = {"overall": summary["overall"], "requirements": summary["requirements"],
                        "gates": summary["gates"]}
    record["finished_utc"] = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
    record["duration_s"] = round(time.perf_counter() - t_all, 2)
    steps_ok = all(s["passed"] for s in record["steps"]) and len(record["steps"]) == len(steps)
    record["passed"] = steps_ok and summary["overall"] == "PASS"
    _write("pipeline.json", record)
    r = summary["requirements"]
    print(f"[{len(steps) + 1:2d}/{len(steps) + 1}] {'PASS' if summary['overall'] == 'PASS' else 'FAIL'}  report             "
          f"requirements {r['PASS']}/{r['total']} PASS, {r['FAIL']} FAIL, {r['GAP']} GAP, {r['NOT VERIFIED']} not verified")
    print(f"\nOVERALL: {'PASS' if record['passed'] else 'FAIL'} in {record['duration_s']} s (simulation only)")
    print("report:  artifacts/verification_report.md\nsummary: artifacts/verification_summary.json\n"
          "trace:   artifacts/traceability.md\nplots:   artifacts/plots/")
    return 0 if record["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
