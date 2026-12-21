"""Averaged DC-equivalent model of a small BLDC motor (simulation environment).

This is the *test harness plant*, not firmware. It is a simplified averaged
model (no phases, no commutation, no PWM ripple):

    di/dt     = (Vbus * duty - R * i - Ke * omega) / L
    domega/dt = (Kt * i - B * omega - T_load) / J
    rpm       = omega * 60 / (2 * pi)

Unidirectional motoring only: after every integration substep current and
speed are projected onto non-negative values. This approximates a drive whose
freewheeling path cannot reverse current (no regenerative braking) and a load
that opposes motion but cannot drive the rotor backwards. The plant does NOT
clamp current to any controller threshold, so faults cannot be hidden here.

All parameter values are synthetic and have not been validated against any
real motor or datasheet.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass

RAD_S_TO_RPM = 60.0 / (2.0 * math.pi)
RPM_TO_RAD_S = 1.0 / RAD_S_TO_RPM


class PlantParameterError(ValueError):
    """Raised when plant parameters are non-finite or non-physical."""


@dataclass(frozen=True)
class MotorParams:
    """Plant parameters. Units are in the field names."""

    vbus_v: float = 12.0
    resistance_ohm: float = 0.4
    inductance_h: float = 0.001
    ke_v_per_rad_s: float = 0.025
    kt_nm_per_a: float = 0.025
    inertia_kg_m2: float = 0.00015
    friction_nm_s_per_rad: float = 0.0001
    load_torque_nm: float = 0.02  # nominal external load
    substeps: int = 10  # RK4 substeps per controller sample

    def validate(self) -> None:
        positive = {
            "vbus_v": self.vbus_v,
            "resistance_ohm": self.resistance_ohm,
            "inductance_h": self.inductance_h,
            "ke_v_per_rad_s": self.ke_v_per_rad_s,
            "kt_nm_per_a": self.kt_nm_per_a,
            "inertia_kg_m2": self.inertia_kg_m2,
        }
        non_negative = {
            "friction_nm_s_per_rad": self.friction_nm_s_per_rad,
            "load_torque_nm": self.load_torque_nm,
        }
        for name, value in {**positive, **non_negative}.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise PlantParameterError(f"{name} must be a number")
            if not math.isfinite(value):
                raise PlantParameterError(f"{name} must be finite, got {value!r}")
        for name, value in positive.items():
            if value <= 0.0:
                raise PlantParameterError(f"{name} must be > 0, got {value!r}")
        for name, value in non_negative.items():
            if value < 0.0:
                raise PlantParameterError(f"{name} must be >= 0, got {value!r}")
        if isinstance(self.substeps, bool) or not isinstance(self.substeps, int):
            raise PlantParameterError("substeps must be an integer")
        if not 1 <= self.substeps <= 1000:
            raise PlantParameterError(f"substeps must be in [1, 1000], got {self.substeps}")

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def electrical_time_constant_s(self) -> float:
        return self.inductance_h / self.resistance_ohm

    @property
    def mechanical_time_constant_s(self) -> float:
        return (self.inertia_kg_m2 * self.resistance_ohm) / (
            self.kt_nm_per_a * self.ke_v_per_rad_s + self.resistance_ohm * self.friction_nm_s_per_rad
        )


class MotorPlant:
    """Fixed-step RK4 integration of the averaged motor model."""

    def __init__(self, params: MotorParams | None = None, *, rpm: float = 0.0,
                 current_a: float = 0.0, load_torque_nm: float | None = None) -> None:
        self.params = params or MotorParams()
        self.params.validate()
        for name, value in (("rpm", rpm), ("current_a", current_a)):
            if not math.isfinite(value) or value < 0.0:
                raise PlantParameterError(f"initial {name} must be finite and >= 0, got {value!r}")
        self.omega = rpm * RPM_TO_RAD_S
        self.current = float(current_a)
        load = self.params.load_torque_nm if load_torque_nm is None else load_torque_nm
        self.set_load(load)

    @property
    def rpm(self) -> float:
        return self.omega * RAD_S_TO_RPM

    def set_load(self, load_torque_nm: float) -> None:
        if not math.isfinite(load_torque_nm) or load_torque_nm < 0.0:
            raise PlantParameterError(f"load torque must be finite and >= 0, got {load_torque_nm!r}")
        self.load = float(load_torque_nm)

    def step(self, duty: float, dt_s: float) -> None:
        """Advance the plant by dt_s with duty held constant (zero-order hold)."""
        if not math.isfinite(duty) or not 0.0 <= duty <= 1.0:
            raise PlantParameterError(f"duty must be finite and in [0, 1], got {duty!r}")
        if not math.isfinite(dt_s) or dt_s <= 0.0:
            raise PlantParameterError(f"dt must be finite and > 0, got {dt_s!r}")
        p = self.params
        h = dt_s / p.substeps
        v = p.vbus_v * duty
        r, inv_l = p.resistance_ohm, 1.0 / p.inductance_h
        ke, kt, b, inv_j = p.ke_v_per_rad_s, p.kt_nm_per_a, p.friction_nm_s_per_rad, 1.0 / p.inertia_kg_m2
        tl = self.load
        i, w = self.current, self.omega
        for _ in range(p.substeps):
            # Derivatives are evaluated on projected (non-negative) states.
            i1, w1 = max(i, 0.0), max(w, 0.0)
            di1 = (v - r * i1 - ke * w1) * inv_l
            dw1 = (kt * i1 - b * w1 - tl) * inv_j
            i2, w2 = max(i + 0.5 * h * di1, 0.0), max(w + 0.5 * h * dw1, 0.0)
            di2 = (v - r * i2 - ke * w2) * inv_l
            dw2 = (kt * i2 - b * w2 - tl) * inv_j
            i3, w3 = max(i + 0.5 * h * di2, 0.0), max(w + 0.5 * h * dw2, 0.0)
            di3 = (v - r * i3 - ke * w3) * inv_l
            dw3 = (kt * i3 - b * w3 - tl) * inv_j
            i4, w4 = max(i + h * di3, 0.0), max(w + h * dw3, 0.0)
            di4 = (v - r * i4 - ke * w4) * inv_l
            dw4 = (kt * i4 - b * w4 - tl) * inv_j
            i = max(i + (h / 6.0) * (di1 + 2.0 * di2 + 2.0 * di3 + di4), 0.0)
            w = max(w + (h / 6.0) * (dw1 + 2.0 * dw2 + 2.0 * dw3 + dw4), 0.0)
        self.current, self.omega = i, w

    def steady_state_rpm(self, duty: float) -> float:
        """Analytic steady-state speed for a duty (continuous conduction, no projection)."""
        p = self.params
        omega = (p.vbus_v * duty * p.kt_nm_per_a - p.resistance_ohm * self.load) / (
            p.kt_nm_per_a * p.ke_v_per_rad_s + p.resistance_ohm * p.friction_nm_s_per_rad
        )
        return max(omega, 0.0) * RAD_S_TO_RPM
