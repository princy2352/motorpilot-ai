/*
 * MotorPilot AI - portable C11 speed controller (single canonical header).
 *
 * This is SIMULATION-TARGETED firmware logic: a PI speed loop with bounded
 * duty, conditional-integration anti-windup, a soft current limit, latched
 * fault handling and an explicit reset policy. It contains no peripheral
 * access, dynamic memory, files, timers, globals or host dependencies, so the
 * same translation unit can be compiled for a host (as here) or an MCU.
 * It has NOT been run on a microcontroller or against a physical motor.
 *
 * Units: speed in RPM, current in amperes, time in seconds, duty as a
 * normalized fraction in [0, 1] (0 = off, 1 = 100 % PWM).
 */
#ifndef MOTOR_CONTROLLER_H
#define MOTOR_CONTROLLER_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Increment whenever any struct layout or function signature changes. */
#define MC_ABI_VERSION 1u

/* ---- Status codes returned by API functions --------------------------- */
typedef int32_t mc_status_t;
#define MC_OK            ((mc_status_t)0)
#define MC_ERR_NULL      ((mc_status_t)-1) /* a required pointer was NULL     */
#define MC_ERR_CONFIG    ((mc_status_t)-2) /* configuration failed validation */
#define MC_ERR_NOT_INIT  ((mc_status_t)-3) /* controller not initialized      */

/* ---- Controller states ------------------------------------------------- */
#define MC_STATE_IDLE    0u /* duty forced to 0, integrator cleared           */
#define MC_STATE_RUNNING 1u /* PI loop active                                 */
#define MC_STATE_FAULT   2u /* latched; duty forced to 0 until eligible reset */

/* ---- Latched fault bits (MotorController.fault_flags) ------------------ */
#define MC_FAULT_NONE            0u
#define MC_FAULT_SENSOR_INVALID  (1u << 0) /* sensor_valid flag was 0               */
#define MC_FAULT_SENSOR_RANGE    (1u << 1) /* NaN/Inf or physically implausible     */
#define MC_FAULT_OVERCURRENT     (1u << 2) /* measured current >= trip_current_a    */
#define MC_FAULT_OVERSPEED       (1u << 3) /* measured speed > overspeed_rpm        */
#define MC_FAULT_COMMAND_INVALID (1u << 4) /* target_rpm was NaN/Inf                */
#define MC_FAULT_STALL           (1u << 5) /* commanded but speed stayed below the
                                              stall threshold for stall_time_s     */

/* ---- Per-sample status bits (MotorOutput.status_flags, not latched) ---- */
#define MC_FLAG_CMD_CLAMPED      (1u << 0) /* negative or > max_rpm command clamped */
#define MC_FLAG_DUTY_SATURATED   (1u << 1) /* PI output clipped to [0, max_duty]    */
#define MC_FLAG_INTEGRATOR_HOLD  (1u << 2) /* integration inhibited this sample     */
#define MC_FLAG_CURRENT_LIMIT    (1u << 3) /* measured current above soft limit:
                                              ceiling folded back this sample      */
#define MC_FLAG_RESET_ACCEPTED   (1u << 4) /* fault reset accepted this sample      */
#define MC_FLAG_RESET_REJECTED   (1u << 5) /* fault reset requested but ineligible  */
#define MC_FLAG_CMD_BELOW_MIN    (1u << 6) /* 0 < command < min_rpm, treated as stop */

/* ---- Project-defined sensor plausibility window ------------------------ */
/* Readings outside these bounds are treated as sensor faults, not as real
 * operating points. The drive is unidirectional, so large negative values
 * are impossible; small negative values are tolerated as sensor offset. */
#define MC_SENSOR_RPM_MIN       (-100.0f)
#define MC_SENSOR_RPM_MAX       (20000.0f)
#define MC_SENSOR_CURRENT_MIN_A (-5.0f)
#define MC_SENSOR_CURRENT_MAX_A (200.0f)

/* Upper bound for stall_time_s / dt_s so the sample counter cannot overflow. */
#define MC_MAX_STALL_SAMPLES 1000000u

