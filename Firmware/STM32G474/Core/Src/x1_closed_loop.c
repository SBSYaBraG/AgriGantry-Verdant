#include "x1_closed_loop.h"
#include "x1_step_timer.h"
#include "x1_startup_trace.h"
#include "x1_index_capture.h"
#include "encoder_diag.h"
#include "tim.h"
#include <stdlib.h>
#include <string.h>

X1Run x1_run;

static uint32_t raw_position(void) { return __HAL_TIM_GET_COUNTER(&htim5); }
static int32_t position(void) { return (int32_t)(raw_position() - x1_run.origin); }

static unsigned fault_pins(void)
{
  unsigned mask = HAL_GPIO_ReadPin(FAULT_X1_GPIO_Port, FAULT_X1_Pin) == GPIO_PIN_RESET ? 1U : 0U;
  if (HAL_GPIO_ReadPin(FAULT_X2_GPIO_Port, FAULT_X2_Pin) == GPIO_PIN_RESET) mask |= 2U;
  return mask;
}

static X1Reason guard(bool (*stop_requested)(void))
{
  unsigned pins = fault_pins();
  if (pins) {
    x1_run.nfault_mask |= pins;
    x1_run.fault_chip = (pins & 1U) ? 1 : 2;
    return X1_NFAULT;
  }
  return stop_requested() ? X1_STOP : X1_RUNNING;
}

static X1Reason read_one(unsigned chip, unsigned reg)
{
  X1Reason reason = X1_DriveRead(chip, reg, &x1_run.live[chip]);
  if (reason != X1_RUNNING) x1_run.fault_chip = (int)chip + 1;
  return reason;
}

static X1Reason check_setting(unsigned slot)
{
  unsigned chip = slot == 4U ? 1U - x1_run.drive_chip : x1_run.drive_chip;
  X1Reason reason = X1_DriveVerifySetting(chip, slot, &x1_run.live[chip]);
  if (reason != X1_RUNNING) x1_run.fault_chip = (int)chip + 1;
  return reason;
}

static void capture_shutdown(void)
{
  /* The external gate is already off. Preserve the SPI evidence while awake,
   * including valid error headers, before sleep resets the driver's latches. */
  x1_run.nfault_mask |= fault_pins();
  X1Reason original = x1_run.reason;
  bool refine = original == X1_NFAULT || original == X1_DRIVER_FAULT ||
                original == X1_CONFIG || original == X1_SETTLED;
  for (unsigned chip = 0; chip < 2; ++chip) {
    for (unsigned reg = 0; reg < 4; ++reg) {
      X1Reason reason = X1_DriveRead(chip, reg, &x1_run.final[chip]);
      if (!refine || reason == X1_RUNNING ||
          (original != X1_SETTLED && x1_run.fault_chip && (unsigned)x1_run.fault_chip != chip + 1U))
        continue;
      if (x1_run.reason == X1_SETTLED || x1_run.reason == X1_CONFIG ||
          ((x1_run.reason == X1_NFAULT || x1_run.reason == X1_DRIVER_FAULT) &&
           reason != X1_SPI && reason != X1_DRIVER_FAULT)) {
        x1_run.reason = reason;
        x1_run.fault_chip = (int)chip + 1;
      }
    }
  }
  if (x1_run.reason == X1_SETTLED && x1_run.nfault_mask) {
    x1_run.reason = X1_NFAULT;
    x1_run.fault_chip = (x1_run.nfault_mask & 1U) ? 1 : 2;
  }
}

