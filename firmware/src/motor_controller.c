/*
 * MotorPilot AI - PI speed controller implementation.
 *
 * Execution order inside mc_step() (one fixed control period):
 *   1. Detect fault conditions from this sample's inputs (all states).
 *   2. Condition the speed command (clamp, minimum-speed deadband).
 *   3. If FAULT and a reset is requested, accept it only when eligible.
 *   4. Latch any new fault -> FAULT, duty 0 in this same call.
 *   5. IDLE when disabled or commanded to stop: duty 0, integrator cleared.
 *   6. RUNNING: stall supervision, current-limit duty ceiling (fast attack,
 *      slow release), PI with conditional integration against the ceiling,
 *      duty saturation.
 *
 * See docs/architecture.md for the state diagram and design rationale.
 */
#include "motor_controller.h"

#include <math.h>

#define MC_INIT_MAGIC 0x4D504331u /* "MPC1" */

static float mc_clampf(float x, float lo, float hi)
{
    if (x < lo) {
        return lo;
    }
    if (x > hi) {
        return hi;
    }
    return x;
}

static int mc_all_finite(const MotorConfig *cfg)
{
    const float values[] = {
        cfg->kp, cfg->ki, cfg->min_rpm, cfg->max_rpm, cfg->max_duty,
        cfg->current_limit_a, cfg->trip_current_a, cfg->overspeed_rpm,
        cfg->dt_s, cfg->stall_speed_rpm, cfg->stall_time_s,
        cfg->reset_max_rpm, cfg->reset_max_current_a, cfg->current_limit_release_per_s,
    };
    size_t k;
    for (k = 0u; k < sizeof(values) / sizeof(values[0]); ++k) {
        if (!isfinite(values[k])) {
            return 0;
        }
    }
    return 1;
}

mc_status_t mc_default_config(MotorConfig *cfg)
{
    if (cfg == NULL) {
        return MC_ERR_NULL;
    }
    /* Gains tuned on the synthetic nominal plant (docs/assumptions.md):
     * ki/kp ~= 1 / (mechanical time constant ~0.09 s), giving an
     * approximately first-order closed loop with ~0.26 s time constant. */
    cfg->kp = 0.00008f;
    cfg->ki = 0.0009f;
    cfg->min_rpm = 200.0f;
    cfg->max_rpm = 3000.0f;
    cfg->max_duty = 0.95f;
    cfg->current_limit_a = 6.0f;
    cfg->trip_current_a = 10.0f;
    cfg->overspeed_rpm = 3300.0f;
    cfg->dt_s = 0.001f;
    cfg->stall_speed_rpm = 50.0f;
    cfg->stall_time_s = 0.5f;
    cfg->reset_max_rpm = 10.0f;
    cfg->reset_max_current_a = 0.2f;
    /* 2.0 /s: at standstill the averaged stall current rises ~30 A per unit
     * duty, so the released ceiling adds ~0.06 A per 1 ms sample, slow
     * relative to the per-sample foldback (no limit cycling). */
    cfg->current_limit_release_per_s = 2.0f;
    return MC_OK;
}

