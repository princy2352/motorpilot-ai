"""Registry of executable scenarios: curated cases plus human-approved proposals.

Only scenarios returned by this module can be executed by the runner or the
MCP tools. Pending (unapproved) proposals live under artifacts/ai_workflow/
pending/ and are deliberately NOT visible here.

Approved proposals are stored one per file as
  {"approval": {"reviewer", "approved_utc", "scenario_sha256", "statement"},
   "scenario": {...}}
The SHA-256 of the canonical scenario JSON is checked on every load, so a
scenario edited after approval is rejected instead of executed.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from simulator.paths import APPROVED_DIR, NEGATIVE_CONTROLS_FILE, ensure_inside_repo
from simulator.scenarios import ScenarioError, load_curated, strict_json_loads, validate_scenario

SAFE_ID = re.compile(r"^[a-z][a-z0-9_]{2,63}$")


def canonical_json(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def scenario_sha256(scenario: dict) -> str:
    return hashlib.sha256(canonical_json(scenario).encode("utf-8")).hexdigest()


def approved_dir() -> Path:
    """Approved-registry directory (env override must stay inside the repo)."""
    override = os.environ.get("MOTORPILOT_APPROVED_DIR")
    path = Path(override) if override else APPROVED_DIR
    if not path.is_absolute():
        from simulator.paths import REPO_ROOT
        path = REPO_ROOT / path
    return ensure_inside_repo(path)


def curated_ids() -> set[str]:
    return {s["id"] for s in load_curated()}


def load_approved(directory: Path | None = None) -> tuple[list[dict], list[dict]]:
    """Return (approved scenarios, rejected entries with reasons)."""
    directory = directory or approved_dir()
    reserved = curated_ids()
    approved: list[dict] = []
    rejected: list[dict] = []
    if not directory.is_dir():
        return approved, rejected
    for path in sorted(directory.glob("*.json")):
        try:
            wrapper = strict_json_loads(path.read_text(encoding="utf-8"), max_bytes=64 * 1024)
            approval, scenario = wrapper["approval"], wrapper["scenario"]
            if not str(approval.get("reviewer", "")).strip():
                raise ValueError("approval.reviewer missing")
            if approval.get("scenario_sha256") != scenario_sha256(scenario):
                raise ValueError("scenario content changed after approval (sha256 mismatch)")
            diags = validate_scenario(scenario, proposal=True,
                                      reserved_ids=reserved | {s["id"] for s in approved})
            if diags:
                raise ScenarioError(diags)
            approved.append({**scenario, "_approval": approval, "_source": "approved"})
        except (ValueError, KeyError, TypeError) as exc:
            rejected.append({"file": path.name, "reason": str(exc)[:300]})
    return approved, rejected


def registry() -> dict[str, dict]:
    """All executable scenarios keyed by id."""
    reg = {s["id"]: {**s, "_source": "curated"} for s in load_curated()}
    approved, _ = load_approved()
    for scn in approved:
        reg.setdefault(scn["id"], scn)
    return reg


def get_registered(scenario_id: str) -> dict | None:
    if not isinstance(scenario_id, str) or not SAFE_ID.match(scenario_id):
        return None
    return registry().get(scenario_id)


def load_negative_controls() -> list[dict]:
    data = strict_json_loads(NEGATIVE_CONTROLS_FILE.read_text(encoding="utf-8"), max_bytes=256 * 1024)
    for scn in data["scenarios"]:
        diags = validate_scenario(scn)
        if diags:
            raise ScenarioError(diags)
    return data["scenarios"]


def strip_private(scenario: dict) -> dict:
    return {k: v for k, v in scenario.items() if not k.startswith("_")}