static X1Reason prepare(bool (*stop_requested)(void))
{
  if (!encoder_diag_initialized || encoder_diag_timer_start_status != HAL_OK) return X1_NO_FEEDBACK;
  if (!X1_StepTimerReady()) return X1_TIMER;
  if (stop_requested()) return X1_STOP;
  X1Reason reason = X1_DrivePrepare(x1_run.drive_chip, x1_run.live, &x1_run.fault_chip);
  if (reason != X1_RUNNING) return reason;
  /* Check thermal and diagnostic registers on both shared-awake drivers before ENA. */
  for (unsigned chip = 0; chip < 2; ++chip) {
    for (unsigned reg = 0; reg < 3; ++reg) {
      reason = read_one(chip, reg);
      if (reason != X1_RUNNING) return reason;
    }
    for (unsigned i = 0; i < X1_POLICY_REGS; ++i) {
      reason = X1_DriveCheckPolicy(chip, i, &x1_run.monitor[chip]);
      if (reason != X1_RUNNING) { x1_run.fault_chip = (int)chip + 1; return reason; }
    }
    reason = X1_DriveSampleSupply(chip, &x1_run.monitor[chip]);
    if (reason != X1_RUNNING) {
      x1_run.fault_chip = (int)chip + 1;
      return reason;
    }
  }
  if (!X1_StepTimerOpen()) return X1_TIMER;
  reason = X1_DriveEnable(x1_run.drive_chip, stop_requested, &x1_run.fault_chip);
  if (reason != X1_RUNNING) return reason;
  for (unsigned slot = 0; slot < 5U; ++slot) {
    reason = guard(stop_requested);
    if (reason != X1_RUNNING) return reason;
    reason = check_setting(slot);
    if (reason != X1_RUNNING) return reason;
  }
  uint32_t start = HAL_GetTick();
  do {
    reason = guard(stop_requested);
    if (reason != X1_RUNNING) return reason;
    __WFI();
  } while ((uint32_t)(HAL_GetTick() - start) < 100U);
  x1_run.origin = raw_position(); /* Only once, after initial rotor alignment. */
  x1_run.referenced = true;
  HAL_GPIO_WritePin(STATUS_RUN_GPIO_Port, STATUS_RUN_Pin, GPIO_PIN_SET);
  return X1_RUNNING;
}

typedef struct {
  uint32_t events, last_edge_ms;
  int32_t last_position;
  uint32_t mark_edges;
  EncoderIndexEdge previous_edge;
  bool seen, validated_spacing, left_mark;
} IndexWindow;

enum { INDEX_MIN_COUNTS = 3984, INDEX_MAX_COUNTS = 4016,
       INDEX_REPEAT_COUNTS = 2, INDEX_REPEAT_MS = 10,
       BENCH_MARK_COUNTS = 4, BENCH_MARK_MS = 50, BENCH_MARK_EDGES = 8 };

const char *X1_IndexEventName(X1IndexEvent event)
{
  static const char *const names[] = {"CLEAN", "SAME_MARK", "BURST", "REPEAT", "SPACING", "MISSING"};
  return (unsigned)event < sizeof(names) / sizeof(names[0]) ? names[event] : "UNKNOWN";
}

static bool within_mark(int64_t distance, int width)
{
  return distance >= -width && distance <= width;
}

static X1IndexEvent consume_index_edge(IndexWindow *w, EncoderIndexEdge edge, int direction)
{
  int32_t at = (int32_t)(edge.raw - x1_run.origin);
  int64_t spacing = ((int64_t)w->last_position - at) * direction;
  if (w->seen) {
    if (within_mark(spacing, x1_run.mark_bench ? BENCH_MARK_COUNTS : INDEX_REPEAT_COUNTS)) {
      uint32_t age = edge.tick_ms - w->last_edge_ms;
      if (x1_run.mark_bench) {
        if (w->left_mark || age > BENCH_MARK_MS || w->mark_edges >= BENCH_MARK_EDGES)
          return X1_Z_REPEAT;
        X1IndexEvidence *e = &x1_run.index_evidence;
        uint32_t offset = (uint32_t)llabs(spacing);
        if (w->mark_edges + 1U > e->max_mark_edges) e->max_mark_edges = w->mark_edges + 1U;
        if (age > e->max_mark_ms) e->max_mark_ms = age;
        if (offset > e->max_mark_offset) e->max_mark_offset = offset;
      } else if (!w->validated_spacing || w->mark_edges >= 2U || age > INDEX_REPEAT_MS) {
        return X1_Z_REPEAT;
      }
      /* Keep the first position and timestamp. Repeated IRQs never extend the
       * acceptance window, add a revolution, or postpone a missing-index trip. */
      ++w->mark_edges;
      return X1_Z_SAME_MARK;
    }
    if (spacing < INDEX_MIN_COUNTS || spacing > INDEX_MAX_COUNTS) return X1_Z_SPACING;
    if (!x1_run.index_intervals || spacing < x1_run.min_index_spacing) x1_run.min_index_spacing = (int32_t)spacing;
    if (!x1_run.index_intervals || spacing > x1_run.max_index_spacing) x1_run.max_index_spacing = (int32_t)spacing;
    ++x1_run.index_intervals;
    w->validated_spacing = true;
  } else if (spacing > INDEX_MAX_COUNTS) {
    return X1_Z_MISSING;
  } else if (x1_run.mark_bench && spacing < -BENCH_MARK_COUNTS) {
    return X1_Z_SPACING;
  }
  w->seen = true;
  w->left_mark = false;
  w->mark_edges = 1U;
  w->last_position = at;
  w->last_edge_ms = edge.tick_ms;
  return X1_Z_CLEAN;
}

