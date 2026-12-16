/* Explicitly armed bench profiles and supervised closed-loop X1 jobs. */
#include "pi_uart_diag.h"
#include "encoder_diag.h"
#include "motor_test.h"
#include "x1_closed_loop.h"
#include "x1_step_timer.h"
#include "x1_startup_trace.h"
#include "x1_index_capture.h"
#include "multi_driver_diag.h"
#include "tim.h"
#include "usart.h"

#include <errno.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define ARM_WINDOW_MS 30000U
#define PAIRED_HEARTBEAT_MS 1200U
static enum { X1_IDLE, X1_ARMED, X1_USED } x1_state;
static uint32_t armed_at_ms;
static MotorMoveResult last_move;
typedef enum { TARGET_X1, TARGET_X, TARGET_X10, TARGET_X10_FAST, TARGET_UNKNOWN } MotionTarget;
static MotionTarget armed_target;
static const char *const axis_names[] = {"X1", "X", "X10", "X10F"};
static bool paired_link_lost;
static uint32_t paired_heartbeat_ms;
static uint32_t heartbeat_count, longest_gap_ms, motion_rx_errors, motion_tx_errors;
static unsigned reported_turns;
static bool closed_armed, closed_latched, closed_active;
static X1MoveMode closed_mode;
static X1Job closed_job;
static uint32_t closed_beats, closed_gap, closed_rx, closed_tx;
static uint32_t closed_live_at;

/* Optional SWD counters. The Pi terminal carries the actual replies. */
static volatile struct {
  uint32_t rx_bytes;
  uint32_t pings_received;
  uint32_t pongs_sent;
  uint32_t rx_errors;
  uint32_t tx_errors;
} pi_uart_stats;

static MotionTarget FindTarget(const char *axis)
{
  for (unsigned i = 0; i < TARGET_UNKNOWN; ++i)
    if (strcmp(axis, axis_names[i]) == 0) return (MotionTarget)i;
  return TARGET_UNKNOWN;
}

static bool TenTurnTarget(MotionTarget target)
{
  return target == TARGET_X10 || target == TARGET_X10_FAST;
}

void PiUart_Init(void)
{
  X1_StepTimerPark();
  Encoder_Diagnostic_StartCounter();
}

static bool Reply(const char *format, ...) __attribute__((format(printf, 1, 2)));

static bool Reply(const char *format, ...)
{
  char line[224];  /* CLINDEX includes the two raw edges and their timing. */
  va_list args;
  va_start(args, format);
  int length = vsnprintf(line, sizeof(line), format, args);
  va_end(args);

  if (length < 0 || (size_t)length >= sizeof(line) ||
      HAL_UART_Transmit(&huart1, (const uint8_t *)line, (uint16_t)length, 50U) != HAL_OK)
  {
    ++pi_uart_stats.tx_errors;
    return false;
  }
  return true;
}

static unsigned OutputCommand(const GPIO_TypeDef *port, uint16_t pin)
{
  return (port->ODR & pin) != 0U;
}

static bool MotorOutputsParked(void)
{
  return !(OutputCommand(ENA_X_MCU_GPIO_Port, ENA_X_MCU_Pin) ||
           OutputCommand(ENA_Y_MCU_GPIO_Port, ENA_Y_MCU_Pin) ||
           OutputCommand(ENA_Z_MCU_GPIO_Port, ENA_Z_MCU_Pin) ||
           OutputCommand(SLEEP_X_GPIO_Port, SLEEP_X_Pin) ||
           OutputCommand(SLEEP_Y_GPIO_Port, SLEEP_Y_Pin) ||
           OutputCommand(SLEEP_Z_GPIO_Port, SLEEP_Z_Pin));
}

static void SendIdleEncoder(void)
{
  if (!MotorOutputsParked() || !encoder_diag_initialized || encoder_diag_timer_start_status != HAL_OK) {
    (void)Reply("ENC unavailable\r\n");
    return;
  }
  EncoderIndexSnapshot s = Encoder_Diagnostic_IndexSnapshot();
  (void)Reply("ENC X1 tick=%lu ab=%ld z=%lu level=%u\r\n", (unsigned long)HAL_GetTick(),
              (long)(int32_t)s.current_raw, (unsigned long)s.events,
              (unsigned)HAL_GPIO_ReadPin(MX1_ENC_Z_GPIO_Port, MX1_ENC_Z_Pin));
}

