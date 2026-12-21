"""Parsing and bounding of untrusted proposal batches (model output or manual JSON).

The text is treated purely as data: it is parsed as strict JSON (no eval, no
code execution), reasoning blocks are stripped, and the batch size is capped.
Each candidate is then validated individually by the MCP
validate_proposed_scenario tool.
"""
from __future__ import annotations

import re
from typing import Any

from simulator.scenarios import strict_json_loads

MAX_PROPOSALS = 8
MAX_BATCH_BYTES = 200 * 1024
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


class ProposalFormatError(ValueError):
    pass


def extract_proposals(text: str) -> list[Any]:
    """Return a bounded list of candidate objects from {"proposals": [...]} or a bare list."""
    if not isinstance(text, str) or not text.strip():
        raise ProposalFormatError("empty proposal text")
    if len(text.encode("utf-8")) > MAX_BATCH_BYTES:
        raise ProposalFormatError(f"proposal text exceeds {MAX_BATCH_BYTES} bytes")
    cleaned = _FENCE.sub("", _THINK.sub("", text)).strip()
    start = min((i for i in (cleaned.find("{"), cleaned.find("[")) if i >= 0), default=-1)
    if start < 0:
        raise ProposalFormatError("no JSON object or array found")
    try:
        data = strict_json_loads(cleaned[start:], max_bytes=MAX_BATCH_BYTES)
    except ValueError as exc:
        raise ProposalFormatError(f"invalid JSON: {exc}") from exc
    if isinstance(data, dict):
        if set(data) - {"proposals", "source", "label", "notes"} or "proposals" not in data:
            raise ProposalFormatError("expected an object with a 'proposals' array")
        data = data["proposals"]
    if not isinstance(data, list):
        raise ProposalFormatError("'proposals' must be an array")
    if len(data) > MAX_PROPOSALS:
        raise ProposalFormatError(f"too many proposals ({len(data)} > {MAX_PROPOSALS})")
    return data