static void record_index_event(X1IndexEvent event, const IndexWindow *w,
                               EncoderIndexEdge previous, EncoderIndexEdge latest,
                               uint32_t current_raw, uint32_t added)
{
  X1IndexEvidence *e = &x1_run.index_evidence;
  e->event = event;
  e->leg = x1_run.active_leg;
  e->batch = added;
  e->anchor = w->last_position;
  e->previous = (int32_t)(previous.raw - x1_run.origin);
  e->latest = (int32_t)(latest.raw - x1_run.origin);
  e->edge_gap_ms = latest.tick_ms - previous.tick_ms;
  e->position = (int32_t)(current_raw - x1_run.origin);
}

static X1Reason check_index(IndexWindow *w, const EncoderIndexSnapshot *s, int direction,
                            bool moving, X1LegResult *row)
{
  uint32_t added = s->events - w->events;
  w->events = s->events;
  EncoderIndexEdge latest = Encoder_IndexEdgeAt(s, s->events);
  EncoderIndexEdge previous = Encoder_IndexEdgeAt(s, s->events - 1U);
  if (!moving && !x1_run.mark_bench) return X1_RUNNING;
  bool strict_burst = !x1_run.mark_bench && (added > 2U || (added == 2U &&
      (!within_mark((int32_t)(latest.raw - previous.raw), INDEX_REPEAT_COUNTS) ||
       latest.tick_ms - previous.tick_ms > INDEX_REPEAT_MS)));
  if (added > ENCODER_INDEX_HISTORY || strict_burst) {
    record_index_event(X1_Z_BURST, w, previous, latest, s->current_raw, added);
    return X1_INDEX;
  }
  for (uint32_t left = added; left > 0U; --left) {
    EncoderIndexEdge edge = Encoder_IndexEdgeAt(s, s->events - left + 1U);
    X1IndexEvent event = consume_index_edge(w, edge, direction);
    if (event != X1_Z_CLEAN) {
      if (x1_run.mark_bench)
        record_index_event(event, w, w->previous_edge, edge, s->current_raw, added);
      else
        record_index_event(event, w, previous, latest, s->current_raw, added);
      if (event != X1_Z_SAME_MARK) return X1_INDEX;
      ++row->index_duplicates;
      ++x1_run.index_evidence.duplicates;
    }
    w->previous_edge = edge;
  }
  int32_t current = (int32_t)(s->current_raw - x1_run.origin);
  if (w->seen && !within_mark((int64_t)current - w->last_position, BENCH_MARK_COUNTS))
    w->left_mark = true;
  if (((int64_t)w->last_position - current) * direction > INDEX_MAX_COUNTS) {
    record_index_event(X1_Z_MISSING, w, previous, latest, s->current_raw, added);
    return X1_INDEX;
  }
  return X1_RUNNING;
}

typedef struct {
  unsigned setting, monitor_slot;
  uint32_t monitor_at;
} DriverSchedule;

static X1Reason service_monitor(DriverSchedule *schedule)
{
  /* For each policy register, read VM on both chips, then that register on both.
   * The sequence continues across leg boundaries so short legs service both sockets. */
  unsigned slot = schedule->monitor_slot, chip = slot & 1U;
  schedule->monitor_slot = (slot + 1U) % (4U * X1_POLICY_REGS);
  X1DriverMonitor *m = &x1_run.monitor[chip];
  X1Reason reason = (slot & 2U) ? X1_DriveCheckPolicy(chip, slot / 4U, m) : X1_DriveSampleSupply(chip, m);
  if (reason != X1_RUNNING) x1_run.fault_chip = (int)chip + 1;
  return reason;
}

