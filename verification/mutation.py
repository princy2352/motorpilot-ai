"""Seeded-defect (mutation) check, P1.

Each mutant is one exact textual change to a TEMPORARY COPY of the controller
source under build/mutation/<id>/. The copy is built with the same CMake
project, then the existing C unit tests and the curated SIL suite are run
against it. A mutant is "detected" if at least one unit test or scenario
fails (or errors). The real firmware/, tests/ and expectations are never
modified; build/mutation/ is deleted afterwards.

  python -m verification.mutation
"""
from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

from simulator.bridge import FirmwareLibrary
from simulator.paths import BUILD_DIR, REPO_ROOT
from verification.registry import registry
from verification.runner import execute_scenario
from verification.toolchain import cmake_executable, run_unit_tests, _run

MUTATION_ROOT = BUILD_DIR / "mutation"
SOURCE_REL = Path("firmware/src/motor_controller.c")

# (id, requirement it would violate, description, exact old text, replacement)
MUTANTS: list[tuple[str, str, str, str, str]] = [
    ("M01_trip_threshold", "R-09", "overcurrent trip threshold raised by 50 %",
     "if (amps >= cfg->trip_current_a) {", "if (amps >= (cfg->trip_current_a * 1.5f)) {"),
    ("M02_reset_while_enabled", "R-12", "reset accepted while the enable input is still asserted",
     "(in->enabled == 0u) &&\n           (in->sensor_valid != 0u)", "(in->sensor_valid != 0u)"),
    ("M03_no_antiwindup", "R-07", "upward integrator clamp removed (integrator winds up)",
     "if (i_candidate > limit) {\n            i_new = limit;", "if (i_candidate > limit) {\n            (void)limit;"),
    ("M04_duty_unbounded", "R-06", "duty clamped to 1.0 instead of the ceiling / max_duty",
     "duty = mc_clampf(u, 0.0f, upper);", "duty = mc_clampf(u, 0.0f, 1.0f);"),
    ("M05_stall_delayed", "R-13", "stall fault needs twice the configured time",
     "if (ctl->stall_count >= ctl->stall_limit) {", "if (ctl->stall_count >= (ctl->stall_limit * 2u)) {"),
    ("M06_nan_unchecked", "R-10", "non-finite sensor readings no longer rejected",
     "if (!isfinite(rpm) || !isfinite(amps) ||\n        (rpm", "if ((rpm"),
    ("M07_cmd_clamp_overspeed", "R-06", "command clamped to overspeed_rpm instead of max_rpm",
     "if (target > cfg->max_rpm) {\n        *flags |= MC_FLAG_CMD_CLAMPED;\n        return cfg->max_rpm;",
     "if (target > cfg->overspeed_rpm) {\n        *flags |= MC_FLAG_CMD_CLAMPED;\n        return cfg->overspeed_rpm;"),
    ("M08_no_foldback", "R-08", "soft current-limit foldback disabled",
     "if (foldback < ctl->duty_ceiling) {\n            ctl->duty_ceiling = foldback;",
     "if (foldback < ctl->duty_ceiling) {\n            (void)foldback;"),
    ("M09_fault_not_zeroed", "R-09", "duty not forced to zero in the sample that latches a fault",
     "if (ctl->state == MC_STATE_FAULT) {\n        mc_force_zero(ctl);\n        mc_write_output",
     "if (ctl->state == MC_STATE_FAULT) {\n        mc_write_output"),
    ("M10_overspeed_off", "R-11", "overspeed comparator compares against max_rpm * 10",
     "if (rpm > cfg->overspeed_rpm) {", "if (rpm > (cfg->max_rpm * 10.0f)) {"),
]


