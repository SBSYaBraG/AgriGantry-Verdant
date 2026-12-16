#include "Arduino.h"
#include "ManualMotion.h"
#include "ManualSafety.h"
#include "panel_pump.h"
#include "panel_frame.h"
#include <array>
#include <cassert>
#include <cstdlib>
#include <iostream>
#include <string>

void setup();
void loop();
void panelAlarmTraceSampleTick();
TestSerial Serial;
std::array<uint8_t, 70> levels{};
constexpr std::array<uint8_t, 3> stepPins{11, 28, 22}, dirPins{10, 29, 23}, enablePins{9, 30, 24};
std::array<long, 3> edgePosition{};
std::array<uint32_t, 3> enableTime{}, directionTime{}, edgeCount{};
uint8_t tickEdges = 0;
unsigned tripleTicks = 0;
uint32_t timeUs = 0;
unsigned long micros() { return timeUs; }
unsigned long millis() { return timeUs / 1000; }
void delayMicroseconds(unsigned int) {}
void pinMode(uint8_t, uint8_t) {}
bool replayGateTrace = false;
bool injectShortAlarms = false;
unsigned alarmReads = 0;
int digitalRead(uint8_t pin) {
  // The observed vacuum pulses can begin or end between two digitalRead calls.
  if (injectShortAlarms && pin == MANUAL_MOTOR_PINS[1].alm && ++alarmReads % 4 == 0) return HIGH;
  return levels.at(pin);
}
void digitalWrite(uint8_t pin, uint8_t value) {
  if (replayGateTrace && pin == PANEL_VACUUM_GATE && value != levels.at(pin)) {
    Serial.output << "#GATE," << int(value) << "," << millis();
    for (long pulse : edgePosition) Serial.output << "," << pulse;
    Serial.output << "\n";
  }
  for (unsigned i = 0; i < stepPins.size(); ++i) {
    if (pin == enablePins[i] && value != levels[pin] && value == MANUAL_ENA_ENABLED_LEVEL) enableTime[i] = timeUs;
    if (pin == dirPins[i] && value != levels[pin]) directionTime[i] = timeUs;
    if (pin != stepPins[i] || value != HIGH) continue;
    assert(!levels[pin] && levels[enablePins[i]] == MANUAL_ENA_ENABLED_LEVEL);
    assert(timeUs - enableTime[i] >= MANUAL_ENABLE_SETTLE_MS * 1000UL && timeUs - directionTime[i] >= 4);
    if (i == 0) assert(levels[5] == MANUAL_ENA_ENABLED_LEVEL && levels[6] == levels[10]);
    ++edgeCount[i];
    edgePosition[i] += levels[dirPins[i]] ? 1 : -1;
    tickEdges |= 1U << i;
  }
  if (panelVacuumTestActive()) {
    if (pin == PANEL_WATER_GATE) assert(value == LOW);
    for (const auto& drive : MANUAL_MOTOR_PINS) {
      if (pin == drive.ena) assert(value == MANUAL_ENA_DISABLED_LEVEL);
      if (pin == drive.pul) assert(value == LOW);
    }
  }
  levels.at(pin) = value;
  assert(!(levels[PANEL_WATER_GATE] && levels[PANEL_VACUUM_GATE]));
}

void advance(unsigned ms) {
  while (ms--) {
    for (unsigned i = 0; i < 20; ++i) {
      timeUs += 50;
      tickEdges = 0;
      manualMotionTick();
      if (tickEdges == 7) ++tripleTicks;
      if (timeUs % 200 == 0) panelAlarmTraceSampleTick();
    }
    loop();
  }
}

std::string sendWire(const std::string& command) {
  for (const char c : command + "\n") Serial.input.push_back(c);
  while (Serial.available()) loop();
  const auto reply = Serial.output.str();
  Serial.output.str("");
  return reply;
}

std::string send(const std::string& command) {
  if (command.compare(0, 6, "WORLD ") || command == "WORLD OPEN" || command == "WORLD STATE")
    return sendWire(command);
  char suffix[6];
  std::snprintf(suffix, sizeof(suffix), "*%04X",
                static_cast<unsigned>(panelFrameCrc(command.data(), command.data() + command.size())));
  return sendWire(command + suffix);
}

void expect(const std::string& text, const std::string& expected) {
  if (text.find(expected) == std::string::npos) {
    std::cerr << "Expected " << expected << " in\n" << text;
    std::abort();
  }
}

void startVacuum() {
  expect(send("PUMP ARM VACUUM"), "TOOL,ARMED,VACUUM");
  assert(levels[PANEL_VACUUM_GATE] == LOW);
  expect(send("PUMP ON VACUUM"), "TOOL,ON,VACUUM");
  assert(levels[PANEL_VACUUM_GATE] == HIGH);
}

void longHold() {
  expect(send("VACUUM_TEST ON"), "VACUUM_TEST,ON,SET");
  startVacuum();
  for (unsigned t = 0; t < 15000; ++t) {
    if (t % 100 == 0) expect(send("PUMP KEEP"), "TOOL,ACK");
    // One 1 ms pulse on each input, then a sustained X2 alarm.
    for (unsigned i = 0; i < MANUAL_MOTOR_COUNT; ++i) {
      levels[MANUAL_MOTOR_PINS[i].alm] = (t == i * 100 + 50) || (i == 1 && t >= 1000);
    }
    advance(1);
    assert(levels[PANEL_VACUUM_GATE] == HIGH);
  }
  const auto release = send("PUMP OFF");
  expect(release, "TOOL,OFF,VACUUM,15000,0,0,0,RELEASE");
  expect(release, "ALM HIGH seen X1 (D8) + X2 (D4) + Y (D31) + Z (D25) | ALM latched at end X2 (D4)");
  assert(levels[PANEL_VACUUM_GATE] == LOW && panelVacuumTestActive());
  expect(send("PUMP ON VACUUM"), "TOOL,REJECTED");  // A release still disarms.
  startVacuum();  // A drive-only latch allows an independent stationary test.
  advance(12);
  expect(send("VACUUM_TEST OFF"), "TOOL,OFF,VACUUM,12,0,0,0,TEST_EXIT");
  assert(levels[PANEL_VACUUM_GATE] == LOW && !panelVacuumTestActive());
  expect(send("PUMP ARM VACUUM"), "TOOL,REJECTED");
  expect(send("HOLD X 1"), "ERR inspect ALM");
  expect(send("CLEAR"), "CLEAR_REJECTED");
  levels[4] = LOW;
  expect(send("CLEAR"), "EMERGENCY_CLEARED");
  for (const std::string tool : {"WATER", "VACUUM"}) {
    expect(send("PUMP ARM " + tool), "TOOL,ARMED,");
    expect(send("PUMP ON " + tool), "TOOL,ON,");
    levels[31] = HIGH;
    advance(tool == "VACUUM" ? MANUAL_ALM_DEBOUNCE_MS + 1 : 1);
    expect(send("STATUS"), "PUMP FAULT " + tool + " | ALM HIGH Y (D31)");
    levels[31] = LOW;
    advance(1);
  }
}

