#pragma once

#include <Arduino.h>

void panelPumpBegin();
void panelPumpPoll();
bool panelPumpSelected();
enum class PanelVacuumMode : uint8_t { NORMAL, STATIONARY_TEST, FILTERED };
bool panelVacuumTestActive();
bool panelVacuumRunning();
bool panelVacuumFilterRunning();
void panelSetVacuumMode(PanelVacuumMode mode, bool enabled);
void panelPumpEndSession(const __FlashStringHelper* reason);
void panelPumpCommand(const char* args);
void panelPumpOff(const __FlashStringHelper* reason);
void panelPumpReport();