static void SendStatus(void)
{
  char encoder_count[sizeof("-2147483648")] = "NA";
  if (encoder_diag_initialized)
  {
    int32_t count = (int32_t)__HAL_TIM_GET_COUNTER(&htim5);
    (void)snprintf(encoder_count, sizeof(encoder_count), "%ld", (long)count);
  }

  (void)Reply("STATUS uptime_ms=%lu ENA_X=%u ENA_Y=%u ENA_Z=%u ENC_X1=%s\r\n",
              (unsigned long)HAL_GetTick(),
              OutputCommand(ENA_X_MCU_GPIO_Port, ENA_X_MCU_Pin),
              OutputCommand(ENA_Y_MCU_GPIO_Port, ENA_Y_MCU_Pin),
              OutputCommand(ENA_Z_MCU_GPIO_Port, ENA_Z_MCU_Pin), encoder_count);
}

static bool SendDriverResult(unsigned index)
{
  static const char *const names[MULTI_DRIVER_DIAG_DRIVER_COUNT] =
      {"U4/X1", "U5/X2", "U6/Y", "U7/Z"};
  const char *name = names[index];
  const volatile MultiDriverDiagDriverResult *result = &multi_driver_diag_driver[index];

  if (multi_driver_diag_summary.spi_init_status != HAL_OK)
  {
    return Reply("SCAN %s SPI=NOT_RUN FAULT=NA nFAULT=NA\r\n", name);
  }
  unsigned early = result->early_nfault_level;
  unsigned settled = result->settled_nfault_level;
  unsigned final = result->final_nfault_level;
  if (!result->communication_valid)
  {
    return Reply("SCAN %s SPI=FAIL FAULT=NA nFAULT=%u/%u/%u\r\n",
                 name, early, settled, final);
  }
  return Reply("SCAN %s SPI=OK FAULT=0x%02X/0x%02X nFAULT=%u/%u/%u "
               "STATUS_BITS=0x%02X CTRL1=0x%02X CTRL2=0x%02X\r\n",
               name, (unsigned)result->fault_first_value, (unsigned)result->fault_recheck_value,
               early, settled, final, (unsigned)result->status_fault_bits_or,
               (unsigned)result->ctrl1_value, (unsigned)result->ctrl2_value);
}

static bool ReceiveFailed(HAL_StatusTypeDef status)
{
  uint32_t errors = huart1.Instance->ISR & (UART_FLAG_PE | UART_FLAG_FE | UART_FLAG_NE | UART_FLAG_ORE);
  if (errors == 0U && HAL_UART_GetError(&huart1) == HAL_UART_ERROR_NONE &&
      (status == HAL_OK || status == HAL_TIMEOUT))
    return false;

  __HAL_UART_CLEAR_FLAG(&huart1, UART_CLEAR_PEF | UART_CLEAR_FEF | UART_CLEAR_NEF | UART_CLEAR_OREF);
  ++pi_uart_stats.rx_errors;
  return true;
}

/* During a move, a new input byte or UART error is a stop request. A trailing
 * CR/LF from the accepted command is harmless. Never dispatch a queued move. */
static bool StopRequested(void)
{
  if ((huart1.Instance->ISR & UART_FLAG_RXNE) == 0U)
    return ReceiveFailed(HAL_TIMEOUT);
  uint8_t byte;
  HAL_StatusTypeDef status = HAL_UART_Receive(&huart1, &byte, 1U, 0U);
  if (ReceiveFailed(status) || status != HAL_OK)
    return true;
  ++pi_uart_stats.rx_bytes;
  return byte != '\r' && byte != '\n';
}

static bool PairedStopRequested(void)
{
  uint32_t now = HAL_GetTick();
  uint32_t gap = now - paired_heartbeat_ms;
  if (gap > longest_gap_ms) longest_gap_ms = gap;
  if (gap >= PAIRED_HEARTBEAT_MS || ReceiveFailed(HAL_TIMEOUT))
  {
    paired_link_lost = true;
    return true;
  }
  if ((huart1.Instance->ISR & UART_FLAG_RXNE) != 0U)
  {
    uint8_t byte;
    HAL_StatusTypeDef status = HAL_UART_Receive(&huart1, &byte, 1U, 0U);
    if (ReceiveFailed(status) || status != HAL_OK)
    {
      paired_link_lost = true;
      return true;
    }
    ++pi_uart_stats.rx_bytes;
    if (byte == '~')
    {
      paired_heartbeat_ms = now;
      ++heartbeat_count;
    }
    else if (byte != '\r' && byte != '\n') return true;
  }
  if (closed_active && x1_run.active_leg > reported_turns)
  {
    reported_turns = x1_run.active_leg;
    if (!Reply("CLPROG leg=%u\r\n", reported_turns)) { paired_link_lost = true; return true; }
  }
  if (closed_active && x1_run.referenced && now - closed_live_at >= 1000U)
  {
    closed_live_at = now;
    int32_t enc = (int32_t)(__HAL_TIM_GET_COUNTER(&htim5) - x1_run.origin);
    if (!Reply("CLLIVE leg=%u enc=%ld\r\n", x1_run.active_leg, (long)enc)) {
      paired_link_lost = true;
      return true;
    }
  }
  if (!closed_active && TenTurnTarget(armed_target) && motor_turns_recorded > reported_turns)
  {
    reported_turns = motor_turns_recorded;
    if (!Reply("REV %u\r\n", reported_turns))
    {
      paired_link_lost = true;
      return true;
    }
  }
  return false;
}

