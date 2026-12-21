"""Static PNG plots of SIL runs (every figure is labelled as simulation).

Colour roles (reference light palette): plant/actual quantity = blue,
measured value fed to the controller when it differs (injected) = orange,
target/reference = neutral grey dashed, soft limit = status "serious",
trip / fault marker = status "critical" (always with a text label).
Each panel has a single y-axis; quantities of different units get separate
stacked panels sharing the time axis.
"""
from __future__ import annotations

import csv
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402
import numpy as np  # noqa: E402

from simulator.bridge import FAULT_BITS, STATE_NAMES  # noqa: E402

BLUE, ORANGE = "#257de0", "#f47230"
TEXT, TEXT2, GRID = "#191919", "#666666", "#e3e3e3"
SERIOUS, CRITICAL = "#f18a59", "#dc3c3d"
SOFT_LIMIT_A, TRIP_A, OVERSPEED_RPM = 6.0, 10.0, 3300.0
BOX = {"boxstyle": "square,pad=0.2", "facecolor": "white", "edgecolor": "none", "alpha": 0.92}

plt.rcParams.update({
    "font.size": 9, "axes.edgecolor": "#b5b5b5", "axes.labelcolor": TEXT, "xtick.color": TEXT2,
    "ytick.color": TEXT2, "axes.titlesize": 10, "axes.titlecolor": TEXT, "axes.grid": True,
    "grid.color": GRID, "grid.linewidth": 0.6, "axes.spines.top": False, "axes.spines.right": False,
    "legend.frameon": True, "legend.facecolor": "white", "legend.edgecolor": "none", "legend.framealpha": 0.92,
    "legend.fontsize": 8, "figure.dpi": 150, "savefig.dpi": 150,
    "lines.linewidth": 1.6,
})


def read_csv(path: Path) -> dict[str, np.ndarray]:
    with path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    return {k: np.array([float(r[k]) for r in rows]) for k in rows[0]}


def _fault_onset(log: dict) -> tuple[float, str] | None:
    idx = np.flatnonzero(log["state"] == 2)
    if idx.size == 0:
        return None
    k = int(idx[0])
    names = [n for n, bit in FAULT_BITS.items() if int(log["fault_flags"][k]) & bit]
    return float(log["t_s"][k]), "+".join(names)


def _mark_fault(axes, onset) -> None:
    if onset is None:
        return
    t, name = onset
    for ax in axes:
        ax.axvline(t, color=CRITICAL, lw=1.2, ls=(0, (2, 2)))
    # Above the plot area (top right), so it never hides data; the dotted line marks the time.
    axes[0].annotate(f"FAULT latched ({name}) at t = {t:.3f} s  ┆", xy=(1.0, 1.0), xycoords="axes fraction",
                     xytext=(0, 17), textcoords="offset points", ha="right", va="bottom", fontsize=8, color=TEXT)


def _sparse(values: np.ndarray) -> list[int]:
    """Mark isolated (1-3 sample) injected points so single-sample injections stay visible."""
    idx = np.flatnonzero(np.isfinite(values))
    return [int(i) for i in idx] if idx.size <= 3 else []


def _injected(log: dict, actual: str, measured: str) -> bool:
    a, m = log[actual], log[measured]
    finite = np.isfinite(m)
    return bool(np.any(~finite) or np.any(np.abs(a[finite] - m[finite]) > 1e-6))