void commandGuards() {
  expect(send("HOLD X 1"), "POSE,START,X");
  expect(send("VACUUM_TEST ON"), "VACUUM_TEST,OFF,REJECTED");
  send("RELEASE");
  advance(20);
  expect(send("PUMP ARM WATER"), "TOOL,ARMED,WATER");
  expect(send("VACUUM_TEST ON"), "VACUUM_TEST,OFF,REJECTED");
  send("PUMP OFF");
  expect(send("VACUUM_TEST ON"), "VACUUM_TEST,ON,SET");
  expect(send("VACUUM_TEST ON"), "VACUUM_TEST,ON,SET");
  for (const std::string command : {"KEYS +++", "HOLD X 1", "JOG Y -5", "GOTO Z 50", "TEACH X 100"}) {
    expect(send(command), "exit stationary vacuum test");
    assert(manualMotionIsIdle());
  }
  expect(send("PUMP ARM WATER"), "TOOL,REJECTED");
  expect(send("PUMP ON VACUUM"), "TOOL,REJECTED");
  startVacuum();
  expect(send("?"), "VACUUM_TEST,OFF,RECONNECT");
  assert(levels[PANEL_VACUUM_GATE] == LOW && !panelVacuumTestActive());
  expect(send("HOLD Z 1"), "POSE,START,Z");
  send("STOP");
}

void overlappingStops() {
  expect(send("VACUUM_TEST ON"), "VACUUM_TEST,ON,SET");
  startVacuum();
  levels[4] = HIGH;
  advance(9);
  assert(manualSafetyHasFault() && !manualMotionSafetyStopActive());
  const auto stop = send("!");
  expect(stop, "EMERGENCY_STOP OPERATOR");
  expect(stop, "TOOL,OFF,VACUUM,9,0,0,0,STOP");
  assert(!panelVacuumTestActive() && manualMotionSafetyStopActive());
  levels[31] = HIGH;
  advance(9);
  expect(send("VACUUM_TEST ON"), "VACUUM_TEST,OFF,REJECTED");
  expect(send("PUMP ARM VACUUM"), "TOOL,REJECTED");
  levels[4] = levels[31] = LOW;
  expect(send("CLEAR"), "EMERGENCY_CLEARED");
  expect(send("VACUUM_TEST ON"), "VACUUM_TEST,ON,SET");
  startVacuum();
  manualMotionEmergencyStop();  // Non-drive stop originating below the serial parser.
  advance(1);
  assert(!panelVacuumTestActive() && levels[PANEL_VACUUM_GATE] == LOW);
}

void lostLink() {
  expect(send("VACUUM_TEST ON"), "VACUUM_TEST,ON,SET");
  startVacuum();
  levels[25] = HIGH;
  for (unsigned i = 0; i < 349; ++i) {
    if (i % 100 == 0) send("HB");  // Motion contact cannot renew the pump.
    advance(1);
  }
  assert(levels[PANEL_VACUUM_GATE] == HIGH);
  advance(1);
  const auto reply = send("STATUS");
  expect(reply, "TOOL,OFF,VACUUM,350,0,0,0,LINK");
  expect(reply, "VACUUM_TEST,OFF,LINK");
  assert(levels[PANEL_VACUUM_GATE] == LOW && !panelVacuumTestActive());
}

void holdKeys(const std::string& keys, unsigned ms, bool keepPump = false) {
  while (ms) {
    expect(send("KEYS " + keys), "KEYS," + keys + ",");
    if (keepPump) expect(send("PUMP KEEP"), "TOOL,ACK");
    const unsigned interval = std::min(ms, 100U);
    advance(interval);
    ms -= interval;
  }
  long reported[3];
  manualMotionGetPositions(reported);
  assert(std::equal(edgePosition.begin(), edgePosition.end(), reported));
}

void concurrentJog(const std::string& tool) {
  expect(send("STATUS"), "CAP KEYS_XYZ");
  holdKeys("+++", 190);
  assert((edgeCount == std::array<uint32_t, 3>{0, 0, 0}));
  holdKeys("+++", 1650);
  assert(tripleTicks > 0);
  const uint8_t gate = tool == "VACUUM" ? PANEL_VACUUM_GATE : PANEL_WATER_GATE;
  expect(send("PUMP ARM " + tool), "TOOL,ARMED," + tool);
  assert(!levels[gate]);
  expect(send("PUMP ON " + tool), "TOOL,ON," + tool);
  const auto cruise = edgePosition;
  holdKeys("+++", 1000, true);
  assert(edgePosition[0] - cruise[0] == 2500 && edgePosition[1] - cruise[1] == 2000
         && edgePosition[2] - cruise[2] == 3000 && levels[gate]);
  expect(send("GOTO X 50"), "POSITION_REJECT");
  holdKeys("0++", 1160, true);
  assert(manualMotionActiveMask() == 6 && levels[9] && levels[5] && levels[gate]);
  const long parkedX = edgePosition[0], yAtReversal = edgePosition[1], zBefore = edgePosition[2];
  holdKeys("0-+", 400, true);
  assert(levels[29] && edgePosition[1] > yAtReversal);  // Y still braking forward.
  holdKeys("0-+", 2000, true);
  assert(!levels[29] && edgePosition[1] < yAtReversal && edgePosition[2] - zBefore == 7200);
  assert(edgePosition[0] == parkedX && levels[gate]);
  expect(send("PUMP OFF"), "TOOL,OFF," + tool);
  assert(!levels[gate] && manualMotionActiveMask() == 6);
  holdKeys("-0+", 200);
  assert(edgePosition[0] == parkedX);  // Fresh enable delay for X only.
  holdKeys("-0+", 800);
  assert(edgePosition[0] < parkedX && manualMotionActiveMask() == 5);
  holdKeys("000", 1200);
  assert(manualMotionIsIdle());
  for (uint8_t pin : {9, 5, 30, 24}) assert(levels[pin] == MANUAL_ENA_DISABLED_LEVEL);
  const auto stopped = edgeCount;
  advance(400);
  assert(stopped == edgeCount);
}

void concurrentStops() {
  startVacuum();
  holdKeys("+++", 500, true);
  levels[4] = HIGH;
  advance(1);
  levels[4] = LOW;
  advance(1);
  assert(levels[PANEL_VACUUM_GATE] && manualMotionActiveMask() == 7);
  expect(send("STATUS"), "VACUUM_FILTER,ON,STATUS");
  levels[31] = HIGH;
  advance(MANUAL_ALM_DEBOUNCE_MS + 1);
  expect(send("STATUS"), "PUMP FAULT VACUUM | ALM HIGH Y (D31) | ALM LATCHED Y (D31)");
  assert(manualMotionIsIdle() && !levels[PANEL_VACUUM_GATE]);
  expect(send("KEYS +++"), "KEYS_REJECT");
  levels[31] = LOW;
  expect(send("CLEAR"), "EMERGENCY_CLEARED");
  startVacuum();
  holdKeys("+-+", 500, true);
  expect(send("!"), "EMERGENCY_STOP OPERATOR");
  assert(manualMotionIsIdle() && !levels[PANEL_VACUUM_GATE]);
  expect(send("STATUS"), "commanded_pps_X/Y/Z=0/0/0");
  expect(send("CLEAR"), "EMERGENCY_CLEARED");
  holdKeys("+-+", 500);
  expect(send("KEYS +-?"), "EMERGENCY_STOP INVALID_KEYS");
  assert(manualMotionIsIdle());
}

void concurrentLink() {
  startVacuum();
  holdKeys("+++", 300, true);
  send("KEYS +++");
  for (unsigned i = 0; i < 3; ++i) {
    send("PUMP KEEP");
    send("HB");  // Neither message renews any keyboard direction.
    advance(100);
  }
  advance(49);
  assert(levels[PANEL_VACUUM_GATE] && manualMotionActiveMask() == 7);
  advance(1);
  expect(send("STATUS"), "EMERGENCY_STOP LINK");
  assert(!levels[PANEL_VACUUM_GATE] && manualMotionIsIdle());
  expect(send("CLEAR"), "EMERGENCY_CLEARED");
  startVacuum();
  holdKeys("+-+", 349);  // Full motion frames alone cannot keep the pump on.
  assert(levels[PANEL_VACUUM_GATE]);
  advance(1);
  assert(!levels[PANEL_VACUUM_GATE] && manualMotionActiveMask() == 7);
  expect(send("?"), "EMERGENCY_STOP RECONNECT");
  assert(manualMotionIsIdle());
}

