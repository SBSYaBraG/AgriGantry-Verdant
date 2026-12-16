#include "panel_pump.h"
#include "panel_alarm_trace.h"

#include <string.h>
#include "ManualMotion.h"
#include "ManualSafety.h"

namespace {
enum class Tool : uint8_t { NONE, VACUUM, WATER };
Tool selected = Tool::NONE;
bool running = false;
PanelVacuumMode vacuumMode = PanelVacuumMode::NORMAL;
bool filterFromVacuumArm = false;
uint8_t vacuumHighMask = 0;
unsigned long lastContact = 0;
unsigned long started = 0;

Tool parseTool(const char* name) {
  if (strcmp(name, "VACUUM") == 0) return Tool::VACUUM;
  if (strcmp(name, "WATER") == 0) return Tool::WATER;
  return Tool::NONE;
}

void printAlarmPins(uint8_t mask) {
  if (!mask) {
    Serial.print(F("none"));
    return;
  }
  const char* const labels[MANUAL_MOTOR_COUNT] = {"X1", "X2", "Y", "Z"};
  bool first = true;
  for (uint8_t i = 0; i < MANUAL_MOTOR_COUNT; ++i) {
    if (!(mask & (1U << i))) continue;
    if (!first) Serial.print(F(" + "));
    Serial.print(labels[i]);
    Serial.print(F(" (D"));
    Serial.print(MANUAL_MOTOR_PINS[i].alm);
    Serial.print(')');
    first = false;
  }
}

bool stopForFault(Tool requested) {
  const ManualAlarmInputs inputs = manualSafetyReadAlarms();
  if (running && selected == Tool::VACUUM && vacuumMode != PanelVacuumMode::NORMAL) {
    vacuumHighMask |= inputs.highMask;
  }
  if (panelVacuumTestActive() && requested == Tool::VACUUM) {
    if (!manualMotionIsIdle() || manualMotionSafetyStopActive()) {
      panelPumpEndSession(F("STOP"));
      return true;
    }
    return false;
  }
  const bool stopActive = manualSafetyHasFault();
  const bool useDriveDebounce = vacuumMode == PanelVacuumMode::FILTERED && requested == Tool::VACUUM;
  if (!stopActive && (!inputs.highMask || useDriveDebounce)) return false;

  // Use the very samples that tripped the interlock. A short HIGH may have
  // disappeared by the time the gates are LOW or the serial line is printed.
  const Tool affected = panelPumpSelected() ? selected : requested;
  if (running && selected == Tool::VACUUM) panelAlarmTraceTrip(inputs.highMask);
  panelPumpOff(F("FAULT"));
  Serial.print(F("PUMP FAULT"));
  if (affected == Tool::VACUUM) Serial.print(F(" VACUUM"));
  if (affected == Tool::WATER) Serial.print(F(" WATER"));
  Serial.print(F(" | ALM HIGH "));
  printAlarmPins(inputs.highMask);
  Serial.print(F(" | ALM LATCHED "));
  printAlarmPins(inputs.latchedMask);
  if (stopActive && !inputs.latchedMask) Serial.print(F(" | SAFETY STOP ACTIVE"));
  Serial.println();
  return true;
}

void report(const __FlashStringHelper* event, unsigned long duration, const __FlashStringHelper* reason) {
  Serial.print(F("TOOL,"));
  Serial.print(event);
  Serial.print(selected == Tool::VACUUM ? F(",VACUUM,") : F(",WATER,"));
  Serial.print(duration);
  long xyz[3];
  manualMotionGetPositions(xyz);
  for (long position : xyz) {
    Serial.print(',');
    Serial.print(position);
  }
  Serial.print(',');
  Serial.println(reason);
}

void reportVacuumMode(PanelVacuumMode mode, const __FlashStringHelper* reason) {
  Serial.print(mode == PanelVacuumMode::FILTERED ? F("VACUUM_FILTER,") : F("VACUUM_TEST,"));
  Serial.print(vacuumMode == mode ? F("ON,") : F("OFF,"));
  Serial.println(reason);
}

void endAutomaticFilter() {
  if (!filterFromVacuumArm) return;
  filterFromVacuumArm = false;
  vacuumMode = PanelVacuumMode::NORMAL;
  reportVacuumMode(PanelVacuumMode::FILTERED, F("AUTO"));
}
}  // namespace

void panelPumpBegin() {
  // External gate pulldowns cover the reset/bootloader interval.
  digitalWrite(PANEL_WATER_GATE, LOW);
  digitalWrite(PANEL_VACUUM_GATE, LOW);
  pinMode(PANEL_WATER_GATE, OUTPUT);
  pinMode(PANEL_VACUUM_GATE, OUTPUT);
}

bool panelPumpSelected() { return selected != Tool::NONE; }
bool panelVacuumTestActive() { return vacuumMode == PanelVacuumMode::STATIONARY_TEST; }
bool panelVacuumRunning() { return running && selected == Tool::VACUUM; }
bool panelVacuumFilterRunning() {
  return vacuumMode == PanelVacuumMode::FILTERED && panelVacuumRunning();
}

