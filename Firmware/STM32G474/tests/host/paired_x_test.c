/* Test the compiled command parser and trajectory together using modeled I/O. */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "motor_test.h"
#include "x1_closed_loop.h"
#include "x1_step_timer.h"
#include "x1_startup_trace.h"
#include "x1_index_capture.h"
#include "multi_driver_diag.h"
#include "encoder_diag.h"
#include "pi_uart_diag.h"
#include "spi.h"
#include "usart.h"
#include "tim.h"

GPIO_TypeDef test_ports[6];
HostCoreDebug test_core_debug;
HostDwt test_dwt;
SPI_HandleTypeDef hspi3 = {SPI3, HAL_SPI_STATE_READY};
TIM_HandleTypeDef htim5;
static TestUSART uart_regs;
UART_HandleTypeDef huart1 = {&uart_regs};
volatile MultiDriverDiagSummary multi_driver_diag_summary;
volatile MultiDriverDiagDriverResult multi_driver_diag_driver[MULTI_DRIVER_DIAG_DRIVER_COUNT];

static const char *scenario;
static char output[131072];
static const char *incoming = "";
static uint8_t registers[2][64], side_byte;
static uint32_t tick, next_beat, move_start, disabled_at;
static unsigned steps, gate_raises;
static bool in_move, step_fell;

static bool is(const char *name) {return strcmp(scenario, name) == 0;}
static bool closed_case(void) { return strncmp(scenario, "cl_", 3) == 0; }
static unsigned burst_left;
static int burst_direction, physical_steps, ms_into_burst;
static bool opened;
static bool injected_uart;
static bool injected_trim;
static uint32_t encoder_offset;
static bool z_at_next_frame, z_delayed;
static uint32_t z_delay_start, z_delay_position;
static bool compare_pending;
static uint32_t trace_first_edge, trace_alignment_edge;
static bool trace_case(void) { return strncmp(scenario, "cl_trace", 8) == 0; }
static bool capture_case(void) { return strncmp(scenario, "cl_cap_", 7) == 0; }
static bool u5_soak_case(void) { return strncmp(scenario, "cl_soak_u5_", 11) == 0; }
static bool u5_case(void) { return strncmp(scenario, "cl_cap_u5_", 10) == 0 || u5_soak_case(); }
static bool burst_case(void) { return is("cl_cap_burst") || is("cl_cap_u5_burst"); }
static bool waypoint_case(void) { return strncmp(scenario, "cl_wp_", 6) == 0; }
static bool mark_case(void) { return strncmp(scenario, "cl_mark_", 8) == 0; }
static bool mark_start_case(void) { return strncmp(scenario, "cl_mark_start_", 14) == 0; }
static uint32_t return_mark_cycle;
static bool sent_return_pair, capture_clock_tick;
uint32_t HAL_RCC_GetHCLKFreq(void) {return 16000000U;}

/* Twenty equally spaced idle observations per model millisecond. A LOW and a
 * second IRQ can occur between two controller ticks with zero A/B motion. */