mc_status_t mc_validate_config(const MotorConfig *cfg)
{
    if (cfg == NULL) {
        return MC_ERR_NULL;
    }
    if (!mc_all_finite(cfg)) {
        return MC_ERR_CONFIG;
    }
    if ((cfg->kp < 0.0f) || (cfg->ki < 0.0f) || ((cfg->kp + cfg->ki) <= 0.0f)) {
        return MC_ERR_CONFIG;
    }
    if ((cfg->min_rpm < 0.0f) || (cfg->max_rpm <= 0.0f) || (cfg->min_rpm >= cfg->max_rpm)) {
        return MC_ERR_CONFIG;
    }
    if ((cfg->max_duty <= 0.0f) || (cfg->max_duty > 1.0f)) {
        return MC_ERR_CONFIG;
    }
    if ((cfg->current_limit_a <= 0.0f) || (cfg->trip_current_a <= cfg->current_limit_a)) {
        return MC_ERR_CONFIG;
    }
    if (cfg->overspeed_rpm <= cfg->max_rpm) {
        return MC_ERR_CONFIG;
    }
    if ((cfg->dt_s <= 0.0f) || (cfg->dt_s > 0.1f)) {
        return MC_ERR_CONFIG;
    }
    if ((cfg->stall_speed_rpm < 0.0f) || (cfg->stall_time_s < 0.0f)) {
        return MC_ERR_CONFIG;
    }
    if ((cfg->stall_time_s > 0.0f) &&
        ((cfg->stall_speed_rpm >= cfg->min_rpm) ||
         ((cfg->stall_time_s / cfg->dt_s) > (float)MC_MAX_STALL_SAMPLES))) {
        return MC_ERR_CONFIG;
    }
    if ((cfg->reset_max_rpm < 0.0f) || (cfg->reset_max_current_a < 0.0f)) {
        return MC_ERR_CONFIG;
    }
    if ((cfg->current_limit_release_per_s <= 0.0f) || (cfg->current_limit_release_per_s > 1000.0f)) {
        return MC_ERR_CONFIG;
    }
    return MC_OK;
}

mc_status_t mc_init(MotorController *ctl, const MotorConfig *cfg)
{
    mc_status_t status;
    if ((ctl == NULL) || (cfg == NULL)) {
        return MC_ERR_NULL;
    }
    ctl->initialized = 0u;
    status = mc_validate_config(cfg);
    if (status != MC_OK) {
        return status;
    }
    ctl->cfg = *cfg;
    ctl->integrator = 0.0f;
    ctl->duty = 0.0f;
    ctl->duty_ceiling = cfg->max_duty;
    ctl->fault_flags = MC_FAULT_NONE;
    ctl->state = MC_STATE_IDLE;
    ctl->stall_count = 0u;
    ctl->stall_limit = 0u;
    if (cfg->stall_time_s > 0.0f) {
        /* Round to the nearest whole number of samples, at least one. */
        ctl->stall_limit = (uint32_t)((cfg->stall_time_s / cfg->dt_s) + 0.5f);
        if (ctl->stall_limit == 0u) {
            ctl->stall_limit = 1u;
        }
    }
    ctl->initialized = MC_INIT_MAGIC;
    return MC_OK;
}

/* Fault conditions visible in this sample, independent of controller state. */
static uint32_t mc_detect_faults(const MotorConfig *cfg, const MotorInput *in)
{
    uint32_t faults = MC_FAULT_NONE;
    const float rpm = in->measured_rpm;
    const float amps = in->measured_current_a;

    if (in->sensor_valid == 0u) {
        faults |= MC_FAULT_SENSOR_INVALID;
    }
    if (!isfinite(rpm) || !isfinite(amps) ||
        (rpm < MC_SENSOR_RPM_MIN) || (rpm > MC_SENSOR_RPM_MAX) ||
        (amps < MC_SENSOR_CURRENT_MIN_A) || (amps > MC_SENSOR_CURRENT_MAX_A)) {
        faults |= MC_FAULT_SENSOR_RANGE;
    }
    /* NaN compares false, so these only fire on finite readings. */
    if (amps >= cfg->trip_current_a) {
        faults |= MC_FAULT_OVERCURRENT;
    }
    if (rpm > cfg->overspeed_rpm) {
        faults |= MC_FAULT_OVERSPEED;
    }
    if (!isfinite(in->target_rpm)) {
        faults |= MC_FAULT_COMMAND_INVALID;
    }
    return faults;
}

/* Clamp the command to [0, max_rpm]; positive commands below min_rpm mean stop.
 * A non-finite command returns 0 here and is latched as a fault by the caller. */