def _prepare(mutant_dir: Path, old: str, new: str) -> None:
    src_dir = mutant_dir / "src"
    if mutant_dir.exists():
        shutil.rmtree(mutant_dir)
    src_dir.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "CMakeLists.txt", src_dir / "CMakeLists.txt")
    shutil.copytree(REPO_ROOT / "firmware", src_dir / "firmware")
    shutil.copytree(REPO_ROOT / "tests" / "c", src_dir / "tests" / "c")
    target = src_dir / SOURCE_REL
    text = target.read_text(encoding="utf-8")
    if text.count(old) != 1:
        raise ValueError(f"mutation anchor occurs {text.count(old)} times (must be exactly once)")
    target.write_text(text.replace(old, new), encoding="utf-8")


def run_mutant(mid: str, req: str, desc: str, old: str, new: str, scenarios: list[dict]) -> dict:
    t0 = time.perf_counter()
    mdir = MUTATION_ROOT / mid
    res = {"id": mid, "requirement": req, "description": desc, "compiled": False, "unit_failed": None,
           "unit_exit_code": None, "unit_failed_ids": [], "sil_failed": None, "sil_failed_ids": [],
           "detected": False, "error": None}
    try:
        _prepare(mdir, old, new)
        cmake = cmake_executable()
        build_dir = mdir / "build"
        conf = _run([cmake, "-S", str(mdir / "src"), "-B", str(build_dir), "-DCMAKE_BUILD_TYPE=Release",
                     "-DMP_WERROR=OFF", "-DMP_COVERAGE=OFF"], timeout=180)
        built = conf["exit_code"] == 0 and _run([cmake, "--build", str(build_dir)], timeout=180)["exit_code"] == 0
        res["compiled"] = built
        if not built:
            res["error"] = "mutant did not compile (not counted as detected)"
            return res
        unit = run_unit_tests(build_dir=build_dir, timeout=60)
        failed_ids = [t["id"] for t in unit["tests"] if t["result"] != "PASS"]
        res["unit_exit_code"] = unit["exit_code"]
        res["unit_failed_ids"] = failed_ids
        # A crash or an exit code that disagrees with the parsed output also counts as a failure.
        res["unit_failed"] = len(failed_ids) if unit["output_consistent_with_exit_code"] else max(1, len(failed_ids))
        manifest = json.loads((build_dir / "motorpilot_build.json").read_text(encoding="utf-8"))
        fw = FirmwareLibrary(Path(manifest["shared_library"]))
        sil = [execute_scenario(s, fw, None) for s in scenarios]
        res["sil_failed_ids"] = [r["id"] for r in sil if r["status"] != "PASS"]
        res["sil_failed"] = len(res["sil_failed_ids"])
        res["detected"] = res["unit_failed"] > 0 or res["sil_failed"] > 0
    except Exception as exc:  # noqa: BLE001 - reported, never counted as detected
        res["error"] = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        res["duration_s"] = round(time.perf_counter() - t0, 2)
    return res


def run_mutation() -> dict:
    if cmake_executable() is None:
        return {"total": len(MUTANTS), "detected": 0, "mutants": [], "error": "cmake not found"}
    scenarios = [s for s in registry().values() if s["_source"] == "curated"]
    mutants = [run_mutant(*m, scenarios=scenarios) for m in MUTANTS]
    shutil.rmtree(MUTATION_ROOT, ignore_errors=True)
    return {
        "method": "one exact textual change per temporary copy of firmware/src/motor_controller.c; "
                  "existing C unit tests + curated SIL suite re-run unchanged",
        "total": len(mutants),
        "compiled": sum(m["compiled"] for m in mutants),
        "detected": sum(m["detected"] for m in mutants),
        "detected_by_unit": sum(bool(m["unit_failed"]) for m in mutants),
        "detected_by_sil": sum(bool(m["sil_failed"]) for m in mutants),
        "survived": [m["id"] for m in mutants if not m["detected"]],
        "mutants": mutants,
    }


def main() -> int:
    res = run_mutation()
    for m in res["mutants"]:
        print(f"  {'DETECTED' if m['detected'] else 'SURVIVED':8s} {m['id']:26s} unit_failed={m['unit_failed']} "
              f"sil_failed={m['sil_failed']}  {m['error'] or ''}")
    print(f"detected {res['detected']}/{res['total']}")
    return 0 if res["detected"] == res["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