static void SendMoveResult(void)
{
  static const char *const names[] = {
    [MOTOR_MOVE_DONE] = "DONE", [MOTOR_MOVE_STOPPED] = "STOPPED",
    [MOTOR_MOVE_ENCODER_UNAVAILABLE] = "ENCODER_UNAVAILABLE",
    [MOTOR_MOVE_PREPARATION_FAILED] = "PREP_FAILED", [MOTOR_MOVE_ENABLE_FAILED] = "ENABLE_FAILED",
    [MOTOR_MOVE_X1_NFAULT] = "X1_NFAULT", [MOTOR_MOVE_X2_NFAULT] = "X2_NFAULT",
    [MOTOR_MOVE_SPI_ERROR] = "SPI_ERROR", [MOTOR_MOVE_DRIVER_FAULT] = "DRIVER_FAULT",
    [MOTOR_MOVE_THERMAL] = "THERMAL", [MOTOR_MOVE_LINK_LOST] = "LINK_LOST",
    [MOTOR_MOVE_ENCODER_TRACKING] = "ENCODER_TRACKING", [MOTOR_MOVE_STEP_TIMER] = "STEP_TIMER"
  };
  if (x1_state != X1_USED)
  {
    (void)Reply("RESULT X1 run=NONE\r\n");
    return;
  }

  const char *axis = axis_names[armed_target];
  if (motor_test_encoder_window_started)
  {
    const char *range = "NA";
    if (last_move == MOTOR_MOVE_DONE)
      range = motor_test_encoder_count_within_tolerance ? "OK" : "OUT";
    if (!Reply("RESULT %s run=%s steps=%u enc_delta=%ld z_delta=%lu ab_range=%s ms=%lu\r\n",
               axis, names[last_move], (unsigned)motor_test_one_rev_pulses_issued,
               (long)motor_test_encoder_delta_total, (unsigned long)motor_test_encoder_index_delta,
               range, (unsigned long)(motor_test_one_rev_end_tick_ms - motor_test_one_rev_start_tick_ms)))
      return;
  }
  else if (!Reply("RESULT %s run=%s steps=0 enc_delta=NA z_delta=NA\r\n", axis, names[last_move]))
    return;

  if (armed_target != TARGET_X1)
  {
    for (unsigned chip = 0; chip < 2U; ++chip)
    {
      const MotorXDriverReport *d = &motor_pair_driver[chip];
      if (!Reply("DRV X%u cfg=%u ctrl1=0x%02X n=%u fault=0x%04X diag2=0x%04X reg=0x%02X hal=%u raw=0x%04X\r\n",
                 chip + 1U, (unsigned)d->configured, (unsigned)d->ctrl1, (unsigned)d->samples,
                 (unsigned)d->fault_frame, (unsigned)d->diag2_frame, (unsigned)d->last_reg,
                 (unsigned)d->last_hal, (unsigned)d->last_frame)) return;
    }
    return;
  }
  if (motor_test_one_rev_diagnostic_sample_count == 0U)
    (void)Reply("DRV X1 samples=0 prep_mask=0x%02lX\r\n", (unsigned long)motor_test_failure_mask);
  else
    (void)Reply("DRV X1 samples=%u FAULT_raw=0x%04X DIAG2_raw=0x%04X HAL=%u/%u OTW=%u OTS=%u\r\n",
                (unsigned)motor_test_one_rev_diagnostic_sample_count,
                (unsigned)motor_test_one_rev_fault_raw_frame, (unsigned)motor_test_one_rev_diag2_raw_frame,
                (unsigned)motor_test_one_rev_fault_read_status, (unsigned)motor_test_one_rev_diag2_read_status,
                (unsigned)motor_test_one_rev_otw_seen, (unsigned)motor_test_one_rev_ots_seen);
}