void filteredTravel() {
  expect(send("STATUS"), "CAP VACUUM_TRAVEL");
  expect(send("VACUUM_FILTER ON"), "VACUUM_FILTER,ON,SET");
  expect(send("VACUUM_TEST ON"), "VACUUM_TEST,OFF,REJECTED");
  startVacuum();
  holdKeys("+00", 750, true);
  const long x = edgePosition[0];
  for (const auto& drive : MANUAL_MOTOR_PINS) {
    levels[drive.alm] = HIGH;
    advance(1);
    expect(send("KEYS +++"), "KEYS_WAIT,+++,+00,1,");
    assert(!manualSafetyHasFault() && levels[PANEL_VACUUM_GATE]);
    levels[drive.alm] = LOW;
    advance(5);
    assert(manualMotionActiveMask() == 1);  // A rejected direction never starts on its own.
  }
  assert(edgePosition[0] > x && !edgeCount[1] && !edgeCount[2]);
  holdKeys("+++", 1400, true);
  assert(manualMotionActiveMask() == 7 && levels[PANEL_VACUUM_GATE]);
  levels[4] = HIGH;
  expect(send("KEYS -0+"), "KEYS_WAIT,-0+,00+,7,");  // Defer reversal, also honor the Y release.
  levels[4] = LOW;
  holdKeys("00+", 1160, true);
  assert(manualMotionActiveMask() == 4 && levels[PANEL_VACUUM_GATE]);
  const auto drop = send("PUMP OFF");
  expect(drop, "TOOL,OFF,VACUUM");
  expect(drop, "ALM HIGH seen X1 (D8) + X2 (D4) + Y (D31) + Z (D25) | ALM latched at end none");
  assert(!levels[PANEL_VACUUM_GATE] && manualMotionActiveMask() == 4);
  expect(send("PUMP ON VACUUM"), "TOOL,REJECTED");
  startVacuum();
  levels[25] = HIGH;
  advance(MANUAL_ALM_DEBOUNCE_MS + 1);
  const auto stopped = send("STATUS");
  expect(stopped, "ALARM_LATCHED Z");
  expect(stopped, "PUMP FAULT VACUUM | ALM HIGH Z (D25) | ALM LATCHED Z (D25)");
  assert(manualMotionIsIdle() && !levels[PANEL_VACUUM_GATE]);
  expect(send("KEYS 00+"), "KEYS_REJECT");
  expect(send("CLEAR"), "CLEAR_REJECTED");
  levels[25] = LOW;
  expect(send("CLEAR"), "EMERGENCY_CLEARED");
  advance(500);
  assert(manualMotionIsIdle() && !levels[PANEL_VACUUM_GATE]);
  expect(send("PUMP ON VACUUM"), "TOOL,REJECTED");

  expect(send("PUMP ARM WATER"), "TOOL,ARMED,WATER");
  expect(send("PUMP ON WATER"), "TOOL,ON,WATER");
  levels[4] = HIGH;
  advance(1);
  expect(send("STATUS"), "PUMP FAULT WATER | ALM HIGH X2 (D4) | ALM LATCHED none");
  assert(!levels[PANEL_WATER_GATE]);
  levels[4] = LOW;
  startVacuum();
  expect(send("VACUUM_FILTER OFF"), "VACUUM_FILTER,OFF,SET");
  assert(!levels[PANEL_VACUUM_GATE]);
}

void filteredLink() {
  expect(send("VACUUM_FILTER ON"), "VACUUM_FILTER,ON,SET");
  startVacuum();
  holdKeys("+++", 349);
  assert(levels[PANEL_VACUUM_GATE]);
  advance(1);
  expect(send("STATUS"), "VACUUM_FILTER,OFF,LINK");
  assert(!levels[PANEL_VACUUM_GATE] && manualMotionActiveMask() == 7);
  holdKeys("000", 1200);
  expect(send("VACUUM_FILTER ON"), "VACUUM_FILTER,ON,SET");
  startVacuum();
  holdKeys("+++", 500, true);
  send("KEYS +++");
  for (unsigned i = 0; i < 4; ++i) {
    expect(send("PUMP KEEP"), "TOOL,ACK");
    advance(i < 3 ? 100 : 50);
  }
  expect(send("STATUS"), "EMERGENCY_STOP LINK");
  assert(manualMotionIsIdle() && !levels[PANEL_VACUUM_GATE]);
  expect(send("VACUUM_FILTER ON"), "VACUUM_FILTER,OFF,REJECTED");
  send("CLEAR");
  send("VACUUM_FILTER ON");
  startVacuum();
  expect(send("?"), "VACUUM_FILTER,OFF,RECONNECT");
  assert(!levels[PANEL_VACUUM_GATE]);
  send("VACUUM_FILTER ON");
  startVacuum();
  holdKeys("+++", 500, true);
  expect(send("!"), "VACUUM_FILTER,OFF,STOP");
  assert(manualMotionIsIdle() && !levels[PANEL_VACUUM_GATE]);
}

void zProfile() {
  expect(send("TEACH Z 0"), "RANGE,Z,ZERO,0,0");
  holdKeys("00+", 4000);
  const long beforeRelease = edgePosition[2];
  holdKeys("000", 310);
  const long brakingSteps = edgePosition[2] - beforeRelease;
  assert(manualMotionIsIdle() && brakingSteps >= 440 && brakingSteps <= 460);
  const long top = edgePosition[2];
  expect(send("TEACH Z 100"), "POSE,START,Z");
  for (unsigned i = 0; i < 40 && !manualMotionIsIdle(); ++i) { send("HB"); advance(100); }
  assert(manualMotionIsIdle() && edgePosition[2] == top / 2);
  send("VACUUM_FILTER ON");
  startVacuum();
  expect(send("GOTO Z 0"), "POSE,START,Z");
  for (unsigned i = 0; i < 7; ++i) { send("HB"); send("PUMP KEEP"); advance(100); }
  const long cruise = edgePosition[2];
  for (unsigned i = 0; i < 5; ++i) { send("HB"); send("PUMP KEEP"); advance(100); }
  assert(edgePosition[2] - cruise == 1800 && levels[PANEL_VACUUM_GATE]);
  for (unsigned i = 0; i < 30 && !manualMotionIsIdle(); ++i) { send("HB"); send("PUMP KEEP"); advance(100); }
  assert(manualMotionIsIdle() && edgePosition[2] == top && levels[PANEL_VACUUM_GATE]);
  send("PUMP OFF");
}

void xyProfile() {
  for (unsigned i = 0; i < 2; ++i) {
    const ManualAxis axis = manualAxisFromChar("XY"[i]);
    const long distance = i == 0 ? 14000 : -14000;
    assert(manualMotionRequestTarget(axis, distance));
    advance(MANUAL_ENABLE_SETTLE_MS + 500);
    // Integral of a 2400 pulses/s² ramp for half a second.
    assert(std::abs(edgePosition[i]) >= 292 && std::abs(edgePosition[i]) <= 311);
    const long cruise = i == 0 ? 3000 : 2500;
    const long brakingDistance = cruise * cruise / 4000;
    bool sawCruise = false, sawEarlyBrake = false;
    for (unsigned n = 0; n < 100 && !manualMotionIsIdle(); ++n) {
      const long from = edgePosition[i];
      const long remaining = std::abs(distance - from);
      advance(100);
      const long edges = std::abs(edgePosition[i] - from);
      if (edges == cruise / 10) sawCruise = true;
      if (remaining >= brakingDistance / 2 && remaining < brakingDistance * 3 / 4) {
        assert(edges > 0 && edges < cruise / 10);
        sawEarlyBrake = true;
      }
    }
    assert(sawCruise && sawEarlyBrake && manualMotionIsIdle());
    assert(edgePosition[i] == distance && edgeCount[i] == 14000);
  }
}