def response_figure(log: dict, title: str, out: Path, *, show_state: bool = True) -> Path:
    """Stacked panels: speed, duty, current (and controller state)."""
    t = log["t_s"]
    n_panels = 4 if show_state else 3
    fig, axes = plt.subplots(n_panels, 1, sharex=True, figsize=(8.0, 1.9 * n_panels + 0.6),
                             gridspec_kw={"height_ratios": [2.2, 1.3, 1.6] + ([0.8] if show_state else [])})
    ax = axes[0]
    ax.plot(t, log["target_eff_rpm"], color=TEXT2, ls="--", lw=1.2)
    ax.plot(t, log["rpm_actual"], color=BLUE)
    injected_any = False
    if _injected(log, "rpm_actual", "rpm_measured"):
        injected_any = True
        meas = np.where(log["injection_active"] > 0, log["rpm_measured"], np.nan)
        ax.plot(t, meas, color=ORANGE, lw=2.2, marker="o", ms=3.5, markevery=_sparse(meas))
    if np.nanmax(log["rpm_actual"]) > 0.85 * OVERSPEED_RPM:
        ax.axhline(OVERSPEED_RPM, color=CRITICAL, lw=1.0)
        ax.text(t[-1], OVERSPEED_RPM, "overspeed trip 3300 ", ha="right", va="bottom", fontsize=7.5, color=TEXT)
    ax.set_ylabel("speed [RPM]")
    speed_ax = ax

    ax = axes[1]
    ax.plot(t, 100 * log["duty"], color=BLUE, label="duty")
    if np.any(log["duty_ceiling"] < 0.95 - 1e-6):
        ax.plot(t, 100 * log["duty_ceiling"], color=TEXT2, ls=":", lw=1.2, label="current-limit ceiling")
        ax.legend(loc="lower right")
    ax.set_ylabel("PWM duty [%]")
    ax.set_ylim(-3, 103)

    ax = axes[2]
    ax.plot(t, log["current_actual_a"], color=BLUE, label="plant current")
    if _injected(log, "current_actual_a", "current_measured_a"):
        injected_any = True
        meas = np.where(log["injection_active"] > 0, log["current_measured_a"], np.nan)
        ax.plot(t, meas, color=ORANGE, lw=2.2, marker="o", ms=3.5, markevery=_sparse(meas))
    peak = max(np.nanmax(log["current_actual_a"]), np.nanmax(np.where(np.isfinite(log["current_measured_a"]),
                                                                       log["current_measured_a"], 0)))
    if peak > 0.6 * SOFT_LIMIT_A:
        ax.axhline(SOFT_LIMIT_A, color=SERIOUS, lw=1.0)
        ax.text(t[-1], SOFT_LIMIT_A, "soft limit 6 A ", ha="right", va="bottom", fontsize=7.5, color=TEXT)
    if peak > 0.6 * TRIP_A:
        ax.axhline(TRIP_A, color=CRITICAL, lw=1.0)
        ax.text(t[-1], TRIP_A, "trip 10 A ", ha="right", va="bottom", fontsize=7.5, color=TEXT)
    ax.set_ylabel("current [A]")

    if show_state:
        ax = axes[3]
        ax.step(t, log["state"], where="post", color=BLUE)
        ax.set_yticks(list(STATE_NAMES), list(STATE_NAMES.values()))
        ax.set_ylim(-0.4, 2.4)
        ax.set_ylabel("state")
        resets = np.flatnonzero(log["status_flags"].astype(int) & (1 << 4))
        rejected = np.flatnonzero(np.diff((log["status_flags"].astype(int) >> 5) & 1, prepend=0) == 1)
        for k in rejected:
            ax.annotate("reset\nrejected", (t[k], 2), xytext=(2, -22), textcoords="offset points", ha="left",
                        fontsize=7, color=TEXT2, arrowprops={"arrowstyle": "-", "color": TEXT2, "lw": 0.6})
        for k in resets:
            ax.annotate("reset\naccepted", (t[k], 0), xytext=(0, 14), textcoords="offset points", ha="center",
                        fontsize=7, color=TEXT, arrowprops={"arrowstyle": "-", "color": TEXT2, "lw": 0.6})
    # One legend for every panel, above the plot area so it never hides data.
    handles = [Line2D([], [], color=TEXT2, ls="--", lw=1.2), Line2D([], [], color=BLUE)]
    labels = ["target (effective)", "plant (actual)"]
    if injected_any:
        handles.append(Line2D([], [], color=ORANGE, lw=2.2, marker="o", ms=3.5))
        labels.append("measured (injected)")
    speed_ax.legend(handles, labels, loc="lower left", bbox_to_anchor=(0.0, 1.0), ncol=3, frameon=False,
                    borderaxespad=0.1)
    axes[-1].set_xlabel("time [s]")
    _mark_fault(list(axes), _fault_onset(log))
    fig.suptitle(f"SIMULATION ONLY - {title}", x=0.01, ha="left", fontsize=11, color=TEXT)
    fig.text(0.01, 0.005, "Synthetic averaged motor model + compiled C controller (SIL). Not hardware data.",
             fontsize=7, color=TEXT2)
    fig.tight_layout(rect=(0, 0.02, 1, 0.97))
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out)
    plt.close(fig)
    return out


