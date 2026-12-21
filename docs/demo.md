# Five-minute tour

A quick run through the project from the repository root, assuming `make setup` has
been run.

1. **The controller.** Open `firmware/src/motor_controller.c` and skim `mc_step`.
   It is the whole control loop: fault checks, reset handling, the current-limit
   ceiling, then the PI update. No heap, no globals.

2. **Unit tests.**

   ```bash
   make test-c
   ```

   39 tests, one JSON line each, exit code 0.

3. **A fault in the closed loop.**

   ```bash
   .venv/bin/python -m verification.runner --scenario hard_overcurrent
   ```

   Then open `artifacts/plots/fault_overcurrent.png`. The fault lands at exactly
   2.000 s, and the duty cycle is already zero in that same sample.

4. **The verifier can say no.**

   ```bash
   .venv/bin/python -m verification.runner --negative-controls
   ```

   Three scenarios with deliberately wrong expectations, and all three are rejected.

5. **MCP.**

   ```bash
   make mcp-smoke
   ```

   A real stdio round trip: it lists the tools, runs a scenario, and checks that an
   unsafe scenario id is refused.

6. **AI proposals.**

   ```bash
   .venv/bin/python -m agent.workflow demo
   ```

   Malformed proposals get rejected, and the valid ones stop at the approval step.

7. **Results.** Open `artifacts/verification_report.md` and
   `artifacts/traceability.md`. All 17 requirements have evidence, and the
   mutation-check table and the limitations are in the report too.

8. **The weak spot.** Open `artifacts/plots/stalled_feedback.png`. With the speed
   sensor stuck at zero, the rotor reaches 3895 RPM before the stall check trips.