static void SendTenReport(MotionTarget requested)
{
  if (x1_state != X1_USED || armed_target != requested)
  {
    (void)Reply("TEN NONE\r\n");
    return;
  }
  SendMoveResult();
  for (unsigned i = 0; i < motor_turns_recorded; ++i)
  {
    const MotorTurnReport *r = &motor_turn_report[i];
    if (!Reply("TURN %u ab=%ld z=%lu min100=%ld max100=%ld ms=%lu\r\n",
               i + 1U, (long)r->encoder_delta, (unsigned long)r->index_delta,
               (long)r->min_delta_100_steps, (long)r->max_delta_100_steps,
               (unsigned long)r->elapsed_ms)) return;
  }
  for (unsigned i = 0; i < encoder_index_trace_events && i < ENCODER_INDEX_TRACE_CAPACITY; ++i)
  {
    int32_t position = (int32_t)(encoder_index_trace_raw[i] - motor_test_encoder_raw_start);
    if (!Reply("INDEX %u ab=%ld\r\n", i + 1U, (long)position)) return;
  }
  if (Reply("LINK beats=%lu max_gap_ms=%lu rx_errors=%lu tx_errors=%lu\r\n",
            (unsigned long)heartbeat_count, (unsigned long)longest_gap_ms,
            (unsigned long)motion_rx_errors, (unsigned long)motion_tx_errors))
    (void)Reply("END10\r\n");
}

static void StartMove(MotionTarget target)
{
  const char *axis = axis_names[target];
  if (x1_state == X1_USED)
  {
    (void)Reply("REFUSED %s already_used (send RESULT)\r\n", axis);
    return;
  }
  if (x1_state != X1_ARMED || armed_target != target || (uint32_t)(HAL_GetTick() - armed_at_ms) >= ARM_WINDOW_MS)
  {
    x1_state = X1_IDLE;
    (void)Reply("REFUSED %s send ARM %s first\r\n", axis, axis);
    return;
  }
  x1_state = X1_IDLE; /* Consume the arm even if the acknowledgement cannot be sent. */
  if (!Reply("MOVE %s START\r\n", axis))
    return;
  x1_state = X1_USED;
  if (target != TARGET_X1)
  {
    paired_link_lost = false;
    reported_turns = 0;
    heartbeat_count = longest_gap_ms = 0U;
    uint32_t rx_before = pi_uart_stats.rx_errors, tx_before = pi_uart_stats.tx_errors;
    paired_heartbeat_ms = HAL_GetTick();
    if (target == TARGET_X10_FAST)
      last_move = Motor_Test_RunFastTenRevolutions(PairedStopRequested);
    else if (target == TARGET_X10)
      last_move = Motor_Test_RunTenRevolutions(PairedStopRequested);
    else
      last_move = Motor_Test_RunPairedRevolution(PairedStopRequested);
    motion_rx_errors = pi_uart_stats.rx_errors - rx_before;
    motion_tx_errors = pi_uart_stats.tx_errors - tx_before;
    if (last_move == MOTOR_MOVE_STOPPED && paired_link_lost) last_move = MOTOR_MOVE_LINK_LOST;
  }
  else
    last_move = Motor_Test_RunSupervisedRevolution(StopRequested);
  if (TenTurnTarget(target)) SendTenReport(target);
  else SendMoveResult();
}