void HostCaptureAdvance(void)
{
  if (!(test_dwt.CTRL & DWT_CTRL_CYCCNTENA_Msk) || is("cl_cap_clock")) return;
  test_dwt.CYCCNT += 800U;
  if (test_dwt.CYCCNT % 16000U == 0U) {
    capture_clock_tick = true;
    HAL_Delay(0U);
    capture_clock_tick = false;
  }
  if (!return_mark_cycle || sent_return_pair) return;
  uint32_t age = test_dwt.CYCCNT - return_mark_cycle;
  if (age >= 1600U && !is("cl_cap_flat")) GPIOA->IDR &= ~MX1_ENC_Z_Pin;
  if (burst_case()) {
    if (age == 4000U || age == 10400U) {
      GPIOA->IDR |= MX1_ENC_Z_Pin;
      HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
      sent_return_pair = age == 10400U;
    }
    return;
  }
  if (age == 4800U) {
    GPIOA->IDR |= MX1_ENC_Z_Pin;
    HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
    sent_return_pair = true;
  }
}
bool X1_StepTimerTakeCompare(void)
{
  bool seen = compare_pending;
  compare_pending = false;
  return seen;
}
bool X1_StepTimerReady(void) { return !is("cl_timer") && !is("fast_timer"); }
bool X1_StepTimerOpen(void) { opened = X1_StepTimerReady(); return opened; }
void X1_StepTimerPark(void) { opened = false; burst_left = 0; }
bool X1_StepTimerBusy(void) { return burst_left != 0; }
bool X1_StepTimerForwardPulse(unsigned period_us, bool *issued)
{
  static unsigned carry_us, previous;
  assert(opened && !burst_left && !(GPIOE->ODR & DIR_X_Pin));
  assert(period_us >= 500 && period_us <= 2500);
  if (steps == 0 || steps == 31999) assert(period_us == 2500);
  else if (steps <= 1600) assert(period_us <= previous);
  else if (steps < 30400) assert(period_us == 500);
  else assert(period_us >= previous);
  previous = period_us;
  *issued = false;
  if (is("fast_timeout") && steps == 499) return false;
  carry_us += period_us;
  if (carry_us >= 1000U) HAL_Delay(carry_us / 1000U - 1U);
  carry_us %= 1000U;
  HAL_GPIO_WritePin(STEP_X_GPIO_Port, STEP_X_Pin, GPIO_PIN_SET);
  HAL_GPIO_WritePin(STEP_X_GPIO_Port, STEP_X_Pin, GPIO_PIN_RESET);
  *issued = true;
  return !(is("fast_timeout_after") && steps == 500U);
}
bool X1_StepTimerBurst(int signed_pulses)
{
  assert(opened && !burst_left && signed_pulses && abs(signed_pulses) <= 30);
  assert(ENA_X_MCU_GPIO_Port->ODR & ENA_X_MCU_Pin);
  unsigned driven = u5_case();
  assert(registers[driven][4] == 0x8F && registers[1U - driven][4] == 0x0F);
  if (z_at_next_frame) {
    z_at_next_frame = false;
    HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
  }
  burst_left = (unsigned)abs(signed_pulses);
  burst_direction = signed_pulses > 0 ? 1 : -1;
  ms_into_burst = 0;
  return true;
}
static int index_band(int position)
{
  /* The soak replay puts the third outward index around -11,603 counts. */
  int phase = strncmp(scenario, "cl_z_", 5) == 0 ? 3602 : 1000;
  if (capture_case()) phase = 1;
  return (position + 1000000 + phase) / 4000;
}
static void simulate_index_crossing(int now)
{
  if (is("cl_index") || is("cl_mark_long_missing")) return;
  bool seventh = x1_run.active_leg == 7U;
  bool third_mark = seventh && now < -11000;
  bool omit_next = is("cl_z_missing_after") && seventh;
  if (omit_next && third_mark) return;
  if (capture_case()) {
    GPIOA->IDR |= MX1_ENC_Z_Pin;
    if (!return_mark_cycle &&
        ((x1_run.active_leg == 2U && (is("cl_cap_pair") || is("cl_cap_flat") || burst_case())) ||
         (x1_run.active_leg == 2U && now < 9000 && is("cl_cap_late")) ||
         (x1_run.active_leg == 1U && is("cl_cap_outward")))) return_mark_cycle = test_dwt.CYCCNT;
  }
  HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
  if (is("cl_mark_long_extra") && x1_run.active_leg == 1U && !sent_return_pair) {
    for (unsigned i = 0; i < 4U; ++i) HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
    sent_return_pair = true;
  }
  if (is("cl_soak_u5_index") && x1_run.active_leg == 7U && now < -8000) {
    HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
    HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
  }
  if ((is("cl_z_first") && x1_run.active_leg == 1U) ||
      (omit_next && now < -7000) ||
      (third_mark && (is("cl_z_pair") || is("cl_z_triple") || is("cl_z_third_split"))))
    HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
  if (!third_mark) return;
  if (is("cl_z_triple")) HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
  if (is("cl_z_split") || is("cl_z_third_split")) z_at_next_frame = true;
  if (is("cl_z_late") || is("cl_z_boundary")) {
    z_delayed = true;
    z_delay_start = tick;
    z_delay_position = htim5.count;
  }
  if (is("cl_z_bad_pair")) {
    htim5.count += 3U;
    HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
    htim5.count -= 3U;
  }
}
static void clock_burst(unsigned ms)
{
  for (unsigned i = 0; i < ms && burst_left; ++i) {
    if (is("cl_timer_stuck")) return;
    ++ms_into_burst;
    unsigned n = (burst_left + 10U - (unsigned)ms_into_burst) / (11U - (unsigned)ms_into_burst);
    for (unsigned j = 0; j < n; ++j) {
      int old = (int32_t)(htim5.count - encoder_offset);
      ++steps;
      compare_pending = true;
      if (!is("cl_missing") && !(is("cl_lag") && steps > 80 && steps <= 94) &&
          !(is("cl_trim_limit") && steps > 385U) &&
          !(is("cl_half") && (steps & 1U))) physical_steps += burst_direction;
      if (is("cl_trim") && !injected_trim && physical_steps >= 400) {
        physical_steps -= 12;
        injected_trim = true;
      }
      if (is("cl_wp_trim") && x1_run.active_leg == 3U && !injected_trim && physical_steps >= -800) {
        physical_steps -= 12;
        injected_trim = true;
      }
      int now = physical_steps * (is("cl_reverse") ? 5 : -5) / 4;
      htim5.count = encoder_offset + (uint32_t)now;
      if (capture_case()) {
        unsigned phase = htim5.count & 3U;
        GPIOA->IDR = phase ^ (phase >> 1);
      }
      if (is("cl_jump") && steps >= 40U) htim5.count = encoder_offset + 0x80000000U;
      if (index_band(now) != index_band(old)) simulate_index_crossing(now);
      if (is("cl_chatter") && steps % 30U == 0U) HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
    }
    burst_left -= n;
  }
}
void HostWaitForInterrupt(void) { HAL_Delay(0U); }
/* Replay the raw Z ordinals and within-mark intervals from jobs 6 and 7.
 * The rest of the motion uses the normal pulse-to-quadrature plant. */
static void mark_start_millisecond(void)
{
  ++tick;
  clock_burst(1U);
  uint32_t actual = htim5.count;
  unsigned edges = 0;
  unsigned age = UINT32_MAX;
  if (!trace_alignment_edge && (ENA_X_MCU_GPIO_Port->ODR & ENA_X_MCU_Pin) && !x1_run.active_leg) {
    trace_alignment_edge = tick;
    edges = 1;
  } else if (steps >= 2U && x1_run.active_leg == 1U) {
    if (!trace_first_edge) trace_first_edge = tick;
    age = tick - trace_first_edge;
    if (age == 0U) edges = 1;
    if ((is("cl_mark_start_job6") || is("cl_mark_start_wrap")) && (age == 6U || age == 7U)) edges = 2;
    if (is("cl_mark_start_job7") && age == 2U) edges = 1;
    if (is("cl_mark_start_eight") && age == 0U) edges = 8;
    if (is("cl_mark_start_overflow") && age == 0U) edges = 9;
    if (is("cl_mark_start_split9") && (age == 0U || age == 12U)) edges = age ? 1 : 8;
    if (is("cl_mark_start_middle") && age == 0U) edges = 3;
    if (is("cl_mark_start_late") && age == 51U) edges = 1;
    if (is("cl_mark_start_boundary") && age == 50U) edges = 1;
    if (is("cl_mark_start_leave") && age == 21U) edges = 1;
    if (is("cl_mark_start_leave") && age >= 8U && age < 21U) actual = encoder_offset - 9U;
    if ((is("cl_mark_start_boundary") || is("cl_mark_start_late")) && age < 52U)
      actual = encoder_offset - 2U;
  }
  uint32_t phase = actual & 3U;
  GPIOA->IDR = phase ^ (phase >> 1);
  for (unsigned i = 0; i < edges; ++i) {
    htim5.count = encoder_offset - 2U;
    if (is("cl_mark_start_middle") && i == 1U) htim5.count += 8U;
    if (is("cl_mark_start_boundary") && age == 50U) htim5.count -= 4U;
    phase = htim5.count & 3U;
    GPIOA->IDR = (phase ^ (phase >> 1)) | MX1_ENC_Z_Pin;
    HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
  }
  htim5.count = actual;
  X1_TraceTick();
}