std::array<long, 3> teachHomeRanges() {
  std::array<long, 3> centers{};
  const std::string directions[] = {"-00", "0+0", "00-"};
  for (unsigned i = 0; i < 3; ++i) {
    const std::string axis(1, "XYZ"[i]);
    expect(send("TEACH " + axis + " 0"), "RANGE," + axis + ",ZERO");
    holdKeys(directions[i], 830 + i * 100);
    holdKeys("000", 1200);
    const long end = edgePosition[i];
    centers[i] = (end + (end < 0 ? -1 : 1)) / 2;
    expect(send("TEACH " + axis + " 100"), "POSE,START," + axis + ",");
    const auto mask = 1U << i;
    assert(manualMotionActiveMask() == mask);
    for (unsigned n = 0; n < 40 && !manualMotionIsIdle(); ++n) { send("HB"); advance(100); }
    assert(manualMotionIsIdle() && edgePosition[i] == centers[i]);
    if (i < 2) {
      expect(send("HOME ALL"), "POSITION_REJECT teach both endpoints");
      assert(manualMotionIsIdle());
    }
  }
  return centers;
}

void simultaneousHome() {
  expect(send("STATUS"), "CAP HOME_ALL");
  expect(send("HOME ALL"), "POSITION_REJECT teach both endpoints");
  const auto centers = teachHomeRanges();
  const auto before = edgeCount;
  expect(send("HOME ALL"), "POSE,START,XYZ,");
  assert(manualMotionIsIdle());
  expect(send("STATUS"), "POSE,DONE,XYZ,");
  assert(edgeCount == before);

  holdKeys("+-+", 1150);
  holdKeys("0-+", 700);
  holdKeys("00+", 700);
  holdKeys("000", 1100);
  const auto away = edgePosition;
  const auto edges = edgeCount;
  send("VACUUM_TEST ON");
  expect(send("HOME ALL"), "POSITION_REJECT exit stationary vacuum test");
  send("VACUUM_TEST OFF");
  levels[4] = HIGH;
  expect(send("HOME ALL"), "POSITION_REJECT check motion");
  levels[4] = LOW;
  assert(manualMotionIsIdle() && edgeCount == edges);
  expect(send("HOME ALL"), "POSE,START,XYZ,");
  assert(manualMotionActiveMask() == 7);
  expect(send("HOME ALL"), "POSITION_REJECT check motion");
  expect(send("KEYS +++"), "ERR position or single-axis jog in progress");
  advance(195);
  assert(edgeCount == edges);
  expect(send("HB"), "POSE,LIVE,XYZ,");
  advance(150);
  for (unsigned i = 0; i < 3; ++i) assert(edgeCount[i] > edges[i]);
  bool finishedSeparately = false;
  for (unsigned n = 0; n < 100 && !manualMotionIsIdle(); ++n) {
    expect(send("HB"), "POSE,LIVE,XYZ,");
    advance(50);
    auto mask = manualMotionActiveMask();
    if (mask && mask != 7) finishedSeparately = true;
    for (unsigned i = 0; i < 3; ++i) {
      assert(edgePosition[i] >= std::min(centers[i], away[i]) && edgePosition[i] <= std::max(centers[i], away[i]));
      if (!(mask & (1U << i))) assert(edgePosition[i] == centers[i]);
    }
  }
  expect(send("STATUS"), "POSE,DONE,XYZ,");
  assert(finishedSeparately && manualMotionIsIdle() && edgePosition == centers);
  for (unsigned i = 0; i < 3; ++i)
    assert(edgeCount[i] - edges[i] == static_cast<unsigned long>(std::abs(away[i] - centers[i])));
}

void stoppedHome() {
  const auto centers = teachHomeRanges();
  holdKeys("-0+", 1700);
  holdKeys("000", 1200);
  expect(send("HOME ALL"), "POSE,START,XYZ,");
  assert(manualMotionActiveMask() == 5);  // Y was already centered.
  const auto yEdges = edgeCount[1];
  for (unsigned i = 0; i < 5; ++i) { send("HB"); advance(100); }
  send("RELEASE");
  for (unsigned i = 0; i < 20 && !manualMotionIsIdle(); ++i) { send("RELEASE"); advance(100); }
  const auto cancelled = send("STATUS");
  expect(cancelled, "POSE,CANCELLED,XYZ,");
  expect(cancelled, "RANGE,X,READY");
  assert(manualMotionIsIdle() && edgePosition != centers);
  const auto released = edgeCount;
  advance(600);
  assert(edgeCount == released);
  expect(send("HOME ALL"), "POSE,START,XYZ,");
  advance(349);
  assert(manualMotionActiveMask() == 5);
  advance(1);
  const auto link = send("STATUS");
  expect(link, "EMERGENCY_STOP LINK");
  expect(link, "POSE,ABORT,XYZ,");
  expect(link, "RANGE,X,EMPTY");
  expect(link, "RANGE,Z,EMPTY");
  expect(link, "RANGE,Y,READY");
  assert(manualMotionIsIdle() && edgeCount[1] == yEdges);
  send("CLEAR");
  expect(send("HOME ALL"), "POSITION_REJECT teach both endpoints");
}

void homeDriveFault() {
  teachHomeRanges();
  holdKeys("-++", 1400);
  holdKeys("000", 1200);
  startVacuum();
  expect(send("HOME ALL"), "POSE,START,XYZ,");
  for (unsigned i = 0; i < 4; ++i) { send("HB"); send("PUMP KEEP"); advance(100); }
  assert(manualMotionActiveMask() == 7);
  levels[8] = HIGH;
  advance(MANUAL_ALM_DEBOUNCE_MS + 1);
  const auto alarm = send("STATUS");
  expect(alarm, "ALARM_LATCHED X-left");
  expect(alarm, "POSE,ABORT,XYZ,");
  for (const char a : std::string("XYZ")) expect(alarm, std::string("RANGE,") + a + ",EMPTY");
  assert(manualMotionIsIdle() && !levels[PANEL_VACUUM_GATE]);
  expect(send("CLEAR"), "CLEAR_REJECTED");
}

// Place the simulated carriage at an observed manual coordinate before a replay.
// During the pickup itself only the actual timer's rising edges change the pose.
using XYZ = std::array<long, 3>;
constexpr XYZ seederStart{-12860, -3022, 32447}, seederSeat{1137, -7413, -12419};

void placeAt(const XYZ& pose) {
  assert(manualMotionIsIdle());
  edgePosition = pose;
  for (unsigned i = 0; i < 3; ++i) manualMotionSetPosition(manualAxisFromChar("XYZ"[i]), pose[i]);
}

void teachSeederFixture() {
  const XYZ zero{1088, -13058, -14320}, full{-26807, 7013, 79214};
  for (unsigned i = 0; i < 3; ++i) {
    const std::string axis(1, "XYZ"[i]);
    placeAt(zero);
    expect(send("TEACH " + axis + " 0"), "RANGE," + axis + ",ZERO");
    placeAt(full);
    expect(send("TEACH " + axis + " 100"), "POSE,START," + axis);
    for (unsigned n = 0; n < 300 && !manualMotionIsIdle(); ++n) { send("HB"); advance(100); }
    assert(manualMotionIsIdle() && edgePosition[i] == seederStart[i]);
  }
}