void panelSetVacuumMode(PanelVacuumMode mode, bool enabled) {
  if (enabled && vacuumMode != mode) {
    if (vacuumMode != PanelVacuumMode::NORMAL || panelPumpSelected() || !manualMotionIsIdle()
        || manualMotionSafetyStopActive() || (mode == PanelVacuumMode::FILTERED && manualSafetyHasFault())) {
      reportVacuumMode(mode, F("REJECTED"));
      return;
    }
    vacuumMode = mode;
  } else if (!enabled && vacuumMode == mode) {
    panelPumpOff(F("TEST_EXIT"));
    vacuumMode = PanelVacuumMode::NORMAL;
  }
  reportVacuumMode(mode, F("SET"));
}

void panelPumpEndSession(const __FlashStringHelper* reason) {
  panelPumpOff(reason);
  if (vacuumMode != PanelVacuumMode::NORMAL) {
    const PanelVacuumMode previous = vacuumMode;
    vacuumMode = PanelVacuumMode::NORMAL;
    reportVacuumMode(previous, reason);
  }
}

void panelPumpOff(const __FlashStringHelper* reason) {
  if (!panelPumpSelected()) return;
  digitalWrite(PANEL_WATER_GATE, LOW);
  digitalWrite(PANEL_VACUUM_GATE, LOW);
  const unsigned long duration = running ? millis() - started : 0;
  if (running && selected == Tool::VACUUM) panelAlarmTraceGateOff();
  report(running ? F("OFF") : F("DISARMED"), duration, reason);
  if (vacuumMode != PanelVacuumMode::NORMAL && running && selected == Tool::VACUUM) {
    Serial.print(panelVacuumTestActive() ? F("VACUUM TEST gate_ms=") : F("VACUUM FILTER gate_ms="));
    Serial.print(duration);
    Serial.print(F(" | ALM HIGH seen "));
    printAlarmPins(vacuumHighMask);
    Serial.print(F(" | ALM latched at end "));
    printAlarmPins(manualSafetyReadAlarms().latchedMask);
    Serial.println();
  }
  running = false;
  selected = Tool::NONE;
  endAutomaticFilter();
}

void panelPumpReport() {
  reportVacuumMode(PanelVacuumMode::STATIONARY_TEST, F("STATUS"));
  reportVacuumMode(PanelVacuumMode::FILTERED, F("STATUS"));
  panelAlarmTracePrintConfig();
  Serial.print(F("PUMP ALM inputs "));
  printAlarmPins((1U << MANUAL_MOTOR_COUNT) - 1U);
  Serial.println();
  if (panelPumpSelected()) report(running ? F("ON") : F("ARMED"), running ? millis() - started : 0, F("STATUS"));
  else Serial.println(F("TOOL,IDLE"));
}

void panelPumpPoll() {
  if ((vacuumMode != PanelVacuumMode::NORMAL && manualMotionSafetyStopActive())
      || (panelVacuumTestActive() && !manualMotionIsIdle())) {
    panelPumpEndSession(F("STOP"));
    return;
  }
  if (!panelPumpSelected()) return;
  if (stopForFault(selected)) return;
  if (millis() - lastContact >= MANUAL_JOG_HEARTBEAT_MS) panelPumpEndSession(F("LINK"));
}

void panelPumpCommand(const char* args) {
  if (strcmp(args, "OFF") == 0) {
    if (panelPumpSelected()) panelPumpOff(F("RELEASE"));
    else Serial.println(F("TOOL,IDLE"));
    return;
  }
  if (strcmp(args, "KEEP") == 0) {
    if (panelPumpSelected()) {
      lastContact = millis();
      Serial.println(F("TOOL,ACK"));
    } else Serial.println(F("TOOL,IDLE"));
    return;
  }
  const char* separator = strchr(args, ' ');
  const Tool tool = separator ? parseTool(separator + 1) : Tool::NONE;
  if (panelVacuumTestActive() && tool != Tool::VACUUM) {
    panelPumpOff(F("REJECT"));
    Serial.println(F("TOOL,REJECTED"));
    return;
  }
  if (!stopForFault(tool) && tool != Tool::NONE) {
    if (strncmp(args, "ARM ", 4) == 0 && !running) {
      if (tool == Tool::WATER) endAutomaticFilter();
      if (tool == Tool::VACUUM && vacuumMode == PanelVacuumMode::NORMAL) {
        filterFromVacuumArm = true;
        vacuumMode = PanelVacuumMode::FILTERED;
        reportVacuumMode(vacuumMode, F("AUTO"));
      }
      selected = tool;
      lastContact = millis();
      report(F("ARMED"), 0, F("SELECT"));
      return;
    }
    if (strncmp(args, "ON ", 3) == 0 && !running && tool == selected) {
      vacuumHighMask = 0;
      if (selected == Tool::VACUUM) panelAlarmTraceStart();
      started = lastContact = millis();
      digitalWrite(selected == Tool::WATER ? PANEL_WATER_GATE : PANEL_VACUUM_GATE, HIGH);
      running = true;
      report(F("ON"), 0, F("PRESS"));
      return;
    }
  }
  panelPumpOff(F("REJECT"));
  Serial.println(F("TOOL,REJECTED"));
}