static X1Reason run_leg(int from, int to, X1LegResult *row, DriverSchedule *schedule, bool (*stop_requested)(void))
{
  X1Leg control;
  EncoderIndexSnapshot sample = Encoder_Diagnostic_IndexSnapshot();
  int32_t initial = (int32_t)(sample.current_raw - x1_run.origin);
  X1_LegStart(&control, from, to, x1_run.job.max_pps, initial);
  uint32_t start = HAL_GetTick(), frame_at = start, first_index = sample.events;
  if (x1_run.active_leg == 1U) X1_TraceLegReference(x1_run.run, x1_run.origin, first_index);
  IndexWindow index = {.events = first_index, .last_position = initial,
                       .previous_edge = Encoder_IndexEdgeAt(&sample, first_index)};
  unsigned pending = 0, slot = 0;
  uint32_t diag_at = start;
  row->goal_counts = -to * 5 / 4;
  X1Reason reason;
  for (;;) {
    reason = guard(stop_requested);
    if (reason != X1_RUNNING) break;
    bool busy = X1_StepTimerBusy();
    if (pending && !busy) {
      row->pulses += pending;
      x1_run.completed_pulses += pending;
      pending = 0;
    }
    uint32_t now = HAL_GetTick(), frame_ms = now - frame_at;
    if (frame_ms > x1_run.max_frame_ms) x1_run.max_frame_ms = frame_ms;
    if (frame_ms > 15U) { reason = X1_TIMER; break; }
    if (frame_ms >= X1_FRAME_MS && !busy) {
      frame_at = now;
      sample = Encoder_Diagnostic_IndexSnapshot();
      int32_t actual = (int32_t)(sample.current_raw - x1_run.origin);
      /* Index spacing is meaningful only with a plausible quadrature count. */
      if (!X1_EncoderInRange(&control, actual)) { reason = X1_ENCODER_RANGE; break; }
      reason = check_index(&index, &sample, control.direction,
                           control.reference_mstep != control.goal_mstep, row);
      if (reason != X1_RUNNING) break;
      int burst;
      reason = X1_PositionFrame(&control, actual, &burst);
      if (reason != X1_RUNNING) break;
      if (burst) {
        if (!X1_StepTimerBurst(burst)) { reason = X1_TIMER; break; }
        pending = (unsigned)abs(burst);
      }
      if (now - diag_at >= 20U) {
        /* One transfer per service interval keeps blocking SPI away from pulse generation. */
        if (slot == 4U) {
          reason = check_setting(schedule->setting);
          schedule->setting = (schedule->setting + 1U) % 5U;
        } else reason = read_one(slot / 2U, (slot & 1U) ? 2U : 0U);
        if (reason != X1_RUNNING) break;
        slot = (slot + 1U) % 5U;
        diag_at = now;
      } else if (now - schedule->monitor_at >= 100U) {
        reason = service_monitor(schedule);
        if (reason != X1_RUNNING) break;
        schedule->monitor_at = now;
      }
    }
    X1_IndexCaptureWait();
  }
  if (pending && !X1_StepTimerBusy()) {
    row->pulses += pending;
    x1_run.completed_pulses += pending;
    pending = 0;
  }
  x1_run.partial_burst = pending; /* On abort, zero to this many additional rising edges. */
  sample = Encoder_Diagnostic_IndexSnapshot();
  if (reason == X1_SETTLED && x1_run.mark_bench) {
    X1Reason end_index = check_index(&index, &sample, control.direction, false, row);
    if (end_index != X1_RUNNING) reason = end_index;
  }
  row->measured = (int32_t)(sample.current_raw - x1_run.origin);
  /* A gross encoder fault may produce INT32_MIN. Saturate the diagnostic subtraction. */
  int64_t error = (int64_t)row->measured - row->goal_counts;
  row->error = error < INT32_MIN ? INT32_MIN : error > INT32_MAX ? INT32_MAX : (int32_t)error;
  row->index_events = sample.events - first_index;
  row->peak_error = control.peak_error_counts;
  row->adjustments = control.adjusted_frames;
  row->trim = control.trim_pulses;
  row->ms = HAL_GetTick() - start;
  return reason;
}