static void SendClosedReport(void)
{
  if (x1_run.run == 0U) { (void)Reply("CL NONE\r\n"); return; }
  if (!Reply("CLRESULT id=%u reason=%s legs=%u pulses=%u pending=%u chip=%d ref=%u ms=%lu drive=U%u encoder=X1%s%s\r\n",
             x1_run.run, X1_ReasonName(x1_run.reason), x1_run.completed_legs,
             x1_run.completed_pulses, x1_run.partial_burst, x1_run.fault_chip,
             (unsigned)x1_run.referenced, (unsigned long)x1_run.elapsed_ms, 4U + x1_run.drive_chip,
             x1_run.mark_bench ? " policy=MARK1" : "", x1_run.waypoints ? " route=WP1" : "")) return;
  for (unsigned i = 0; i < x1_run.active_leg; ++i) {
    const X1LegResult *r = &x1_run.leg[i];
    if (!Reply("CLLEG %u goal=%ld enc=%ld err=%ld peak=%lu pulses=%lu trim=%lu adj=%lu z=%lu ms=%lu zd=%lu\r\n",
               i+1U, (long)r->goal_counts, (long)r->measured, (long)r->error, (unsigned long)r->peak_error,
               (unsigned long)r->pulses, (unsigned long)r->trim, (unsigned long)r->adjustments,
               (unsigned long)r->index_events, (unsigned long)r->ms, (unsigned long)r->index_duplicates)) return;
  }
  const X1IndexEvidence *z = &x1_run.index_evidence;
  if (x1_run.mark_bench &&
      !Reply("CLMARK max_edges=%lu max_ms=%lu max_offset=%lu\r\n", (unsigned long)z->max_mark_edges,
             (unsigned long)z->max_mark_ms, (unsigned long)z->max_mark_offset)) return;
  for (unsigned chip = 0; chip < 2U; ++chip) {
    const X1DriverSample *d = &x1_run.final[chip];
    const X1DriverSample *l = &x1_run.live[chip];
    const X1DriverMonitor *m = &x1_run.monitor[chip];
    if (!Reply("CLDRV X%u live=%04X/%04X n=%lu mask=%X final=%04X/%04X/%04X/%04X valid=%X hal=%u/%u/%u/%u "
               "policy=%04X/%04X/%04X/%04X/%04X checks=%u pmon=%lu vm=%04X vmrange=%u/%u vmn=%lu monhal=%u/%u\r\n",
               chip+1U, (unsigned)l->raw[0], (unsigned)l->raw[2], (unsigned long)l->reads, (unsigned)l->valid,
               (unsigned)d->raw[0], (unsigned)d->raw[1], (unsigned)d->raw[2], (unsigned)d->raw[3],
               (unsigned)d->valid, (unsigned)d->hal[0], (unsigned)d->hal[1],
               (unsigned)d->hal[2], (unsigned)d->hal[3], (unsigned)m->policy[0], (unsigned)m->policy[1],
               (unsigned)m->policy[2], (unsigned)m->policy[3], (unsigned)m->policy[4], (unsigned)m->policy_checked,
               (unsigned long)m->policy_rereads, (unsigned)m->supply_raw, (unsigned)m->min_code, (unsigned)m->max_code,
               (unsigned long)m->supply_samples, (unsigned)m->policy_hal, (unsigned)m->supply_hal)) return;
  }
  unsigned active = x1_run.drive_chip, inactive = 1U - active;
  const X1DriverSample *drive = &x1_run.live[active], *parked = &x1_run.live[inactive];
  if (!Reply("CLINDEX intervals=%lu min=%ld max=%ld dup=%lu kind=%s leg=%u batch=%lu anchor=%ld prev=%ld last=%ld dt=%lu pos=%ld\r\n",
             (unsigned long)x1_run.index_intervals, (long)x1_run.min_index_spacing,
             (long)x1_run.max_index_spacing, (unsigned long)z->duplicates, X1_IndexEventName(z->event),
             z->leg, (unsigned long)z->batch, (long)z->anchor, (long)z->previous,
             (long)z->latest, (unsigned long)z->edge_gap_ms, (long)z->position)) return;
  if (!Reply("CLCFG u%u=%04X/%04X/%04X/%04X u%u=%04X masks=%X/%X hal=%u/%u\r\n",
             4U + active, (unsigned)drive->setting[0], (unsigned)drive->setting[1], (unsigned)drive->setting[2],
             (unsigned)drive->setting[3], 4U + inactive, (unsigned)parked->setting[0], (unsigned)drive->setting_valid,
             (unsigned)parked->setting_valid, (unsigned)drive->setting_hal, (unsigned)parked->setting_hal)) return;
  if (Reply("CLEND held=%ld released=%ld nfault_mask=%u frame_ms=%lu beats=%lu gap=%lu rx=%lu tx=%lu\r\n",
            (long)x1_run.under_torque, (long)x1_run.after_release, x1_run.nfault_mask,
            (unsigned long)x1_run.max_frame_ms, (unsigned long)closed_beats, (unsigned long)closed_gap,
            (unsigned long)closed_rx, (unsigned long)closed_tx))
    (void)Reply("ENDCL\r\n");
}

/* Only dispatched by the idle command loop. Printing cannot delay motion
 * control, the heartbeat or shutdown. The last capture can be read again. */
static void SendStartupTrace(void)
{
  const X1StartupTrace *t = &x1_startup_trace;
  if (!t->count) { (void)Reply("TR NONE\r\n"); return; }
  if (!Reply("TRHEAD id=%lu span=%lu polls=%lu gap=%lu dropped=%lu rows=%lu z0=%lu z1=%lu leg1z=%lu ref=%u origin=%ld\r\n",
             (unsigned long)t->job, (unsigned long)t->span_ms, (unsigned long)t->polls,
             (unsigned long)t->max_gap_ms, (unsigned long)t->dropped, (unsigned long)t->count,
             (unsigned long)t->z_start, (unsigned long)t->z_end, (unsigned long)t->leg1_z,
             t->referenced, (long)(int32_t)t->origin)) return;
  for (uint32_t i = 0; i < t->count; ++i) {
    const X1TraceRow *r = &t->rows[i];
    if (!Reply("TR ms=%lu raw=%ld pins=%02X leg=%u ev=%u\r\n", (unsigned long)r->ms,
               (long)r->raw, (unsigned)r->pins, (unsigned)r->leg, (unsigned)r->events)) return;
  }
  (void)Reply("ENDTRACE\r\n");
}

