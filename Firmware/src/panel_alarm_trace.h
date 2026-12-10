#pragma once

#include <Arduino.h>

// The trace observes the four drive ALMs and the vacuum gate. Only the pump
// interlock decides when to cut the gate.
void panelAlarmTraceStart();
void panelAlarmTraceTrip(uint8_t highMask);
void panelAlarmTraceGateOff();
void panelAlarmTraceReport();
void panelAlarmTracePrintConfig();