bool X1_ModeAllowsJob(X1Job job, X1MoveMode mode)
{
  if (mode == X1_U4_WAYPOINTS)
    return job.travel_steps == -2400 && job.max_pps == 1000U && job.cycles == 2U;
  if (mode == X1_STANDARD_MOVE) return X1_JobValid(job);
  if (mode == X1_U4_MARK_BENCH) {
    if (job.travel_steps == 64) return job.max_pps == 200U && job.cycles == 1U;
    if (job.travel_steps == X1_BENCH_LONG_STEPS) return job.max_pps == 3000U && job.cycles == 18U;
    return job.travel_steps == 10000 && job.max_pps == 200U && job.cycles == 18U;
  }
  if (mode == X1_U5_ENDURANCE)
    return job.travel_steps == 10000 && job.max_pps == 200U && job.cycles == 18U;
  return (mode == X1_U4_RETURN_CAPTURE || mode == X1_U5_RETURN_CAPTURE) &&
         job.travel_steps == -10000 && job.max_pps == 200U && job.cycles == 1U;
}

void X1_RunPositionJob(X1Job job, bool (*stop_requested)(void), X1MoveMode mode)
{
  unsigned run = x1_run.run + 1U;
  memset(&x1_run, 0, sizeof(x1_run));
  x1_run.run = run;
  x1_run.job = job;
  x1_run.waypoints = mode == X1_U4_WAYPOINTS;
  x1_run.mark_bench = mode == X1_U4_MARK_BENCH || x1_run.waypoints;
  for (unsigned chip = 0; chip < 2; ++chip) {
    x1_run.monitor[chip].policy_hal = UINT8_MAX;
    x1_run.monitor[chip].supply_hal = UINT8_MAX;
  }
  x1_run.drive_chip = (mode == X1_U5_RETURN_CAPTURE || mode == X1_U5_ENDURANCE) ? 1U : 0U;
  bool capture_index = mode == X1_U4_RETURN_CAPTURE || mode == X1_U5_RETURN_CAPTURE;
  uint32_t start = HAL_GetTick();
  if (job.travel_steps == 64 && job.max_pps == 200U && job.cycles == 1U)
    X1_TraceStart(run);
  bool ready = X1_ModeAllowsJob(job, mode) && stop_requested;
  if (ready && capture_index) ready = X1_IndexCapturePrepare(run);
  X1Reason reason = ready ? prepare(stop_requested) : X1_CONFIG;
  /* Absolute STEP coordinates share the one powered job origin across all four stops. */
  static const int waypoint_steps[] = {-800, -2400, -800, 0};
  unsigned leg_count = x1_run.waypoints ? sizeof(waypoint_steps) / sizeof(waypoint_steps[0]) : 2U * job.cycles;
  int from = 0;
  DriverSchedule schedule = {.monitor_at = HAL_GetTick()};
  for (unsigned n = 0; reason == X1_RUNNING && n < leg_count; ++n) {
    int to = x1_run.waypoints ? waypoint_steps[n] : ((n & 1U) ? 0 : job.travel_steps);
    x1_run.active_leg = n + 1U;
    if (capture_index && n == 0U) X1_IndexCaptureBegin(x1_run.origin);
    reason = run_leg(from, to, &x1_run.leg[n], &schedule, stop_requested);
    from = to;
    if (reason == X1_SETTLED) {
      ++x1_run.completed_legs;
      if (n + 1U < leg_count) reason = X1_RUNNING;
    }
  }
  HAL_GPIO_WritePin(ENA_X_MCU_GPIO_Port, ENA_X_MCU_Pin, GPIO_PIN_RESET);
  if (capture_index) X1_IndexCaptureFinish();
  X1_StepTimerPark();
  x1_run.reason = reason;
  /* Last frame's encoder reading was taken before dropping ENA. */
  if (x1_run.active_leg) x1_run.under_torque = x1_run.leg[x1_run.active_leg - 1U].measured;
  if (SLEEP_X_GPIO_Port->ODR & SLEEP_X_Pin) capture_shutdown();
  X1_DriveSleep();
  x1_run.elapsed_ms = HAL_GetTick() - start;
  if (x1_run.referenced) {
    HAL_Delay(100U);
    x1_run.after_release = position();
  }
  X1_TraceObserve(X1_TRACE_END);
}
