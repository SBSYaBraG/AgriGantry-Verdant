// Manual jog, taught positions and operator-controlled pumps for the printed Mega/iCL panel.
#include <Arduino.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>

#include "ManualMotion.h"
#include "ManualSafety.h"
#include "panel_pump.h"
#include "panel_alarm_trace.h"
#include "panel_frame.h"

namespace {

enum class JogMode { IDLE, DISTANCE, KEY_HELD, KEY_RELEASED, ABSOLUTE, ABS_BRAKING };
enum class SeederLeg { IDLE, CLEAR, ALIGN, APPROACH, SEAT, EXTRACT };
SeederLeg seederLeg = SeederLeg::IDLE;
long seederDock[3] = {};
bool dockTaught = false;
long seedPickup[3] = {};
bool seedTaught = false;
// FETCH reuses the existing tool pickup. Each later stage starts only after
// the preceding target has finished, or after a stationary pump dwell.
enum class PlantStage : uint8_t {
  OFF, FETCH, CLEAR_SEED, OVER_SEED, APPROACH_SEED, AT_SEED, TAKE_SEED,
  CLEAR_CARRY, DROP_X, DROP_Y, AT_DROP, DROP_SEED, CLEAR_RETURN,
  OVER_ENTRY, APPROACH_ENTRY, AT_ENTRY, INSERT, DETACH, CLEAR_END
};
enum class PlantRun { PICK_SEED, PLANT_ATTACHED, PLANT_PARKED };
enum class SeedMode { NORMAL, TRIAL, DRY, SOW_ATTACHED };
SeedMode seedMode = SeedMode::NORMAL;
enum class ToolRun { OFF, PICK, PARK };
ToolRun toolRun = ToolRun::OFF;
PlantStage plantStage = PlantStage::OFF;
bool pauseForDelivery = false;
bool waitingForDelivery = false;
// Actual automation of our system: a running route owns its pulse targets.
// The Pi resolves millimetres and tool reach. The Mega owns admission and motion.
struct PlantPath {
  long dock[3], seed[3], drop[3];
  long clearance, extractX, approachZ;
};
PlantPath path = {};
unsigned long plantDwellStart = 0;
constexpr unsigned long VACUUM_SETTLE_MS = 1500;
// The full seed trial cleared the socket in one -X pull with Y and Z fixed.
constexpr long SEEDER_PULL_PULSES = 3806;
constexpr long SEEDER_APPROACH_PULSES = 3000;
constexpr float SEEDER_SEAT_PPS = 500;
constexpr float SEEDER_PULL_PPS = 800;
enum class Taught : uint8_t { EMPTY, ZERO, BOTH };
struct Travel {
  long zero;
  long full;
  Taught taught;
};
Travel travel[4] = {};
ManualAxis jogAxis = ManualAxis::NONE;
JogMode jogMode = JogMode::IDLE;
long jogSteps = 0;
uint8_t jogMovingAxes = 0;
// Latest full keyboard intent and axes actually enabled (including braking).
constexpr ManualAxis axes[] = {ManualAxis::X, ManualAxis::Y, ManualAxis::Z};
char lastKeys[4] = "000";
uint8_t keyAxes = 0;
unsigned long lastHeartbeat = 0;
bool hostIdentified = false;
bool worldSession = false;
char input[176];  // A complete world-coordinate route arrives in one command.
uint8_t used = 0;
bool discardLine = false;

void printXYZ() {
  long xyz[3];
  manualMotionGetPositions(xyz);
  for (long position : xyz) {
    Serial.print(',');
    Serial.print(position);
  }
  Serial.println();
}

void reportPose(const __FlashStringHelper* event, const char* label, long requested = 0,
                bool hasDistance = true) {
  Serial.print(F("POSE,"));
  Serial.print(event);
  Serial.print(',');
  Serial.print(label);
  Serial.print(',');
  if (hasDistance) Serial.print(requested);
  printXYZ();
}

void reportJog(const __FlashStringHelper* event) {
  const char axis[] = {manualAxisName(jogAxis), '\0'};
  const char* label = jogAxis == ManualAxis::NONE ? "XYZ" : axis;
  if (seederLeg != SeederLeg::IDLE) label = "SEEDER";
  if (plantStage != PlantStage::OFF) label = "PLANT";
  if (toolRun != ToolRun::OFF) label = "TOOL";
  reportPose(event, label, jogSteps, jogMode == JogMode::DISTANCE);
}

void beginJog(JogMode mode, ManualAxis axis, long steps = 0) {
  jogMode = mode;
  jogAxis = axis;
  jogSteps = steps;
  jogMovingAxes = manualMotionActiveMask();
  lastHeartbeat = millis();
  reportJog(F("START"));
}

void reportRange(ManualAxis axis) {
  const Travel& range = travel[static_cast<uint8_t>(axis)];
  Serial.print(F("RANGE,"));
  Serial.print(manualAxisName(axis));
  Serial.print(',');
  Serial.print(range.taught == Taught::BOTH ? F("READY") : range.taught == Taught::ZERO ? F("ZERO") : F("EMPTY"));
  Serial.print(',');
  Serial.print(range.zero);
  Serial.print(',');
  Serial.println(range.full);
}

void invalidateRange(ManualAxis axis) {
  Travel& range = travel[static_cast<uint8_t>(axis)];
  if (range.taught != Taught::EMPTY) {
    range = {};
    reportRange(axis);
  }
}

void reportPoint(const __FlashStringHelper* name, const __FlashStringHelper* state, const long* xyz) {
  Serial.print(name);
  Serial.print(',');
  if (!xyz) {
    Serial.println(F("EMPTY"));
    return;
  }
  Serial.print(state);
  for (uint8_t i = 0; i < 3; ++i) {
    Serial.print(',');
    Serial.print(xyz[i]);
  }
  Serial.println();
}

void reportSeederDock() {
  reportPoint(F("SEEDER_DOCK"), F("READY"), dockTaught ? seederDock : nullptr);
}

void forgetSeederDock() {
  if (dockTaught) {
    dockTaught = false;
    reportSeederDock();
  }
}

void forgetPickupPoints() {
  forgetSeederDock();
  if (seedTaught) {
    seedTaught = false;
    reportPoint(F("SEED_POINT"), F("READY"), nullptr);
  }
}

bool within(const Travel& range, int64_t value);

void saveSeedPickup() {
  // Save the stationary nozzle position after the operator tests and releases suction.
  if (!dockTaught || panelPumpSelected() || panelVacuumTestActive() || manualSafetyHasFault() ||
      !manualSafetyInputsNormal() || jogMode != JogMode::IDLE || !manualMotionIsIdle()) {
    Serial.println(F("SEED_POINT,REJECTED"));
    return;
  }
  for (ManualAxis axis : axes) {
    const Travel& range = travel[static_cast<uint8_t>(axis)];
    if (range.taught != Taught::BOTH || !within(range, manualMotionGetPosition(axis))) {
      Serial.println(F("SEED_POINT,OUTSIDE_TRAVEL"));
      return;
    }
  }
  manualMotionGetPositions(seedPickup);
  seedTaught = true;
  reportPoint(F("SEED_POINT"), F("SAVED"), seedPickup);
}

bool nextSeederLeg() {
  if (manualSafetyHasFault() || !manualSafetyInputsNormal() || panelPumpSelected()) return false;
  const char* label;
  switch (seederLeg) {
    case SeederLeg::IDLE:
    case SeederLeg::CLEAR: {
      const long target[] = {path.dock[0], path.dock[1], manualMotionGetPosition(ManualAxis::Z)};
      if (!manualMotionRequestTargets(target)) return false;
      seederLeg = SeederLeg::ALIGN;
      label = "ALIGN_XY";
      break;
    }
    case SeederLeg::ALIGN:
      if (!manualMotionRequestTarget(ManualAxis::Z, path.dock[2] + path.approachZ)) return false;
      seederLeg = SeederLeg::APPROACH;
      label = "APPROACH_Z";
      break;
    case SeederLeg::APPROACH:
      if (!manualMotionRequestTarget(ManualAxis::Z, path.dock[2], SEEDER_SEAT_PPS)) return false;
      seederLeg = SeederLeg::SEAT;
      label = "SEAT_Z";
      break;
    case SeederLeg::SEAT:
      if (!manualMotionRequestTarget(ManualAxis::X, path.dock[0] + path.extractX, SEEDER_PULL_PPS)) return false;
      seederLeg = SeederLeg::EXTRACT;
      label = "EXTRACT_X";
      break;
    default: return false;
  }
  jogMovingAxes = manualMotionActiveMask();
  reportPose(F("PHASE"), label, 0, false);
  return true;
}

bool startToolPickup(long clearance) {
  long here[3];
  manualMotionGetPositions(here);
  if (memcmp(here, path.dock, sizeof(here)) == 0) return false;
  if (here[2] >= clearance) return nextSeederLeg();  // Keep an already higher mount high until aligned.
  if (!manualMotionRequestTarget(ManualAxis::Z, clearance)) return false;
  seederLeg = SeederLeg::CLEAR;
  reportPose(F("PHASE"), "CLEAR_TO_TOOL", 0, false);
  return true;
}

bool plantNeedsVacuum() {
  return seedMode != SeedMode::DRY && plantStage >= PlantStage::TAKE_SEED && plantStage <= PlantStage::AT_DROP;
}

long approachHeight(long target) {
  const long current = manualMotionGetPosition(ManualAxis::Z);
  const int64_t difference = static_cast<int64_t>(current) - target;
  if (difference > path.approachZ) return target + path.approachZ;
  if (difference < -path.approachZ) return target - path.approachZ;
  return current;
}

bool startPlantAction(PlantStage next, const char*& label) {
  auto moveZ = [&label](const char* name, long target, float speed = 0) {
    label = name;
    return manualMotionRequestTarget(ManualAxis::Z, target, speed);
  };
  if (next == PlantStage::AT_DROP &&
      (manualMotionGetPosition(ManualAxis::X) != path.drop[0] ||
       manualMotionGetPosition(ManualAxis::Y) != path.drop[1])) return false;
  switch (next) {
    case PlantStage::CLEAR_SEED: {
      const long here = manualMotionGetPosition(ManualAxis::Z);
      return moveZ(toolRun == ToolRun::PICK ? "LIFT_TOOL" : "CLEAR_TO_SEED", max(here, path.clearance));
    }
    case PlantStage::CLEAR_CARRY:  return moveZ("LIFT_WITH_SEED", path.clearance);
    case PlantStage::CLEAR_RETURN: return moveZ("CLEAR_TO_DOCK", path.clearance);
    case PlantStage::CLEAR_END:    return moveZ("CLEAR_EMPTY_MOUNT", path.clearance);
    case PlantStage::APPROACH_SEED:
      return moveZ("APPROACH_SEED", approachHeight(path.seed[2]));
    case PlantStage::AT_SEED:
      return moveZ("LOWER_TO_SEED", path.seed[2], SEEDER_SEAT_PPS);
    case PlantStage::AT_DROP:
      return moveZ("REACH_DROP", path.drop[2]);
    case PlantStage::APPROACH_ENTRY:
      return moveZ("APPROACH_SOCKET", path.dock[2] + path.approachZ);
    case PlantStage::AT_ENTRY:
      return moveZ("REACH_SOCKET", path.dock[2], SEEDER_SEAT_PPS);
    case PlantStage::DETACH:
      return moveZ("WITHDRAW_MOUNT", path.dock[2] + path.approachZ, SEEDER_SEAT_PPS);
    case PlantStage::OVER_SEED:
    case PlantStage::OVER_ENTRY: {
      const bool returning = next == PlantStage::OVER_ENTRY;
      const long here = manualMotionGetPosition(ManualAxis::Z);
      if (here < path.clearance || (returning && here != path.clearance)) return false;
      const long xyz[] = {returning ? path.dock[0] + path.extractX : path.seed[0],
                          returning ? path.dock[1] : path.seed[1], here};
      label = returning ? "OVER_SOCKET_ENTRY" : "OVER_SEED";
      return manualMotionRequestTargets(xyz);
    }
    case PlantStage::DROP_X:
      label = "MOVE_TO_DROP_X";
      return manualMotionGetPosition(ManualAxis::Z) == path.clearance &&
             manualMotionRequestTarget(ManualAxis::X, path.drop[0]);
    case PlantStage::DROP_Y:
      label = "MOVE_TO_DROP_Y";
      return manualMotionGetPosition(ManualAxis::Z) == path.clearance &&
             manualMotionGetPosition(ManualAxis::X) == path.drop[0] &&
             manualMotionRequestTarget(ManualAxis::Y, path.drop[1]);
    case PlantStage::INSERT:
      label = "SLIDE_TOOL_IN";
      return manualMotionRequestTarget(ManualAxis::X, path.dock[0], SEEDER_PULL_PPS);
    case PlantStage::TAKE_SEED:
      if (seedMode == SeedMode::DRY) {
        label = "DRY_PICK";
        plantDwellStart = millis();
        return !panelPumpSelected();
      }
      label = "VACUUM_PICK";
      panelPumpCommand("ARM VACUUM");
      if (panelPumpSelected()) panelPumpCommand("ON VACUUM");
      plantDwellStart = millis();
      return panelVacuumRunning();
    case PlantStage::DROP_SEED:
      for (uint8_t i = 0; i < 3; ++i) {
        if (manualMotionGetPosition(axes[i]) != path.drop[i]) return false;
      }
      if (seedMode == SeedMode::DRY) {
        label = "DRY_DROP";
        plantDwellStart = millis();
        return !panelPumpSelected();
      }
      if (!panelVacuumRunning()) return false;
      label = "RELEASE_SEED";
      panelPumpOff(F("DROP"));
      plantDwellStart = millis();
      return !panelPumpSelected();
    default: return false;
  }
}

bool nextPlantStage() {
  const PlantStage next = static_cast<PlantStage>(static_cast<uint8_t>(plantStage) + 1);
  const char* label = nullptr;
  if (!startPlantAction(next, label)) return false;
  plantStage = next;
  jogMovingAxes = manualMotionActiveMask();
  reportPose(F("PHASE"), label, 0, false);
  return true;
}

void completeJog() {
  const __FlashStringHelper* endReason = F("PLANT_END");
  if (keyAxes) {
    if (manualSafetyHasFault()) {
      for (uint8_t i = 0; i < 3; ++i) {
        if (keyAxes & (1U << i)) invalidateRange(axes[i]);
      }
      reportPose(F("ABORT"), "KEYS", 0, false);
    }
    keyAxes = manualMotionActiveMask();
    if (!keyAxes) strcpy(lastKeys, "000");
  }
  if (jogMode == JogMode::IDLE) return;
  if (!manualMotionIsIdle()) {
    jogMovingAxes = manualMotionActiveMask();
    return;
  }
  if (manualSafetyHasFault()) {
    for (uint8_t i = 0; i < 3; ++i) {
      if (jogMovingAxes & (1U << i)) invalidateRange(axes[i]);
    }
    reportJog(F("ABORT"));
  } else if (jogMode == JogMode::ABS_BRAKING) {
    reportJog(F("CANCELLED"));
  } else if (seederLeg != SeederLeg::IDLE && seederLeg != SeederLeg::EXTRACT) {
    if (manualMotionLastTargetReached() && nextSeederLeg()) return;
    manualSafetyEmergencyStop(F("SEEDER_TRANSITION"));
    reportJog(F("ABORT"));
  } else if (plantStage != PlantStage::OFF) {
    seederLeg = SeederLeg::IDLE;
    const bool dwell = plantStage == PlantStage::TAKE_SEED || plantStage == PlantStage::DROP_SEED;
    if (dwell && millis() - plantDwellStart < VACUUM_SETTLE_MS) return;
    // A vacuum transient can start between two reads of the same ALM pin.
    // Make the wait/abort decision from one sample. manualSafetyPoll still
    // latches sustained highs on every loop, including while holding a seed.
    const bool alarmsNormal = manualSafetyInputsNormal();
    if (!alarmsNormal && panelVacuumFilterRunning()) return;
    if ((dwell || manualMotionLastTargetReached()) && alarmsNormal) {
      if (plantStage == PlantStage::CLEAR_CARRY && pauseForDelivery) {
        if (!waitingForDelivery) {
          waitingForDelivery = true;
          reportPose(F("PHASE"), "SEED_HELD", 0, false);
        }
        return;
      }
      if (plantStage == PlantStage::CLEAR_END || (toolRun == ToolRun::PICK && plantStage == PlantStage::CLEAR_SEED) ||
          ((seedMode == SeedMode::TRIAL || seedMode == SeedMode::SOW_ATTACHED) &&
           plantStage == PlantStage::CLEAR_RETURN)) {
        reportJog(F("DONE"));
      } else if (nextPlantStage()) {
        return;
      } else {
        endReason = F("PLANT_TRANSITION");
        manualSafetyEmergencyStop(endReason);
        reportJog(F("ABORT"));
      }
    } else {
      endReason = alarmsNormal ? F("PLANT_TARGET_MISSED") : F("PLANT_RAW_ALARM");
      manualSafetyEmergencyStop(endReason);
      reportJog(F("ABORT"));
    }
  } else {
    reportJog(jogMode == JogMode::KEY_RELEASED || manualMotionLastTargetReached() ? F("DONE") : F("ABORT"));
  }
  // After an interrupted world move, establish a fresh physical reference.
  // This panel reports generated STEP pulses and cannot measure displaced axes.
  if (worldSession && manualSafetyHasFault()) {
    for (ManualAxis axis : axes) invalidateRange(axis);
  }
  jogMode = JogMode::IDLE;
  jogAxis = ManualAxis::NONE;
  seederLeg = SeederLeg::IDLE;
  if (plantStage != PlantStage::OFF) panelPumpEndSession(endReason);
  plantStage = PlantStage::OFF;
  seedMode = SeedMode::NORMAL;
  toolRun = ToolRun::OFF;
  waitingForDelivery = pauseForDelivery = false;
  jogMovingAxes = 0;
}

void applyKeys(const char* keys) {
  if (strlen(keys) != 3 || strspn(keys, "+-0") != 3) {
    if (keyAxes) manualSafetyEmergencyStop(F("INVALID_KEYS"));
    Serial.println(F("ERR KEYS expects three directions from + - 0"));
    return;
  }
  if (jogMode != JogMode::IDLE) {
    Serial.println(F("ERR position or single-axis jog in progress"));
    return;
  }
  const bool wantsMotion = strcmp(keys, "000") != 0;
  if (wantsMotion && panelVacuumTestActive()) {
    Serial.println(F("ERR exit stationary vacuum test before motion"));
    return;
  }
  bool starting = false;
  for (uint8_t i = 0; i < 3; ++i) {
    if (keys[i] != '0' && keys[i] != lastKeys[i]) starting = true;
  }
  const bool alarmAtStart = starting && !manualSafetyInputsNormal();
  if (wantsMotion && (manualSafetyHasFault() || (alarmAtStart && !panelVacuumFilterRunning()))) {
    if (keyAxes && !manualSafetyHasFault()) manualSafetyEmergencyStop(F("ALM_AT_START"));
    Serial.println(F("KEYS_REJECT check drive alarms and clear before motion"));
    return;
  }
  char applied[4];
  strcpy(applied, keys);
  if (!manualSafetyHasFault()) {
    for (uint8_t i = 0; i < 3; ++i) {
      // A new or reversing axis waits for a healthy sample and a fresh key packet.
      // Released axes brake immediately. Existing motion is still protected by the drive latch.
      if (alarmAtStart && keys[i] != lastKeys[i]) applied[i] = '0';
      const int8_t direction = applied[i] == '+' ? 1 : applied[i] == '-' ? -1 : 0;
      if (!manualMotionRequestJog(axes[i], direction)) {
        keyAxes |= manualMotionActiveMask();
        manualSafetyEmergencyStop(F("KEYS_REJECTED"));
        Serial.println(F("KEYS_REJECT motion request refused"));
        return;
      }
    }
    strcpy(lastKeys, applied);
    keyAxes = manualMotionActiveMask();
    lastHeartbeat = millis();
  }
  if (strcmp(keys, applied) != 0) {
    Serial.print(F("KEYS_WAIT,"));
    Serial.print(keys);
    Serial.print(',');
  } else {
    Serial.print(F("KEYS,"));
  }
  Serial.print(applied);
  Serial.print(',');
  Serial.print(manualMotionActiveMask());
  printXYZ();
}

void startJog(const char* args, JogMode mode) {
  if (panelVacuumTestActive()) {
    Serial.println(F("ERR exit stationary vacuum test before motion"));
    return;
  }
  const ManualAxis axis = manualAxisFromChar(args[0]);
  if (!manualIsAxis(axis) || args[1] != ' ') {
    Serial.println(F("ERR expected axis X, Y or Z followed by a signed number"));
    return;
  }
  char* end = nullptr;
  const long delta = strtol(args + 2, &end, 10);
  if (mode == JogMode::KEY_HELD && delta != 1 && delta != -1) {
    Serial.println(F("ERR HOLD direction must be 1 or -1"));
    return;
  }
  if (*end != '\0' || delta == 0 || delta < -PANEL_MAX_JOG_STEPS || delta > PANEL_MAX_JOG_STEPS) {
    Serial.println(F("ERR use 1 to 200 steps with either sign"));
    return;
  }
  if (manualSafetyHasFault() || !manualSafetyInputsNormal()) {
    Serial.println(F("ERR inspect ALM, then CLEAR"));
    return;
  }
  if (jogMode != JogMode::IDLE || !manualMotionIsIdle()) {
    Serial.println(F("ERR jog busy"));
    return;
  }
  bool accepted;
  if (mode == JogMode::KEY_HELD) {
    accepted = manualMotionRequestJog(axis, static_cast<int8_t>(delta));
  } else {
    const long current = manualMotionGetPosition(axis);
    if ((delta > 0 && current > LONG_MAX - delta) || (delta < 0 && current < LONG_MIN - delta)) {
      Serial.println(F("ERR coordinate range"));
      return;
    }
    accepted = manualMotionRequestTarget(axis, current + delta, PANEL_DISTANCE_CRUISE_PPS);
  }
  if (!accepted) {
    Serial.println(F("ERR jog rejected"));
    return;
  }
  beginJog(mode, axis, delta);
}

bool positioningAllowed(bool teach) {
  if (panelVacuumTestActive()) {
    Serial.println(F("POSITION_REJECT exit stationary vacuum test before positioning"));
    return false;
  }
  if (jogMode != JogMode::IDLE || !manualMotionIsIdle() || manualSafetyHasFault() ||
      !manualSafetyInputsNormal() || (teach && panelPumpSelected())) {
    Serial.println(F("POSITION_REJECT check motion, tool selection and alarms"));
    return false;
  }
  return true;
}

long positionAtPercent(const Travel& range, long percent) {
  const int64_t span = static_cast<int64_t>(range.full) - range.zero;
  return static_cast<long>(range.zero + (span * percent + (span < 0 ? -50 : 50)) / 100);
}

bool within(const Travel& range, int64_t value) {
  return value >= min(range.zero, range.full) && value <= max(range.zero, range.full);
}

bool usableDock(const long dock[3], const Travel& x, long clearance) {
  return within(x, static_cast<int64_t>(dock[0]) - SEEDER_PULL_PULSES) &&
         static_cast<int64_t>(dock[2]) + SEEDER_APPROACH_PULSES < clearance;
}

bool plantingDock(const long dock[3], const Travel& x, const Travel& y, const Travel& z, long clearance) {
  // The last pull/seat can extend just beyond a manually taught end. Both
  // approach points, where the long moves finish, must lie inside the travel.
  return usableDock(dock, x, clearance) && within(y, dock[1]) &&
         within(z, static_cast<int64_t>(dock[2]) + SEEDER_APPROACH_PULSES);
}

bool metricDockFits(const PlantPath& target) {
  for (uint8_t i = 0; i < 3; ++i) {
    const Travel& range = travel[static_cast<uint8_t>(axes[i])];
    if (range.taught != Taught::BOTH || !within(range, target.dock[i]) ||
        !within(range, manualMotionGetPosition(axes[i]))) return false;
  }
  const Travel& x = travel[static_cast<uint8_t>(ManualAxis::X)];
  const Travel& z = travel[static_cast<uint8_t>(ManualAxis::Z)];
  const int64_t approach = static_cast<int64_t>(target.dock[2]) + target.approachZ;
  const int64_t extracted = static_cast<int64_t>(target.dock[0]) + target.extractX;
  return z.full < z.zero && target.approachZ > 0 && target.extractX != 0 &&
         within(x, extracted) && within(z, approach) && within(z, target.clearance) &&
         approach < target.clearance;
}

void startMetricTool(ToolRun run, const PlantPath& target) {
  long here[3];
  manualMotionGetPositions(here);
  if (!metricDockFits(target) || !memcmp(here, target.dock, sizeof(here))) {
    Serial.println(F("POSITION_REJECT check dock path and start clear of the socket"));
    return;
  }
  path = target;
  toolRun = run;
  plantStage = run == ToolRun::PICK ? PlantStage::FETCH : PlantStage::CLEAR_RETURN;
  const char* label = nullptr;
  const bool accepted = run == ToolRun::PICK ? startToolPickup(path.clearance) : startPlantAction(plantStage, label);
  if (!accepted) {
    toolRun = ToolRun::OFF;
    plantStage = PlantStage::OFF;
    Serial.println(F("POSITION_REJECT tool move refused"));
    return;
  }
  if (label) reportPose(F("PHASE"), label, 0, false);
  beginJog(JogMode::ABSOLUTE, ManualAxis::NONE);
}

void startPlant(PlantRun run, const PlantPath* metric = nullptr, SeedMode mode = SeedMode::NORMAL) {
  if (!positioningAllowed(true)) return;
  const Travel& x = travel[static_cast<uint8_t>(ManualAxis::X)];
  const Travel& y = travel[static_cast<uint8_t>(ManualAxis::Y)];
  const Travel& z = travel[static_cast<uint8_t>(ManualAxis::Z)];
  if (!metric && (!dockTaught || !seedTaught)) {
    Serial.println(F("POSITION_REJECT save the seated dock and seed pickup first"));
    return;
  }
  if (metric) {
    path = *metric;
  } else {
    memcpy(path.dock, seederDock, sizeof(path.dock));
    memcpy(path.seed, seedPickup, sizeof(path.seed));
    path.clearance = positionAtPercent(z, 60);
    path.drop[0] = positionAtPercent(x, 40);
    path.drop[1] = positionAtPercent(y, 40);
    path.drop[2] = positionAtPercent(z, 95);
    path.extractX = -SEEDER_PULL_PULSES;
    path.approachZ = SEEDER_APPROACH_PULSES;
  }
  for (uint8_t i = 0; i < 3; ++i) {
    const Travel& range = travel[static_cast<uint8_t>(axes[i])];
    if (range.taught != Taught::BOTH || !within(range, path.seed[i]) ||
        (metric && !within(range, path.drop[i]))) {
      Serial.println(F("POSITION_REJECT check taught travel and stations"));
      return;
    }
  }
  if (path.drop[2] > path.clearance ||
      ((!metric || mode == SeedMode::SOW_ATTACHED) && path.drop[2] == path.clearance)) {
    Serial.println(F("POSITION_REJECT drop is above travel clearance. Teach both Z ends again"));
    return;
  }
  const bool fits = metric ? metricDockFits(path) && path.seed[2] < path.clearance
                           : plantingDock(path.dock, x, y, z, path.clearance);
  if (!fits) {
    Serial.println(F("POSITION_REJECT check dock approach and extraction clearance"));
    return;
  }

  long here[3];
  manualMotionGetPositions(here);
  const bool fetch = run == PlantRun::PLANT_PARKED;
  if (memcmp(here, path.dock, sizeof(here)) == 0) {
    Serial.println(F("POSITION_REJECT move the mount clear of the socket first"));
    return;
  }
  pauseForDelivery = run == PlantRun::PICK_SEED;
  waitingForDelivery = false;
  seedMode = mode;
  // If already at the seed, apply suction there without a needless round trip.
  plantStage = !fetch && memcmp(here, path.seed, sizeof(here)) == 0 ? PlantStage::AT_SEED : PlantStage::FETCH;
  if (!(fetch ? startToolPickup(path.clearance) : nextPlantStage())) {
    panelPumpEndSession(F("PLANT_REJECT"));
    plantStage = PlantStage::OFF;
    seedMode = SeedMode::NORMAL;
    pauseForDelivery = false;
    Serial.println(F("POSITION_REJECT planting start refused"));
    return;
  }
  beginJog(JogMode::ABSOLUTE, ManualAxis::NONE);
}

void seederCommand(bool teachDock) {
  if (!positioningAllowed(true)) return;
  for (ManualAxis axis : axes) {
    if (travel[static_cast<uint8_t>(axis)].taught != Taught::BOTH) {
      Serial.println(F("POSITION_REJECT teach all three axis ranges first"));
      return;
    }
  }
  const long clearance = positionAtPercent(travel[static_cast<uint8_t>(ManualAxis::Z)], 50);
  if (teachDock) {
    long here[3];
    manualMotionGetPositions(here);
    // The physically observed seat can extend past a manually taught endpoint.
    // Require the extraction endpoint inside X travel and room for the slow Z approach.
    const Travel& x = travel[static_cast<uint8_t>(ManualAxis::X)];
    if (!usableDock(here, x, clearance)) {
      forgetSeederDock();
      Serial.println(F("POSITION_REJECT check seated XYZ, X pull-out travel and Z clearance"));
      return;
    }
    memcpy(seederDock, here, sizeof(seederDock));
    dockTaught = true;
    reportSeederDock();
    return;
  }
  memcpy(path.dock, seederDock, sizeof(path.dock));
  path.extractX = -SEEDER_PULL_PULSES;
  path.approachZ = SEEDER_APPROACH_PULSES;
  if (!dockTaught || !startToolPickup(clearance)) {
    Serial.println(F("POSITION_REJECT save the dock, park the tool and move the empty mount clear"));
    return;
  }
  beginJog(JogMode::ABSOLUTE, ManualAxis::NONE);
}

void homeAll() {
  if (!positioningAllowed(false)) return;
  long targets[3];
  for (uint8_t i = 0; i < 3; ++i) {
    const Travel& range = travel[static_cast<uint8_t>(axes[i])];
    if (range.taught != Taught::BOTH) {
      Serial.println(F("POSITION_REJECT teach both endpoints on X, Y and Z before Home All"));
      return;
    }
    targets[i] = positionAtPercent(range, 50);
  }
  if (!manualMotionRequestTargets(targets)) {
    Serial.println(F("POSITION_REJECT drive refused Home All"));
    return;
  }
  beginJog(JogMode::ABSOLUTE, ManualAxis::NONE);
}

void positionCommand(const char* args, bool teach) {
  if (!positioningAllowed(teach)) return;
  const ManualAxis axis = manualAxisFromChar(args[0]);
  if (!manualIsAxis(axis) || args[1] != ' ' || args[2] < '0' || args[2] > '9') {
    Serial.println(F("POSITION_REJECT expected axis and percent"));
    return;
  }
  char* end = nullptr;
  const long percent = strtol(args + 2, &end, 10);
  if (*end || percent < 0 || percent > 100 || (teach && percent != 0 && percent != 100)) {
    Serial.println(F("POSITION_REJECT invalid percent"));
    return;
  }
  Travel& range = travel[static_cast<uint8_t>(axis)];
  const long current = manualMotionGetPosition(axis);
  if (teach && percent == 0) {
    forgetPickupPoints();
    range = {current, current, Taught::ZERO};
    reportRange(axis);
    if (worldSession) reportPose(F("TAUGHT_ZERO"), args, 0, false);
    return;
  }
  if (teach) {
    const int64_t span = static_cast<int64_t>(current) - range.zero;
    if (range.taught != Taught::ZERO || (span > -MANUAL_MIN_CALIBRATION_STEPS && span < MANUAL_MIN_CALIBRATION_STEPS)) {
      Serial.println(F("POSITION_REJECT set 0% then jog at least 100 pulses to the other endpoint"));
      return;
    }
    forgetPickupPoints();
    // On this panel positive Z pulses lift the nozzle. Store Z as depth
    // below the upper end even when the operator touched the bed end first.
    if (axis == ManualAxis::Z && current > range.zero) {
      range.full = range.zero;
      range.zero = current;
    } else {
      range.full = current;
    }
    range.taught = Taught::BOTH;
    reportRange(axis);
  } else if (range.taught != Taught::BOTH) {
    Serial.println(F("POSITION_REJECT teach both endpoints first"));
    return;
  }
  const long target = positionAtPercent(range, teach ? 50 : percent);
  if (!manualMotionRequestTarget(axis, target)) {
    Serial.println(F("POSITION_REJECT drive refused target"));
    return;
  }
  beginJog(JogMode::ABSOLUTE, axis);
}

void stopFromOperator() {
  manualSafetyEmergencyStop(F("OPERATOR"));
  panelPumpEndSession(F("STOP"));
  completeJog();
  forgetPickupPoints();
  reportPose(F("STOP"), "");
}

// The world protocol accepts absolute pulse coordinates only within this boot's
// physical reference. Parsing all fields first prevents a partial route starting.
bool readPulseFields(const char* text, long* values, uint8_t count) {
  for (uint8_t i = 0; i < count; ++i) {
    const char* digits = (*text == '-' || *text == '+') ? text + 1 : text;
    if (*digits < '0' || *digits > '9') return false;
    char* end;
    values[i] = strtol(text, &end, 10);
    if (values[i] < -10000000L || values[i] > 10000000L) return false;
    if (i + 1 == count) return *end == '\0';
    if (*end != ' ') return false;
    text = end + 1;
  }
  return false;
}

// Actual automation of our system. The operator puts the installed needle at
// the seed. Lift first, then wait for a separate, checked delivery command.
bool worldPointFits(const long* point) {
  for (uint8_t i = 0; i < 3; ++i) {
    const Travel& range = travel[static_cast<uint8_t>(axes[i])];
    if (range.taught != Taught::BOTH || !within(range, point[i])) return false;
  }
  return true;
}

void takeTrialSeed(const long* expected) {
  long here[3];
  manualMotionGetPositions(here);
  const long lifted[] = {here[0], here[1], expected[3]};
  if (memcmp(here, expected, sizeof(here)) || !worldPointFits(here) || !worldPointFits(lifted) ||
      lifted[2] <= here[2]) {
    Serial.println(F("POSITION_REJECT check pickup position and travel height"));
    return;
  }
  path = {};
  memcpy(path.seed, here, sizeof(here));
  path.clearance = lifted[2];
  seedMode = SeedMode::TRIAL;
  pauseForDelivery = true;
  waitingForDelivery = false;
  plantStage = PlantStage::AT_SEED;
  if (!nextPlantStage()) {
    panelPumpEndSession(F("PICK_REJECT"));
    plantStage = PlantStage::OFF;
    seedMode = SeedMode::NORMAL;
    pauseForDelivery = false;
    Serial.println(F("POSITION_REJECT vacuum did not start"));
    return;
  }
  beginJog(JogMode::ABSOLUTE, ManualAxis::NONE);
}

void worldCommand(const char* command) {
  if (!strcmp(command, "OPEN")) {
    if (!manualMotionIsIdle() || jogMode != JogMode::IDLE || keyAxes || panelPumpSelected()) {
      Serial.println(F("ERR panel is busy"));
      return;
    }
    for (ManualAxis axis : axes) invalidateRange(axis);
    forgetPickupPoints();
    hostIdentified = worldSession = true;
    Serial.println(F("WORLD_OPEN"));
    return;
  }
  if (!worldSession) { Serial.println(F("ERR open a new world session")); return; }
  if (!strcmp(command, "CAPS")) {
    Serial.println(F("WORLD_CAPS,SEED_TRIAL,DRY_PLANT,ATTACHED_SOW"));
    return;
  }
  if (!strncmp(command, "DROP ", 5)) {
    long drop[3], here[3];
    manualMotionGetPositions(here);
    if (seedMode != SeedMode::TRIAL || !waitingForDelivery || jogMode != JogMode::ABSOLUTE ||
        !panelVacuumRunning() || manualSafetyHasFault() || here[0] != path.seed[0] ||
        here[1] != path.seed[1] || here[2] != path.clearance ||
        !readPulseFields(command + 5, drop, 3) || !worldPointFits(drop) || drop[2] > path.clearance) {
      Serial.println(F("DELIVERY_REJECT check held seed and destination"));
      return;
    }
    memcpy(path.drop, drop, sizeof(drop));
    waitingForDelivery = pauseForDelivery = false;
    reportPose(F("PHASE"), "DELIVERY_ACCEPTED", 0, false);
    return;
  }
  if (!strcmp(command, "STATE")) {
    for (ManualAxis axis : axes) reportRange(axis);
    Serial.print(F("WORLD_VACUUM,"));
    Serial.println(panelVacuumRunning() ? 1 : 0);
    const ManualAlarmInputs alarms = manualSafetyReadAlarms();
    Serial.print(F("WORLD_STATE,"));
    Serial.print(manualSafetyHasFault() ? 1 : 0); Serial.print(',');
    Serial.print(manualMotionActiveMask()); Serial.print(',');
    Serial.print(alarms.highMask); Serial.print(',');
    Serial.print(alarms.latchedMask);
    printXYZ();
    return;
  }
  if (!positioningAllowed(true)) return;
  if (!strncmp(command, "TAKE ", 5)) {
    long values[4];
    if (readPulseFields(command + 5, values, 4)) {
      takeTrialSeed(values);
      return;
    }
  } else if (!strncmp(command, "PLANT ", 6) || !strncmp(command, "DRY ", 4) || !strncmp(command, "SOW ", 4)) {
    long v[12];
    const bool dry = command[0] == 'D';
    const bool sow = command[0] == 'S';
    if (readPulseFields(command + (dry || sow ? 4 : 6), v, 12)) {
      const PlantPath target = {{v[0],v[1],v[2]}, {v[3],v[4],v[5]}, {v[6],v[7],v[8]}, v[9],v[10],v[11]};
      if (sow) startPlant(PlantRun::PLANT_ATTACHED, &target, SeedMode::SOW_ATTACHED);
      else startPlant(PlantRun::PLANT_PARKED, &target, dry ? SeedMode::DRY : SeedMode::NORMAL);
      return;
    }
  } else if (!strncmp(command, "PICK ", 5) || !strncmp(command, "PARK ", 5)) {
    long v[6];
    if (readPulseFields(command + 5, v, 6)) {
      const PlantPath target = {{v[0],v[1],v[2]}, {}, {}, v[3],v[4],v[5]};
      startMetricTool(command[1] == 'I' ? ToolRun::PICK : ToolRun::PARK, target);
      return;
    }
  } else if (!strncmp(command, "REF ", 4)) {
    // Operator has physically aligned the carriage with the same three datum marks.
    long span[3], here[3], full[3];
    if (readPulseFields(command + 4, span, 3) && span[2] < 0) {
      manualMotionGetPositions(here);
      for (uint8_t i = 0; i < 3; ++i) {
        const int64_t end = static_cast<int64_t>(here[i]) + span[i];
        if (labs(span[i]) < MANUAL_MIN_CALIBRATION_STEPS || end < -10000000L || end > 10000000L) {
          Serial.println(F("POSITION_REJECT invalid reference span"));
          return;
        }
        full[i] = static_cast<long>(end);
      }
      forgetPickupPoints();
      for (uint8_t i = 0; i < 3; ++i) {
        travel[static_cast<uint8_t>(axes[i])] = {here[i], full[i], Taught::BOTH};
        reportRange(axes[i]);
      }
      reportPose(F("REFERENCE"), "XYZ", 0, false);
      return;
    }
  } else if (!strncmp(command, "SHIFT ", 6) || !strncmp(command, "GOTO ", 5)) {
    const bool shift = command[0] == 'S';
    const char* args = command + (shift ? 6 : 5);
    const ManualAxis axis = manualAxisFromChar(*args);
    long value;
    if (manualIsAxis(axis) && args[1] == ' ' && readPulseFields(args + 2, &value, 1)) {
      const Travel& range = travel[static_cast<uint8_t>(axis)];
      int64_t target = value;
      if (shift) target += manualMotionGetPosition(axis);
      if ((!shift && range.taught != Taught::BOTH) || (shift && (value == 0 || labs(value) > 10000L)) ||
          target < -10000000L || target > 10000000L || (range.taught == Taught::BOTH && !within(range, target))) {
        Serial.println(F("POSITION_REJECT move outside travel"));
        return;
      }
      if (manualMotionRequestTarget(axis, static_cast<long>(target))) {
        beginJog(JogMode::ABSOLUTE, axis);
        return;
      }
    }
  }
  Serial.println(F("POSITION_REJECT invalid world command"));
}

void processLine() {
  if (strcmp(input, "WORLD?") == 0) {
    Serial.println(F("AGRIGANTRY-PANEL-WORLD-v1"));
  } else if (strncmp(input, "WORLD ", 6) == 0) {
    if (strcmp(input + 6, "OPEN") && strcmp(input + 6, "STATE")) {
      char* check = strchr(input, '*');
      if (!check || strlen(check + 1) != 4 || strspn(check + 1, "0123456789ABCDEF") != 4 ||
          strtoul(check + 1, nullptr, 16) != panelFrameCrc(input, check)) {
        Serial.println(F("POSITION_REJECT invalid world command checksum"));
        return;
      }
      *check = '\0';
    }
    worldCommand(input + 6);
  } else if (strcmp(input, "?") == 0) {
    worldSession = false;
    if (!manualMotionIsIdle() || seederLeg != SeederLeg::IDLE || plantStage != PlantStage::OFF) {
      manualSafetyEmergencyStop(F("RECONNECT"));
      completeJog();
    }
    forgetPickupPoints();
    panelPumpEndSession(F("RECONNECT"));
    hostIdentified = true;
    Serial.println(PANEL_JOG_ID);
  } else if (strcmp(input, "HB") == 0) {
    if (jogMode != JogMode::IDLE) {
      lastHeartbeat = millis();
      manualMotionNoteHeartbeat();
    }
    if (jogMode == JogMode::KEY_HELD || jogMode == JogMode::ABSOLUTE) reportJog(F("LIVE"));
  } else if (strcmp(input, "PUMP OFF") == 0 && plantStage == PlantStage::OFF) {
    panelPumpCommand("OFF");
  } else if (strcmp(input, "RELEASE") == 0 || strcmp(input, "PUMP OFF") == 0) {
    if (plantStage != PlantStage::OFF) panelPumpEndSession(F("CANCEL"));
    if (keyAxes) applyKeys("000");
    if (jogMode != JogMode::IDLE && jogMode != JogMode::DISTANCE) {
      lastHeartbeat = millis();
      if (jogMode == JogMode::KEY_HELD || jogMode == JogMode::ABSOLUTE) {
        jogMode = jogMode == JogMode::KEY_HELD ? JogMode::KEY_RELEASED : JogMode::ABS_BRAKING;
        manualMotionControlledStop();
      }
    }
  } else if (strcmp(input, "STOP") == 0) {
    stopFromOperator();
  } else if (strcmp(input, "CLEAR") == 0) {
    if (manualSafetyHasFault()) forgetPickupPoints();
    if (jogMode == JogMode::IDLE && !keyAxes && manualMotionIsIdle()) manualSafetyClearFault();
    else Serial.println(F("ERR jog busy"));
  } else if (strcmp(input, "STATUS") == 0) {
    Serial.println(F("CAP KEYS_XYZ"));
    Serial.println(F("CAP VACUUM_TRAVEL"));
    Serial.println(F("CAP AUTO_VACUUM_FILTER"));
    Serial.println(F("CAP HOME_ALL"));
    Serial.println(F("CAP SEEDER_PICKUP"));
    Serial.println(F("CAP SEED_POINT"));
    Serial.println(F("CAP SEED_WORKFLOW"));
    Serial.println(F("CAP Z_DEPTH_PERCENT"));
    manualSafetyPrintStatus();
    manualMotionPrintStatus();
    reportRange(ManualAxis::X);
    reportRange(ManualAxis::Y);
    reportRange(ManualAxis::Z);
    reportSeederDock();
    reportPoint(F("SEED_POINT"), F("READY"), seedTaught ? seedPickup : nullptr);
    panelPumpReport();
    reportPose(F("STATUS"), "");
  } else if (!hostIdentified) {
    // A console from before reset must reconnect before using the new origin.
    Serial.println(F("ERR identify this boot with ?"));
  } else if (plantStage != PlantStage::OFF && strcmp(input, "PUMP KEEP") == 0) {
    panelPumpCommand("KEEP");
  } else if (strcmp(input, "PLANT DELIVER") == 0) {
    if (seedMode != SeedMode::TRIAL && waitingForDelivery && jogMode == JogMode::ABSOLUTE &&
        panelVacuumRunning() && !manualSafetyHasFault()) {
      waitingForDelivery = pauseForDelivery = false;
      reportPose(F("PHASE"), "DELIVERY_ACCEPTED", 0, false);
    } else {
      Serial.println(F("DELIVERY_REJECT no seed waiting at clearance"));
    }
  } else if (seederLeg != SeederLeg::IDLE || plantStage != PlantStage::OFF) {
    Serial.println(F("SEEDER_BUSY"));
  } else if (strcmp(input, "PLANT PICK") == 0) {
    startPlant(PlantRun::PICK_SEED);
  } else if (strcmp(input, "PLANT PARKED") == 0) {
    startPlant(PlantRun::PLANT_PARKED);
  } else if (strcmp(input, "PLANT ATTACHED") == 0) {
    startPlant(PlantRun::PLANT_ATTACHED);
  } else if (strcmp(input, "SEEDER SET") == 0) {
    seederCommand(true);
  } else if (strcmp(input, "SEEDER START") == 0) {
    seederCommand(false);
  } else if (strcmp(input, "SEED SET") == 0) {
    saveSeedPickup();
  } else if (strcmp(input, "VACUUM_TEST ON") == 0) {
    panelSetVacuumMode(PanelVacuumMode::STATIONARY_TEST, true);
  } else if (strcmp(input, "VACUUM_TEST OFF") == 0) {
    panelSetVacuumMode(PanelVacuumMode::STATIONARY_TEST, false);
  } else if (strcmp(input, "VACUUM_FILTER ON") == 0) {
    panelSetVacuumMode(PanelVacuumMode::FILTERED, true);
  } else if (strcmp(input, "VACUUM_FILTER OFF") == 0) {
    panelSetVacuumMode(PanelVacuumMode::FILTERED, false);
  } else if (strncmp(input, "KEYS ", 5) == 0) {
    applyKeys(input + 5);
  } else if (strncmp(input, "JOG ", 4) == 0) {
    startJog(input + 4, JogMode::DISTANCE);
  } else if (strncmp(input, "HOLD ", 5) == 0) {
    startJog(input + 5, JogMode::KEY_HELD);
  } else if (strncmp(input, "PUMP ", 5) == 0) {
    panelPumpCommand(input + 5);
  } else if (strncmp(input, "TEACH ", 6) == 0) {
    positionCommand(input + 6, true);
  } else if (strncmp(input, "GOTO ", 5) == 0) {
    positionCommand(input + 5, false);
  } else if (strcmp(input, "HOME ALL") == 0) {
    homeAll();
  } else if (strncmp(input, "MARK ", 5) == 0) {
    const char* label = input + 5;
    if (jogMode != JogMode::IDLE || !manualMotionIsIdle() || manualSafetyHasFault() ||
        !manualSafetyInputsNormal()) {
      Serial.println(F("ERR mark requires idle, healthy drives"));
    } else if (!*label || strspn(label, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-") != strlen(label)) {
      Serial.println(F("ERR use letters, digits, a dash or underscore for the mark"));
    } else {
      reportPose(F("MARK"), label);
    }
  } else {
    Serial.println(F("ERR unknown panel command"));
  }
}

void pollCommands() {
  for (uint8_t n = 0; n < 32 && Serial.available(); ++n) {
    const char c = static_cast<char>(Serial.read());
    if (c == '!') {  // Immediate even in a partial command.
      stopFromOperator();
      discardLine = true;
    } else if (c == '\r' || c == '\n') {
      if (!discardLine && used > 0) {
        input[used] = '\0';
        processLine();
      }
      used = 0;
      discardLine = false;
    } else if (!discardLine) {
      if (c < ' ' || c > '~' || used == sizeof(input) - 1) {
        discardLine = true;
        Serial.println(F("ERR invalid command line"));
      } else {
        input[used++] = c;
      }
    }
  }
}

}  // namespace

void setup() {
  panelPumpBegin();
  manualMotionBegin();
  manualSafetyBegin();
  Serial.begin(MANUAL_SERIAL_BAUD);
  Serial.println(F("PANEL_BOOT"));
}

void loop() {
  manualSafetyPoll();
  if ((keyAxes || jogMode != JogMode::IDLE) && millis() - lastHeartbeat >= MANUAL_JOG_HEARTBEAT_MS) {
    manualSafetyEmergencyStop(F("LINK"));
  }
  manualMotionUpdate();
  panelPumpPoll();
  if (jogMode == JogMode::ABSOLUTE && plantNeedsVacuum() && !panelVacuumRunning() && !manualSafetyHasFault()) {
    manualSafetyEmergencyStop(F("PLANT_VACUUM_LOST"));
  }
  if ((dockTaught || seedTaught) && manualSafetyHasFault()) forgetPickupPoints();
  completeJog();
  pollCommands();
  panelAlarmTraceReport();
}
