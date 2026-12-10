#include "x1_position.h"
#include <stdlib.h>

static int clamp(int v, int low, int high)
{
  if (v < low) return low;
  return v > high ? high : v;
}

bool X1_JobValid(X1Job job)
{
  if (job.travel_steps < -X1_MAX_TRAVEL || job.travel_steps > X1_MAX_TRAVEL ||
      job.max_pps < 100U || job.max_pps > X1_MAX_PPS ||
      job.cycles == 0U || job.cycles > X1_MAX_CYCLES) return false;
  return abs(job.travel_steps) >= 64;
}

void X1_LegStart(X1Leg *leg, int from_steps, int to_steps, unsigned max_pps, int32_t encoder)
{
  unsigned distance = (unsigned)abs(to_steps - from_steps);
  *leg = (X1Leg){
    .reference_mstep = from_steps * 1000, .goal_mstep = to_steps * 1000,
    .max_pps = (int)max_pps, .accel_pps2 = clamp((int)max_pps * 2, 400, 3000),
    .direction = to_steps > from_steps ? 1 : -1, .window_encoder = encoder,
    .encoder_limit = distance == X1_BENCH_LONG_STEPS ? X1_BENCH_LONG_STEPS * 5 / 4 + 200 : 20000,
    .pulse_limit = distance + 64U + distance / 20U,
    .time_limit_ms = 5000U + 2U * distance * 1000U / max_pps
  };
}

static int advance_reference(X1Leg *leg, int remaining)
{
  int dv = leg->accel_pps2 * X1_FRAME_MS / 1000;
  int v = leg->velocity_pps;
  int64_t braking = (int64_t)v * v * 1000;
  int change = braking >= (int64_t)2 * leg->accel_pps2 * abs(remaining) ? -dv : dv;
  leg->velocity_pps = clamp(v + change, dv, leg->max_pps);
  int increment = clamp(leg->velocity_pps * X1_FRAME_MS, 0, abs(remaining)) * leg->direction;
  leg->reference_mstep += increment;
  return increment;
}

X1Reason X1_PositionFrame(X1Leg *leg, int32_t encoder, int *burst)
{
  *burst = 0;
  /* This bound also protects conversions against broken wiring or a counter jump. */
  if (!X1_EncoderInRange(leg, encoder)) return X1_ENCODER_RANGE;
  const int measured_mstep = -encoder * 800; /* 4000 counts = 3200 STEP. */
  int error = leg->reference_mstep - measured_mstep;
  unsigned error_counts = ((unsigned)abs(error) + 400U) / 800U;
  if (error_counts > leg->peak_error_counts) leg->peak_error_counts = error_counts;
  leg->elapsed_ms += X1_FRAME_MS;
  if (leg->elapsed_ms > leg->time_limit_ms) return X1_TIMEOUT;

  if (leg->window_steps >= 32) {
    int64_t forward_counts = ((int64_t)leg->window_encoder - encoder) * leg->direction;
    if (forward_counts < -4) return X1_REVERSED;
    if (forward_counts < 3) return X1_NO_FEEDBACK;
    leg->window_encoder = encoder;
    leg->window_steps = 0;
  }
  leg->bad_frames = error_counts > 80U ? leg->bad_frames + 1U : 0U;
  if (error_counts > 200U || leg->bad_frames >= 10U) return X1_FOLLOW_ERROR;

  const int remaining = leg->goal_mstep - leg->reference_mstep;
  int increment;
  if (remaining != 0) {
    int feedforward = advance_reference(leg, remaining);
    int limit = clamp(leg->max_pps / 4, 25, 240);
    /* A shaft lag adds pulses and a lead subtracts them on the same trajectory. */
    int correction_pps = abs(error) <= 1600 ? 0 : clamp(error * 12 / 1000, -limit, limit);
    if (correction_pps != 0) ++leg->adjusted_frames;
    increment = feedforward + correction_pps * X1_FRAME_MS;
    /* Only the bounded endpoint trim can reverse within one leg. */
    if (increment * leg->direction < 0) increment = 0;
  } else {
    leg->endpoint_ms += X1_FRAME_MS;
    if (leg->endpoint_ms > 2000U) return X1_TRIM_LIMIT;
    if ((unsigned)abs(error) <= X1_SETTLE_COUNTS * 800U) {
      leg->carry_mstep = 0;
      leg->settle_ms += X1_FRAME_MS;
      return leg->settle_ms >= 100U ? X1_SETTLED : X1_RUNNING;
    }
    leg->settle_ms = 0;
    int trim_pps = clamp(abs(error) * 12 / 1000, 20, 80);
    increment = (error > 0 ? trim_pps : -trim_pps) * X1_FRAME_MS;
  }

  int frame_limit = leg->max_pps * X1_FRAME_MS;
  leg->carry_mstep += clamp(increment, -frame_limit, frame_limit);
  int pulses = leg->carry_mstep / 1000;
  leg->carry_mstep -= pulses * 1000;
  unsigned count = (unsigned)abs(pulses);
  if (leg->pulses + count > leg->pulse_limit) return X1_TRIM_LIMIT;
  if (remaining == 0) {
    if (leg->trim_pulses + count > 40U) return X1_TRIM_LIMIT;
    leg->trim_pulses += count;
  } else {
    leg->window_steps += (int)count;
  }
  leg->pulses += count;
  *burst = pulses;
  return X1_RUNNING;
}

const char *X1_ReasonName(X1Reason reason)
{
  static const char *const names[] = {
    "RUNNING", "DONE", "ENCODER_MISSING", "ENCODER_REVERSED", "FOLLOWING_ERROR",
    "CORRECTION_LIMIT", "ENCODER_RANGE", "TIMEOUT", "TIMER", "STOPPED",
    "LINK_LOST", "CONFIG", "SPI", "NFAULT", "OVERCURRENT", "THERMAL_WARNING",
    "THERMAL_SHUTDOWN", "UNDERVOLTAGE", "PUMP_UNDERVOLTAGE", "OPEN_LOAD",
    "DRIVER_STALL", "DRIVER_SPI_PROTOCOL", "DRIVER_FAULT", "INDEX"
  };
  return (unsigned)reason < sizeof(names) / sizeof(names[0]) ? names[reason] : "UNKNOWN";
}
