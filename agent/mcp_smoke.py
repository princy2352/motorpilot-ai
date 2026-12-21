"""Protocol-level MCP smoke test (real client <-> real stdio server).

Checks: initialize handshake, tools/list contents and schemas, successful
calls of every required tool, and typed errors for invalid or unauthorized
arguments. Writes artifacts/evidence/mcp_smoke.json and exits non-zero on any
failed check.

Run:  python -m agent.mcp_smoke
"""
from __future__ import annotations

import datetime as _dt
import json
import sys
import time
from importlib.metadata import version

import anyio

from agent.mcp_client import connect
from simulator.paths import EVIDENCE_DIR

REQUIRED_TOOLS = {
    "get_requirements", "build_firmware", "run_unit_tests", "run_scenario",
    "get_verification_results", "validate_proposed_scenario",
}
OPTIONAL_TOOLS = {"list_scenarios", "run_curated_suite"}

MALFORMED_PROPOSAL = json.dumps({
    "schema_version": 1, "id": "prop_bad", "title": "bad", "duration_s": 99,
    "commands": [{"time_s": 0, "rpm": 1500}], "events": [{"time_s": 0, "type": "shell_exec", "cmd": "rm -rf /"}],
    "assertions": [{"metric": "made_up_metric", "op": "<=", "value": 1}], "requirement_ids": ["R-99"],
})


async def run_smoke() -> dict:
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: object = None) -> None:
        checks.append({"check": name, "passed": bool(ok), "detail": detail})

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    stderr_path = EVIDENCE_DIR / "mcp_server_stderr.log"
    t0 = time.perf_counter()
    with stderr_path.open("w", encoding="utf-8") as errlog:
        async with connect(errlog=errlog) as tools:
            init = tools.init
            check("initialize", init.server_info.name == "motorpilot-ai",
                  {"protocol_version": init.protocol_version, "server": init.server_info.name,
                   "server_version": init.server_info.version})
            listed = await tools.list_tools()
            names = {t.name for t in listed}
            check("tools_list_contains_required", REQUIRED_TOOLS <= names, sorted(names))
            check("no_generic_shell_or_file_tools",
                  not any(k in n for n in names for k in ("shell", "exec", "write_file", "flash")), sorted(names))
            check("all_tools_have_input_and_output_schemas",
                  all(t.input_schema and t.output_schema for t in listed),
                  {t.name: bool(t.output_schema) for t in listed})

            req = await tools.call("get_requirements")
            ids = [r["id"] for r in (req.structured or {}).get("requirements", [])]
            check("get_requirements", not req.is_error and len(ids) == 17 and ids[0] == "R-01", ids)

            build = await tools.call("build_firmware")
            b = build.structured or {}
            check("build_firmware", not build.is_error and b.get("success") is True and b.get("exit_code") == 0
                  and b.get("compiler_warnings") == 0,
                  {k: b.get(k) for k in ("success", "exit_code", "compiler_warnings", "artifact_id", "duration_s")})

            unit = await tools.call("run_unit_tests")
            u = unit.structured or {}
            check("run_unit_tests", not unit.is_error and u.get("exit_code") == 0 and u.get("failed") == 0
                  and u.get("total", 0) > 0, {k: u.get(k) for k in ("exit_code", "total", "passed", "failed")})

            lst = await tools.call("list_scenarios")
            check("list_scenarios", not lst.is_error and len((lst.structured or {}).get("scenarios", [])) >= 10,
                  len((lst.structured or {}).get("scenarios", [])))

            run = await tools.call("run_scenario", {"scenario_id": "nominal_step_1500"})
            r = run.structured or {}
            scen = r.get("scenario", {})
            check("run_scenario_nominal", not run.is_error and scen.get("status") == "PASS" and r.get("run_id"),
                  {"run_id": r.get("run_id"), "status": scen.get("status"),
                   "final_mae_pct": scen.get("metrics", {}).get("final_mae_pct")})

            res = await tools.call("get_verification_results", {"run_id": r.get("run_id", "run-00000000T000000Z-000000")})
            v = res.structured or {}
            check("get_verification_results", not res.is_error and v.get("run_id") == r.get("run_id")
                  and v.get("results", [{}])[0].get("id") == "nominal_step_1500",
                  {"run_id": v.get("run_id"), "summary": v.get("summary")})

            val = await tools.call("validate_proposed_scenario", {"candidate_json": MALFORMED_PROPOSAL})
            vv = val.structured or {}
            check("validate_rejects_malformed_proposal",
                  not val.is_error and vv.get("valid") is False and vv.get("executed") is False
                  and len(vv.get("diagnostics", [])) > 0,
                  [d["message"][:120] for d in vv.get("diagnostics", [])][:6])

            bad_id = await tools.call("run_scenario", {"scenario_id": "../../etc/passwd"})
            check("run_scenario_rejects_unsafe_id", bad_id.is_error, bad_id.text[:200])
            unapproved = await tools.call("run_scenario", {"scenario_id": "prop_not_approved"})
            check("run_scenario_rejects_unregistered", unapproved.is_error, unapproved.text[:200])
            bad_run = await tools.call("get_verification_results", {"run_id": "run-20000101T000000Z-abcdef"})
            check("get_results_unknown_run_is_error", bad_run.is_error, bad_run.text[:200])

    passed = all(c["passed"] for c in checks)
    report = {
        "checked_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "transport": "stdio (server launched as subprocess: python -m agent.mcp_server)",
        "client": "mcp SDK ClientSession + stdio_client",
        "mcp_sdk_version": version("mcp"),
        "duration_s": round(time.perf_counter() - t0, 2),
        "passed": passed,
        "checks": checks,
    }
    (EVIDENCE_DIR / "mcp_smoke.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main() -> int:
    report = anyio.run(run_smoke)
    for c in report["checks"]:
        print(f"  {'PASS' if c['passed'] else 'FAIL'}  {c['check']}")
    print(f"MCP smoke ({report['transport']}, sdk {report['mcp_sdk_version']}): "
          f"{'PASSED' if report['passed'] else 'FAILED'} in {report['duration_s']} s")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