typedef struct {
    float kp;                  /* proportional gain [duty / RPM]                 */
    float ki;                  /* integral gain [duty / (RPM * s)]               */
    float min_rpm;             /* positive commands below this mean "stop"       */
    float max_rpm;             /* commands above this are clamped                */
    float max_duty;            /* duty ceiling, 0 < max_duty <= 1                */
    float current_limit_a;     /* soft current limit (foldback threshold) [A]    */
    float trip_current_a;      /* hard overcurrent trip threshold [A]            */
    float overspeed_rpm;       /* overspeed trip threshold [RPM]                 */
    float dt_s;                /* fixed controller sample period [s]             */
    float stall_speed_rpm;     /* stall if measured speed below this ...         */
    float stall_time_s;        /* ... for this long while commanded; 0 disables  */
    float reset_max_rpm;       /* reset only if |speed| <= this [RPM]            */
    float reset_max_current_a; /* reset only if |current| <= this [A]           */
    float current_limit_release_per_s; /* duty-ceiling recovery slew [1/s]       */
} MotorConfig;

typedef struct {
    MotorConfig cfg;      /* validated private copy, set by mc_init()          */
    float integrator;     /* integral term, bounded to [0, max_duty]           */
    float duty;           /* duty applied on the previous call                 */
    float duty_ceiling;   /* current-limit duty ceiling, in [0, max_duty]      */
    uint32_t fault_flags; /* latched MC_FAULT_* bits                           */
    uint32_t state;       /* MC_STATE_*                                        */
    uint32_t stall_count; /* consecutive stall-condition samples               */
    uint32_t stall_limit; /* samples required to declare a stall (0 = off)     */
    uint32_t initialized; /* set to a magic value by mc_init()                 */
} MotorController;

typedef struct {
    float target_rpm;         /* requested speed [RPM]                          */
    float measured_rpm;       /* speed feedback [RPM]                           */
    float measured_current_a; /* current feedback [A]                           */
    uint32_t enabled;         /* 1 = drive enable requested                     */
    uint32_t sensor_valid;    /* 1 = feedback channel reports valid data        */
    uint32_t reset_requested; /* 1 = request clearing of a latched fault        */
} MotorInput;

typedef struct {
    float duty;            /* commanded duty fraction in [0, max_duty]          */
    float target_rpm;      /* effective (conditioned) speed target [RPM]        */
    float integrator;      /* integrator after this step (for observability)    */
    float duty_ceiling;    /* current-limit duty ceiling after this step        */
    uint32_t state;        /* MC_STATE_* after this step                        */
    uint32_t fault_flags;  /* latched MC_FAULT_* bits after this step           */
    uint32_t status_flags; /* MC_FLAG_* bits describing this step               */
} MotorOutput;

typedef struct {
    uint32_t abi_version;
    uint32_t sizeof_config;
    uint32_t sizeof_controller;
    uint32_t sizeof_input;
    uint32_t sizeof_output;
} MotorAbiInfo;

/* Fill *cfg with the project's documented default (tuned) configuration. */
mc_status_t mc_default_config(MotorConfig *cfg);

/* Check every field is finite and consistent; MC_OK or MC_ERR_CONFIG. */
mc_status_t mc_validate_config(const MotorConfig *cfg);

/* Validate cfg, copy it into ctl and enter IDLE with zero duty/integrator.
 * On failure ctl is left uninitialized and mc_step() refuses to run. */
mc_status_t mc_init(MotorController *ctl, const MotorConfig *cfg);

/* Execute exactly one control period. Deterministic: the result depends only
 * on *ctl and *in. Fault conditions force duty = 0 in the same call. Returns
 * MC_OK whenever *out was written (including when a fault was latched). */
mc_status_t mc_step(MotorController *ctl, const MotorInput *in, MotorOutput *out);

/* Report struct sizes so host bridges can verify their mirrored layouts. */
mc_status_t mc_get_abi_info(MotorAbiInfo *info);

#ifdef __cplusplus
}
#endif

#endif /* MOTOR_CONTROLLER_H */