void saveAndStartPickup(const XYZ& dock) {
  placeAt(dock);
  const auto before = edgeCount;
  expect(send("SEEDER SET"), "SEEDER_DOCK,READY");
  assert(edgeCount == before && !manualMotionActiveMask());
  placeAt(seederStart);
  const auto start = send("SEEDER START");
  expect(start, "POSE,PHASE,ALIGN_XY");
  expect(start, "POSE,START,SEEDER");
}

void seederPickup() {
  expect(send("STATUS"), "CAP SEEDER_PICKUP");
  expect(send("SEEDER START"), "POSITION_REJECT");
  teachSeederFixture();
  const XYZ seats[] = {{976, -7565, -12054}, {1068, -7507, -11970}, seederSeat};
  for (auto dock : seats) {
    saveAndStartPickup(dock);
    const auto before = edgeCount;
    expect(send("PUMP ARM VACUUM"), "SEEDER_BUSY");
    expect(send("PUMP ON WATER"), "SEEDER_BUSY");
    expect(send("KEYS ---"), "SEEDER_BUSY");
    expect(send("SEEDER START"), "SEEDER_BUSY");
    std::string phase = "ALIGN_XY";
    bool done = false;
    for (unsigned n = 0; n < 1200 && !done; ++n) {
      const XYZ previous = edgePosition;
      advance(50);
      auto reply = send("HB");
      assert(!levels[PANEL_WATER_GATE] && !levels[PANEL_VACUUM_GATE]);
      if (phase == "ALIGN_XY") assert(edgePosition[2] == seederStart[2]);
      else if (phase == "EXTRACT_X") {
        assert(edgePosition[1] == dock[1] && edgePosition[2] == dock[2]);
        assert(previous[0] - edgePosition[0] >= 0 && previous[0] - edgePosition[0] <= 41);
      } else {
        assert(edgePosition[0] == dock[0] && edgePosition[1] == dock[1]);
        if (phase == "SEAT_Z") assert(previous[2] - edgePosition[2] >= 0 && previous[2] - edgePosition[2] <= 26);
      }
      if (reply.find("PHASE,APPROACH_Z") != std::string::npos) {
        assert(phase == "ALIGN_XY" && edgePosition[0] == dock[0] && edgePosition[1] == dock[1]);
        phase = "APPROACH_Z";
      }
      if (reply.find("PHASE,SEAT_Z") != std::string::npos) {
        assert(phase == "APPROACH_Z" && edgePosition[2] == dock[2] + 3000);
        phase = "SEAT_Z";
      }
      if (reply.find("PHASE,EXTRACT_X") != std::string::npos) {
        assert(phase == "SEAT_Z" && edgePosition == dock);
        phase = "EXTRACT_X";
      }
      done = reply.find("POSE,DONE,SEEDER") != std::string::npos;
    }
    assert(phase == "EXTRACT_X" && done && manualMotionIsIdle());
    XYZ end{dock[0] - 3806, dock[1], dock[2]};
    assert(edgePosition == end);
    for (unsigned i = 0; i < 3; ++i) {
      const unsigned long distance = std::abs(dock[i] - seederStart[i]) + (i == 0 ? 3806 : 0);
      assert(edgeCount[i] - before[i] == distance);
    }
  }
}

void stopSeeder(const std::string& how, const std::string& phase) {
  teachSeederFixture();
  saveAndStartPickup(seederSeat);
  bool reached = phase == "ALIGN_XY";
  for (unsigned n = 0; n < 1000 && !reached; ++n) {
    advance(50);
    reached = send("HB").find("PHASE," + phase) != std::string::npos;
  }
  assert(reached);
  for (unsigned n = 0; n < 4; ++n) { send("HB"); advance(90); }
  std::string result;
  if (how == "brake") {
    result = send("RELEASE");
    for (unsigned n = 0; n < 25 && !manualMotionIsIdle(); ++n) { advance(80); result += send("RELEASE"); }
    expect(result, "POSE,CANCELLED,SEEDER");
  } else {
    if (how == "stop") result = send("!");
    else if (how == "alarm") { levels[4] = HIGH; advance(8); }
    else advance(360);
    result += send("STATUS");
    expect(result, "POSE,ABORT,SEEDER");
    expect(result, "SEEDER_DOCK,EMPTY");
    assert(manualSafetyHasFault());
    levels[4] = LOW;
    expect(send("CLEAR"), "EMERGENCY_CLEARED");
  }
  assert(manualMotionIsIdle());
  const auto stopped = edgeCount;
  advance(1500);
  assert(edgeCount == stopped && result.find("POSE,DONE,SEEDER") == std::string::npos);
}

void seederReferenceGuards() {
  teachSeederFixture();
  placeAt(seederStart);
  expect(send("SEEDER START"), "POSITION_REJECT");
  expect(send("SEEDER SET"), "POSITION_REJECT check seated XYZ");
  placeAt({-26000, -7413, -12419});
  expect(send("SEEDER SET"), "POSITION_REJECT check seated XYZ");
  placeAt(seederSeat);
  expect(send("PUMP ARM WATER"), "TOOL,ARMED,WATER");
  expect(send("SEEDER SET"), "POSITION_REJECT");
  send("PUMP OFF");
  expect(send("SEEDER SET"), "SEEDER_DOCK,READY");
  expect(send("SEEDER START"), "POSITION_REJECT");
  placeAt(seederStart);
  levels[4] = HIGH;
  expect(send("SEEDER START"), "POSITION_REJECT");
  levels[4] = LOW;
  startVacuum();
  expect(send("SEEDER START"), "POSITION_REJECT");
  send("PUMP OFF");
  expect(send("?"), "SEEDER_DOCK,EMPTY");
  expect(send("SEEDER START"), "POSITION_REJECT");
  placeAt(seederSeat);
  expect(send("SEEDER SET"), "SEEDER_DOCK,READY");
  expect(send("TEACH Y 0"), "SEEDER_DOCK,EMPTY");
  expect(send("SEEDER START"), "POSITION_REJECT");
  assert(manualMotionIsIdle());
}

// Identical physical points to the recorded tool trial, with Z taught top-to-bottom.
constexpr XYZ plantSeed{-340, 8028, 9391}, plantDock{259, 29, -1190};
constexpr XYZ testDrop{-16304, 2958, 998};
constexpr long clearZ = 24542;

void teachPlantFixture(const XYZ& first = {-27346, -4978, 64902}, const XYZ& other = {259, 14862, -2365},
                       const XYZ& dock = plantDock, const XYZ& seed = plantSeed) {
  for (unsigned i = 0; i < 3; ++i) {
    const std::string axis(1, "XYZ"[i]);
    placeAt(first);
    expect(send("TEACH " + axis + " 0"), "RANGE," + axis + ",ZERO");
    placeAt(other);
    expect(send("TEACH " + axis + " 100"), "POSE,START," + axis);
    for (unsigned n = 0; n < 600 && !manualMotionIsIdle(); ++n) { send("HB"); advance(100); }
    assert(manualMotionIsIdle() && !manualSafetyHasFault());
  }
  placeAt(dock);
  expect(send("SEEDER SET"), "SEEDER_DOCK,READY");
  placeAt(seed);
}

void teachPlant() {
  teachPlantFixture();
  startVacuum();
  expect(send("PUMP OFF"), "TOOL,OFF,VACUUM");
  const auto held = edgeCount;
  expect(send("SEED SET"), "SEED_POINT,SAVED,-340,8028,9391");
  assert(edgeCount == held && !levels[PANEL_VACUUM_GATE]);
}

