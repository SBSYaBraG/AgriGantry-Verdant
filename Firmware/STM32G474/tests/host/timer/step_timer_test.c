#include "main.h"
#include "x1_step_timer.h"
#include <assert.h>
#include <limits.h>

TIM_TypeDef test_tim20;
RCC_TypeDef test_rcc;
GPIO_TypeDef test_port_e;
static GPIO_InitTypeDef mux;
static unsigned clock_hz = 16000000;
static enum { COMPLETE, NO_COMPARE, STUCK_LOW, STUCK_AFTER_COMPARE } one_pulse;
uint32_t HAL_GetTick(void)
{
  static uint32_t tick;
  if (TIM20->CR1 & TIM_CR1_CEN) {
    if (one_pulse == COMPLETE || one_pulse == STUCK_AFTER_COMPARE) TIM20->SR |= TIM_SR_CC2IF;
    if (one_pulse == COMPLETE || one_pulse == NO_COMPARE) TIM20->CR1 &= ~TIM_CR1_CEN;
  }
  return tick++;
}
void X1_TraceObserve(unsigned events) { (void)events; }
unsigned HAL_RCC_GetPCLK2Freq(void) { return clock_hz; }
void HAL_GPIO_Init(GPIO_TypeDef *p, const GPIO_InitTypeDef *cfg)
{
  assert(p == STEP_X_GPIO_Port && cfg->Pin == STEP_X_Pin);
  mux = *cfg;
}
void HAL_GPIO_WritePin(GPIO_TypeDef *p, unsigned pin, unsigned level)
{
  if (level) p->ODR |= pin; else p->ODR &= ~pin;
}

int main(void)
{
  X1_StepTimerPark();
  assert(!X1_StepTimerReady() && !X1_StepTimerOpen() && !X1_StepTimerBurst(1));
  RCC->APB2ENR = RCC_APB2ENR_TIM20EN;
  TIM20->PSC = 15;
  TIM20->CCMR1 = 7U << TIM_CCMR1_OC2M_Pos;
  clock_hz /= 2;
  assert(!X1_StepTimerReady());
  clock_hz *= 2;
  TIM20->SMCR = TIM_SMCR_ECE;
  assert(!X1_StepTimerReady());
  TIM20->SMCR = 0;
  TIM20->BDTR = TIM_BDTR_AOE;
  assert(!X1_StepTimerReady());
  TIM20->BDTR = 0;
  assert(X1_StepTimerOpen() && mux.Mode == GPIO_MODE_AF_PP && mux.Alternate == 6);
  assert(!(TIM20->BDTR & TIM_BDTR_MOE) && (TIM20->CR1 & TIM_CR1_OPM));
  assert(!X1_StepTimerBurst(0) && !X1_StepTimerBurst(INT_MIN) && !X1_StepTimerBurst(31));
  for (int count = 1; count <= 30; ++count) {
    int sign = count % 2 ? 1 : -1;
    assert(X1_StepTimerBurst(sign * count));
    assert((test_port_e.ODR & DIR_X_Pin) == (sign > 0 ? 0U : DIR_X_Pin));
    assert(TIM20->CCR2 > 200 && TIM20->ARR + 1 - TIM20->CCR2 == 4);
    assert(TIM20->RCR + 1 == (unsigned)count && (TIM20->ARR + 1) * count <= 9500);
    assert(TIM20->EGR == TIM_EGR_UG && (TIM20->CCER & TIM_CCER_CC2E) &&
           (TIM20->BDTR & TIM_BDTR_MOE) && X1_StepTimerBusy());
    assert(!X1_StepTimerBurst(1));
    TIM20->SR = TIM_SR_CC2IF | TIM_SR_UIF;
    assert(X1_StepTimerTakeCompare() && !X1_StepTimerTakeCompare());
    assert(TIM20->SR == ~(uint32_t)TIM_SR_CC2IF); /* W0C write preserves every other flag. */
    TIM20->CR1 &= ~TIM_CR1_CEN; /* End of the finite repetition group in hardware. */
  }
  assert(X1_StepTimerBurst(7));
  X1_StepTimerPark();
  assert(mux.Mode == GPIO_MODE_OUTPUT_PP && !(test_port_e.ODR & STEP_X_Pin));
  assert(!(TIM20->BDTR & TIM_BDTR_MOE) && !(TIM20->CCER & TIM_CCER_CC2E));
  assert(!X1_StepTimerBusy() && !X1_StepTimerBurst(1) && X1_StepTimerOpen());
  bool issued;
  assert(!X1_StepTimerForwardPulse(499U, &issued) && !issued);
  assert(!X1_StepTimerForwardPulse(2501U, &issued) && !issued);
  assert(X1_StepTimerForwardPulse(2500U, &issued) && issued);
  assert(TIM20->RCR == 0 && TIM20->ARR == 2499 && TIM20->CCR2 == 2496);
  assert(X1_StepTimerForwardPulse(500U, &issued) && issued);
  assert(TIM20->RCR == 0 && TIM20->ARR == 499 && TIM20->CCR2 == 496);
  assert(!(test_port_e.ODR & DIR_X_Pin) && !X1_StepTimerBusy());
  one_pulse = NO_COMPARE;
  assert(!X1_StepTimerForwardPulse(500U, &issued) && !issued);
  one_pulse = STUCK_LOW;
  assert(!X1_StepTimerForwardPulse(500U, &issued) && !issued);
  assert(!X1_StepTimerBusy() && mux.Mode == GPIO_MODE_OUTPUT_PP && !(TIM20->BDTR & TIM_BDTR_MOE));
  assert(X1_StepTimerOpen());
  one_pulse = STUCK_AFTER_COMPARE;
  assert(!X1_StepTimerForwardPulse(500U, &issued) && issued);
  assert(!X1_StepTimerBusy() && mux.Mode == GPIO_MODE_OUTPUT_PP && !(test_port_e.ODR & STEP_X_Pin));
  return 0;
}