static void SendIndexCapture(void)
{
  const X1IndexCapture *c = &x1_index_capture;
  if (!c->job) { (void)Reply("ZCAP NONE\r\n"); return; }
  if (!Reply("ZHEAD id=%lu hz=%lu origin=%ld base=%lu trigger=%lu rows=%lu tail=%lu edges=%lu lost=%lu\r\n",
             (unsigned long)c->job, (unsigned long)c->clock_hz, (long)(int32_t)c->origin,
             (unsigned long)c->base_events, (unsigned long)c->trigger, (unsigned long)c->window[0].count,
             (unsigned long)c->window[1].count, (unsigned long)c->edges, (unsigned long)c->lost_edges)) return;
  for (uint32_t i = 0; i < c->edges; ++i) {
    const X1RiseRow *r = &c->rise[i];
    if (!Reply("ZIRQ leg=%lu total=%lu ms=%lu lo=%lu hi=%lu pos=%ld padpos=%ld pins=%lu\r\n",
               (unsigned long)r->leg, (unsigned long)r->total, (unsigned long)r->tick_ms,
               (unsigned long)r->pins.before, (unsigned long)r->pins.after, (long)r->index_position,
               (long)r->pins.position, (unsigned long)r->pins.pins)) return;
  }
  for (unsigned bank = 0; bank < 2U; ++bank) {
    const X1PadWindow *w = &c->window[bank];
    uint32_t oldest = (w->next + X1_CAPTURE_SAMPLES - w->count) % X1_CAPTURE_SAMPLES;
    for (uint32_t i = 0; i < w->count; ++i) {
      const X1PollRow *r = &w->poll[(oldest + i) % X1_CAPTURE_SAMPLES];
      if (!Reply("ZPAD lo=%lu hi=%lu pos=%ld pins=%lu gap=%lu\r\n",
                 (unsigned long)r->pins.before, (unsigned long)r->pins.after, (long)r->pins.position,
                 (unsigned long)r->pins.pins, (unsigned long)r->max_gap)) return;
    }
  }
  (void)Reply("ENDZCAP\r\n");
}

static bool ParseClosedJob(const char *p, X1Job *job, uint32_t *previous)
{
  long args[3];
  for (unsigned i = 0; i < 3U; ++i) {
    char *end;
    if ((*p < '0' || *p > '9') && !(i == 0U && *p == '-')) return false;
    args[i] = strtol(p, &end, 10);
    if (p == end || *end != ' ') return false;
    p = end + 1;
  }
  if (*p < '0' || *p > '9') return false;
  char *end;
  errno = 0;
  unsigned long id = strtoul(p, &end, 10);
  if (*end || errno == ERANGE || id > UINT32_MAX) return false;
  *previous = (uint32_t)id;
  if (args[0] < -X1_BENCH_LONG_STEPS || args[0] > X1_BENCH_LONG_STEPS || args[1] < 0 ||
      args[1] > X1_MAX_PPS || args[2] < 1 || args[2] > X1_MAX_CYCLES) return false;
  *job = (X1Job){(int)args[0], (unsigned)args[1], (unsigned)args[2]};
  return true;
}

static void StartClosedMove(void)
{
  bool available = closed_armed && !closed_latched && x1_state != X1_USED &&
                   (uint32_t)(HAL_GetTick() - armed_at_ms) < ARM_WINDOW_MS;
  closed_armed = false;
  if (!available) { (void)Reply("REFUSED CL arm_required\r\n"); return; }
  if (!Reply("MOVE CL START\r\n")) return;
  closed_active = true;
  reported_turns = 0;
  paired_link_lost = false;
  heartbeat_count = longest_gap_ms = 0U;
  uint32_t rx_before = pi_uart_stats.rx_errors, tx_before = pi_uart_stats.tx_errors;
  paired_heartbeat_ms = HAL_GetTick();
  closed_live_at = paired_heartbeat_ms;
  X1_RunPositionJob(closed_job, PairedStopRequested, closed_mode);
  if (x1_run.reason == X1_STOP && paired_link_lost) x1_run.reason = X1_LINK_LOSS;
  closed_latched = x1_run.reason != X1_SETTLED;
  closed_active = false;
  closed_beats = heartbeat_count;
  closed_gap = longest_gap_ms;
  closed_rx = pi_uart_stats.rx_errors - rx_before;
  closed_tx = pi_uart_stats.tx_errors - tx_before;
  SendClosedReport();
}