void plantRun(const std::string& origin) {
  teachPlant();
  const bool fetch = origin == "parked";
  const bool staged = origin == "staged";
  if (origin != "at-seed") placeAt({-9100, 4300, origin == "above" ? 44542L : 16420L});
  const char* command = staged ? "PLANT PICK" : fetch ? "PLANT PARKED" : "PLANT ATTACHED";
  auto log = send(command);
  expect(log, "POSE,START,PLANT");
  const auto firstPhase = fetch ? "CLEAR_TO_TOOL" : origin == "at-seed" ? "VACUUM_PICK" : "CLEAR_TO_SEED";
  expect(log, std::string("POSE,PHASE,") + firstPhase);
  const auto earlyDelivery = send("PLANT DELIVER");
  expect(earlyDelivery, "DELIVERY_REJECT");
  log += earlyDelivery;
  bool holding = false, done = false;
  for (unsigned n = 0; n < 13000 && !done; ++n) {
    const bool suction = levels[PANEL_VACUUM_GATE];
    advance(40);
    std::string reply = send("HB");
    if (levels[PANEL_VACUUM_GATE]) reply += send("PUMP KEEP");
    if (suction != bool(levels[PANEL_VACUUM_GATE]))
      assert(edgePosition == (suction ? testDrop : plantSeed));
    assert(!manualSafetyHasFault() && !levels[PANEL_WATER_GATE]);
    if (reply.find("POSE,PHASE,SEED_HELD") != std::string::npos) {
      assert(staged && !holding && !manualMotionActiveMask());
      assert((edgePosition == XYZ{plantSeed[0], plantSeed[1], clearZ}));
      holding = true;
      const auto before = edgeCount;
      for (unsigned i = 0; i < 25; ++i) {
        send("HB"); send("PUMP KEEP"); advance(100);
        assert(edgeCount == before && levels[PANEL_VACUUM_GATE]);
      }
      expect(send("PLANT PARKED"), "SEEDER_BUSY");
      reply += send("PLANT DELIVER");
      expect(reply, "POSE,PHASE,DELIVERY_ACCEPTED");
      const auto duplicate = send("PLANT DELIVER");
      expect(duplicate, "DELIVERY_REJECT");
      reply += duplicate;
    }
    done = reply.find("POSE,DONE,PLANT") != std::string::npos;
    log += reply;
  }
  assert(done && holding == staged);
  if (fetch) {
    expect(log, "POSE,PHASE,ALIGN_XY,,-9100,4300,24542");
    expect(log, "POSE,PHASE,CLEAR_TO_SEED,,-3547,29,-1190");
  } else assert(log.find("POSE,PHASE,ALIGN_XY") == std::string::npos);
  if (origin == "above") {
    expect(log, "POSE,PHASE,OVER_SEED,,-9100,4300,44542");
    expect(log, "POSE,PHASE,APPROACH_SEED,,-340,8028,44542");
  } else if (origin != "at-seed") {
    expect(log, "POSE,PHASE,APPROACH_SEED,,-340,8028,24542");
  }
  const char* ordered[] = {"POSE,PHASE,LIFT_WITH_SEED,,-340,8028,9391", "POSE,PHASE,MOVE_TO_DROP_X,,-340,8028,24542",
    "POSE,PHASE,MOVE_TO_DROP_Y,,-16304,8028,24542", "POSE,PHASE,REACH_DROP,,-16304,2958,24542",
    "TOOL,OFF,VACUUM", ",-16304,2958,998,DROP",
    "POSE,PHASE,CLEAR_TO_DOCK,,-16304,2958,998", "POSE,PHASE,OVER_SOCKET_ENTRY,,-16304,2958,24542",
    "POSE,PHASE,APPROACH_SOCKET,,-3547,29,24542", "POSE,PHASE,SLIDE_TOOL_IN,,-3547,29,-1190",
    "POSE,PHASE,WITHDRAW_MOUNT,,259,29,-1190", "POSE,DONE,PLANT,,259,29,24542"};
  size_t offset = 0;
  for (const char* message : ordered) {
    const size_t found = log.find(message, offset);
    if (found == std::string::npos) { std::cerr << "Missing phase " << message; std::abort(); }
    offset = found + std::string(message).size();
  }
  assert((edgePosition == XYZ{plantDock[0], plantDock[1], clearZ}));
  assert(manualMotionIsIdle() && !panelPumpSelected());
  const auto before = edgeCount;
  advance(800);
  assert(edgeCount == before);
}

void checkStationaryDwell(bool vacuumOn, const char* nextPhase) {
  const auto before = edgeCount;
  for (unsigned ms = 0; ms < 1500; ++ms) {
    if (ms % 100 == 0) {
      send("HB");
      if (vacuumOn) send("PUMP KEEP");
    }
    assert(bool(levels[PANEL_VACUUM_GATE]) == vacuumOn);
    assert(manualMotionIsIdle() && edgeCount == before);
    advance(1);
  }
  expect(send("HB"), nextPhase);
  assert(edgeCount == before);
}

void plantDropTiming() {
  teachPlant();
  expect(send("PLANT ATTACHED"), "PHASE,VACUUM_PICK");
  checkStationaryDwell(true, "PHASE,LIFT_WITH_SEED");

  // Compare two 100-pulse intervals in the last part of the descent.
  unsigned cruiseMs = 0, brakingMs = 0;
  for (unsigned ms = 0; levels[PANEL_VACUUM_GATE] && ms < 120000; ++ms) {
    if (ms % 100 == 0) { send("HB"); send("PUMP KEEP"); }
    advance(1);
    if (edgePosition[0] != testDrop[0] || edgePosition[1] != testDrop[1]) continue;
    const long remaining = edgePosition[2] - testDrop[2];
    if (remaining > 1000 && remaining <= 1100) ++cruiseMs;
    if (remaining > 0 && remaining <= 100) ++brakingMs;
  }
  assert(edgePosition == testDrop && !levels[PANEL_VACUUM_GATE]);
  assert(cruiseMs > 0 && cruiseMs < 100 && brakingMs > cruiseMs);
  checkStationaryDwell(false, "PHASE,CLEAR_TO_DOCK");
  send("!");
}

void plantInterruption(const std::string& why) {
  teachPlant();
  const bool held = why == "held-release" || why == "held-link";
  expect(send(held ? "PLANT PICK" : "PLANT ATTACHED"), "TOOL,ON,VACUUM");
  if (held) {
    std::string reply;
    for (unsigned i = 0; i < 500 && reply.find("SEED_HELD") == std::string::npos; ++i) {
      advance(80); reply = send("HB"); send("PUMP KEEP");
    }
    expect(reply, "SEED_HELD");
    assert(manualMotionIsIdle() && levels[PANEL_VACUUM_GATE]);
  } else {
    for (unsigned i = 0; i < 20; ++i) { send("PUMP KEEP"); send("HB"); advance(100); }
    assert(manualMotionActiveMask() == 4 && levels[PANEL_VACUUM_GATE]);
  }
  std::string log;
  const bool brake = why == "brake" || why == "held-release";
  if (brake) log = send("RELEASE");
  else if (why == "stop") log = send("!");
  else if (why == "fault") levels[4] = HIGH;
  if (brake || why == "stop") assert(!levels[PANEL_VACUUM_GATE]);
  for (unsigned i = 0; i < 40; ++i) {
    if (why == "pump-link" || why == "held-link") log += send("HB");
    if (why == "motion-link") log += send("PUMP KEEP");
    if (brake) log += send("RELEASE");
    advance(60);
  }
  log += send("STATUS");
  expect(log, brake ? "POSE,CANCELLED,PLANT" : "POSE,ABORT,PLANT");
  assert(manualMotionIsIdle() && !levels[PANEL_VACUUM_GATE] && !levels[PANEL_WATER_GATE]);
  assert(log.find("POSE,DONE,PLANT") == std::string::npos);
  if (why == "fault") expect(send("CLEAR"), "CLEAR_REJECTED");
  levels[4] = LOW;
  send("CLEAR");
  const auto before = edgeCount;
  expect(send("PLANT DELIVER"), "DELIVERY_REJECT");
  advance(1200);
  assert(edgeCount == before && !panelPumpSelected());
}

