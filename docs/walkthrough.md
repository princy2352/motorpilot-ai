# Walkthrough

How the pieces fit together: where to start reading, the control ideas behind
`mc_step`, what each test layer catches, and one fault traced end to end.
Everything here is software-in-the-loop simulation.

## 1. Reading order

1. `firmware/include/motor_controller.h`: the contract. Inputs, outputs, faults,
   flags, config, and what each function promises.
2. `firmware/src/motor_controller.c`: `mc_step` is the whole controller, about 140
   lines, with numbered sections that match `docs/architecture.md`.
3. `tests/c/test_controller.c`: 39 unit tests. Read one per requirement (search for
   `R-09`, for example).
4. `simulator/plant.py`, then `simulator/run.py`: the motor model and the
   closed loop (note the timestamp convention).
5. `verification/cases/curated.json` with `simulator/metrics.py`: what a scenario
   is and how a verdict is computed.
6. `verification/report.py`: how evidence becomes a traceability matrix.
7. `agent/mcp_server.py`, then `agent/workflow.py`: the tool boundary and the human
   approval gate.

## 2. Control concepts

### 2.1 The plant

A brushless motor driven by an inverter behaves, *on average*, like a DC motor. The
duty cycle sets an average voltage `V = Vbus·duty`:

```
L·di/dt = V − R·i − Ke·ω          (electrical: voltage balance, back-EMF Ke·ω)
J·dω/dt = Kt·i − B·ω − T_load     (mechanical: torque balance)
```

Two time constants matter. τe = L/R = 2.5 ms (current) and τm ≈ 90 ms (speed). The
current settles about 36× faster than the speed, which is why a single speed loop
works acceptably here. A real drive would normally add an inner current loop.

What this model leaves out: phase currents, commutation, field-oriented control,
PWM ripple, dead-time, sensor noise and delay, temperature, saturation and
cogging. It is a useful harness for logic and control-law verification, not a
substitute for a hardware test.

### 2.2 Discrete PI control

At every 1 ms period:

```
e  = target − measured
p  = kp · e
I  = I + ki · e · dt        (subject to anti-windup)
duty = clamp(p + I, 0, ceiling)
```

**Why these gains.** The speed dynamics behave like a first-order lag with time
constant τm. A PI controller has a zero at `s = −ki/kp`. Choosing `ki/kp ≈ 1/τm`
(11.25 vs 11.08 s⁻¹) roughly cancels that pole, leaving an approximately
first-order closed loop. That is why the simulated step responses show 0 %
overshoot and settle in about 0.8 s. This is a sound starting point. It is not a
guarantee for a real motor with delays and an inner current loop.

### 2.3 Saturation and anti-windup

Duty is bounded by [0, 0.95]. When the output saturates, a naive integrator keeps
accumulating error ("winds up"). When the error finally changes sign, the large
integrator causes overshoot and slow recovery. This project uses *conditional
integration (clamping)*: the integrator may move only until `p + I` reaches the limit,
then it holds. See UT-AW-01…03 and the history in `architecture.md`, where a too-strict
variant left the duty stuck below its limit.

### 2.4 Current limiting: soft vs hard

- **Soft limit (6 A).** Lower a duty ceiling quickly when measured current is high,
  then release it slowly (2.0/s). The motor keeps running at reduced torque. The
  integrator is held, not reset, so a short spike does not discard the operating
  point. The first design (integrator back-calculation) failed the 3 % tracking
  requirement after a 50 ms spike, and the redesign fixed it without changing the
  threshold.
- **Hard trip (10 A).** A latched fault. Duty goes to 0 in the same sample.

### 2.5 State machine and latched faults

IDLE → RUNNING → FAULT, with FAULT exiting only through an explicit reset that is
accepted only when the drive is disabled, the motor is at rest, the sensors are
valid and no fault is present. A good reading alone never clears a fault. This
prevents a drive from silently restarting after an intermittent fault. After a
reset the drive goes to IDLE, and the operator must enable it again.

### 2.6 Sensor plausibility and stall detection

- Range and NaN/Inf checks catch broken or disconnected sensors. NaN compares
  false in every `<`/`>` test, so `isfinite` is checked explicitly. Removing that
  check is seeded defect `M06`.
- Stall detection: commanded to run, yet measured speed < 50 RPM for 0.5 s.
- **Limitation worth understanding.** In `stalled_feedback` the speed sensor reads 0
  while the rotor actually spins. The PI loop pushes duty up, and the real rotor
  reached about 3900 RPM before the stall timer tripped. Because the overspeed check
  uses the same faulty sensor, it could not see this. Real drives cross-check
  independent signals, such as back-EMF estimated from voltage and current.

## 3. Testing layers and what each one catches

| Layer | Where | Catches | Cannot catch |
|---|---|---|---|
| Strict compile | CMake, `-Wall -Wextra -Wconversion … -Werror` | implicit conversions, shadowing, prototypes | logic errors |
| C unit tests (39) | `tests/c/test_controller.c` | exact per-call behaviour, edge cases, config validation | closed-loop dynamics |
| SIL scenarios (14) | `verification/cases/curated.json` | closed-loop tracking, transients, fault timing | anything the averaged model leaves out |
| Python tests | `tests/python/` | plant physics sanity, schema, MCP, workflow gates, report rules | – |
| Negative controls (3) | `negative_controls.json` | a verifier that always says PASS | – |
| Seeded defects (10) | `verification/mutation.py` | test-suite blind spots | defects outside the 10 chosen |
| Coverage | llvm-cov over unit tests | code never executed by unit tests | whether the executed code is *right* |
| MCP smoke | `agent/mcp_smoke.py` | protocol-level interoperability | client-specific quirks |

