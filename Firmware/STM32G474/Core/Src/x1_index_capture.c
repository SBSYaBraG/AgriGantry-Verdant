#include "x1_index_capture.h"
#include "encoder_diag.h"
#include "tim.h"
#include <string.h>

X1IndexCapture x1_index_capture;
static volatile bool active;
static volatile uint32_t trigger_cycles;
static uint32_t epoch, previous_poll, worst_gap, last_saved, last_irq_count;
static unsigned bank;
static bool owned_counter, owned_trace;

bool X1_IndexCapturePrepare(uint32_t job)
{
  memset(&x1_index_capture, 0, sizeof(x1_index_capture));
  x1_index_capture.job = job;
  /* Read the running counter without resetting a debugger's time base. */
  owned_trace = (CoreDebug->DEMCR & CoreDebug_DEMCR_TRCENA_Msk) == 0U;
  CoreDebug->DEMCR |= CoreDebug_DEMCR_TRCENA_Msk;
  __DSB();
  owned_counter = (DWT->CTRL & DWT_CTRL_CYCCNTENA_Msk) == 0U;
  DWT->CTRL |= DWT_CTRL_CYCCNTENA_Msk;
  __DSB();
  __ISB();
  uint32_t first = DWT->CYCCNT;
  __NOP();
  __NOP();
  if ((DWT->CTRL & DWT_CTRL_NOCYCCNT_Msk) || DWT->CYCCNT == first ||
      HAL_RCC_GetHCLKFreq() != 16000000U) return false;
  x1_index_capture.clock_hz = 16000000U;
  return true;
}

void X1_IndexCaptureBegin(uint32_t origin)
{
  uint32_t mask = __get_PRIMASK();
  __disable_irq();
  x1_index_capture.origin = origin;
  x1_index_capture.base_events = encoder_diag_index_event_count;
  epoch = DWT->CYCCNT;
  previous_poll = worst_gap = last_saved = 0;
  trigger_cycles = 0U;
  bank = 0U;
  last_irq_count = x1_index_capture.base_events;
  active = true;
  __set_PRIMASK(mask);
}

static X1PinSample read_pins(void)
{
  X1PinSample s;
  s.before = DWT->CYCCNT - epoch;
  s.pins = GPIOA->IDR & 7U;
  s.position = (int32_t)(__HAL_TIM_GET_COUNTER(&htim5) - x1_index_capture.origin);
  s.after = DWT->CYCCNT - epoch;
  return s;
}

/* The rising-only interrupt owns this list. Polling observes the pads on an
 * independent path and never acknowledges EXTI or alters the index count. */
void X1_IndexCaptureRise(uint32_t count, uint32_t leg)
{
  if (!active || !(ENA_X_MCU_GPIO_Port->ODR & ENA_X_MCU_Pin)) return;
  X1IndexCapture *c = &x1_index_capture;
  if (c->edges == X1_CAPTURE_EDGES) {
    ++c->lost_edges;
    return;
  }
  X1RiseRow *row = &c->rise[c->edges++];
  row->pins = read_pins();
  row->leg = leg;
  row->total = count;
  row->tick_ms = encoder_diag_last_index_tick_ms;
  row->index_position = (int32_t)(encoder_diag_raw_count_at_last_index - c->origin);
  if (leg == 2U && !c->trigger) {
    trigger_cycles = row->pins.before;
    c->trigger = c->edges; /* One-based ordinal. Zero means return never crossed Z. */
  }
}

static void poll_pins(void)
{
  X1IndexCapture *c = &x1_index_capture;
  uint32_t irq_count = encoder_diag_index_event_count;
  X1PinSample s = read_pins();
  /* The pad was read somewhere within [before,after]. This upper bound
   * includes an IRQ that preempted either of two successive samples. */
  uint32_t gap = s.after - previous_poll;
  previous_poll = s.before;
  if (gap > worst_gap) worst_gap = gap;
  X1PadWindow *w = &c->window[bank];
  const X1PinSample *last = &w->poll[(w->next + X1_CAPTURE_SAMPLES - 1U) % X1_CAPTURE_SAMPLES].pins;
  bool triggered = c->trigger && (int32_t)(s.before - trigger_cycles) >= 0;
  bool finish_first = bank == 0U && triggered && s.before - trigger_cycles >= 16000U * 12U;
  if (!finish_first && w->count && last_irq_count == irq_count &&
      last->pins == s.pins && last->position == s.position &&
      s.before - last_saved < 8000U) return; /* Keep a baseline at least every 0.5 ms of polling. */
  w->poll[w->next] = (X1PollRow){s, worst_gap};
  w->next = (w->next + 1U) % X1_CAPTURE_SAMPLES;
  if (w->count < X1_CAPTURE_SAMPLES) ++w->count;
  worst_gap = 0U;
  last_saved = s.before;
  last_irq_count = irq_count;
  if (finish_first) bank = 1U; /* Preserve the first window without a copy during motion. */
}

void X1_IndexCaptureWait(void)
{
  if (!active) { __WFI(); return; }
  /* CYCCNT can stop in sleep. During this opt-in profile the core stays awake
   * between frames, including after the pad window freezes. IRQs stay enabled.
   * Each bounded group returns to the existing Stop, nFAULT and heartbeat checks. */
  for (unsigned i = 0; i < 4U; ++i) {
    poll_pins();
    __NOP();
  }
}

void X1_IndexCaptureFinish(void)
{
  active = false;
  if (owned_counter) DWT->CTRL &= ~DWT_CTRL_CYCCNTENA_Msk;
  if (owned_trace) CoreDebug->DEMCR &= ~CoreDebug_DEMCR_TRCENA_Msk;
}