void plantGuards() {
  expect(send("PLANT PARKED"), "POSITION_REJECT");
  teachPlantFixture({-27346, -4978, -2365}, {259, 14862, 64902});
  const auto before = edgeCount;
  expect(send("PLANT PICK"), "POSITION_REJECT save the seated dock and seed pickup first");
  assert(edgeCount == before && !panelPumpSelected());
  expect(send("SEED SET"), "SEED_POINT,SAVED");
  placeAt(plantDock);
  expect(send("PLANT PARKED"), "POSITION_REJECT move the mount clear");
  placeAt(plantSeed);
  startVacuum();
  expect(send("PLANT ATTACHED"), "POSITION_REJECT");
  send("PUMP OFF");
  expect(send("TEACH Z 0"), "SEED_POINT,EMPTY");
  expect(send("PLANT PARKED"), "POSITION_REJECT");
  assert(manualMotionIsIdle());
}

void plantNewLimits() {
  teachPlant();
  expect(send("?"), "SEED_POINT,EMPTY");
  teachPlantFixture({1360, -4292, 67380}, {-30360, 15427, -3297});
  expect(send("SEED SET"), "SEED_POINT,SAVED");
  expect(send("PLANT ATTACHED"), "POSE,START,PLANT");
  bool released = false;
  for (unsigned i = 0; i < 3500 && !released; ++i) {
    advance(50);
    const auto status = send("HB");
    if (levels[PANEL_VACUUM_GATE]) send("PUMP KEEP");
    if (status.find("MOVE_TO_DROP_X") != std::string::npos) assert(edgePosition[2] == 24974);
    if (status.find("TOOL,OFF,VACUUM") != std::string::npos) {
      assert((edgePosition == XYZ{-11328, 3596, 237}));
      released = true;
    }
  }
  assert(released);
  send("!");
}

// Replay the operator's stored ranges, dock, nozzle point and post-extraction pose.
void plantEitherZEndFirst(bool bedFirst) {
  const XYZ dock{802, -7835, -11187}, seed{129, 254, -289};
  teachPlantFixture({802, 6941, bedFirst ? -11633L : 68993L},
                    {-26599, -12848, bedFirst ? 68993L : -11633L}, dock, seed);
  const auto ranges = send("STATUS");
  expect(ranges, "CAP Z_DEPTH_PERCENT");
  expect(ranges, "RANGE,X,READY,802,-26599");
  expect(ranges, "RANGE,Y,READY,6941,-12848");
  expect(ranges, "RANGE,Z,READY,68993,-11633");
  startVacuum();
  send("PUMP OFF");
  expect(send("SEED SET"), "SEED_POINT,SAVED,129,254,-289");
  placeAt({-3004, -7835, -11187});
  expect(send("PLANT PICK"), "POSE,START,PLANT");
  bool held = false, aligned = false, released = false, done = false;
  for (unsigned i = 0; i < 4000 && !done; ++i) {
    advance(50);
    auto log = send("HB");
    if (levels[PANEL_VACUUM_GATE]) log += send("PUMP KEEP");
    if (log.find("PHASE,SEED_HELD") != std::string::npos) {
      assert(levels[PANEL_VACUUM_GATE] && (edgePosition == XYZ{129, 254, 20617}));
      held = true;
      expect(send("PLANT DELIVER"), "PHASE,DELIVERY_ACCEPTED");
    }
    if (log.find("PHASE,REACH_DROP") != std::string::npos) {
      assert(held && (edgePosition == XYZ{-10158, -975, 20617}));
      aligned = true;
    }
    if (log.find("TOOL,OFF,VACUUM") != std::string::npos) {
      assert(aligned && !levels[PANEL_VACUUM_GATE] && (edgePosition == XYZ{-10158, -975, -7602}));
      released = true;
    }
    done = log.find("POSE,DONE,PLANT") != std::string::npos;
  }
  assert(held && aligned && released && done && (edgePosition == XYZ{802, -7835, 20617}));
}

void seedTeach() {
  expect(send("STATUS"), "CAP SEED_WORKFLOW");
  expect(send("SEED SET"), "SEED_POINT,REJECTED");
  teachPlantFixture();
  const auto before = edgeCount;
  expect(send("PUMP ARM VACUUM"), "VACUUM_FILTER,ON,AUTO");
  expect(send("SEED SET"), "SEED_POINT,REJECTED");
  expect(send("PUMP ON VACUUM"), "TOOL,ON,VACUUM");
  expect(send("SEED SET"), "SEED_POINT,REJECTED");
  send("PUMP OFF");
  expect(send("SEED SET"), "SEED_POINT,SAVED,-340,8028,9391");
  assert(edgeCount == before && !levels[PANEL_VACUUM_GATE] && !levels[PANEL_WATER_GATE]);
  expect(send("STATUS"), "SEED_POINT,READY,-340,8028,9391");
  placeAt({300, 8028, 9391});
  expect(send("SEED SET"), "SEED_POINT,OUTSIDE_TRAVEL");
  expect(send("STATUS"), "SEED_POINT,READY,-340,8028,9391");
  send("KEYS -00"); advance(250); send("KEYS -00");
  expect(send("SEED SET"), "SEED_POINT,REJECTED");
  holdKeys("000", 1200, false);
  placeAt(plantSeed);
  expect(send("PUMP ARM WATER"), "TOOL,ARMED,WATER");
  expect(send("SEED SET"), "SEED_POINT,REJECTED");
  send("PUMP OFF");
  levels[4] = HIGH;
  advance(MANUAL_ALM_DEBOUNCE_MS + 2);
  expect(send("SEED SET"), "SEED_POINT,REJECTED");
  expect(send("STATUS"), "SEED_POINT,EMPTY");
  assert(!levels[PANEL_VACUUM_GATE] && manualSafetyHasFault());
  levels[4] = LOW;
  send("CLEAR");
  teachPlant();
  expect(send("?"), "SEED_POINT,EMPTY");
  expect(send("PLANT PARKED"), "POSITION_REJECT");
}

