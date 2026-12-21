"""Shared fixtures. Each test declares the requirement ids it verifies with
@pytest.mark.req("R-xx"); the ids are written to the JUnit XML as properties
so the traceability report is built from executed tests, not from claims."""
from __future__ import annotations

import pytest

from simulator.bridge import BridgeError, FirmwareLibrary


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "req(*ids): requirement ids verified by this test")


@pytest.fixture(autouse=True)
def _record_requirements(request: pytest.FixtureRequest, record_property) -> None:
    marker = request.node.get_closest_marker("req")
    if marker:
        record_property("requirements", ",".join(marker.args))


@pytest.fixture(scope="session")
def firmware() -> FirmwareLibrary:
    try:
        return FirmwareLibrary()
    except BridgeError:
        from verification.toolchain import build_firmware
        result = build_firmware()
        assert result["success"], result["log"]
        return FirmwareLibrary()
