"""Fixed, allowlisted toolchain commands: CMake build, unit tests, coverage.

Every subprocess uses a fixed argument array (shell=False), repository-rooted
paths, a timeout, and captured, size-bounded output. Nothing here accepts a
user-supplied command or path.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from simulator.bridge import file_sha256
from simulator.paths import BUILD_DIR, COVERAGE_BUILD_DIR, REPO_ROOT, rel

LOG_LIMIT = 4000
FIRMWARE_SOURCE = REPO_ROOT / "firmware" / "src" / "motor_controller.c"
WARNING_RE = re.compile(r"\bwarning:", re.IGNORECASE)
ERROR_RE = re.compile(r"\berror:", re.IGNORECASE)


def _tail(text: str, limit: int = LOG_LIMIT) -> str:
    return text if len(text) <= limit else "...[truncated]...\n" + text[-limit:]


def _run(cmd: list[str], *, timeout: float, env: dict | None = None, cwd: Path = REPO_ROOT) -> dict[str, Any]:
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                              shell=False, env=env, check=False)
        out = (proc.stdout or "") + (proc.stderr or "")
        code = proc.returncode
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        out = ((exc.stdout or b"").decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""))
        code, timed_out = -1, True
    except FileNotFoundError as exc:
        out, code, timed_out = str(exc), -2, False
    return {"cmd": [rel(Path(c)) if os.path.isabs(c) else c for c in cmd], "exit_code": code,
            "timed_out": timed_out, "duration_s": round(time.perf_counter() - t0, 3), "output": out}


def cmake_executable() -> str | None:
    return shutil.which("cmake")


def build_firmware(*, build_dir: Path = BUILD_DIR, coverage: bool = False, clean: bool = False,
                   timeout: float = 300.0) -> dict[str, Any]:
    """Configure and build with CMake; returns a bounded, structured result."""
    cmake = cmake_executable()
    if cmake is None:
        return {"success": False, "exit_code": -2, "error": "cmake not found on PATH", "log": ""}
    if clean and build_dir.exists():
        shutil.rmtree(build_dir)
    build_type = "Debug" if coverage else "Release"
    configure = _run([cmake, "-S", str(REPO_ROOT), "-B", str(build_dir), f"-DCMAKE_BUILD_TYPE={build_type}",
                      f"-DMP_COVERAGE={'ON' if coverage else 'OFF'}", "-DMP_WERROR=ON"], timeout=timeout)
    steps = [configure]
    if configure["exit_code"] == 0:
        steps.append(_run([cmake, "--build", str(build_dir), "--clean-first"], timeout=timeout))
    full_log = "\n".join(s["output"] for s in steps)
    success = all(s["exit_code"] == 0 for s in steps) and len(steps) == 2
    manifest_path = build_dir / "motorpilot_build.json"
    manifest: dict[str, Any] = {}
    artifacts: dict[str, Any] = {}
    if success and manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        lib, test_bin = Path(manifest["shared_library"]), Path(manifest["unit_test_binary"])
        artifacts = {
            "shared_library": rel(lib),
            "shared_library_sha256": file_sha256(lib) if lib.is_file() else None,
            "unit_test_binary": rel(test_bin),
            "unit_test_binary_exists": test_bin.is_file(),
        }
        success = success and lib.is_file() and test_bin.is_file()
    exit_code = next((s["exit_code"] for s in steps if s["exit_code"] != 0), 0)
    return {
        "success": success,
        "exit_code": exit_code,
        "build_type": build_type,
        "coverage_instrumented": coverage,
        "commands": [s["cmd"] for s in steps],
        "duration_s": round(sum(s["duration_s"] for s in steps), 3),
        "compiler_warnings": len(WARNING_RE.findall(full_log)),
        "compiler_errors": len(ERROR_RE.findall(full_log)),
        "warning_flags": manifest.get("warning_flags"),
        "compiler": f"{manifest.get('c_compiler_id', '?')} {manifest.get('c_compiler_version', '?')}",
        "artifact_id": (artifacts.get("shared_library_sha256") or "")[:12] or None,
        "artifacts": artifacts,
        "log": _tail(full_log),
    }


def unit_test_binary(build_dir: Path = BUILD_DIR) -> Path | None:
    manifest = build_dir / "motorpilot_build.json"
    if not manifest.is_file():
        return None
    path = Path(json.loads(manifest.read_text(encoding="utf-8"))["unit_test_binary"])
    return path if path.is_file() else None


def parse_unit_output(stdout: str) -> tuple[list[dict], dict | None]:
    tests, summary = [], None
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if obj.get("type") == "test":
            tests.append(obj)
        elif obj.get("type") == "summary":
            summary = obj
    return tests, summary


def run_unit_tests(*, build_dir: Path = BUILD_DIR, timeout: float = 120.0,
                   env_extra: dict[str, str] | None = None) -> dict[str, Any]:
    binary = unit_test_binary(build_dir)
    if binary is None:
        return {"success": False, "exit_code": -2, "error": "unit-test binary not built", "tests": [],
                "summary": None}
    env = {**os.environ, **(env_extra or {})}
    t0 = time.perf_counter()
    try:
        proc = subprocess.run([str(binary)], cwd=REPO_ROOT, capture_output=True, text=True,
                              timeout=timeout, shell=False, env=env, check=False)
        code, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired:
        code, stdout, stderr = -1, "", "timeout"
    tests, summary = parse_unit_output(stdout)
    consistent = summary is not None and summary["tests"] == len(tests) and (
        (code == 0) == (summary["failed"] == 0))
    return {
        "success": code == 0 and consistent,
        "exit_code": code,
        "binary": rel(binary),
        "duration_s": round(time.perf_counter() - t0, 3),
        "summary": summary,
        "output_consistent_with_exit_code": consistent,
        "tests": tests,
        "stderr": _tail(stderr, 2000),
    }


def _find_llvm_tool(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    xcrun = shutil.which("xcrun")
    if xcrun:
        res = _run([xcrun, "--find", name], timeout=30)
        if res["exit_code"] == 0 and res["output"].strip():
            return res["output"].strip().splitlines()[-1]
    return None


def measure_coverage(*, timeout: float = 300.0) -> dict[str, Any]:
    """Build an instrumented unit-test binary, run it and report tool-measured coverage
    of firmware/src/motor_controller.c. Reports 'available: false' rather than guessing."""
    build = build_firmware(build_dir=COVERAGE_BUILD_DIR, coverage=True, clean=True, timeout=timeout)
    if not build["success"]:
        return {"available": False, "reason": "instrumented build failed", "build_log": build["log"]}
    manifest = json.loads((COVERAGE_BUILD_DIR / "motorpilot_build.json").read_text(encoding="utf-8"))
    kind = manifest.get("coverage")
    binary = Path(manifest["unit_test_binary"])
    if kind == "llvm":
        profraw = COVERAGE_BUILD_DIR / "unit.profraw"
        profdata = COVERAGE_BUILD_DIR / "unit.profdata"
        tests = run_unit_tests(build_dir=COVERAGE_BUILD_DIR, env_extra={"LLVM_PROFILE_FILE": str(profraw)})
        profdata_tool, cov_tool = _find_llvm_tool("llvm-profdata"), _find_llvm_tool("llvm-cov")
        if not (profdata_tool and cov_tool):
            return {"available": False, "reason": "llvm-profdata/llvm-cov not found"}
        merge = _run([profdata_tool, "merge", "-sparse", str(profraw), "-o", str(profdata)], timeout=timeout)
        if merge["exit_code"] != 0:
            return {"available": False, "reason": "llvm-profdata merge failed: " + _tail(merge["output"], 500)}
        export = _run([cov_tool, "export", "-summary-only", str(binary), f"-instr-profile={profdata}",
                       str(FIRMWARE_SOURCE)], timeout=timeout)
        if export["exit_code"] != 0:
            return {"available": False, "reason": "llvm-cov export failed: " + _tail(export["output"], 500)}
        data = json.loads(export["output"])
        files = [f for f in data["data"][0]["files"] if f["filename"].endswith("motor_controller.c")]
        if not files:
            return {"available": False, "reason": "firmware source not present in coverage data"}
        s = files[0]["summary"]
        show = _run([cov_tool, "show", str(binary), f"-instr-profile={profdata}", "-show-branches=count",
                     "-show-line-counts-or-regions", str(FIRMWARE_SOURCE)], timeout=timeout)
        version = _run([cov_tool, "--version"], timeout=30)["output"].strip().splitlines()
        def pick(key: str) -> dict:
            return {"covered": s[key]["covered"], "total": s[key]["count"], "percent": round(s[key]["percent"], 2)}
        return {
            "available": True,
            "tool": "llvm source-based coverage (" + next(
                (v.strip() for v in version if "LLVM version" in v), "llvm-cov") + ")",
            "scope": "firmware/src/motor_controller.c exercised by the native unit-test binary only",
            "unit_tests_exit_code": tests["exit_code"],
            "line": pick("lines"),
            "branch": pick("branches"),
            "function": pick("functions"),
            "region": pick("regions"),
            "annotated_source": show["output"] if show["exit_code"] == 0 else None,
        }
    if kind == "gcov":
        tests = run_unit_tests(build_dir=COVERAGE_BUILD_DIR)
        # gcov must match the compiler that wrote the .gcno files (gcc-15 -> gcov-15).
        major = str(manifest.get("c_compiler_version", "")).split(".")[0]
        gcov = (shutil.which(f"gcov-{major}") if major.isdigit() else None) or shutil.which("gcov")
        # Only the unit-test target is instrumented; its object is .../test_controller.dir/.../motor_controller.c.o
        gcdas = sorted(COVERAGE_BUILD_DIR.rglob("motor_controller.c.gcda"),
                       key=lambda p: "test_controller.dir" not in str(p))
        if not gcov or not gcdas:
            return {"available": False, "reason": "gcov or motor_controller.c.gcda not found"}
        # CMake names coverage files after the object ("motor_controller.c.gcda"). With -o <directory>,
        # gcov would look for "motor_controller.gcda" and find nothing; with -o <file> it strips only
        # the last extension, which matches CMake's naming.
        res = _run([gcov, "-b", "-c", "-o", str(gcdas[0]), str(FIRMWARE_SOURCE)], timeout=timeout,
                   cwd=COVERAGE_BUILD_DIR)
        summary = parse_gcov_summary(res["output"], FIRMWARE_SOURCE.name)
        if res["exit_code"] != 0 or summary is None:
            return {"available": False, "reason": f"gcov exit {res['exit_code']}; no summary for "
                    f"{FIRMWARE_SOURCE.name}: " + _tail(res["output"], 500)}
        annotated = COVERAGE_BUILD_DIR / f"{FIRMWARE_SOURCE.name}.gcov"
        version = _run([gcov, "--version"], timeout=30)["output"].strip().splitlines()
        return {
            "available": True,
            "tool": f"gcov ({version[0].strip() if version else 'unknown version'})",
            "scope": "firmware/src/motor_controller.c exercised by the native unit-test binary only",
            "unit_tests_exit_code": tests["exit_code"],
            "line": summary["line"],
            "branch": summary["branch"],
            "function": None,
            "region": None,
            "annotated_source": annotated.read_text(encoding="utf-8", errors="replace")
            if annotated.is_file() else None,
        }
    return {"available": False, "reason": f"unsupported coverage kind {kind!r}"}


def parse_gcov_summary(output: str, source_name: str) -> dict | None:
    """Pick the summary block of `source_name` out of `gcov -b -c` output.

    gcov prints one block per file (headers with inline code can appear too):
        File '.../motor_controller.c'
        Lines executed:100.00% of 296
        Branches executed:100.00% of 160
        Taken at least once:99.38% of 160
    Returns {"line": {...}, "branch": {... or None}}, or None when the file's
    line summary is missing, so callers never report coverage they did not get.
    """
    blocks = re.split(r"(?m)^File '", output)
    for block in blocks[1:]:
        name = block.split("'", 1)[0]
        if Path(name).name != source_name:
            continue

        def grab(label: str) -> dict | None:
            m = re.search(rf"(?m)^{label}:\s*([\d.]+)% of (\d+)", block)
            if not m:
                return None
            pct, total = float(m.group(1)), int(m.group(2))
            return {"covered": round(pct * total / 100.0), "total": total, "percent": pct}

        line = grab("Lines executed")
        if line is None:
            return None
        return {"line": line, "branch": grab("Taken at least once")}
    return None
