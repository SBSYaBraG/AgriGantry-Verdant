#ifndef MANUAL_SAFETY_H
#define MANUAL_SAFETY_H

#include "ManualConfig.h"

struct ManualAlarmInputs {
  // One bit per entry in MANUAL_MOTOR_PINS.
  uint8_t highMask;
  uint8_t latchedMask;
};

void manualSafetyBegin();
void manualSafetyPoll();
bool manualSafetyHasFault();
ManualAlarmInputs manualSafetyReadAlarms();
bool manualSafetyInputsNormal();
void manualSafetyEmergencyStop(const __FlashStringHelper* reason);
bool manualSafetyClearFault();
void manualSafetyPrintStatus();

#endif