static float mc_condition_command(const MotorConfig *cfg, float target, uint32_t *flags)
{
    if (!isfinite(target)) {
        return 0.0f;
    }
    if (target <= 0.0f) {
        if (target < 0.0f) {
            *flags |= MC_FLAG_CMD_CLAMPED;
        }
        return 0.0f;
    }
    if (target > cfg->max_rpm) {
        *flags |= MC_FLAG_CMD_CLAMPED;
        return cfg->max_rpm;
    }
    if (target < cfg->min_rpm) {
        *flags |= MC_FLAG_CMD_BELOW_MIN;
        return 0.0f;
    }
    return target;
}

static int mc_reset_eligible(const MotorConfig *cfg, const MotorInput *in, uint32_t new_faults)
{
    return (new_faults == MC_FAULT_NONE) &&
           (in->enabled == 0u) &&
           (in->sensor_valid != 0u) &&
           (fabsf(in->measured_rpm) <= cfg->reset_max_rpm) &&
           (fabsf(in->measured_current_a) <= cfg->reset_max_current_a);
}

static void mc_force_zero(MotorController *ctl)
{
    ctl->duty = 0.0f;
    ctl->integrator = 0.0f;
    ctl->duty_ceiling = ctl->cfg.max_duty;
    ctl->stall_count = 0u;
}

static void mc_write_output(const MotorController *ctl, float target, uint32_t flags, MotorOutput *out)
{
    out->duty = ctl->duty;
    out->target_rpm = target;
    out->integrator = ctl->integrator;
    out->duty_ceiling = ctl->duty_ceiling;
    out->state = ctl->state;
    out->fault_flags = ctl->fault_flags;
    out->status_flags = flags;
}

