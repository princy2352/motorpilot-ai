/*
 * Native unit tests for the MotorPilot AI controller.
 *
 * Each test prints one JSON line to stdout:
 *   {"type":"test","id":"UT-...","name":"...","requirements":[...],
 *    "result":"PASS|FAIL","checks":N,"failed_checks":M}
 * followed by a final {"type":"summary",...} line. Diagnostics for failed
 * checks go to stderr. The exit code is 0 only if every test passed.
 */
#include "motor_controller.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

/* ---- Minimal test harness ---------------------------------------------- */
static int g_checks;
static int g_failed_checks;

static void check_impl(int ok, const char *expr, const char *file, int line)
{
    g_checks++;
    if (!ok) {
        g_failed_checks++;
        fprintf(stderr, "    CHECK FAILED %s:%d: %s\n", file, line, expr);
    }
}

#define CHECK(cond) check_impl((cond) ? 1 : 0, #cond, __FILE__, __LINE__)
#define CHECK_NEAR(a, b, tol) \
    check_impl((fabsf((a) - (b)) <= (tol)) ? 1 : 0, #a " ~= " #b, __FILE__, __LINE__)

typedef void (*test_fn)(void);
typedef struct {
    const char *id;
    const char *name;
    const char *requirements; /* JSON array literal */
    test_fn fn;
} TestCase;

/* ---- Helpers ------------------------------------------------------------ */
static MotorConfig default_cfg(void)
{
    MotorConfig cfg;
    (void)mc_default_config(&cfg);
    return cfg;
}

static MotorController make_ctl(const MotorConfig *cfg)
{
    MotorController ctl;
    memset(&ctl, 0, sizeof(ctl));
    (void)mc_init(&ctl, cfg);
    return ctl;
}

static MotorInput make_input(float target, float rpm, float amps, uint32_t enabled)
{
    MotorInput in;
    in.target_rpm = target;
    in.measured_rpm = rpm;
    in.measured_current_a = amps;
    in.enabled = enabled;
    in.sensor_valid = 1u;
    in.reset_requested = 0u;
    return in;
}

/* Run n identical steps; returns the last output. */
static MotorOutput run_steps(MotorController *ctl, const MotorInput *in, int n)
{
    MotorOutput out;
    int k;
    memset(&out, 0, sizeof(out));
    for (k = 0; k < n; ++k) {
        (void)mc_step(ctl, in, &out);
    }
    return out;
}

/* Put a controller into RUNNING with a positive duty. */
static MotorOutput start_running(MotorController *ctl)
{
    MotorInput in = make_input(1500.0f, 1000.0f, 1.0f, 1u);
    return run_steps(ctl, &in, 20);
}

static uint32_t g_lcg = 12345u;
static float rand_uniform(float lo, float hi)
{
    g_lcg = (g_lcg * 1664525u) + 1013904223u;
    return lo + ((hi - lo) * ((float)(g_lcg >> 8) / 16777216.0f));
}

/* ---- Tests ---------------------------------------------------------------- */
static void test_abi_info(void)
{
    MotorAbiInfo info;
    CHECK(mc_get_abi_info(&info) == MC_OK);
    CHECK(info.abi_version == MC_ABI_VERSION);
    CHECK(info.sizeof_config == sizeof(MotorConfig));
    CHECK(info.sizeof_controller == sizeof(MotorController));
    CHECK(info.sizeof_input == sizeof(MotorInput));
    CHECK(info.sizeof_output == sizeof(MotorOutput));
    CHECK(mc_get_abi_info(NULL) == MC_ERR_NULL);
}

static void test_default_init_idle(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl;
    CHECK(mc_validate_config(&cfg) == MC_OK);
    CHECK(mc_init(&ctl, &cfg) == MC_OK);
    CHECK(ctl.state == MC_STATE_IDLE);
    CHECK(ctl.duty == 0.0f);
    CHECK(ctl.integrator == 0.0f);
    CHECK(ctl.fault_flags == MC_FAULT_NONE);
    CHECK(ctl.stall_limit == 500u);
}

static void test_invalid_config_rejected(void)
{
    MotorConfig bad[24];
    MotorController ctl;
    MotorInput in = make_input(1500.0f, 0.0f, 0.0f, 1u);
    MotorOutput out;
    size_t k;
    for (k = 0; k < sizeof(bad) / sizeof(bad[0]); ++k) {
        bad[k] = default_cfg();
    }
    bad[0].kp = NAN;
    bad[1].ki = -0.001f;
    bad[2].kp = 0.0f;
    bad[2].ki = 0.0f;
    bad[3].max_duty = 0.0f;
    bad[4].max_duty = 1.5f;
    bad[5].current_limit_a = 10.0f; /* not below trip */
    bad[6].overspeed_rpm = 3000.0f; /* not above max_rpm */
    bad[7].dt_s = 0.0f;
    bad[8].dt_s = 0.5f;
    bad[9].min_rpm = 3000.0f;
    bad[10].stall_speed_rpm = 250.0f; /* >= min_rpm */
    bad[11].reset_max_rpm = -1.0f;
    bad[12].trip_current_a = INFINITY;
    bad[13].max_rpm = -10.0f;
    bad[14].stall_time_s = -0.1f;
    bad[15].stall_time_s = 5000.0f; /* > MC_MAX_STALL_SAMPLES samples */
    bad[16].current_limit_release_per_s = 0.0f;
    bad[17].current_limit_release_per_s = NAN;
    bad[18].kp = -0.001f;
    bad[19].min_rpm = -5.0f;
    bad[20].current_limit_a = 0.0f;
    bad[21].stall_speed_rpm = -1.0f;
    bad[22].reset_max_current_a = -1.0f;
    bad[23].current_limit_release_per_s = 2000.0f;
    for (k = 0; k < sizeof(bad) / sizeof(bad[0]); ++k) {
        CHECK(mc_validate_config(&bad[k]) == MC_ERR_CONFIG);
        memset(&ctl, 0, sizeof(ctl));
        CHECK(mc_init(&ctl, &bad[k]) == MC_ERR_CONFIG);
        CHECK(mc_step(&ctl, &in, &out) == MC_ERR_NOT_INIT);
    }
}

static void test_null_and_uninitialized(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl;
    MotorInput in = make_input(1500.0f, 0.0f, 0.0f, 1u);
    MotorOutput out;
    CHECK(mc_default_config(NULL) == MC_ERR_NULL);
    CHECK(mc_validate_config(NULL) == MC_ERR_NULL);
    CHECK(mc_init(NULL, &cfg) == MC_ERR_NULL);
    CHECK(mc_init(&ctl, NULL) == MC_ERR_NULL);
    memset(&ctl, 0, sizeof(ctl));
    CHECK(mc_step(&ctl, &in, &out) == MC_ERR_NOT_INIT);
    CHECK(mc_init(&ctl, &cfg) == MC_OK);
    CHECK(mc_step(NULL, &in, &out) == MC_ERR_NULL);
    CHECK(mc_step(&ctl, NULL, &out) == MC_ERR_NULL);
    CHECK(mc_step(&ctl, &in, NULL) == MC_ERR_NULL);
}

static void test_disabled_stays_idle(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput in = make_input(1500.0f, 0.0f, 0.0f, 0u);
    MotorOutput out;
    int k;
    for (k = 0; k < 100; ++k) {
        CHECK(mc_step(&ctl, &in, &out) == MC_OK);
        CHECK(out.duty == 0.0f);
        CHECK(out.state == MC_STATE_IDLE);
        CHECK(out.integrator == 0.0f);
    }
}

static void test_enable_starts_running(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput in = make_input(1500.0f, 0.0f, 0.0f, 1u);
    MotorOutput out;
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK(out.state == MC_STATE_RUNNING);
    CHECK(out.duty > 0.0f);
    CHECK(out.duty <= cfg.max_duty);
    CHECK(out.fault_flags == MC_FAULT_NONE);
}

static void test_disable_clears_integrator(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput run = make_input(1500.0f, 1000.0f, 1.0f, 1u);
    MotorInput off = make_input(1500.0f, 1000.0f, 1.0f, 0u);
    MotorOutput out = run_steps(&ctl, &run, 200);
    const float err = 500.0f;
    CHECK(out.integrator > 0.0f);
    CHECK(mc_step(&ctl, &off, &out) == MC_OK);
    CHECK(out.duty == 0.0f);
    CHECK(out.integrator == 0.0f);
    CHECK(out.state == MC_STATE_IDLE);
    /* Re-enable: first duty comes from a fresh integrator (no stale state). */
    CHECK(mc_step(&ctl, &run, &out) == MC_OK);
    CHECK_NEAR(out.duty, (cfg.kp * err) + (cfg.ki * err * cfg.dt_s), 1e-6f);
}

static void test_zero_command_idles(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput zero = make_input(0.0f, 1000.0f, 1.0f, 1u);
    MotorOutput out;
    (void)start_running(&ctl);
    CHECK(ctl.integrator > 0.0f);
    CHECK(mc_step(&ctl, &zero, &out) == MC_OK);
    CHECK(out.duty == 0.0f);
    CHECK(out.integrator == 0.0f);
    CHECK(out.state == MC_STATE_IDLE);
    CHECK((out.status_flags & MC_FLAG_CMD_CLAMPED) == 0u);
}

static void test_negative_command_clamped(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput in = make_input(-1500.0f, 0.0f, 0.0f, 1u);
    MotorOutput out;
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK(out.target_rpm == 0.0f);
    CHECK((out.status_flags & MC_FLAG_CMD_CLAMPED) != 0u);
    CHECK(out.duty == 0.0f);
    CHECK(out.state == MC_STATE_IDLE);
    CHECK(out.fault_flags == MC_FAULT_NONE);
}

static void test_excessive_command_clamped(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput in = make_input(1.0e6f, 2900.0f, 2.0f, 1u);
    MotorOutput out;
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK(out.target_rpm == cfg.max_rpm);
    CHECK((out.status_flags & MC_FLAG_CMD_CLAMPED) != 0u);
    CHECK(isfinite(out.duty));
    CHECK_NEAR(out.duty, (cfg.kp * 100.0f) + (cfg.ki * 100.0f * cfg.dt_s), 1e-6f);
    CHECK(out.state == MC_STATE_RUNNING);
}

static void test_nonfinite_command_faults(void)
{
    const float bad[3] = {NAN, INFINITY, -INFINITY};
    size_t k;
    for (k = 0; k < 3u; ++k) {
        MotorConfig cfg = default_cfg();
        MotorController ctl = make_ctl(&cfg);
        MotorInput in = make_input(1500.0f, 1000.0f, 1.0f, 1u);
        MotorOutput out = start_running(&ctl);
        CHECK(out.duty > 0.0f);
        in.target_rpm = bad[k];
        CHECK(mc_step(&ctl, &in, &out) == MC_OK);
        CHECK((out.fault_flags & MC_FAULT_COMMAND_INVALID) != 0u);
        CHECK(out.state == MC_STATE_FAULT);
        CHECK(out.duty == 0.0f);
    }
}

static void test_below_min_command_stops(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput in = make_input(150.0f, 0.0f, 0.0f, 1u);
    MotorOutput out;
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK((out.status_flags & MC_FLAG_CMD_BELOW_MIN) != 0u);
    CHECK(out.target_rpm == 0.0f);
    CHECK(out.duty == 0.0f);
    CHECK(out.state == MC_STATE_IDLE);
    in.target_rpm = cfg.min_rpm;
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK(out.state == MC_STATE_RUNNING);
    CHECK(out.target_rpm == cfg.min_rpm);
}

static void test_proportional_term(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl;
    MotorInput in = make_input(1500.0f, 1200.0f, 1.0f, 1u);
    MotorOutput out;
    int k;
    cfg.ki = 0.0f;
    ctl = make_ctl(&cfg);
    for (k = 0; k < 10; ++k) {
        CHECK(mc_step(&ctl, &in, &out) == MC_OK);
        CHECK_NEAR(out.duty, cfg.kp * 300.0f, 1e-7f);
        CHECK(out.integrator == 0.0f);
    }
}

static void test_integral_accumulates(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl;
    MotorInput in = make_input(1500.0f, 1400.0f, 1.0f, 1u);
    MotorOutput out;
    cfg.kp = 0.0f;
    cfg.ki = 0.001f;
    ctl = make_ctl(&cfg);
    out = run_steps(&ctl, &in, 100);
    /* 100 samples * ki * error * dt = 100 * 0.001 * 100 * 0.001 = 0.01 */
    CHECK_NEAR(out.integrator, 0.01f, 1e-6f);
    CHECK_NEAR(out.duty, 0.01f, 1e-6f);
}

static void test_duty_bounds_sweep(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput in = make_input(1.0e6f, 100.0f, 1.0f, 1u);
    MotorOutput out;
    int k;
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    out = run_steps(&ctl, &in, 2000);
    /* The integrator lands exactly on the headroom, so duty reaches max_duty. */
    CHECK_NEAR(out.duty, cfg.max_duty, 1e-6f);
    CHECK(out.duty <= cfg.max_duty);
    CHECK((out.status_flags & MC_FLAG_INTEGRATOR_HOLD) != 0u);
    in.measured_rpm = 0.5f; /* larger error: proportional term alone exceeds headroom */
    cfg.kp = 0.001f;
    ctl = make_ctl(&cfg);
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK(out.duty == cfg.max_duty);
    CHECK((out.status_flags & MC_FLAG_DUTY_SATURATED) != 0u);
    cfg.kp = default_cfg().kp;
    ctl = make_ctl(&cfg);
    /* Deterministic pseudo-random sweep across valid and boundary inputs. */
    g_lcg = 2024u;
    for (k = 0; k < 20000; ++k) {
        in.target_rpm = rand_uniform(-5000.0f, 50000.0f);
        in.measured_rpm = rand_uniform(-100.0f, 3300.0f);
        in.measured_current_a = rand_uniform(-5.0f, 9.99f);
        in.enabled = (rand_uniform(0.0f, 1.0f) < 0.9f) ? 1u : 0u;
        CHECK(mc_step(&ctl, &in, &out) == MC_OK);
        CHECK(isfinite(out.duty) && (out.duty >= 0.0f) && (out.duty <= cfg.max_duty));
        CHECK(isfinite(out.integrator) && (out.integrator >= 0.0f) &&
              (out.integrator <= cfg.max_duty));
        CHECK(out.state != MC_STATE_FAULT);
    }
}

static void test_negative_output_saturates_low(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput in = make_input(1000.0f, 3000.0f, 1.0f, 1u);
    MotorOutput out;
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK(out.duty == 0.0f);
    CHECK((out.status_flags & MC_FLAG_DUTY_SATURATED) != 0u);
    CHECK((out.status_flags & MC_FLAG_INTEGRATOR_HOLD) != 0u);
    CHECK(out.integrator == 0.0f);
}

static void test_antiwindup_bounded(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput in = make_input(3000.0f, 100.0f, 2.0f, 1u);
    MotorOutput out;
    float first_hold_integrator = -1.0f;
    int k;
    for (k = 0; k < 10000; ++k) {
        CHECK(mc_step(&ctl, &in, &out) == MC_OK);
        CHECK(out.integrator <= cfg.max_duty);
        if (((out.status_flags & MC_FLAG_INTEGRATOR_HOLD) != 0u) && (first_hold_integrator < 0.0f)) {
            first_hold_integrator = out.integrator;
        }
    }
    CHECK_NEAR(out.duty, cfg.max_duty, 1e-6f);
    CHECK(first_hold_integrator >= 0.0f);
    /* Once saturated the integrator never grows again. */
    CHECK(out.integrator == first_hold_integrator);
    CHECK(out.integrator < cfg.max_duty);
}

static void test_antiwindup_recovery(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput sat = make_input(3000.0f, 100.0f, 2.0f, 1u);
    MotorInput lower = make_input(1000.0f, 1500.0f, 2.0f, 1u);
    MotorOutput out = run_steps(&ctl, &sat, 10000);
    float prev;
    int k;
    CHECK_NEAR(out.duty, cfg.max_duty, 1e-6f);
    /* After the target drops below the measurement the output must leave
     * saturation on the very next sample and the integrator must unwind. */
    CHECK(mc_step(&ctl, &lower, &out) == MC_OK);
    CHECK(out.duty < cfg.max_duty);
    prev = out.integrator;
    for (k = 0; k < 100; ++k) {
        CHECK(mc_step(&ctl, &lower, &out) == MC_OK);
        if ((out.status_flags & MC_FLAG_INTEGRATOR_HOLD) == 0u) {
            CHECK(out.integrator < prev);
        }
        prev = out.integrator;
    }
}

static void test_conditional_integration_rule(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl;
    MotorInput lin = make_input(1500.0f, 1400.0f, 1.0f, 1u);   /* e = 100  */
    MotorInput mid = make_input(1500.0f, 1000.0f, 1.0f, 1u);   /* e = 500  */
    MotorInput high = make_input(3000.0f, 100.0f, 1.0f, 1u);   /* e = 2900 */
    MotorInput low = make_input(500.0f, 3000.0f, 1.0f, 1u);    /* e = -2500 */
    MotorOutput out;
    float before;
    cfg.kp = 0.0005f;
    cfg.ki = 0.005f;
    ctl = make_ctl(&cfg);
    /* Unsaturated: integrator moves by exactly ki * e * dt, no hold. */
    CHECK(mc_step(&ctl, &lin, &out) == MC_OK);
    before = out.integrator;
    CHECK(mc_step(&ctl, &lin, &out) == MC_OK);
    CHECK_NEAR(out.integrator - before, cfg.ki * 100.0f * cfg.dt_s, 1e-7f);
    CHECK((out.status_flags & MC_FLAG_INTEGRATOR_HOLD) == 0u);
    /* Integrating upward stops exactly at the duty ceiling (p = 0.25). */
    out = run_steps(&ctl, &mid, 2000);
    CHECK_NEAR(out.integrator, cfg.max_duty - (cfg.kp * 500.0f), 1e-6f);
    CHECK_NEAR(out.duty, cfg.max_duty, 1e-6f);
    CHECK((out.status_flags & MC_FLAG_INTEGRATOR_HOLD) != 0u);
    /* Proportional term alone saturates high (p = 1.45): integrator held. */
    before = ctl.integrator;
    CHECK(mc_step(&ctl, &high, &out) == MC_OK);
    CHECK((out.status_flags & MC_FLAG_INTEGRATOR_HOLD) != 0u);
    CHECK((out.status_flags & MC_FLAG_DUTY_SATURATED) != 0u);
    CHECK(out.integrator == before);
    CHECK(out.duty == cfg.max_duty);
    /* Proportional term alone saturates low (p = -1.25): integrator held. */
    CHECK(mc_step(&ctl, &low, &out) == MC_OK);
    CHECK((out.status_flags & MC_FLAG_INTEGRATOR_HOLD) != 0u);
    CHECK((out.status_flags & MC_FLAG_DUTY_SATURATED) != 0u);
    CHECK(out.integrator == before);
    CHECK(out.duty == 0.0f);
}

static void test_soft_current_limit_foldback(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput in = make_input(1500.0f, 1000.0f, 8.0f, 1u);
    MotorOutput out = start_running(&ctl);
    float prev_duty = out.duty;
    float prev_int = out.integrator;
    int k;
    CHECK(prev_duty > 0.0f);
    for (k = 0; k < 50; ++k) {
        CHECK(mc_step(&ctl, &in, &out) == MC_OK);
        CHECK((out.status_flags & MC_FLAG_CURRENT_LIMIT) != 0u);
        CHECK((out.status_flags & MC_FLAG_INTEGRATOR_HOLD) != 0u);
        CHECK(out.duty <= (prev_duty * (6.0f / 8.0f)) + 1e-7f);
        CHECK(out.duty <= out.duty_ceiling);
        CHECK(out.integrator <= prev_int);
        CHECK(out.fault_flags == MC_FAULT_NONE);
        prev_duty = out.duty;
        prev_int = out.integrator;
    }
    CHECK(out.duty < 1e-5f);
}

static void test_soft_current_limit_boundary(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput in = make_input(1500.0f, 1000.0f, 6.0f, 1u);
    MotorOutput out;
    (void)start_running(&ctl);
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK((out.status_flags & MC_FLAG_CURRENT_LIMIT) == 0u);
    in.measured_current_a = 6.001f;
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK((out.status_flags & MC_FLAG_CURRENT_LIMIT) != 0u);
}

static void test_soft_current_limit_release(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput over = make_input(1500.0f, 1000.0f, 7.5f, 1u);
    MotorInput normal = make_input(1500.0f, 1000.0f, 2.0f, 1u);
    MotorOutput out = start_running(&ctl);
    const float integ_before_limit = out.integrator;
    const float step = cfg.current_limit_release_per_s * cfg.dt_s;
    float ceiling;
    int k;
    out = run_steps(&ctl, &over, 3);
    /* The integrator is held (not dumped) during the over-limit samples. */
    CHECK(out.integrator == integ_before_limit);
    ceiling = out.duty_ceiling;
    CHECK(ceiling < cfg.max_duty);
    /* Release: the ceiling recovers by exactly release_per_s * dt per sample
     * and the duty follows it (PI output is above the ceiling). */
    for (k = 1; k <= 10; ++k) {
        CHECK(mc_step(&ctl, &normal, &out) == MC_OK);
        CHECK((out.status_flags & MC_FLAG_CURRENT_LIMIT) == 0u);
        CHECK_NEAR(out.duty_ceiling, ceiling + ((float)k * step), 1e-6f);
        CHECK(out.duty <= out.duty_ceiling);
        CHECK(out.integrator == integ_before_limit);
    }
    /* Eventually the ceiling is back at max_duty and the PI law is unlimited. */
    out = run_steps(&ctl, &normal, 1000);
    CHECK(out.duty_ceiling == cfg.max_duty);
    CHECK((out.status_flags & MC_FLAG_CURRENT_LIMIT) == 0u);
}

static void test_hard_overcurrent_same_sample(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput in = make_input(1500.0f, 1000.0f, 10.0f, 1u);
    MotorOutput out = start_running(&ctl);
    CHECK(out.duty > 0.0f);
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK((out.fault_flags & MC_FAULT_OVERCURRENT) != 0u);
    CHECK(out.state == MC_STATE_FAULT);
    CHECK(out.duty == 0.0f);
    CHECK(out.integrator == 0.0f);
}

static void test_below_trip_no_fault(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput in = make_input(1500.0f, 1000.0f, 9.99f, 1u);
    MotorOutput out;
    (void)start_running(&ctl);
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK(out.fault_flags == MC_FAULT_NONE);
    CHECK(out.state == MC_STATE_RUNNING);
    CHECK((out.status_flags & MC_FLAG_CURRENT_LIMIT) != 0u);
}

static void test_sensor_invalid_flag(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput in = make_input(1500.0f, 1000.0f, 1.0f, 1u);
    MotorOutput out = start_running(&ctl);
    in.sensor_valid = 0u;
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK((out.fault_flags & MC_FAULT_SENSOR_INVALID) != 0u);
    CHECK(out.state == MC_STATE_FAULT);
    CHECK(out.duty == 0.0f);
}

static void test_sensor_nonfinite(void)
{
    const float rpm_vals[4] = {NAN, INFINITY, 1000.0f, 1000.0f};
    const float amp_vals[4] = {1.0f, 1.0f, NAN, -INFINITY};
    size_t k;
    for (k = 0; k < 4u; ++k) {
        MotorConfig cfg = default_cfg();
        MotorController ctl = make_ctl(&cfg);
        MotorInput in = make_input(1500.0f, rpm_vals[k], amp_vals[k], 1u);
        MotorOutput out = start_running(&ctl);
        CHECK(out.duty > 0.0f);
        CHECK(mc_step(&ctl, &in, &out) == MC_OK);
        CHECK((out.fault_flags & MC_FAULT_SENSOR_RANGE) != 0u);
        CHECK(out.state == MC_STATE_FAULT);
        CHECK(out.duty == 0.0f);
        CHECK(isfinite(out.duty) && isfinite(out.integrator));
    }
}

static void test_sensor_implausible(void)
{
    const float rpm_vals[5] = {-500.0f, 1000.0f, 1.0e6f, -50.0f, 1000.0f};
    const float amp_vals[5] = {1.0f, -10.0f, 1.0f, -1.0f, 250.0f};
    const int expect_fault[5] = {1, 1, 1, 0, 1};
    size_t k;
    for (k = 0; k < 5u; ++k) {
        MotorConfig cfg = default_cfg();
        MotorController ctl = make_ctl(&cfg);
        MotorInput in = make_input(1500.0f, rpm_vals[k], amp_vals[k], 1u);
        MotorOutput out;
        (void)start_running(&ctl);
        CHECK(mc_step(&ctl, &in, &out) == MC_OK);
        if (expect_fault[k] != 0) {
            CHECK((out.fault_flags & MC_FAULT_SENSOR_RANGE) != 0u);
            CHECK(out.duty == 0.0f);
        } else {
            CHECK(out.fault_flags == MC_FAULT_NONE);
            CHECK(out.state == MC_STATE_RUNNING);
        }
    }
}

static void test_faults_detected_while_idle(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput in = make_input(0.0f, 0.0f, 0.0f, 0u);
    MotorOutput out;
    in.sensor_valid = 0u;
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK(out.state == MC_STATE_FAULT);
    CHECK((out.fault_flags & MC_FAULT_SENSOR_INVALID) != 0u);
    CHECK(out.duty == 0.0f);
}

static void test_overspeed_trip(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput in = make_input(3000.0f, 3300.5f, 2.0f, 1u);
    MotorOutput out = start_running(&ctl);
    CHECK(out.duty > 0.0f);
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK((out.fault_flags & MC_FAULT_OVERSPEED) != 0u);
    CHECK(out.state == MC_STATE_FAULT);
    CHECK(out.duty == 0.0f);
    in.measured_rpm = 2900.0f;
    out = run_steps(&ctl, &in, 10);
    CHECK(out.state == MC_STATE_FAULT);
    CHECK(out.duty == 0.0f);
}

static void test_overspeed_boundary(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput in = make_input(3000.0f, 3300.0f, 2.0f, 1u);
    MotorOutput out;
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK(out.fault_flags == MC_FAULT_NONE);
}

/* Latch an overcurrent fault, then return the controller. */
static MotorController faulted_ctl(const MotorConfig *cfg)
{
    MotorController ctl = make_ctl(cfg);
    MotorInput in = make_input(1500.0f, 1000.0f, 12.0f, 1u);
    MotorOutput out;
    (void)start_running(&ctl);
    (void)mc_step(&ctl, &in, &out);
    return ctl;
}

static void test_fault_latched_against_valid_readings(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = faulted_ctl(&cfg);
    MotorInput in = make_input(1500.0f, 0.0f, 0.0f, 1u);
    MotorOutput out;
    int k;
    CHECK(ctl.state == MC_STATE_FAULT);
    for (k = 0; k < 1000; ++k) {
        CHECK(mc_step(&ctl, &in, &out) == MC_OK);
        CHECK(out.state == MC_STATE_FAULT);
        CHECK(out.duty == 0.0f);
    }
}

static void test_reset_rejected_while_enabled(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = faulted_ctl(&cfg);
    MotorInput in = make_input(1500.0f, 0.0f, 0.0f, 1u);
    MotorOutput out;
    in.reset_requested = 1u;
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK((out.status_flags & MC_FLAG_RESET_REJECTED) != 0u);
    CHECK(out.state == MC_STATE_FAULT);
    CHECK(out.duty == 0.0f);
}

static void test_reset_rejected_conditions(void)
{
    const float rpm_vals[5] = {50.0f, 0.0f, 0.0f, 0.0f, 3400.0f};
    const float amp_vals[5] = {0.0f, 0.5f, 0.0f, 10.0f, 0.0f};
    const uint32_t valid[5] = {1u, 1u, 0u, 1u, 1u};
    size_t k;
    for (k = 0; k < 5u; ++k) {
        MotorConfig cfg = default_cfg();
        MotorController ctl = faulted_ctl(&cfg);
        MotorInput in = make_input(0.0f, rpm_vals[k], amp_vals[k], 0u);
        MotorOutput out;
        in.sensor_valid = valid[k];
        in.reset_requested = 1u;
        CHECK(mc_step(&ctl, &in, &out) == MC_OK);
        CHECK((out.status_flags & MC_FLAG_RESET_REJECTED) != 0u);
        CHECK(out.state == MC_STATE_FAULT);
        CHECK(out.duty == 0.0f);
    }
}

static void test_reset_accepted_then_separate_enable(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = faulted_ctl(&cfg);
    MotorInput reset = make_input(1500.0f, 5.0f, 0.1f, 0u);
    MotorInput idle = make_input(1500.0f, 0.0f, 0.0f, 0u);
    MotorInput enable = make_input(1500.0f, 0.0f, 0.0f, 1u);
    MotorOutput out;
    reset.reset_requested = 1u;
    CHECK(mc_step(&ctl, &reset, &out) == MC_OK);
    CHECK((out.status_flags & MC_FLAG_RESET_ACCEPTED) != 0u);
    CHECK(out.state == MC_STATE_IDLE);
    CHECK(out.fault_flags == MC_FAULT_NONE);
    CHECK(out.duty == 0.0f);
    CHECK(out.integrator == 0.0f);
    out = run_steps(&ctl, &idle, 100);
    CHECK(out.state == MC_STATE_IDLE);
    CHECK(out.duty == 0.0f);
    CHECK(mc_step(&ctl, &enable, &out) == MC_OK);
    CHECK(out.state == MC_STATE_RUNNING);
    CHECK(out.duty > 0.0f);
}

static void test_reset_ignored_when_not_faulted(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput in = make_input(1500.0f, 1000.0f, 1.0f, 1u);
    MotorOutput out = start_running(&ctl);
    in.reset_requested = 1u;
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK(out.state == MC_STATE_RUNNING);
    CHECK((out.status_flags & (MC_FLAG_RESET_ACCEPTED | MC_FLAG_RESET_REJECTED)) == 0u);
}

static void test_fault_bits_accumulate_and_clear(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = faulted_ctl(&cfg);
    MotorInput in = make_input(1500.0f, 3400.0f, 0.0f, 1u);
    MotorOutput out;
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK(out.fault_flags == (MC_FAULT_OVERCURRENT | MC_FAULT_OVERSPEED));
    in = make_input(0.0f, 0.0f, 0.0f, 0u);
    in.reset_requested = 1u;
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK(out.fault_flags == MC_FAULT_NONE);
    CHECK(out.state == MC_STATE_IDLE);
}

static void test_stall_detection_timing(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput in = make_input(1500.0f, 0.0f, 3.0f, 1u);
    MotorOutput out;
    uint32_t k;
    for (k = 1u; k < ctl.stall_limit; ++k) {
        CHECK(mc_step(&ctl, &in, &out) == MC_OK);
        CHECK(out.state == MC_STATE_RUNNING);
    }
    CHECK(mc_step(&ctl, &in, &out) == MC_OK);
    CHECK((out.fault_flags & MC_FAULT_STALL) != 0u);
    CHECK(out.state == MC_STATE_FAULT);
    CHECK(out.duty == 0.0f);
}

static void test_stall_counter_resets(void)
{
    MotorConfig cfg = default_cfg();
    MotorController ctl = make_ctl(&cfg);
    MotorInput slow = make_input(1500.0f, 10.0f, 3.0f, 1u);
    MotorInput moving = make_input(1500.0f, 60.0f, 3.0f, 1u);
    MotorOutput out;
    int k;
    for (k = 0; k < 20; ++k) {
        (void)run_steps(&ctl, &slow, 400);
        out = run_steps(&ctl, &moving, 1);
        CHECK(out.state == MC_STATE_RUNNING);
    }
    cfg.stall_time_s = 0.0004f; /* rounds to zero samples: at least one */
    ctl = make_ctl(&cfg);
    CHECK(ctl.stall_limit == 1u);
    cfg.stall_time_s = 0.0f; /* disabled */
    ctl = make_ctl(&cfg);
    out = run_steps(&ctl, &slow, 5000);
    CHECK(out.state == MC_STATE_RUNNING);
    CHECK(ctl.stall_limit == 0u);
}

static uint32_t float_bits(float f)
{
    uint32_t u;
    memcpy(&u, &f, sizeof(u));
    return u;
}

static void test_deterministic_replay(void)
{
    MotorConfig cfg = default_cfg();
    MotorController a = make_ctl(&cfg);
    MotorController b = make_ctl(&cfg);
    MotorInput in = make_input(0.0f, 0.0f, 0.0f, 1u);
    MotorOutput oa;
    MotorOutput ob;
    int k;
    int identical = 1;
    for (k = 0; k < 5000; ++k) {
        g_lcg = (uint32_t)k * 2654435761u;
        in.target_rpm = rand_uniform(0.0f, 3500.0f);
        in.measured_rpm = rand_uniform(0.0f, 3200.0f);
        in.measured_current_a = rand_uniform(0.0f, 9.0f);
        (void)mc_step(&a, &in, &oa);
        (void)mc_step(&b, &in, &ob);
        if ((float_bits(oa.duty) != float_bits(ob.duty)) ||
            (float_bits(oa.integrator) != float_bits(ob.integrator)) ||
            (oa.state != ob.state) || (oa.fault_flags != ob.fault_flags) ||
            (oa.status_flags != ob.status_flags)) {
            identical = 0;
        }
    }
    CHECK(identical == 1);
}

static const TestCase k_tests[] = {
    {"UT-ABI-01", "abi_info_matches_struct_sizes", "[\"R-01\"]", test_abi_info},
    {"UT-CFG-01", "default_config_valid_and_init_idle", "[\"R-02\"]", test_default_init_idle},
    {"UT-CFG-02", "invalid_configs_rejected", "[\"R-02\"]", test_invalid_config_rejected},
    {"UT-API-01", "null_and_uninitialized_rejected", "[\"R-02\"]", test_null_and_uninitialized},
    {"UT-EN-01", "disabled_stays_idle_zero_duty", "[\"R-02\"]", test_disabled_stays_idle},
    {"UT-EN-02", "explicit_enable_starts_running", "[\"R-02\"]", test_enable_starts_running},
    {"UT-EN-03", "disable_clears_duty_and_integrator", "[\"R-02\"]", test_disable_clears_integrator},
    {"UT-EN-04", "zero_command_idles_and_resets", "[\"R-02\",\"R-06\"]", test_zero_command_idles},
    {"UT-CMD-01", "negative_command_clamped_to_zero", "[\"R-06\"]", test_negative_command_clamped},
    {"UT-CMD-02", "excessive_command_clamped_to_max", "[\"R-06\"]", test_excessive_command_clamped},
    {"UT-CMD-03", "nonfinite_command_faults", "[\"R-06\",\"R-10\"]", test_nonfinite_command_faults},
    {"UT-CMD-04", "below_min_command_stops", "[\"R-06\"]", test_below_min_command_stops},
    {"UT-PI-01", "proportional_term_exact", "[\"R-03\"]", test_proportional_term},
    {"UT-PI-02", "integral_term_accumulates", "[\"R-03\"]", test_integral_accumulates},
    {"UT-SAT-01", "duty_finite_and_bounded_sweep", "[\"R-06\"]", test_duty_bounds_sweep},
    {"UT-SAT-02", "negative_output_saturates_low", "[\"R-06\",\"R-07\"]", test_negative_output_saturates_low},
    {"UT-AW-01", "antiwindup_integrator_bounded", "[\"R-07\"]", test_antiwindup_bounded},
    {"UT-AW-02", "antiwindup_recovers_after_target_change", "[\"R-07\"]", test_antiwindup_recovery},
    {"UT-AW-03", "conditional_integration_rule", "[\"R-07\"]", test_conditional_integration_rule},
    {"UT-CL-01", "soft_current_limit_foldback", "[\"R-08\"]", test_soft_current_limit_foldback},
    {"UT-CL-02", "soft_current_limit_boundary", "[\"R-08\"]", test_soft_current_limit_boundary},
    {"UT-CL-03", "soft_current_limit_release", "[\"R-08\"]", test_soft_current_limit_release},
    {"UT-OC-01", "hard_overcurrent_same_sample", "[\"R-09\"]", test_hard_overcurrent_same_sample},
    {"UT-OC-02", "below_trip_no_fault", "[\"R-09\"]", test_below_trip_no_fault},
    {"UT-SNS-01", "sensor_invalid_flag_faults", "[\"R-10\"]", test_sensor_invalid_flag},
    {"UT-SNS-02", "sensor_nonfinite_faults", "[\"R-10\"]", test_sensor_nonfinite},
    {"UT-SNS-03", "sensor_implausible_faults", "[\"R-10\"]", test_sensor_implausible},
    {"UT-SNS-04", "faults_detected_while_idle", "[\"R-10\"]", test_faults_detected_while_idle},
    {"UT-OS-01", "overspeed_trip_latched", "[\"R-11\"]", test_overspeed_trip},
    {"UT-OS-02", "overspeed_boundary_no_trip", "[\"R-11\"]", test_overspeed_boundary},
    {"UT-LAT-01", "fault_latched_against_valid_readings", "[\"R-12\"]", test_fault_latched_against_valid_readings},
    {"UT-LAT-02", "reset_rejected_while_enabled", "[\"R-12\"]", test_reset_rejected_while_enabled},
    {"UT-LAT-03", "reset_rejected_conditions", "[\"R-12\"]", test_reset_rejected_conditions},
    {"UT-LAT-04", "reset_accepted_then_separate_enable", "[\"R-12\"]", test_reset_accepted_then_separate_enable},
    {"UT-LAT-05", "reset_ignored_when_not_faulted", "[\"R-12\"]", test_reset_ignored_when_not_faulted},
    {"UT-LAT-06", "fault_bits_accumulate_and_clear", "[\"R-12\"]", test_fault_bits_accumulate_and_clear},
    {"UT-STALL-01", "stall_detection_timing", "[\"R-13\"]", test_stall_detection_timing},
    {"UT-STALL-02", "stall_counter_resets_and_disable", "[\"R-13\"]", test_stall_counter_resets},
    {"UT-DET-01", "deterministic_replay_bit_identical", "[\"R-14\"]", test_deterministic_replay},
};

int main(void)
{
    const size_t n = sizeof(k_tests) / sizeof(k_tests[0]);
    size_t k;
    int passed = 0;
    int failed = 0;
    int total_checks = 0;
    for (k = 0; k < n; ++k) {
        const TestCase *tc = &k_tests[k];
        int ok;
        g_checks = 0;
        g_failed_checks = 0;
        tc->fn();
        ok = (g_failed_checks == 0) && (g_checks > 0);
        if (ok) {
            passed++;
        } else {
            failed++;
            fprintf(stderr, "FAIL %s %s\n", tc->id, tc->name);
        }
        total_checks += g_checks;
        printf("{\"type\":\"test\",\"id\":\"%s\",\"name\":\"%s\",\"requirements\":%s,"
               "\"result\":\"%s\",\"checks\":%d,\"failed_checks\":%d}\n",
               tc->id, tc->name, tc->requirements, ok ? "PASS" : "FAIL", g_checks,
               g_failed_checks);
    }
    printf("{\"type\":\"summary\",\"tests\":%d,\"passed\":%d,\"failed\":%d,\"checks\":%d}\n",
           (int)n, passed, failed, total_checks);
    return (failed == 0) ? 0 : 1;
}
