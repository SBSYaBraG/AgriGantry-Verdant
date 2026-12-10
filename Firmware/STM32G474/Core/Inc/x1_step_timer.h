#ifndef X1_STEP_TIMER_H
#define X1_STEP_TIMER_H
#include <stdbool.h>
bool X1_StepTimerReady(void);
bool X1_StepTimerOpen(void);
bool X1_StepTimerBurst(int signed_pulses);
/* One forward PWM pulse. Report a real compare edge even if completion times out. */
bool X1_StepTimerForwardPulse(unsigned period_us, bool *issued);
bool X1_StepTimerBusy(void);
bool X1_StepTimerTakeCompare(void);
void X1_StepTimerPark(void);
#endif
