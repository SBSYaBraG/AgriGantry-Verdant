#ifndef MANUAL_MOTION_H
#define MANUAL_MOTION_H

#include "ManualConfig.h"

// Call manualMotionUpdate() frequently from loop() and manualMotionTick() from
// Timer1. Panel keyboard jogs can share the timer across all three axes.
void manualMotionBegin();
void manualMotionUpdate();
void manualMotionTick();

bool manualMotionRequestJog(ManualAxis axis, int8_t direction);
bool manualMotionRequestTarget(ManualAxis axis, long rawTargetPosition, float speedLimit = 0);
#ifdef AGRIGANTRY_PANEL_JOG
bool manualMotionRequestTargets(const long xyz[3]);
#endif
void manualMotionNoteHeartbeat();
void manualMotionControlledStop();
enum class ManualStopSource : uint8_t { DRIVE_ALARM = 1, SAFETY = 2 };
void manualMotionEmergencyStop(ManualStopSource source = ManualStopSource::SAFETY);
void manualMotionClearEmergency();

bool manualMotionIsIdle();
// X, Y and Z use bits 0, 1 and 2, including while ramping down.
uint8_t manualMotionActiveMask();
bool manualMotionEmergencyActive();
bool manualMotionSafetyStopActive();
// Valid after a target move has become idle. False means it was stopped or
// interrupted before reaching its requested coordinate.
bool manualMotionLastTargetReached();
ManualAxis manualMotionActiveAxis();
long manualMotionGetPosition(ManualAxis axis);
void manualMotionGetPositions(long xyz[3]);
void manualMotionSetPosition(ManualAxis axis, long position);
int16_t manualMotionGetVelocity();
void manualMotionPrintStatus();

#endif