static void HandleCommand(const char *command)
{
  if (strcmp(command, "MOVE CL") == 0) {
    if (x1_state == X1_ARMED) x1_state = X1_IDLE;
    StartClosedMove();
    return;
  }
  closed_armed = false;
  if (strncmp(command, "MOVE ", 5) == 0)
  {
    MotionTarget target = FindTarget(command + 5);
    if (target != TARGET_UNKNOWN) StartMove(target);
    else if (x1_state == X1_ARMED) x1_state = X1_IDLE;
    return;
  }
  /* Any other nonempty command cancels an outstanding arm. */
  if (x1_state == X1_ARMED)
    x1_state = X1_IDLE;
  if (strcmp(command, "PING") == 0)
  {
    ++pi_uart_stats.pings_received;
    if (Reply("PONG\r\n"))
    {
      ++pi_uart_stats.pongs_sent;
    }
  }
  else if (strcmp(command, "CL?") == 0)
    (void)Reply("CL X1 v=1 state=%s timer=%u enc=%u id=%u\r\n",
                closed_latched ? "LATCHED" : x1_state == X1_USED ? "LEGACY_USED" : "READY",
                (unsigned)X1_StepTimerReady(), (unsigned)encoder_diag_initialized, x1_run.run);
  else if (strcmp(command, "CLLOG") == 0)
    SendClosedReport();
  else if (strcmp(command, "CLTRACE?") == 0)
    (void)Reply("X1TRACE v=1\r\n");
  else if (strcmp(command, "CLTRACE") == 0)
    SendStartupTrace();
  else if (strcmp(command, "ZCAP?") == 0)
    (void)Reply("X1ZCAP v=1\r\n");
  else if (strcmp(command, "ZCAP2?") == 0)
    (void)Reply("ZCAP2 v=1 drive=U5 encoder=X1\r\n");
  else if (strcmp(command, "SOAK2?") == 0)
    (void)Reply("SOAK2 v=1 drive=U5 encoder=X1\r\n");
  else if (strcmp(command, "WAYPOINT?") == 0)
    (void)Reply("WAYPOINT v=1 drive=U4 encoder=X1\r\n");
  else if (strcmp(command, "MARK?") == 0)
    (void)Reply("INDEXMARK v=1 drive=U4 encoder=X1\r\n");
  else if (strcmp(command, "ENC?") == 0)
    SendIdleEncoder();
  else if (strcmp(command, "ZCAP") == 0)
    SendIndexCapture();
  else if (strcmp(command, "CL CLEAR") == 0) {
    if (!MotorOutputsParked())
      (void)Reply("REFUSED CL outputs_active\r\n");
    else { closed_latched = false; (void)Reply("CL CLEARED\r\n"); }
  }
  else if (strncmp(command, "ARM CL ", 7) == 0 || strncmp(command, "ARM ZC ", 7) == 0 ||
           strncmp(command, "ARM Z2 ", 7) == 0 || strncmp(command, "ARM S2 ", 7) == 0 ||
           strncmp(command, "ARM MK ", 7) == 0 || strncmp(command, "ARM WP ", 7) == 0) {
    uint32_t previous;
    closed_mode = X1_STANDARD_MOVE;
    if (command[4] == 'Z') closed_mode = command[5] == '2' ? X1_U5_RETURN_CAPTURE : X1_U4_RETURN_CAPTURE;
    else if (command[4] == 'S') closed_mode = X1_U5_ENDURANCE;
    else if (command[4] == 'M') closed_mode = X1_U4_MARK_BENCH;
    else if (command[4] == 'W') closed_mode = X1_U4_WAYPOINTS;
    if (!ParseClosedJob(command + 7, &closed_job, &previous) || !X1_ModeAllowsJob(closed_job, closed_mode))
      (void)Reply("REFUSED CL arguments\r\n");
    else if (previous != x1_run.run) (void)Reply("REFUSED CL stale_job\r\n");
    else if (closed_latched || x1_state == X1_USED) (void)Reply("REFUSED CL state_locked\r\n");
    else if (!X1_StepTimerReady() || !encoder_diag_initialized) (void)Reply("REFUSED CL timer_or_encoder\r\n");
    else if (Reply("ARMED %.2s steps=%d pps=%u cycles=%u previous=%lu\r\n", command + 4, closed_job.travel_steps,
                   closed_job.max_pps, closed_job.cycles, (unsigned long)previous)) {
      armed_at_ms = HAL_GetTick();
      closed_armed = true;
    }
  }
  else if (strcmp(command, "STATUS") == 0)
  {
    SendStatus();
  }
  else if (strcmp(command, "PAIR?") == 0)
    (void)Reply("PAIR X v=1 state=%s\r\n", x1_state != X1_USED ? "READY" :
                (TenTurnTarget(armed_target) ? "TEN_USED" : "USED"));
  else if (strcmp(command, "TEN?") == 0)
    (void)Reply("TEN X v=1 state=%s\r\n", x1_state != X1_USED ? "READY" :
                (armed_target == TARGET_X10 ? "USED" : "OTHER"));
  else if (strcmp(command, "TENLOG") == 0)
    SendTenReport(TARGET_X10);
  else if (strcmp(command, "TENFAST?") == 0)
  {
    const char *state = "READY";
    if (x1_state == X1_USED) state = armed_target == TARGET_X10_FAST ? "USED" : "OTHER";
    else if (closed_latched) state = "LATCHED";
    else if (!X1_StepTimerReady() || !encoder_diag_initialized) state = "UNAVAILABLE";
    (void)Reply("TENFAST X10F v=1 pps=2000 state=%s\r\n", state);
  }
  else if (strcmp(command, "TENFLOG") == 0)
    SendTenReport(TARGET_X10_FAST);
  else if (strcmp(command, "SCAN") == 0)
  {
    /* The Test 11 scan returns all drivers to sleep before the first reply. */
    Multi_Driver_Diagnostic_Run();
    for (unsigned i = 0; i < MULTI_DRIVER_DIAG_DRIVER_COUNT; ++i)
    {
      if (!SendDriverResult(i))
      {
        break;
      }
    }
  }
  else if (strncmp(command, "ARM ", 4) == 0)
  {
    const char *axis = command + 4;
    MotionTarget target = FindTarget(axis);
    if (target == TARGET_UNKNOWN) return;
    if (closed_latched)
      (void)Reply("REFUSED %s closed_loop_fault\r\n", axis);
    else if (x1_state == X1_USED)
      (void)Reply("REFUSED %s already_used (send RESULT)\r\n", axis);
    else if (!encoder_diag_initialized)
      (void)Reply("REFUSED %s encoder_unavailable\r\n", axis);
    else if (target == TARGET_X10_FAST && !X1_StepTimerReady())
      (void)Reply("REFUSED %s timer_unavailable\r\n", axis);
    else if (Reply("ARMED %s window_ms=%u\r\n", axis, (unsigned)ARM_WINDOW_MS))
    {
      armed_target = target;
      armed_at_ms = HAL_GetTick();
      x1_state = X1_ARMED;
    }
  }
  else if (strcmp(command, "RESULT") == 0)
    SendMoveResult();
  else if (strcmp(command, "STOP") == 0)
    (void)Reply("STOP X1 idle\r\n");
}

