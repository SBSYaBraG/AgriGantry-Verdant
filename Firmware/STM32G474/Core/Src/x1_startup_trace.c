#include "x1_startup_trace.h"
#include "x1_closed_loop.h"
#include "x1_step_timer.h"
#include "encoder_diag.h"
#include "tim.h"
#include <stddef.h>

X1StartupTrace x1_startup_trace;
static volatile bool active;
static uint32_t started, last_poll;

/* Called with interrupts masked, so the higher-priority Z IRQ cannot interleave
 * two records. GPIOA IDR latches A/B/Z in one read. The other peripherals are
 * sampled a few CPU instructions apart. Only changed or tagged rows use RAM. */
static void sample(uint32_t now, unsigned events)
{
  uint32_t pins = GPIOA->IDR & 7U;
  uint32_t output_pads = GPIOE->IDR;
  if (output_pads & STEP_X_Pin) pins |= 8U;
  if (ENA_X_MCU_GPIO_Port->ODR & ENA_X_MCU_Pin) pins |= 16U;
  if (output_pads & DIR_X_Pin) pins |= 32U;
  int32_t raw = (int32_t)((events & X1_TRACE_Z_IRQ) ? encoder_diag_raw_count_at_last_index :
                                                    __HAL_TIM_GET_COUNTER(&htim5));
  if (X1_StepTimerTakeCompare()) events |= X1_TRACE_STEP_COMPARE;
  uint32_t elapsed = now - started;
  if (elapsed >= X1_TRACE_WINDOW_MS) events |= X1_TRACE_END;
  X1StartupTrace *t = &x1_startup_trace;
  t->span_ms = elapsed;
  const X1TraceRow *last = t->count ? &t->rows[t->count - 1U] : NULL;
  if (events || !last || raw != last->raw || pins != last->pins || x1_run.active_leg != last->leg) {
    if (t->count < X1_TRACE_CAPACITY) {
      t->rows[t->count++] = (X1TraceRow){elapsed, raw, pins, x1_run.active_leg, events};
    } else {
      ++t->dropped;
    }
  }
  if (events & X1_TRACE_END) {
    t->z_end = encoder_diag_index_event_count;
    active = false;
  }
}

void X1_TraceStart(uint32_t job)
{
  uint32_t mask = __get_PRIMASK();
  __disable_irq();
  x1_startup_trace.job = job;
  x1_startup_trace.count = x1_startup_trace.dropped = x1_startup_trace.polls = 0;
  x1_startup_trace.max_gap_ms = 0;
  x1_startup_trace.z_start = encoder_diag_index_event_count;
  x1_startup_trace.referenced = 0;
  x1_startup_trace.leg1_z = x1_startup_trace.origin = 0;
  last_poll = started = HAL_GetTick();
  active = true;
  sample(started, X1_TRACE_BEGIN);
  __set_PRIMASK(mask);
}

void X1_TraceLegReference(uint32_t job, uint32_t origin, uint32_t first_index)
{
  if (x1_startup_trace.count && x1_startup_trace.job == job) {
    x1_startup_trace.origin = origin;
    x1_startup_trace.leg1_z = first_index;
    x1_startup_trace.referenced = 1;
  }
}

void X1_TraceObserve(unsigned events)
{
  if (!active) return;
  uint32_t mask = __get_PRIMASK();
  __disable_irq();
  if (active) {
    uint32_t now = (events & X1_TRACE_Z_IRQ) ? encoder_diag_last_index_tick_ms : HAL_GetTick();
    sample(now, events);
  }
  __set_PRIMASK(mask);
}

void X1_TraceTick(void)
{
  if (!active) return;
  uint32_t mask = __get_PRIMASK();
  __disable_irq();
  if (active) {
    uint32_t now = HAL_GetTick(), gap = now - last_poll;
    if (gap > x1_startup_trace.max_gap_ms) x1_startup_trace.max_gap_ms = gap;
    last_poll = now;
    ++x1_startup_trace.polls;
    sample(now, 0);
  }
  __set_PRIMASK(mask);
}