def fault_grid(logs: dict[str, dict], titles: dict[str, str], out: Path) -> Path:
    """Small multiples: plant speed and duty around each fault scenario (same axes per row)."""
    ids = list(logs)
    fig, axes = plt.subplots(2, len(ids), sharex="col", figsize=(3.1 * len(ids), 4.6),
                             gridspec_kw={"height_ratios": [1.6, 1.0]})
    def finite_max(a: np.ndarray) -> float:
        return float(np.max(a[np.isfinite(a)])) if np.any(np.isfinite(a)) else 0.0
    rpm_max = max(max(finite_max(lg["rpm_actual"]), finite_max(lg["rpm_measured"])) for lg in logs.values()) * 1.1
    for j, sid in enumerate(ids):
        lg = logs[sid]
        t = lg["t_s"]
        a0, a1 = axes[0, j], axes[1, j]
        a0.plot(t, lg["target_eff_rpm"], color=TEXT2, ls="--", lw=1.0)
        a0.plot(t, lg["rpm_actual"], color=BLUE)
        if _injected(lg, "rpm_actual", "rpm_measured"):
            meas = np.where(lg["injection_active"] > 0, lg["rpm_measured"], np.nan)
            a0.plot(t, meas, color=ORANGE, lw=2.2, marker="o", ms=4, markevery=_sparse(meas))
        a0.set_ylim(-50, rpm_max)
        a0.set_title(titles[sid], fontsize=8.5, loc="left")
        a1.plot(t, 100 * lg["duty"], color=BLUE)
        a1.set_ylim(-3, 103)
        a1.set_xlabel("time [s]")
        onset = _fault_onset(lg)
        if onset:
            for ax in (a0, a1):
                ax.axvline(onset[0], color=CRITICAL, lw=1.1, ls=(0, (2, 2)))
            a0.text(onset[0], rpm_max * 0.80, f" {onset[1]}\n t={onset[0]:.3f} s", va="top", fontsize=7,
                    color=TEXT, bbox=BOX)
        if j == 0:
            a0.set_ylabel("speed [RPM]")
            a1.set_ylabel("PWM duty [%]")
    handles = [plt.Line2D([], [], color=TEXT2, ls="--", lw=1.0), plt.Line2D([], [], color=BLUE),
               plt.Line2D([], [], color=ORANGE, lw=2.2), plt.Line2D([], [], color=CRITICAL, ls=(0, (2, 2)))]
    fig.legend(handles, ["target", "plant (actual)", "measured (injected)", "fault latched"], loc="upper right",
               ncol=4, bbox_to_anchor=(0.995, 1.0))
    fig.suptitle("SIMULATION ONLY - fault responses (duty forced to 0 in the latching sample)", x=0.01,
                 ha="left", fontsize=11, color=TEXT)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out)
    plt.close(fig)
    return out


def plot_run(run_dir: Path, out_dir: Path) -> list[Path]:
    """Generate the standard figure set from a curated-suite run directory."""
    def load(sid: str) -> dict | None:
        p = run_dir / f"{sid}.csv"
        return read_csv(p) if p.is_file() else None

    made: list[Path] = []
    singles = {
        "nominal_step_1500": ("nominal 1500 RPM step (0.02 N m load)", "nominal_step.png", False),
        "two_step_1500_3000": ("two-step command 1500 -> 3000 RPM", "two_step.png", False),
        "hard_overcurrent": ("injected 10.5 A measured current at t = 2.0 s", "fault_overcurrent.png", True),
        "soft_current_limit": ("injected 7.5 A measured current for 50 ms (soft limit)", "soft_current_limit.png", True),
        "load_disturbance": ("load torque step 0.02 -> 0.06 N m at t = 2.0 s", "load_disturbance.png", False),
        "fault_latch_reset": ("fault latch, rejected/accepted reset, separate enable", "fault_latch_reset.png", True),
        "stalled_feedback": ("speed feedback stuck at 0 RPM from t = 2.0 s", "stalled_feedback.png", True),
    }
    for sid, (title, name, state) in singles.items():
        lg = load(sid)
        if lg is not None:
            made.append(response_figure(lg, title, out_dir / name, show_state=state))
    grid_ids = {"sensor_dropout": "sensor-valid flag dropped", "sensor_nan_speed": "NaN speed reading",
                "overspeed_override": "3400 RPM reading", "locked_rotor_stall": "locked rotor (0.5 N m)"}
    logs = {sid: lg for sid in grid_ids if (lg := load(sid)) is not None}
    if logs:
        made.append(fault_grid(logs, grid_ids, out_dir / "fault_grid.png"))
    return made
