#ifndef X1_POSITION_H
#define X1_POSITION_H

#include <stdbool.h>
#include <stdint.h>

#define X1_FRAME_MS             10
#define X1_SETTLE_COUNTS         4
#define X1_MAX_PPS            3000
#define X1_MAX_TRAVEL        10000
#define X1_BENCH_LONG_STEPS  48000
#define X1_MAX_CYCLES           20

typedef struct {
  int travel_steps; /* Positive = DIR low = decreasing TIM5 counts. */
  unsigned max_pps, cycles;
} X1Job;

typedef enum {
  X1_RUNNING, X1_SETTLED, X1_NO_FEEDBACK, X1_REVERSED, X1_FOLLOW_ERROR,
  X1_TRIM_LIMIT, X1_ENCODER_RANGE, X1_TIMEOUT, X1_TIMER, X1_STOP,
  X1_LINK_LOSS, X1_CONFIG, X1_SPI, X1_NFAULT, X1_OVERCURRENT, X1_OT_WARNING,
  X1_OT_SHUTDOWN, X1_UNDERVOLTAGE, X1_PUMP_UNDERVOLTAGE, X1_OPEN_LOAD,
  X1_DRIVER_STALL, X1_DRIVER_PROTOCOL, X1_DRIVER_FAULT, X1_INDEX
} X1Reason;

/* The reference and fractional pulse accumulator use thousandths of a STEP.
 * The measured position is the signed TIM5 delta from one origin for the job. */
typedef struct {
  int32_t reference_mstep, goal_mstep, carry_mstep;
  int velocity_pps, max_pps, accel_pps2;
  int direction, window_steps;
  int32_t window_encoder, encoder_limit;
  unsigned elapsed_ms, time_limit_ms, settle_ms, endpoint_ms, bad_frames;
  unsigned pulses, pulse_limit, trim_pulses, adjusted_frames, peak_error_counts;
} X1Leg;

static inline bool X1_EncoderInRange(const X1Leg *leg, int32_t counts)
{
  return counts >= -leg->encoder_limit && counts <= leg->encoder_limit;
}

bool X1_JobValid(X1Job job);
void X1_LegStart(X1Leg *leg, int from_steps, int to_steps, unsigned max_pps, int32_t encoder);
/* Each call consumes the preceding completed frame and plans one finite burst. */
X1Reason X1_PositionFrame(X1Leg *leg, int32_t encoder, int *burst);
const char *X1_ReasonName(X1Reason reason);

#endif