void worldGarden(bool breakLink) {
  const std::string route = "WORLD PLANT 500 5000 -2000 -3000 6500 -2600 -2467 8125 -4000 1000 250 400";
  expect(send("WORLD?"), "AGRIGANTRY-PANEL-WORLD-v1");
  expect(send("WORLD OPEN"), "WORLD_OPEN");
  const auto initial = edgeCount;
  expect(sendWire(route), "invalid world command checksum");
  expect(sendWire(route + "*0000"), "invalid world command checksum");
  expect(send(route), "POSITION_REJECT");
  placeAt({1000, 2000, 3000});
  expect(send("WORLD REF -8000 10000 -14000"), "POSE,REFERENCE");
  expect(send("WORLD STATE"), "RANGE,X,READY,1000,-7000");
  expect(send("WORLD STATE"), "WORLD_STATE,0,0,0,0,1000,2000,3000");
  expect(send(route + " 99"), "POSITION_REJECT");
  expect(send("WORLD PLANT 500 5000 -2000 -3000 6500 -2600 -2467 8125 -4000 1000 9999 400"), "POSITION_REJECT");
  expect(send("WORLD SHIFT X 1000"), "POSITION_REJECT");  // Already at the high raw X end.
  expect(send("WORLD GOTO Z -90000"), "POSITION_REJECT");
  assert(edgeCount == initial && !panelPumpSelected());
  expect(send(route), "POSE,START,PLANT");
  expect(send(route), "POSITION_REJECT");
  bool picked = false, released = false, done = false;
  std::string log;
  for (unsigned i = 0; i < 4000 && !done; ++i) {
    const bool suction = levels[PANEL_VACUUM_GATE];
    advance(40);
    auto reply = send("HB");
    if (levels[PANEL_VACUUM_GATE]) reply += send("PUMP KEEP");
    if (!suction && levels[PANEL_VACUUM_GATE]) {
      assert((edgePosition == XYZ{-3000,6500,-2600}));
      picked = true;
      if (breakLink) {
        advance(500);
        assert(manualSafetyHasFault() && manualMotionIsIdle() && !levels[PANEL_VACUUM_GATE]);
        expect(send("HB"), "POSE,ABORT,PLANT");
        expect(send("WORLD STATE"), "RANGE,Z,EMPTY");
        return;
      }
    }
    if (suction && !levels[PANEL_VACUUM_GATE]) {
      assert((edgePosition == XYZ{-2467,8125,-4000}));
      released = true;
    }
    assert(!levels[PANEL_WATER_GATE] && !manualSafetyHasFault());
    log += reply;
    done = reply.find("POSE,DONE,PLANT") != std::string::npos;
  }
  assert(done && picked && released && (edgePosition == XYZ{500,5000,1000}));
  expect(log, "POSE,PHASE,CLEAR_TO_SEED,,750,5000,-2000");  // Positive signed extraction.
  expect(log, "POSE,PHASE,REACH_DROP,,-2467,8125,1000");
  expect(log, "POSE,PHASE,OVER_SOCKET_ENTRY,,-2467,8125,1000");
  expect(send("WORLD OPEN"), "WORLD_OPEN");
  expect(send(route), "POSITION_REJECT");  // Reconnect cannot reuse the previous zero.
}

void metricWaterTool() {
  expect(send("WORLD OPEN"), "WORLD_OPEN");
  placeAt({1000,2000,3000});
  send("WORLD REF -8000 10000 -14000");
  const std::string dock = " 250 6200 -3400 2000 -300 280";
  std::string log;
  for (const auto action : {"PICK", "PARK"}) {
    expect(send(std::string("WORLD ") + action + dock), "POSE,START,TOOL");
    bool done = false;
    for (unsigned n = 0; n < 5000 && !done; ++n) {
      advance(25);
      const auto reply = send("HB");
      log += reply;
      done = reply.find("POSE,DONE,TOOL") != std::string::npos;
      assert(!manualSafetyHasFault() && !panelPumpSelected());
      assert(!levels[PANEL_VACUUM_GATE] && !levels[PANEL_WATER_GATE]);
    }
    assert(done);
    assert((edgePosition == XYZ{action[1] == 'I' ? -50L : 250L,6200,2000}));
  }
  expect(log, "POSE,PHASE,LIFT_TOOL,,-50,6200,-3400");
  expect(log, "POSE,PHASE,REACH_SOCKET,,-50,6200,-3120");
  expect(log, "POSE,PHASE,WITHDRAW_MOUNT,,250,6200,-3400");
}

void sustainedAlarmDuringSowing() {
  send("WORLD OPEN");
  placeAt({1000,2000,3000});
  send("WORLD REF -8000 10000 -14000");
  placeAt({-3000,6500,-2600});
  const std::string prefix = "WORLD SOW 500 5000 -2000 -3000 6500 -2600 -2467 8125 ";
  expect(send(prefix + "1000 1000 250 400"), "POSITION_REJECT");
  assert(!levels[PANEL_VACUUM_GATE]);
  expect(send(prefix + "-4000 1000 250 400"), "TOOL,ON,VACUUM");
  for (unsigned n = 0; n < 20; ++n) {
    send("HB");
    send("PUMP KEEP");
    advance(80);
  }
  assert(levels[PANEL_VACUUM_GATE] == HIGH);
  levels[4] = HIGH;
  advance(MANUAL_ALM_DEBOUNCE_MS + 2);
  auto result = send("WORLD STATE");
  expect(result, "ALARM_LATCHED X-right");
  expect(result, "POSE,ABORT,PLANT");
  expect(result, "RANGE,Z,EMPTY");
  assert(result.find(",DROP\n") == std::string::npos);
  assert(manualSafetyHasFault() && manualMotionIsIdle() && !levels[PANEL_VACUUM_GATE]);
}

int main(int argc, char** argv) {
  assert(argc == 2);
  setup();
  if (std::string(argv[1]) == "serial-replay") {
    // A host test can use actual command parsing, step edges and pump gates.
    placeAt({1000,2000,3000});
    replayGateTrace = true;
    std::string command;
    while (std::getline(std::cin, command)) {
      if (command == "#tick") {
        advance(80);
        std::cout << Serial.output.str();
        Serial.output.str("");
      } else if (command == "#held-noise") {
        assert(levels[PANEL_VACUUM_GATE] == HIGH);
        injectShortAlarms = true;
        alarmReads = 0;
        for (unsigned i = 0; i < 24; ++i) loop();
        injectShortAlarms = false;
        assert(alarmReads > 4 && levels[PANEL_VACUUM_GATE] == HIGH && !manualSafetyHasFault());
        std::cout << Serial.output.str();
        Serial.output.str("");
      } else {
        std::cout << sendWire(command);
      }
      std::cout << "#end" << std::endl;
    }
    return 0;
  }
  expect(send("VACUUM_TEST ON"), "ERR identify this boot");
  expect(send("?"), "AGRIGANTRY-PANEL-JOG-v4");
  expect(send("STATUS"), "VACUUM_TEST,OFF,STATUS");
  assert(!levels[PANEL_VACUUM_GATE] && !levels[PANEL_WATER_GATE]);
  const std::string test = argv[1];
  if (test == "world-garden" || test == "world-link") worldGarden(test == "world-link");
  else if (test == "world-water") metricWaterTool();
  else if (test == "sow-alarm") sustainedAlarmDuringSowing();
  else if (test == "hold") longHold();
  else if (test == "guards") commandGuards();
  else if (test == "stops") overlappingStops();
  else if (test == "link") lostLink();
  else if (test == "multi-vacuum") concurrentJog("VACUUM");
  else if (test == "multi-water") concurrentJog("WATER");
  else if (test == "multi-stops") concurrentStops();
  else if (test == "multi-link") concurrentLink();
  else if (test == "filtered-travel") filteredTravel();
  else if (test == "filtered-link") filteredLink();
  else if (test == "z-profile") zProfile();
  else if (test == "xy-profile") xyProfile();
  else if (test == "seed-teach") seedTeach();
  else if (test == "plant-guards") plantGuards();
  else if (test == "plant-drop-timing") plantDropTiming();
  else if (test == "plant-new-limits") plantNewLimits();
  else if (test == "plant-z-bed-first") plantEitherZEndFirst(true);
  else if (test == "plant-z-top-first") plantEitherZEndFirst(false);
  else if (test.compare(0, 10, "plant-run-") == 0) plantRun(test.substr(10));
  else if (test.compare(0, 16, "plant-interrupt-") == 0) plantInterruption(test.substr(16));
  else if (test == "home-all") simultaneousHome();
  else if (test == "home-stop") stoppedHome();
  else if (test == "home-fault") homeDriveFault();
  else if (test == "seeder") seederPickup();
  else if (test == "seeder-guards") seederReferenceGuards();
  else if (test == "seeder-stop") stopSeeder("stop", "SEAT_Z");
  else if (test == "seeder-brake") stopSeeder("brake", "EXTRACT_X");
  else if (test == "seeder-link") stopSeeder("link", "ALIGN_XY");
  else if (test == "seeder-alarm") stopSeeder("alarm", "APPROACH_Z");
  else return 2;
  assert(!levels[PANEL_VACUUM_GATE] && !levels[PANEL_WATER_GATE]);
  return 0;
}