void PiUart_Poll(void)
{
  static char command[40];
  static size_t used; /* sizeof(command) means discard through the next line ending. */
  uint8_t byte;
  HAL_StatusTypeDef status = HAL_UART_Receive(&huart1, &byte, 1U, 20U);
  if (x1_state == X1_ARMED && (uint32_t)(HAL_GetTick() - armed_at_ms) >= ARM_WINDOW_MS)
    x1_state = X1_IDLE;
  if (ReceiveFailed(status))
  {
    closed_armed = false;
    if (x1_state == X1_ARMED)
      x1_state = X1_IDLE;
    used = sizeof(command);
    return;
  }
  if (status == HAL_TIMEOUT)
  {
    return; /* A pause between characters preserves the partial line. */
  }

  ++pi_uart_stats.rx_bytes;
  if (byte == '\r' || byte == '\n')
  {
    if (used > 0U && used < sizeof(command))
    {
      command[used] = '\0';
      HandleCommand(command);
    }
    used = 0U;
  }
  else if (used == 0U && byte == '~')
  {
    /* A final host heartbeat can cross the result in flight. */
  }
  else if (byte == '!')
  {
    closed_armed = false;
    /* A standalone stop can also arrive just before or after a move. */
    if (x1_state == X1_ARMED) x1_state = X1_IDLE;
    if (used != 0U) used = sizeof(command); /* Discard an interrupted line. */
  }
  else if (used < sizeof(command) - 1U && byte != '\0')
  {
    command[used++] = (char)byte;
  }
  else
  {
    closed_armed = false;
    if (x1_state == X1_ARMED)
      x1_state = X1_IDLE;
    used = sizeof(command);
  }
}
