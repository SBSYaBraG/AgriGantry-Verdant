#include "x1_step_timer.h"
#include "main.h"
#include "x1_position.h"
#include "x1_startup_trace.h"
#include <stdlib.h>

static bool opened;
static volatile bool compare_armed;

/* The startup recorder or the single-pulse movement reads CC2IF. In PWM2 the compare
 * marks the start of the 4 us HIGH interval. Clearing this W0C flag neither
 * acknowledges other timer flags nor changes CNT, PWM or the pulse budget. */
bool X1_StepTimerTakeCompare(void)
{
  if (!compare_armed || !(TIM20->SR & TIM_SR_CC2IF)) return false;
  TIM20->SR = ~(uint32_t)TIM_SR_CC2IF;
  return true;
}

/* CubeMX owns the clock and PWM channel. With the older GPIO-only project the
 * closed-loop entry fails closed. The older software-pulsed profiles use PE3
 * as a low GPIO outside this entry. No register write starts the timer at boot. */
bool X1_StepTimerReady(void)
{
  if (!__HAL_RCC_TIM20_IS_CLK_ENABLED()) return false;
  return HAL_RCC_GetPCLK2Freq() == 16000000U && (RCC->CFGR & RCC_CFGR_PPRE2) == 0U &&
         TIM20->DIER == 0U && (TIM20->SMCR & (TIM_SMCR_SMS | TIM_SMCR_ECE)) == 0U &&
         TIM20->PSC == 15U && (TIM20->CR1 & (TIM_CR1_CEN | TIM_CR1_DIR | TIM_CR1_CMS)) == 0U &&
         (TIM20->CCMR1 & (TIM_CCMR1_CC2S | TIM_CCMR1_OC2M)) == (7UL << TIM_CCMR1_OC2M_Pos) &&
         (TIM20->CCER & (TIM_CCER_CC2P | TIM_CCER_CC2NE | TIM_CCER_CC2NP)) == 0U &&
         (TIM20->BDTR & (TIM_BDTR_AOE | TIM_BDTR_MOE | TIM_BDTR_BKE | TIM_BDTR_BK2E)) == 0U;
}

void X1_StepTimerPark(void)
{
  opened = false;
  if (__HAL_RCC_TIM20_IS_CLK_ENABLED()) {
    CLEAR_BIT(TIM20->BDTR, TIM_BDTR_MOE);
    CLEAR_BIT(TIM20->CCER, TIM_CCER_CC2E);
    CLEAR_BIT(TIM20->CR1, TIM_CR1_CEN);
    X1_TraceObserve(0);
    compare_armed = false;
    TIM20->CNT = 0U;
  }
  HAL_GPIO_WritePin(STEP_X_GPIO_Port, STEP_X_Pin, GPIO_PIN_RESET);
  GPIO_InitTypeDef pin = {.Pin = STEP_X_Pin, .Mode = GPIO_MODE_OUTPUT_PP,
                         .Pull = GPIO_PULLDOWN, .Speed = GPIO_SPEED_FREQ_LOW};
  HAL_GPIO_Init(STEP_X_GPIO_Port, &pin);
}

bool X1_StepTimerOpen(void)
{
  if (!X1_StepTimerReady()) return false;
  SET_BIT(TIM20->CR1, TIM_CR1_OPM);
  TIM20->CNT = 0U;
  GPIO_InitTypeDef pin = {.Pin = STEP_X_Pin, .Mode = GPIO_MODE_AF_PP, .Pull = GPIO_PULLDOWN,
                         .Speed = GPIO_SPEED_FREQ_LOW, .Alternate = GPIO_AF6_TIM20};
  HAL_GPIO_Init(STEP_X_GPIO_Port, &pin);
  opened = true;
  return true;
}

bool X1_StepTimerBusy(void)
{
  return (TIM20->CR1 & TIM_CR1_CEN) != 0U;
}

static void start_pulses(int signed_pulses, unsigned period_us)
{
  unsigned count = (unsigned)abs(signed_pulses);
  /* PWM2 rises 4 us before the end of the period. OPM bounds the pulse train. */
  X1_TraceObserve(0); /* Drain a final compare before the next update clears SR. */
  compare_armed = false;
  HAL_GPIO_WritePin(DIR_X_GPIO_Port, DIR_X_Pin, signed_pulses > 0 ? GPIO_PIN_RESET : GPIO_PIN_SET);
  TIM20->ARR = period_us - 1U;
  TIM20->CCR2 = period_us - 4U;
  TIM20->RCR = count - 1U;
  TIM20->EGR = TIM_EGR_UG;
  TIM20->SR = 0U;
  SET_BIT(TIM20->CCER, TIM_CCER_CC2E);
  SET_BIT(TIM20->BDTR, TIM_BDTR_MOE);
  compare_armed = true;
  SET_BIT(TIM20->CR1, TIM_CR1_CEN);
}

bool X1_StepTimerBurst(int signed_pulses)
{
  const int limit = X1_MAX_PPS * X1_FRAME_MS / 1000;
  if (!opened || !signed_pulses || signed_pulses < -limit || signed_pulses > limit ||
      X1_StepTimerBusy()) return false;
  /* Leave a short LOW interval between adjacent closed-loop frames. */
  start_pulses(signed_pulses, (X1_FRAME_MS * 1000U - 500U) / (unsigned)abs(signed_pulses));
  return true;
}

bool X1_StepTimerForwardPulse(unsigned period_us, bool *issued)
{
  *issued = false;
  if (!opened || X1_StepTimerBusy() || period_us < 500U || period_us > 2500U)
    return false;
  uint32_t start = HAL_GetTick();
  uint32_t timeout_ms = (period_us + 999U) / 1000U + 2U;
  start_pulses(1, period_us);
  while (X1_StepTimerBusy()) {
    if ((uint32_t)(HAL_GetTick() - start) >= timeout_ms && X1_StepTimerBusy()) {
      CLEAR_BIT(TIM20->CR1, TIM_CR1_CEN);
      *issued = X1_StepTimerTakeCompare();
      X1_StepTimerPark();
      return false;
    }
  }
  *issued = X1_StepTimerTakeCompare();
  return *issued;
}