static void trace_millisecond(void)
{
  ++tick;
  clock_burst(1U);
  unsigned age = UINT32_MAX;
  if (steps && !is("cl_trace_ok")) {
    if (!trace_first_edge) trace_first_edge = tick;
    age = tick - trace_first_edge;
    htim5.count = encoder_offset - 1U;
    if (is("cl_trace_recross") && age >= 8U && age < 19U) ++htim5.count;
  }
  uint32_t phase = htim5.count & 3U;
  GPIOA->IDR = phase ^ (phase >> 1);
  if (!trace_alignment_edge && (ENA_X_MCU_GPIO_Port->ODR & ENA_X_MCU_Pin) && !x1_run.active_leg)
    trace_alignment_edge = tick;
  if ((trace_alignment_edge && tick - trace_alignment_edge < 2U) || age < 2U || (age >= 28U && age < 30U))
    GPIOA->IDR |= MX1_ENC_Z_Pin;
  if (tick == trace_alignment_edge || age == 0U || age == 28U) HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
  X1_TraceTick();
}
HAL_StatusTypeDef HAL_TIM_Encoder_Start(TIM_HandleTypeDef *timer, uint32_t channels)
{
  assert(timer == &htim5 && channels == TIM_CHANNEL_ALL);
  return is("no_encoder") || is("cl_no_encoder") ? HAL_ERROR : HAL_OK;
}
void Multi_Driver_Diagnostic_Run(void) {assert(0 && "A trajectory must not trigger a scan");}
uint32_t HAL_GetTick(void) {return tick;}
void HAL_Delay(uint32_t ms)
{
  if ((test_dwt.CTRL & DWT_CTRL_CYCCNTENA_Msk) && !capture_clock_tick && !is("cl_cap_clock"))
    test_dwt.CYCCNT += (ms + 1U) * 16000U;
  if (step_fell && is("ten_ok"))
  {
    if (steps == 1 || steps == 32000) assert(ms == 10);
    if (steps >= 400 && steps <= 31601) assert(ms == 1);
    step_fell = false;
  }
  if (mark_start_case()) {
    for (unsigned i = 0; i <= ms; ++i) mark_start_millisecond();
  } else if (trace_case()) {
    for (unsigned i = 0; i <= ms; ++i) trace_millisecond();
  } else {
    tick += ms + 1U;
    if (closed_case()) clock_burst(ms + 1U);
  }
  if (z_delayed && tick - z_delay_start >= (is("cl_z_boundary") ? 10U : 11U)) {
    uint32_t actual = htim5.count;
    htim5.count = z_delay_position + (is("cl_z_boundary") ? 2U : 0U);
    HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
    htim5.count = actual;
    z_delayed = false;
  }
  if (is("cl_uart") && in_move && steps >= 40U && !injected_uart) {
    uart_regs.ISR |= UART_FLAG_FE;
    injected_uart = true;
  }
  if (in_move && !side_byte && tick >= next_beat && !is("legacy") && !is("link_loss") &&
      !((is("ten_link") || is("fast_link")) && steps >= 6500U) && !is("cl_link") &&
      !((is("cl_soak_u5_link") || is("cl_mark_long_link")) && x1_run.active_leg >= 3U))
  {
    next_beat = tick + 180U;
    side_byte = ((is("stop") && steps >= 18U) || ((is("ten_stop") || is("fast_stop")) && steps >= 6555U) ||
                 (is("cl_stop") && steps >= 40U)) ? '!' : '~';
    uart_regs.ISR |= UART_FLAG_RXNE;
  }
}
void HAL_GPIO_WritePin(GPIO_TypeDef *port, uint16_t pins, GPIO_PinState value)
{
  if (closed_case() && port == SLEEP_X_GPIO_Port && (pins & SLEEP_X_Pin) && !value &&
      (port->ODR & SLEEP_X_Pin)) {
    registers[0][4] = registers[1][4] = 0x0F;
    for (unsigned chip = 0; chip < 2; ++chip) {
      registers[chip][0x10] = 0x10; registers[chip][0x0E] = 0xFF;
    }
  }
  if (value) port->ODR |= pins; else port->ODR &= ~pins;
  if (port == ENA_X_MCU_GPIO_Port && (pins & ENA_X_MCU_Pin))
  {
    if (value) {
      ++gate_raises;
      for (unsigned chip = 0; chip < 2; ++chip) {
        if (closed_case()) {
          bool driven = chip == (unsigned)u5_case();
          assert(registers[chip][4] == (driven ? 0x8F : 0x0F));
          if (driven) assert(registers[chip][0x10] == 0x12 && registers[chip][0x0E] == 0x19);
          continue;
        }
        if (is("legacy") && chip == 1) {assert(registers[chip][4] == 0x0F); continue;}
        assert(registers[chip][4] == (is("legacy") ? 0x0F : 0x8F) && registers[chip][0x10] == 0x12);
        assert(registers[chip][0x0E] == 0x19 && (is("legacy") || motor_pair_driver[chip].configured));
      }
    } else if (gate_raises) disabled_at = tick;
  }
  if (!value && port == STEP_X_GPIO_Port && pins == STEP_X_Pin)
    step_fell = true;
  if (value && port == STEP_X_GPIO_Port && (pins & STEP_X_Pin))
  {
    assert(ENA_X_MCU_GPIO_Port->ODR & ENA_X_MCU_Pin);
    assert(SLEEP_X_GPIO_Port->ODR & SLEEP_X_Pin);
    assert(registers[0][4] == 0x8F && registers[1][4] == (is("legacy") ? 0x0F : 0x8F));
    ++steps;
    htim5.count = 0U - steps * 4000U / 3200U;
    if (is("ten_still") || is("fast_still")) htim5.count = 0;
    if (is("ten_reverse")) htim5.count = 0U - htim5.count;
    if (is("ten_slip") && steps > 3200U) htim5.count = 0U - 4000U - (steps - 3200U);
    if (is("ten_drift")) htim5.count += steps / 64U;
    if (steps % 3200U == 400U && !is("turn_no_index") && !(is("ten_index") && steps == 6800U))
      HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
    if ((is("ten_extra") && steps == 6810U) || (is("fast_extra") && steps == 6800U) || is("ten_chatter"))
      HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
    if (is("turn_extra_index") && (steps == 2U || steps == 5U))
      HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
    if (is("ten_uart") && steps == 6501U) uart_regs.ISR |= UART_FLAG_FE;
  }
  assert(!(ENA_Y_MCU_GPIO_Port->ODR & ENA_Y_MCU_Pin));
  assert(!(ENA_Z_MCU_GPIO_Port->ODR & ENA_Z_MCU_Pin));
}
GPIO_PinState HAL_GPIO_ReadPin(GPIO_TypeDef *port, uint16_t pin)
{
  if (is("cl_pin_thermal") && steps >= 40U && port == FAULT_X1_GPIO_Port && pin == FAULT_X1_Pin)
    return GPIO_PIN_RESET;
  if (is("nfault_x2") && port == FAULT_X2_GPIO_Port && pin == FAULT_X2_Pin && steps >= 13)
    return GPIO_PIN_RESET;
  return GPIO_PIN_SET;
}
HAL_StatusTypeDef HAL_SPI_TransmitReceive(SPI_HandleTypeDef *h, uint8_t *tx, uint8_t *rx, uint16_t n, uint32_t wait)
{
  (void)h; (void)wait;
  bool x1 = !(GPIOE->ODR & CS_X1_Pin), x2 = !(GPIOE->ODR & CS_X2_Pin);
  assert(x1 != x2 && n == 2 && (CS_Y_GPIO_Port->ODR & CS_Y_Pin) && (CS_Z_GPIO_Port->ODR & CS_Z_Pin));
  unsigned chip = x2, reg = tx[0] & 0x3FU;
  rx[0] = 0xC0; rx[1] = registers[chip][reg];
  if (closed_case() && (tx[0] & 0x40U)) {
    /* Fault status in a well-formed first FAULT reply clears before a second read. */
    if (is("cl_wake_ocp") && chip == 1 && reg == 0 && !x1_run.live[1].reads) {
      rx[0] = 0xC4; rx[1] = 0x88;
    }
    if (is("cl_wake_spi") && chip == 1 && reg == 0) return HAL_TIMEOUT;
    if (chip == 0 && reg == 0x06 && is("cl_wp_retry")) rx[1] |= 0x04;
    if (chip == 1 && reg == 0x06 && is("cl_wp_live_retry") && x1_run.active_leg >= 3U) rx[1] |= 0x02;
    if (chip == 0 && reg == 0x07 && is("cl_wp_stallmode")) rx[1] |= 0x10;
    if (chip == 1 && reg == 0x0c && is("cl_wp_doubleedge")) rx[1] |= 0x08;
    if (chip == 1 && reg == 0x0f && is("cl_wp_holdmode")) rx[1] |= 0x80;
    if (chip == 0 && reg == 0x28 && is("cl_wp_atq")) rx[1] |= 0x80;
    if (reg == 0x3c && x1_run.active_leg == 3U) {
      if (is("cl_wp_supply_timeout") && chip == 1) return HAL_TIMEOUT;
      if (is("cl_wp_supply_frame") && chip == 0) rx[0] = 0;
      if (is("cl_wp_ok") && chip == 0) rx[1] = 0x50;
    }
    if (is("cl_wp_hot") && x1_run.active_leg == 3U && chip == 0 && reg == 2) rx[1] = 0x40;
    if (is("cl_x2_on") && chip == 1 && reg == 4) rx[1] |= 0x80;
    if (is("cl_cap_u5_mask") && chip == 0 && reg == 4 && registers[1][4] == 0x8F) rx[1] |= 0x80;
    if (is("cl_cap_u5_current") && chip == 1 && reg == 0x0E) rx[1] = 0xFF;
    if (chip == 1 && reg == 2 && ((is("cl_cap_u5_hot") && steps >= 40U) ||
                                   (is("cl_soak_u5_hot") && x1_run.active_leg >= 20U))) rx[1] = 0x40;
    if (steps >= 40U && chip == 0) {
      if (reg == 2 && (is("cl_otw") || is("cl_mark_long_hot"))) rx[1] = 0x40;
      if (reg == 2 && (is("cl_ots") || is("cl_pin_thermal"))) rx[1] = 0x20;
      if (reg == 0 && is("cl_ocp")) rx[1] = 0x88;
      if (reg == 0 && is("cl_uv")) rx[1] = 0xA0;
      if (reg == 0 && is("cl_pump")) rx[1] = 0x90;
      if (reg == 0 && is("cl_protocol")) rx[1] = 0xC0;
      if (reg == 0x0E && is("cl_config_drift")) rx[1] = 0xFF;
      if (reg == 2 && is("cl_open")) rx[1] = 0x01;
      if (reg == 2 && is("cl_stall")) rx[1] = 0x08;
      if (is("cl_spi")) return HAL_TIMEOUT;
      if (is("cl_header")) rx[0] = 0;
    }
  } else if (!(tx[0] & 0x40U)) {
    if (is("cl_enable_spi") && chip == 0 && reg == 4 && tx[1] == 0x8F) return HAL_TIMEOUT;
    if (closed_case()) {
      assert((chip == 0 || u5_case()) && !(ENA_X_MCU_GPIO_Port->ODR & ENA_X_MCU_Pin));
      if (reg == 4 && (tx[1] & 0x80U)) assert(chip == (unsigned)u5_case());
      assert(reg == 4 || reg == 0x0E || reg == 0x10);
    }
    if (ENA_X_MCU_GPIO_Port->ODR & ENA_X_MCU_Pin)
      assert(is("legacy") && chip == 0 && reg == 4 && tx[1] == 0x8F);
    bool reject_write = chip == 1 && ((is("readback_x2") && reg == 0x0E) ||
                                      (is("enable_x2") && reg == 4 && tx[1] == 0x8F));
    if (!reject_write)
      registers[chip][reg] = tx[1];
  } else if (chip == 1 && steps >= 100) {
    if (is("thermal_x2") && reg == 2) rx[1] = 0x40;
    if (is("spi_x2") && reg == 0) return HAL_TIMEOUT;
    if ((is("ten_spi") || is("fast_spi")) && steps >= 6400U && reg == 2) return HAL_TIMEOUT;
    if ((is("ten_thermal") || is("fast_thermal")) && steps >= 6400U && reg == 2) rx[1] = 0x40;
    if (is("fast_fault") && steps == 6475U) {
      if (reg == 0) rx[1] = 0x88;
      if (reg == 2) assert(!(ENA_X_MCU_GPIO_Port->ODR & ENA_X_MCU_Pin));
    }
    if (is("open_x2") && reg == 2) rx[1] = 1;
    if (is("header_x2") && reg == 0) rx[0] = 0;
  }
  return HAL_OK;
}
uint32_t HAL_UART_GetError(UART_HandleTypeDef *h) {(void)h; return 0;}
HAL_StatusTypeDef HAL_UART_Receive(UART_HandleTypeDef *h, uint8_t *data, uint16_t n, uint32_t wait)
{
  (void)h; (void)n; (void)wait;
  if (*incoming) *data = (uint8_t)*incoming++;
  else if (side_byte) {*data = side_byte; side_byte = 0;}
  else return HAL_TIMEOUT;
  if (!side_byte && !*incoming) uart_regs.ISR &= ~UART_FLAG_RXNE;
  return HAL_OK;
}
HAL_StatusTypeDef HAL_UART_Transmit(UART_HandleTypeDef *h, const uint8_t *data, uint16_t n, uint32_t wait)
{
  (void)h; (void)wait;
  assert(strlen(output) + n < sizeof(output));
  strncat(output, (const char *)data, n);
  if (strncmp((const char *)data, "MOVE ", 5) == 0) {in_move = true; move_start = tick;}
  if (strncmp((const char *)data, "CLRESULT", 8) == 0) in_move = false;
  if (strncmp((const char *)data, "RESULT ", 7) == 0) in_move = false;
  return HAL_OK;
}
static void send_line(const char *line)
{
  incoming = line;
  uart_regs.ISR |= UART_FLAG_RXNE;
  while (*incoming) PiUart_Poll();
}
static void run_closed_test(bool dump)
{
  send_line("MOVE CL\nARM CL 400 200 1 extra\nMOVE CL\nARM CL 999999999999 200 1\nMOVE CL\n");
  send_line("ARM CL 400 200 1 0\n!MOVE CL\nARM CL 400 200 1 0\nSTATUS\nMOVE CL\n");
  send_line("ARM CL 400 200 1 7\nMOVE CL\n");
  assert(!gate_raises && !steps);
  int trial = is("cl_max") ? -3200 : is("cl_index") ? 6400 : 400;
  unsigned rate = is("cl_max") || is("cl_index") ? 3000 : 200;
  unsigned cycles = is("cl_ok") || is("cl_max") ? 3 : 1;
  if (waypoint_case()) {
    send_line("WAYPOINT?\nARM WP -2400 1000 1 0\nMOVE CL\nARM WP 2400 1000 2 0\nMOVE CL\n");
    send_line("ARM WP -2400 3000 2 0\nMOVE CL\nARM WP -2400 1000 2 9\nMOVE CL\n");
    assert(strstr(output, "WAYPOINT v=1 drive=U4 encoder=X1") && !gate_raises && !steps);
    trial = -2400; rate = 1000; cycles = 2;
  }
  if (is("cl_reverse_repeat")) {
    trial = -3200;
    rate = 500;
    cycles = 3;
  }
  if (is("cl_soak") || u5_soak_case()) { trial = 10000; rate = 200; cycles = 18; }
  if (mark_case()) {
    send_line("MARK?\nARM CL 48000 3000 18 0\nMOVE CL\nARM MK 48000 3000 19 0\nMOVE CL\n");
    send_line("ARM MK 48000 200 18 0\nMOVE CL\nARM MK -48000 3000 18 0\nMOVE CL\n");
    assert(strstr(output, "INDEXMARK v=1 drive=U4 encoder=X1") && !steps && !gate_raises);
    trial = X1_BENCH_LONG_STEPS; rate = 3000; cycles = 18;
    if (is("cl_mark_soak")) { trial = 10000; rate = 200; }
    if (mark_start_case()) {
      trial = 64; rate = 200; cycles = 1;
      unsigned prior = is("cl_mark_start_job7") ? 74U : 68U;
      for (unsigned i = 0; i < prior; ++i) HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
      if (is("cl_mark_start_wrap")) encoder_diag_index_event_count = UINT32_MAX - 3U;
    }
  }
  if (u5_soak_case()) {
    send_line("SOAK2?\nARM S2 10000 200 1 0\nMOVE CL\nARM S2 -10000 200 18 0\nMOVE CL\n");
    send_line("ARM S2 10000 500 18 0\nMOVE CL\nARM S2 10000 200 18 9\nMOVE CL\n");
    assert(strstr(output, "SOAK2 v=1 drive=U5 encoder=X1") && !steps && !gate_raises);
  }
  if (trace_case()) {
    trial = 64;
    for (unsigned i = 0; i < 4U; ++i) HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
    send_line("CLTRACE?\nCLTRACE\n");
    assert(strstr(output, "X1TRACE v=1") && strstr(output, "TR NONE") && !steps && !gate_raises);
  }
  if (capture_case()) {
    trial = -10000;
    if (u5_case()) {
      for (unsigned i = 0; i < 4; ++i) HAL_GPIO_EXTI_Callback(MX1_ENC_Z_Pin);
      send_line("ENC?\nENC?\n");
      assert(strstr(output, "ENC X1 tick=") && strstr(output, " z=4 level=1") &&
             encoder_diag_index_event_count == 4 && !steps && !gate_raises);
    }
    send_line("ZCAP?\nZCAP\nARM ZC 64 200 1 0\nMOVE CL\n");
    assert(strstr(output, "X1ZCAP v=1") && strstr(output, "ZCAP NONE") && !steps && !gate_raises);
    send_line("ZCAP2?\nARM Z2 -10000 200 18 0\nMOVE CL\nARM Z2 -10000 500 1 0\nMOVE CL\n");
    send_line("ARM Z2 10000 200 1 0\nMOVE CL\nARM Z2 -10000 200 1 9\nMOVE CL\n");
    assert(strstr(output, "ZCAP2 v=1 drive=U5 encoder=X1") && !steps && !gate_raises);
  }
  if (strncmp(scenario, "cl_z_", 5) == 0) { trial = 10000; rate = 200; cycles = 4; }
  char arm[60];
  const char *arm_name = capture_case() ? "ZC" : "CL";
  if (u5_case()) arm_name = u5_soak_case() ? "S2" : "Z2";
  if (mark_case()) arm_name = "MK";
  if (waypoint_case()) arm_name = "WP";
  snprintf(arm, sizeof(arm), "ARM %s %d %u %u 0\n", arm_name, trial, rate, cycles);
  send_line(arm);
  if (is("cl_expired")) tick += 30001U;
  send_line("MOVE CL\n");
  if (is("cl_timer") || is("cl_expired") || is("cl_no_encoder")) {
    assert(!steps && !gate_raises && x1_run.run == 0);
    puts("Interlock refused the run."); return;
  }
  const char *expected = "DONE";
  if (is("cl_cap_pair") || is("cl_cap_flat") || is("cl_cap_outward") || burst_case()) expected = "INDEX";
  if (is("cl_cap_u5_mask") || is("cl_cap_u5_current")) expected = "CONFIG";
  if (is("cl_cap_u5_hot") || is("cl_soak_u5_hot")) expected = "THERMAL_WARNING";
  if (is("cl_soak_u5_index")) expected = "INDEX";
  if (is("cl_mark_long_missing") || is("cl_mark_start_overflow") || is("cl_mark_start_split9") ||
      is("cl_mark_start_middle") || is("cl_mark_start_late") || is("cl_mark_start_leave")) expected = "INDEX";
  if (is("cl_mark_long_hot") || is("cl_wp_hot")) expected = "THERMAL_WARNING";
  if (is("cl_wp_retry") || is("cl_wp_doubleedge") || is("cl_wp_holdmode") ||
      is("cl_wp_atq") || is("cl_wp_stallmode")) {
    expected = "CONFIG";
    assert(!steps && !gate_raises);
  }
  if (is("cl_wp_live_retry")) { expected = "CONFIG"; assert(gate_raises == 1 && x1_run.completed_legs >= 2); }
  if (is("cl_wp_supply_frame") || is("cl_wp_supply_timeout")) expected = "SPI";
  if (is("cl_wp_hot") || is("cl_wp_supply_frame") || is("cl_wp_supply_timeout"))
    assert(x1_run.completed_legs == 2 && x1_run.active_leg == 3);
  if (is("cl_mark_long_link")) expected = "LINK_LOST";
  if (is("cl_cap_clock")) expected = "CONFIG";
  if (trace_case() && !is("cl_trace_ok")) expected = "INDEX";
  if (is("cl_missing")) expected = "ENCODER_MISSING";
  if (is("cl_reverse")) expected = "ENCODER_REVERSED";
  if (is("cl_half")) expected = "FOLLOWING_ERROR";
  if (is("cl_jump")) expected = "ENCODER_RANGE";
  if (is("cl_index") || is("cl_chatter") ||
      (strncmp(scenario, "cl_z_", 5) == 0 &&
       !is("cl_z_pair") && !is("cl_z_split") && !is("cl_z_boundary"))) expected = "INDEX";
  if (is("cl_timer_stuck")) expected = "TIMER";
  if (is("cl_stop")) expected = "STOPPED";
  if (is("cl_link") || is("cl_uart") || is("cl_soak_u5_link")) expected = "LINK_LOST";
  if (is("cl_spi") || is("cl_header") || is("cl_wake_spi") || is("cl_enable_spi")) expected = "SPI";
  if (is("cl_otw")) expected = "THERMAL_WARNING";
  if (is("cl_ots") || is("cl_pin_thermal")) expected = "THERMAL_SHUTDOWN";
  if (is("cl_ocp") || is("cl_wake_ocp")) expected = "OVERCURRENT";
  if (is("cl_uv")) expected = "UNDERVOLTAGE";
  if (is("cl_pump")) expected = "PUMP_UNDERVOLTAGE";
  if (is("cl_protocol")) expected = "DRIVER_SPI_PROTOCOL";
  if (is("cl_open")) expected = "OPEN_LOAD";
  if (is("cl_stall")) expected = "DRIVER_STALL";
  if (is("cl_trim_limit")) expected = "CORRECTION_LIMIT";
  if (is("cl_x2_on")) expected = "CONFIG";
  if (is("cl_config_drift")) expected = "CONFIG";
  if (strcmp(X1_ReasonName(x1_run.reason), expected) != 0) {
    fprintf(stderr,"%s expected %s, got %s\n%s",scenario,expected,X1_ReasonName(x1_run.reason),output);
    abort();
  }
  assert(!opened && !(GPIOE->ODR & (STEP_X_Pin | SLEEP_X_Pin)));
  assert(!(ENA_X_MCU_GPIO_Port->ODR & ENA_X_MCU_Pin));
  unsigned prior_steps = steps, prior_raises = gate_raises;
  if (u5_soak_case()) {
    assert(x1_run.drive_chip == 1U && gate_raises == 1U && !(test_dwt.CTRL & DWT_CTRL_CYCCNTENA_Msk));
    if (is("cl_soak_u5_hot")) assert(x1_run.active_leg == 20U && x1_run.fault_chip == 2);
    if (is("cl_soak_u5_index")) assert(x1_run.active_leg == 7U && x1_run.index_evidence.event == X1_Z_BURST);
  }
  if (capture_case()) {
    send_line("ZCAP\n");
    assert(strstr(output, "ENDZCAP") && steps == prior_steps && gate_raises == prior_raises);
    if (is("cl_cap_clock")) assert(!steps && !gate_raises);
  }
  if (trace_case() || mark_start_case()) {
    send_line("CLTRACE\n");
    assert(strstr(output, "ENDTRACE") && steps == prior_steps && gate_raises == prior_raises);
  }
  if (x1_run.reason == X1_SETTLED) {
    assert(x1_run.completed_pulses == steps && x1_run.completed_legs == 2U * cycles);
    for (unsigned i = 0; i < x1_run.completed_legs; ++i)
      assert(abs(x1_run.leg[i].error) <= X1_SETTLE_COUNTS);
    if (is("cl_lag")) assert(x1_run.leg[0].adjustments && x1_run.leg[0].pulses > 408U);
    if (is("cl_trim")) assert(x1_run.leg[0].trim > 0);
    if (waypoint_case()) {
      static const int goals[] = {1000, 3000, 1000, 0};
      assert(gate_raises == 1U && x1_run.referenced);
      for (unsigned i = 0; i < 4U; ++i) assert(x1_run.leg[i].goal_counts == goals[i]);
      if (is("cl_wp_ok")) assert(steps == 4800 && x1_run.monitor[0].min_code == 10);
      if (is("cl_wp_trim")) assert(injected_trim && x1_run.leg[2].trim > 0);
    }
    if (is("cl_soak") || u5_soak_case()) assert(x1_run.completed_pulses == 360000U && x1_run.elapsed_ms >= 1800000U &&
                              x1_run.index_intervals && x1_run.min_index_spacing >= 3984);
    send_line("MOVE CL\n");
    assert(steps == prior_steps && gate_raises == prior_raises);
    if (is("cl_repeat")) {
      send_line(arm); send_line("MOVE CL\n");
      assert(strstr(output,"stale_job") && x1_run.run == 1 && gate_raises == 1);
      snprintf(arm, sizeof(arm), "ARM CL %d %u %u 1\n", trial, rate, cycles);
      send_line(arm); send_line("MOVE CL\n");
      assert(x1_run.run == 2 && x1_run.reason == X1_SETTLED && gate_raises == 2);
    }
  } else {
    send_line("CL?\n");
    snprintf(arm, sizeof(arm), "ARM %s %d %u %u 1\n", arm_name, trial, rate, cycles);
    send_line(arm); send_line("MOVE CL\nARM X\nMOVE X\n");
    assert(strstr(output,"state=LATCHED") && steps == prior_steps && gate_raises == prior_raises);
    if (is("cl_pin_thermal")) assert(x1_run.nfault_mask == 1 && x1_run.final[0].raw[2] == 0xC020);
    if (is("cl_x2_on")) assert(gate_raises == 0);
    if (is("cl_cap_u5_current") || is("cl_cap_u5_mask")) {
      assert(!gate_raises && !steps);
      assert(x1_run.fault_chip == (is("cl_cap_u5_mask") ? 1 : 2));
    }
    if (is("cl_cap_u5_hot")) assert(steps >= 40U && x1_run.fault_chip == 2);
    if (is("cl_wake_ocp")) assert(!gate_raises && !steps && x1_run.fault_chip == 2 &&
        x1_run.live[1].raw[0] == 0xC488 && x1_run.final[1].raw[0] == 0xC000);
    if (is("cl_wake_spi") || is("cl_enable_spi"))
      assert(!gate_raises && !steps && x1_run.fault_chip == (is("cl_wake_spi") ? 2 : 1));
    send_line("CL CLEAR\nMOVE CL\n");
    assert(strstr(output,"CL CLEARED") && steps == prior_steps && gate_raises == prior_raises);
  }
  if (dump) fputs(output,stdout); else printf("%s: %s, %u pulses\n",scenario,expected,steps);
}
int main(int argc, char **argv)
{
  assert(argc == 2 || (argc == 3 && strcmp(argv[2], "--uart") == 0));
  scenario = argv[1];
  const char *expected = NULL;
  for (unsigned chip = 0; chip < 2; ++chip) {
    registers[chip][4] = 0x0F; registers[chip][5] = 6;
    registers[chip][0x06] = 0x38; registers[chip][0x07] = 0x49; registers[chip][0x0c] = 0x10;
    registers[chip][0x0f] = 0x20; registers[chip][0x28] = 0x08; registers[chip][0x3c] = 0x58;
    registers[chip][0x10] = 0x10; registers[chip][0x0E] = 0xFF;
  }
  PiUart_Init();
  if (closed_case()) {
    encoder_offset = mark_start_case() ? (uint32_t)-6 : 0xFFFFFFC0U;
    htim5.count = encoder_offset;
    run_closed_test(argc == 3); return 0;
  }
  if (is("legacy"))
  {
    send_line("ARM X1\nMOVE X1\n");
    send_line("ARM X10\nMOVE X10\nTEN?\n");
    assert(strstr(output,"RESULT X1 run=DONE steps=3200 enc_delta=-4000 z_delta=1 ab_range=OK"));
    assert(strstr(output,"TEN X v=1 state=OTHER") && gate_raises == 1 && steps == 3200);
    assert(!(ENA_X_MCU_GPIO_Port->ODR & ENA_X_MCU_Pin) && !(GPIOE->ODR & (STEP_X_Pin | SLEEP_X_Pin)));
    puts("Legacy X1 one-turn path preserved.");
    return 0;
  }
  if (strncmp(scenario, "fast_", 5) == 0) {
    send_line("TENFAST?\nTENFLOG\nMOVE X10F\nARM X10\nMOVE X10F\nARM X10F\nMOVE X10\n");
    assert(!gate_raises && !steps && strstr(output, "TEN NONE"));
    send_line("ARM X10F\nMOVE X10F\n");
    if (is("fast_timer")) {
      assert(!gate_raises && !steps && strstr(output, "state=UNAVAILABLE") && !strstr(output, "MOVE X10F START"));
      return 0;
    }
    assert(strstr(output, "TENFAST X10F v=1 pps=2000 state=READY"));
    if (is("fast_ok") || is("fast_extra")) {
      expected = is("fast_ok") ? "enc_delta=-40000 z_delta=10" : "enc_delta=-40000 z_delta=11";
      assert(strstr(output, "RESULT X10F run=DONE steps=32000") && strstr(output, "REV 10"));
      assert(motor_pair_driver[0].samples == 322 && motor_pair_driver[1].samples == 322);
    } else if (is("fast_timeout")) expected = "run=STEP_TIMER steps=499";
    else if (is("fast_timeout_after")) expected = "run=STEP_TIMER steps=500";
    else if (is("fast_still")) expected = "run=ENCODER_TRACKING steps=400";
    else if (is("fast_spi")) expected = "run=SPI_ERROR steps=6400";
    else if (is("fast_fault")) expected = "run=DRIVER_FAULT steps=6475";
    else if (is("fast_thermal")) expected = "run=THERMAL steps=6400";
    else if (is("fast_stop")) { expected = "run=STOPPED"; assert(steps >= 6555 && steps <= 6950); }
    else if (is("fast_link")) { expected = "run=LINK_LOST"; assert(steps >= 6500 && steps <= 8901); }
    assert(expected && strstr(output, expected) && strstr(output, "END10"));
    unsigned saved_steps = steps;
    send_line("TEN?\nTENLOG\nTENFAST?\nARM X10F\nMOVE X10F\nTENFLOG\n");
    assert(gate_raises == 1 && steps == saved_steps && !opened);
    assert(strstr(output, "TEN X v=1 state=OTHER") && strstr(output, "pps=2000 state=USED"));
    assert(!(ENA_X_MCU_GPIO_Port->ODR & ENA_X_MCU_Pin) && !(GPIOE->ODR & (STEP_X_Pin | SLEEP_X_Pin)));
    if (argc == 3) fputs(output, stdout);
    return 0;
  }
  if (strncmp(scenario, "ten_", 4) == 0) {
    send_line("TEN?\nTENLOG\nMOVE X10\nARM X\nMOVE X10\nARM X10\nMOVE X\nARM X10\nSTOP\nMOVE X10\n");
    assert(!gate_raises && !steps && strstr(output, "TEN NONE") && strstr(output, "TEN X v=1 state=READY"));
    send_line("ARM X10\nMOVE X10\n");
    if (is("ten_ok")) {
      expected = "run=DONE steps=32000 enc_delta=-40000 z_delta=10 ab_range=OK";
      assert(motor_turns_recorded == 10 && motor_pair_driver[0].samples == 322 && motor_pair_driver[1].samples == 322);
      assert(strstr(output, "REV 10") && strstr(output, "TURN 10 ab=-4000 z=1 min100=-125 max100=-125"));
      assert(strstr(output, "INDEX 10 ab=-36500") && strstr(output, "rx_errors=0 tx_errors=0"));
    } else if (is("ten_still") || is("ten_reverse")) {expected = "run=ENCODER_TRACKING steps=400"; assert(motor_turns_recorded == 0);}
    else if (is("ten_slip")) {expected = "run=ENCODER_TRACKING steps=6400"; assert(motor_turns_recorded == 2);}
    else if (is("ten_drift")) expected = "run=DONE steps=32000 enc_delta=-39500 z_delta=10 ab_range=OUT";
    else if (is("ten_index")) expected = "run=DONE steps=32000 enc_delta=-40000 z_delta=9";
    else if (is("ten_extra")) expected = "run=DONE steps=32000 enc_delta=-40000 z_delta=11";
    else if (is("ten_chatter")) {
      expected = "run=DONE steps=32000 enc_delta=-40000 z_delta=32010";
      assert(strstr(output, "INDEX 12 ") && !strstr(output, "INDEX 13 "));
    } else if (is("ten_stop")) {expected = "run=STOPPED"; assert(steps >= 6555U && steps < 6655U);}
    else if (is("ten_link")) {expected = "run=LINK_LOST"; assert(steps >= 6500U && steps < 6800U);}
    else if (is("ten_spi")) expected = "run=SPI_ERROR steps=6400";
    else if (is("ten_thermal")) expected = "run=THERMAL steps=6400";
    else if (is("ten_uart")) {expected = "run=LINK_LOST steps=6501"; assert(strstr(output, "rx_errors=1"));}
    assert(expected && strstr(output, expected) && strstr(output, "END10"));
    unsigned captured_steps = steps;
    send_line("PAIR?\nTEN?\nARM X\nMOVE X\nARM X10\nMOVE X10\nTENLOG\n");
    assert(steps == captured_steps && gate_raises == 1 && strstr(output, "state=TEN_USED"));
    assert(strstr(output, "TEN X v=1 state=USED") && strstr(strstr(output,"END10") + 5, "END10"));
    assert(!(ENA_X_MCU_GPIO_Port->ODR & ENA_X_MCU_Pin) && !(GPIOE->ODR & (STEP_X_Pin | SLEEP_X_Pin)));
    if (argc == 3) fputs(output, stdout); else printf("%s: %s\n", scenario, expected);
    return 0;
  }
  send_line("~!PAIR?\nMOVE X\nARM X1\nMOVE X\nARM X\n!MOVE X\nAR!M X\nMOVE X\nARM X\n");
  assert(!gate_raises && !steps && strstr(output,"REFUSED X send ARM X first"));
  if (is("expired")) tick += 30001;
  send_line("MOVE X\n");
  if (is("expired") || is("no_encoder")) {
    assert(!steps && !gate_raises && !strstr(output, "MOVE X START"));
    puts("No move admitted.");
    return 0;
  }
  if (is("ok")) {expected = "run=DONE steps=3200 enc_delta=-4000 z_delta=1 ab_range=OK"; assert(steps == 3200);}
  else if (is("turn_extra_index")) expected = "run=DONE steps=3200 enc_delta=-4000 z_delta=3";
  else if (is("turn_no_index")) expected = "run=DONE steps=3200 enc_delta=-4000 z_delta=0";
  else if (is("readback_x2")) {expected = "run=PREP_FAILED"; assert(!gate_raises && !steps);}
  else if (is("enable_x2")) {expected = "run=ENABLE_FAILED"; assert(!gate_raises && !steps && registers[0][4] == 0x8F);}
  else if (is("thermal_x2")) {expected = "run=THERMAL"; assert(steps == 100);}
  else if (is("spi_x2") || is("header_x2")) {expected = "run=SPI_ERROR"; assert(steps == 100);}
  else if (is("open_x2")) {expected = "run=DRIVER_FAULT"; assert(steps == 100);}
  else if (is("nfault_x2")) {expected = "run=X2_NFAULT"; assert(steps == 13);}
  else if (is("stop")) {expected = "run=STOPPED"; assert(steps > 0 && steps < 100);}
  else if (is("link_loss")) {expected = "run=LINK_LOST"; assert(steps < 3200 && disabled_at - move_start <= 1230U);}
  assert(expected && strstr(output,expected));
  assert(strstr(output,"DRV X1 ") && strstr(output,"DRV X2 "));
  unsigned first_steps = steps;
  send_line("PAIR?\nARM X\nMOVE X\n");
  assert(strstr(output,"state=USED") && steps == first_steps);
  assert(!(ENA_X_MCU_GPIO_Port->ODR & ENA_X_MCU_Pin) && !(GPIOE->ODR & (SLEEP_X_Pin | STEP_X_Pin)));
  if (argc == 3) fputs(output, stdout); else printf("%s: %s\n", scenario, expected);
  return 0;
}