The seeded-defect run gave a concrete lesson. Removing anti-windup (`M03`) and
accepting a reset while enabled (`M02`) were **caught only by the unit tests**; the
14 SIL scenarios still passed. Closed-loop tests alone would have missed both
defects. Layers complement each other.

Coverage measured line 100 % and branch 99.38 % (159/160). The one uncovered branch
is the `sensor_valid` term inside `mc_reset_eligible`: an invalid sensor is already
reported as a new fault, so that term can never be the deciding one. It is defensive
redundancy, kept on purpose. 100 % line coverage does not mean the code is correct;
the seeded-defect check is a better measure of test strength.

## 4. Walkthrough: one fault, end to end

Scenario `hard_overcurrent`: run at 1500 RPM, and at t = 2.000 s the *measured*
current reads 10.5 A for one sample.

1. `simulator/scenarios.py` compiles the event into `current_override[k=2000] = 10.5`.
2. `simulator/run.py`, sample 2000: samples the plant (about 1.4 A real), replaces
   the measurement with 10.5 A, and calls `mc_step`.
3. `mc_detect_faults`: `10.5 >= 10.0` → `OVERCURRENT`. The fault is latched, state is
   FAULT, and `mc_force_zero` sets duty to 0 in this same call.
4. The log row at t = 2.000 shows duty 0, state 2 and fault_flags 4.
5. `metrics.py`:
   - `first_fault_time_s = 2.0`;
   - `fault_latency_samples = 0` (fault onset minus injection onset);
   - `max_duty_while_faulted = 0`;
   - `final_state = FAULT`, because nothing resets it.
6. Six assertions pass, so the scenario is PASS. R-09 links to it, plus UT-OC-01/02,
   so R-09 is PASS in `artifacts/traceability.md`.
7. Plot: `artifacts/plots/fault_overcurrent.png`.

To see a failure, run the seeded-defect check: `M09_fault_not_zeroed` breaks
step 3, and 9 unit tests plus 5 scenarios fail.

## 5. Things to try

1. Raise `kp` 3× in `mc_default_config`, rebuild, and run `make suite`. Which
   assertions fail first? Restore the value afterwards.
2. Add 1-sample measurement delay to `simulator/run.py`. How do overshoot and
   settling change?
3. Add a back-EMF plausibility check so `stalled_feedback` trips sooner. Write the
   unit test first, then a scenario with a tighter `first_fault_time_s`.
4. Add an inner current loop (cascade control). Which requirements need new
   predicates?
5. Write a SIL scenario that *does* catch `M03_no_antiwindup` (hint: long
   saturation, then a command drop). Propose it through the workflow, approve it as
   yourself, and run it.
6. Port `firmware/` to a microcontroller project of your choice. What would you
   need to verify that this repository cannot?

## 6. Design questions

1. **What is the difference between MIL, SIL and HIL? Which one is this?**
   Model-in-the-loop simulates a model of the controller; software-in-the-loop runs
   the real controller code against a simulated plant; hardware-in-the-loop runs it
   on the target hardware against a real-time plant simulator. This project is SIL
   on a desktop host. There is no HIL.
2. **Why anti-windup?** Saturation breaks the linear loop. Without anti-windup the
   integrator accumulates error it cannot act on, causing overshoot and slow
   recovery.
3. **Clamping vs back-calculation?** Clamping stops integrating at the limit;
   back-calculation feeds the saturation error back into the integrator. Here, back
   calculation combined with a current-limit ceiling drained the integrator and failed
   tracking, so clamping plus a held integrator was chosen.
4. **Why latch faults?** So an intermittent fault cannot cause a silent restart. A
   deliberate, conditioned reset is an operator decision.
5. **What does fault latency 0 samples mean here?** Duty is zero in the same
   control period that observes the fault. It says nothing about ADC, ISR or PWM
   update latency on real hardware.
6. **How do you know your tests are any good?** Negative controls show the verifier
   can fail. Seeded defects showed 10/10 detected, and also which layer detected
   each one. Coverage shows what code ran.
7. **What would you need before running this on a motor?** A real motor model or
   identification, a current loop, timing analysis on the MCU, PWM and ADC driver
   integration, independent plausibility checks, a hazard analysis, HIL tests, then
   bench tests with current-limited supplies.
8. **How do you keep an LLM from weakening tests?** The model only proposes. Its
   proposals are schema-validated as untrusted data and held pending. A human
   approves each expectation explicitly. Execution goes through typed MCP tools that
   run only registered scenarios, and curated expectations are never edited by the
   workflow.
9. **Why MCP instead of letting the model run shell commands?** A small, typed,
   audited tool surface with input validation, no arbitrary command execution, and
   structured results that can be checked.
10. **Why is `float` used in the controller and `double` in the plant?** `float`
    matches what a typical MCU FPU supports. The plant is the reference, so it uses
    higher precision. The interface casts explicitly, and the compiler warns on
    implicit promotion (`-Wdouble-promotion`).

## 7. Vocabulary used carefully

- *SIL*: what this project does.
- *HIL*, *MCU testing*: **not done**.
- *FOC*: field-oriented control. **Not implemented**; this is a scalar speed loop on an averaged model.
- *ASPICE-inspired traceability*: requirement → code → test → evidence links. **No compliance claim.**
