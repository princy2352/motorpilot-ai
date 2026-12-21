"""Protocol-level MCP tests: a real SDK client talks to the server over stdio."""
from __future__ import annotations

import json

import anyio
import pytest

from agent.mcp_client import connect

pytestmark = pytest.mark.req("R-16")


def run(coro_fn):
    return anyio.run(coro_fn)


def test_tools_listed_with_typed_schemas(firmware):
    async def go():
        async with connect() as tools:
            return await tools.list_tools()
    listed = run(go)
    names = {t.name for t in listed}
    assert {"get_requirements", "build_firmware", "run_unit_tests", "run_scenario",
            "get_verification_results", "validate_proposed_scenario"} <= names
    run_scenario = next(t for t in listed if t.name == "run_scenario")
    assert run_scenario.input_schema["properties"]["scenario_id"]["pattern"].startswith("^[a-z]")
    assert all(t.output_schema for t in listed)


def test_scenario_round_trip_and_results(firmware):
    async def go():
        async with connect() as tools:
            run_res = await tools.call("run_scenario", {"scenario_id": "sensor_dropout"})
            results = await tools.call("get_verification_results", {"run_id": run_res.structured["run_id"]})
            unit = await tools.call("run_unit_tests")
            return run_res, results, unit
    run_res, results, unit = run(go)
    assert not run_res.is_error and run_res.structured["scenario"]["status"] == "PASS"
    assert run_res.structured["simulation_only"] is True
    assert results.structured["results"][0]["metrics"]["fault_latency_samples"] == 0
    assert not unit.is_error and unit.structured["failed"] == 0 and unit.structured["exit_code"] == 0


def test_errors_are_typed_and_nothing_unregistered_runs(firmware):
    async def go():
        async with connect() as tools:
            return (await tools.call("run_scenario", {"scenario_id": "rm -rf /"}),
                    await tools.call("run_scenario", {"scenario_id": "prop_pending_only"}),
                    await tools.call("get_verification_results", {"run_id": "../../secrets"}),
                    await tools.call("validate_proposed_scenario", {"candidate_json": '{"id": NaN}'}))
    unsafe, unregistered, bad_run, bad_json = run(go)
    assert unsafe.is_error and unregistered.is_error and bad_run.is_error
    assert not bad_json.is_error
    assert bad_json.structured["valid"] is False and bad_json.structured["executed"] is False
    assert bad_json.structured["diagnostics"][0]["code"] == "parse"


def test_requirements_tool_returns_versioned_set(firmware):
    async def go():
        async with connect() as tools:
            return await tools.call("get_requirements")
    res = run(go)
    data = res.structured
    assert data["schema_version"] == 1 and len(data["requirements"]) == 17
    assert json.dumps(data)  # structured content is plain JSON
