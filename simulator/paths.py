"""Repository-rooted paths. No absolute machine paths are hard-coded."""
from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BUILD_DIR = REPO_ROOT / "build"
COVERAGE_BUILD_DIR = REPO_ROOT / "build-coverage"
ARTIFACTS_DIR = REPO_ROOT / "artifacts"
RUNS_DIR = ARTIFACTS_DIR / "runs"
EVIDENCE_DIR = ARTIFACTS_DIR / "evidence"
PLOTS_DIR = ARTIFACTS_DIR / "plots"
AI_DIR = ARTIFACTS_DIR / "ai_workflow"
AUDIT_LOG = ARTIFACTS_DIR / "audit.jsonl"
VERIFICATION_DIR = REPO_ROOT / "verification"
REQUIREMENTS_FILE = VERIFICATION_DIR / "requirements.json"
SCHEMA_FILE = VERIFICATION_DIR / "schemas" / "scenario.schema.json"
CURATED_FILE = VERIFICATION_DIR / "cases" / "curated.json"
NEGATIVE_CONTROLS_FILE = VERIFICATION_DIR / "cases" / "negative_controls.json"
APPROVED_DIR = VERIFICATION_DIR / "cases" / "approved"


def ensure_inside_repo(path: Path) -> Path:
    """Resolve path and refuse anything outside the repository."""
    resolved = path.resolve()
    if resolved != REPO_ROOT and REPO_ROOT not in resolved.parents:
        raise ValueError(f"path escapes repository: {path}")
    return resolved


def rel(path: Path) -> str:
    """Repository-relative POSIX path for reports."""
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return str(path)