mc_status_t mc_step(MotorController *ctl, const MotorInput *in, MotorOutput *out)
{
    const MotorConfig *cfg;
    uint32_t flags = 0u;
    uint32_t new_faults;
    float target;
    float error;
    float p_term;
    float i_candidate;
    float i_new;
    float u;
    float duty;
    float upper;
    float prev_integrator;

    if ((ctl == NULL) || (in == NULL) || (out == NULL)) {
        return MC_ERR_NULL;
    }
    if (ctl->initialized != MC_INIT_MAGIC) {
        return MC_ERR_NOT_INIT;
    }
    cfg = &ctl->cfg;

    /* 1-2. Fault detection and command conditioning. */
    new_faults = mc_detect_faults(cfg, in);
    target = mc_condition_command(cfg, in->target_rpm, &flags);

    /* 3. Explicit reset of a latched fault. Valid readings alone never clear
     *    a fault; the drive returns to IDLE and needs a separate enable. */
    if ((ctl->state == MC_STATE_FAULT) && (in->reset_requested != 0u)) {
        if (mc_reset_eligible(cfg, in, new_faults)) {
            ctl->fault_flags = MC_FAULT_NONE;
            ctl->state = MC_STATE_IDLE;
            mc_force_zero(ctl);
            flags |= MC_FLAG_RESET_ACCEPTED;
            mc_write_output(ctl, target, flags, out);
            return MC_OK;
        }
        flags |= MC_FLAG_RESET_REJECTED;
    }

    /* 4. Latch new faults; zero duty in this same invocation. */
    if (new_faults != MC_FAULT_NONE) {
        ctl->fault_flags |= new_faults;
        ctl->state = MC_STATE_FAULT;
    }
    if (ctl->state == MC_STATE_FAULT) {
        mc_force_zero(ctl);
        mc_write_output(ctl, target, flags, out);
        return MC_OK;
    }

    /* 5. Disabled or stop command: IDLE, integrator reset (documented rule). */
    if ((in->enabled == 0u) || (target <= 0.0f)) {
        ctl->state = MC_STATE_IDLE;
        mc_force_zero(ctl);
        mc_write_output(ctl, target, flags, out);
        return MC_OK;
    }
    ctl->state = MC_STATE_RUNNING;

    /* 6a. Stall supervision: commanded (target >= min_rpm) yet measured speed
     *     below stall_speed_rpm for stall_limit consecutive samples. */
    if (ctl->stall_limit > 0u) {
        if (in->measured_rpm < cfg->stall_speed_rpm) {
            ctl->stall_count++;
        } else {
            ctl->stall_count = 0u;
        }
        if (ctl->stall_count >= ctl->stall_limit) {
            ctl->fault_flags |= MC_FAULT_STALL;
            ctl->state = MC_STATE_FAULT;
            mc_force_zero(ctl);
            mc_write_output(ctl, target, flags, out);
            return MC_OK;
        }
    }

    /* 6b. Soft current limit: a duty ceiling with fast attack and slow
     *     release. While measured current exceeds current_limit_a the ceiling
     *     drops to previous_duty * (current_limit_a / measured_current) (it
     *     can only fall). Otherwise it recovers toward max_duty at
     *     current_limit_release_per_s. The integrator is not dumped, so a
     *     brief over-limit reading does not discard the operating point. */
    if (in->measured_current_a > cfg->current_limit_a) {
        const float foldback = ctl->duty * (cfg->current_limit_a / in->measured_current_a);
        if (foldback < ctl->duty_ceiling) {
            ctl->duty_ceiling = foldback;
        }
        flags |= MC_FLAG_CURRENT_LIMIT;
    } else if (ctl->duty_ceiling < cfg->max_duty) {
        ctl->duty_ceiling = mc_clampf(ctl->duty_ceiling + (cfg->current_limit_release_per_s * cfg->dt_s),
                                      0.0f, cfg->max_duty);
    }
    upper = ctl->duty_ceiling;

    /* 6c. PI with conditional-integration (clamping) anti-windup. The
     *     integrator moves toward its candidate value but stops exactly where
     *     p_term + integrator reaches a duty limit (the ceiling when
     *     integrating upward, 0 when integrating downward). If the output is
     *     already beyond that limit because of the proportional term or a
     *     lowered ceiling, the integrator is held. It is never pushed further
     *     into saturation and stays bounded to [0, max_duty]. */
    error = target - in->measured_rpm;
    p_term = cfg->kp * error;
    prev_integrator = ctl->integrator;
    i_candidate = prev_integrator + (cfg->ki * error * cfg->dt_s);
    i_new = i_candidate;
    if (i_candidate > prev_integrator) {
        float limit = upper - p_term;
        /* Over the soft current limit: no upward integration at all. */
        if ((limit < prev_integrator) || ((flags & MC_FLAG_CURRENT_LIMIT) != 0u)) {
            limit = prev_integrator;
        }
        if (i_candidate > limit) {
            i_new = limit;
            flags |= MC_FLAG_INTEGRATOR_HOLD;
        }
    } else {
        float limit = -p_term;
        if (limit > prev_integrator) {
            limit = prev_integrator;
        }
        if (i_candidate < limit) {
            i_new = limit;
            flags |= MC_FLAG_INTEGRATOR_HOLD;
        }
    }
    ctl->integrator = mc_clampf(i_new, 0.0f, cfg->max_duty);

    u = p_term + ctl->integrator;
    duty = mc_clampf(u, 0.0f, upper);
    if ((u > upper) || (u < 0.0f)) {
        flags |= MC_FLAG_DUTY_SATURATED;
    }

    ctl->duty = duty;
    mc_write_output(ctl, target, flags, out);
    return MC_OK;
}

mc_status_t mc_get_abi_info(MotorAbiInfo *info)
{
    if (info == NULL) {
        return MC_ERR_NULL;
    }
    info->abi_version = MC_ABI_VERSION;
    info->sizeof_config = (uint32_t)sizeof(MotorConfig);
    info->sizeof_controller = (uint32_t)sizeof(MotorController);
    info->sizeof_input = (uint32_t)sizeof(MotorInput);
    info->sizeof_output = (uint32_t)sizeof(MotorOutput);
    return MC_OK;
}
