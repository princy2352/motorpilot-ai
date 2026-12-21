"""Plant model tests: parameter validation, analytic sanity, numerical convergence."""
from __future__ import annotations

import math

import pytest

from simulator.plant import MotorParams, MotorPlant, PlantParameterError

pytestmark = pytest.mark.req("R-14")


def run_open_loop(params: MotorParams, duty_profile, seconds: float, dt: float = 0.001):
    plant = MotorPlant(params)
    rpm, cur = [], []
    for k in range(int(round(seconds / dt))):
        plant.step(duty_profile(k * dt), dt)
        rpm.append(plant.rpm)
        cur.append(plant.current)
    return rpm, cur


def test_default_parameters_valid_and_documented_time_constants():
    p = MotorParams()
    p.validate()
    assert p.electrical_time_constant_s == pytest.approx(0.0025)
    assert 0.08 < p.mechanical_time_constant_s < 0.1


@pytest.mark.parametrize("field,value", [
    ("vbus_v", math.nan), ("resistance_ohm", 0.0), ("inductance_h", -1e-3), ("ke_v_per_rad_s", math.inf),
    ("inertia_kg_m2", 0.0), ("friction_nm_s_per_rad", -0.1), ("load_torque_nm", -0.01), ("substeps", 0),
    ("substeps", 5000), ("kt_nm_per_a", "0.025"),
])
def test_rejects_nonfinite_or_nonphysical_parameters(field, value):
    params = MotorParams(**{field: value})
    with pytest.raises(PlantParameterError):
        params.validate()


def test_steady_state_matches_analytic_solution():
    params = MotorParams()
    rpm, _ = run_open_loop(params, lambda t: 0.5, 2.0)
    expected = MotorPlant(params).steady_state_rpm(0.5)
    assert rpm[-1] == pytest.approx(expected, rel=2e-3)


def test_rk4_substeps_converged():
    profile = lambda t: 0.3 if t < 0.5 else (0.8 if t < 1.0 else 0.1)  # noqa: E731
    rpm10, cur10 = run_open_loop(MotorParams(substeps=10), profile, 1.5)
    rpm100, cur100 = run_open_loop(MotorParams(substeps=100), profile, 1.5)
    assert max(abs(a - b) for a, b in zip(rpm10, rpm100)) < 0.5
    assert max(abs(a - b) for a, b in zip(cur10, cur100)) < 0.01


def test_projection_prevents_reverse_rotation_and_current():
    plant = MotorPlant(MotorParams(load_torque_nm=0.05))
    for _ in range(500):
        plant.step(0.0, 0.001)
        assert plant.omega >= 0.0 and plant.current >= 0.0
    assert plant.rpm == 0.0 and plant.current == 0.0


@pytest.mark.req("R-09")
def test_plant_does_not_clamp_current_to_controller_thresholds():
    """Full duty into a stalled rotor must exceed the 10 A trip (Vbus/R = 30 A):
    the plant never hides an overcurrent."""
    plant = MotorPlant(MotorParams())
    peak = 0.0
    for _ in range(10):
        plant.step(1.0, 0.001)
        peak = max(peak, plant.current)
    assert peak > 10.0


@pytest.mark.req("R-06")
@pytest.mark.parametrize("duty", [-0.01, 1.01, math.nan, math.inf])
def test_plant_rejects_out_of_range_duty(duty):
    with pytest.raises(PlantParameterError):
        MotorPlant().step(duty, 0.001)


def test_deterministic_integration():
    a, _ = run_open_loop(MotorParams(), lambda t: 0.4, 0.5)
    b, _ = run_open_loop(MotorParams(), lambda t: 0.4, 0.5)
    assert a == b
