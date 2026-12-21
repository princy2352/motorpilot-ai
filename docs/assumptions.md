# Assumptions, parameters and units

Every number here is **synthetic**. None was taken from a motor datasheet or
validated against hardware. The derived values below were computed from the code's
own parameters (`simulator/plant.py`, `mc_default_config`).

## Units

| Quantity | Unit | Notes |
|---|---|---|
| speed | RPM (logged), rad/s (inside the plant) | `rpm = ω · 60 / 2π` |
| current | A | |
| duty | fraction 0…1 | PWM duty; an average, no switching |
| torque | N·m | |
| time | s | controller period `dt = 0.001 s` (1 kHz) |

## Plant (test harness, not firmware)

An averaged DC-equivalent model of a small brushless motor. It has no phases,
commutation, PWM ripple, back-EMF shape, sensor noise or quantisation.

```
di/dt = (Vbus·duty − R·i − Ke·ω) / L
dω/dt = (Kt·i − B·ω − T_load) / J
```

Integrated with fixed-step RK4, 10 substeps per 1 ms sample (h = 0.1 ms, 25× smaller
than τe). After each substep, `i` and `ω` are projected to ≥ 0: unidirectional
motoring, no regenerative braking, and a load that cannot drive the rotor backwards.
The plant never limits current to a controller threshold.

| Parameter | Value |
|---|---|
| `vbus_v` | 12.0 V |
| `resistance_ohm` | 0.4 Ω |
| `inductance_h` | 0.001 H |
| `ke_v_per_rad_s` | 0.025 V·s/rad |
| `kt_nm_per_a` | 0.025 N·m/A |
| `inertia_kg_m2` | 1.5e-4 kg·m² |
| `friction_nm_s_per_rad` | 1.0e-4 N·m·s/rad |
| `load_torque_nm` (nominal) | 0.02 N·m |
| `substeps` | 10 |

Derived values (computed, not measured on hardware):

| Quantity | Value |
|---|---|
| electrical time constant τe = L/R | 2.5 ms |
| mechanical time constant τm = J / (B + Kt·Ke/R) | 90.2 ms |
| steady speed at duty 0.95, nominal load | 3978 RPM (so 3000 RPM has headroom) |
| steady current / duty at 1500 RPM | 1.43 A / 0.375 |
| steady current / duty at 3000 RPM | 2.06 A / 0.723 |
| steady current at 1500 RPM with 0.06 N·m load | 3.03 A |
| locked-rotor current at duty 0.95 | 28.5 A (so current protection matters) |
| torque at the 6 A soft limit | 0.15 N·m (below the 0.5 N·m locked-rotor load used in `locked_rotor_stall`) |

## Controller defaults (`mc_default_config`)

| Field | Value | Rationale |
|---|---|---|
| `kp` | 8.0e-5 duty/RPM | 1500 RPM error → 0.12 duty; moderate, no overshoot in simulation |
| `ki` | 9.0e-4 duty/(RPM·s) | `ki/kp = 11.25 s⁻¹ ≈ 1/τm = 11.08 s⁻¹`: the PI zero roughly cancels the mechanical pole |
| `min_rpm` | 200 | positive commands below this mean "stop" |
| `max_rpm` | 3000 | command clamp |
| `max_duty` | 0.95 | leaves PWM margin |
| `current_limit_a` | 6.0 A | soft limit (duty ceiling) |
| `trip_current_a` | 10.0 A | hard fault, latched |
| `overspeed_rpm` | 3300 | 10 % above `max_rpm` |
| `dt_s` | 0.001 s | must equal the SIL sample period (checked) |
| `stall_speed_rpm` / `stall_time_s` | 50 RPM / 0.5 s | 500 consecutive samples while RUNNING |
| `reset_max_rpm` / `reset_max_current_a` | 10 RPM / 0.2 A | reset only when the motor is at rest |
| `current_limit_release_per_s` | 2.0 /s | ceiling recovers 0.002 per sample |

The gains were tuned by hand on this synthetic model. They were not derived for any
real motor. Re-tune for any other plant.

## Sensor and input assumptions

- The controller receives measured speed and current once per period with no
  delay, filtering or noise. Real sensors would need filtering and plausibility
  logic.
- Plausible ranges: speed [-100, 20000] RPM, current [-5, 200] A; anything outside,
  or NaN/Inf, is a `SENSOR_RANGE` fault.
- Fault injection changes only what the controller **sees** (measured values or the
  valid flag). It does not change the plant. Load-torque events change the plant.
- The controller is single-threaded and reentrant per instance (no globals).
  Timing, interrupts and the PWM peripheral are outside its scope.

## Numerical assumptions

- The controller uses `float` (32-bit). The plant and metrics use 64-bit floats.
  Timestamps are `k · 0.001` in Python and rounded, so assertions such as
  `first_fault_time_s == 2.0` are exact (tolerance 1e-9).
- Determinism: same inputs give the same log, checked by `repeat_determinism`
  (SHA-256 over every logged column, two runs) and `UT-DET-01` (identical C outputs for
  identical input sequences). This holds on this host and compiler;
  cross-compiler or cross-platform bit-equality was not tested.

## Acceptance thresholds

These are project targets for this model. They do **not** come from a safety
analysis or a standard. They were fixed before the first SIL run and were not
loosened afterwards (see the anti-windup / current-limit history in
`architecture.md`).

| Requirement | Threshold |
|---|---|
| tracking (R-03, R-04) | final 0.5 s mean absolute error ≤ 3 % of target |
| step response (R-05) | settling (±5 % band) ≤ 2 s; overshoot ≤ 15 % of step |
| disturbance (R-13) | 3× load step: dip ≤ 300 RPM, recovery ≤ 2 s, peak current < 10 A |
| faults (R-09…R-11) | detection and zero duty in the same sample (latency 0) |
| stall (R-13) | locked rotor from t = 2.0 s → stall fault by t = 3.0 s; speed feedback stuck at 0 from t = 2.0 s → fault by t = 2.6 s |

## Toolchain used for the recorded results

The recorded results come from macOS 27.0 on an Apple-silicon (arm64) machine. The
toolchain is x86_64 Homebrew builds running under Rosetta 2: Python 3.13.2,
CMake 3.29.3 and AppleClang 15.0.0. The controller library was therefore compiled
and exercised as x86_64. A native arm64 build was not run. Python ran in a local
`.venv`. The pinned packages are in
`requirements.txt`: numpy 2.5.5, matplotlib 3.11.2, mcp 2.4.0, jsonschema 4.26.0,
pytest 9.2.0; pydantic 2.14.4 and anyio come with `mcp`. Ollama 0.40.19 with
`qwen3:8b` was used for the optional live-model comparison.

GitHub Actions CI also runs the baseline (without the seeded-defect step) on Linux
with GCC 15.2.0 and Python 3.13. There, gcov measured the same coverage as llvm on
macOS: line 100 % (296/296), branch 99.38 % (159/160). The Linux library hash
differs from the macOS one, as expected for a different compiler.
