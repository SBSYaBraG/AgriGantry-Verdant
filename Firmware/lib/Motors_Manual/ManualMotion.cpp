#include "ManualMotion.h"

#include <limits.h>
#include <math.h>

#ifdef ARDUINO_ARCH_AVR
#include <avr/interrupt.h>
#include <util/atomic.h>
#define MANUAL_ATOMIC ATOMIC_BLOCK(ATOMIC_RESTORESTATE)
#else
#define MANUAL_ATOMIC for (bool manualOnce = true; manualOnce; manualOnce = false)
#endif

namespace {

constexpr ManualAxis axes[] = {ManualAxis::X, ManualAxis::Y, ManualAxis::Z};
enum class MotionMode : uint8_t { IDLE, JOG, TARGET, TARGET_BRAKING };

struct PulseState {
  volatile long position;
  volatile long target;
  volatile uint16_t rate;
  volatile uint16_t phase;
  volatile int8_t direction;
};

struct Ramp {
  MotionMode mode;
  int8_t request;
  float speed;
  float cruise;
  unsigned long enabledMs;
};

PulseState pulses[3] = {};
Ramp ramps[3] = {};
volatile uint8_t activeMask = 0;
volatile uint8_t stopSources = 0;
volatile bool coordinateLimitReached = false;
// Each set bit clamps that axis's STEP output at its own target.
volatile uint8_t targetMask = 0;
bool lastTargetReached = false;
unsigned long lastControlUs = 0;
unsigned long lastHeartbeatMs = 0;

uint8_t indexOf(ManualAxis axis) { return static_cast<uint8_t>(axis) - 1; }

void setDirection(uint8_t index, int8_t direction) {
  for (const auto& motor : MANUAL_MOTOR_PINS) {
    if (motor.axis == axes[index]) {
      const bool high = direction > 0 ? motor.positiveDirectionHigh : !motor.positiveDirectionHigh;
      digitalWrite(motor.dir, high ? HIGH : LOW);
    }
  }
  pulses[index].direction = direction;
}

void setEnable(ManualAxis axis, uint8_t level) {
  for (const auto& motor : MANUAL_MOTOR_PINS) {
    if (motor.axis == axis) digitalWrite(motor.ena, level);
  }
}

void emitSteps(uint8_t mask) {
#if defined(__AVR_ATmega2560__) && defined(AGRIGANTRY_PANEL_JOG)
  // One masked write per port. The Y and Z edges can coincide, and both X
  // drivers share a single STEP edge. Preserve all unrelated port levels.
  static_assert(MANUAL_MOTOR_PINS[0].pul == 11 && MANUAL_MOTOR_PINS[1].pul == 11 &&
                MANUAL_MOTOR_PINS[2].pul == 28 && MANUAL_MOTOR_PINS[3].pul == 22,
                "Update STEP port masks when changing the panel wiring");
  const uint8_t portA = ((mask & 2) ? _BV(PA6) : 0) | ((mask & 4) ? _BV(PA0) : 0);
  const uint8_t portB = (mask & 1) ? _BV(PB5) : 0;
  PORTA |= portA;
  PORTB |= portB;
  // Reserve the full HIGH time even when the compiler inlines the GPIO writes.
  __builtin_avr_delay_cycles((F_CPU / 1000000UL) * MANUAL_STEP_PULSE_US);
  PORTB &= static_cast<uint8_t>(~portB);
  PORTA &= static_cast<uint8_t>(~portA);
#else
  for (uint8_t edge = 0; edge < 2; ++edge) {
    const uint8_t level = edge == 0 ? HIGH : LOW;
    for (uint8_t i = 0; i < MANUAL_MOTOR_COUNT; ++i) {
      const auto& motor = MANUAL_MOTOR_PINS[i];
      if (i == 1 && motor.pul == MANUAL_MOTOR_PINS[0].pul) continue;
      if (mask & (1U << indexOf(motor.axis))) digitalWrite(motor.pul, level);
    }
    if (level == HIGH) delayMicroseconds(MANUAL_STEP_PULSE_US);
  }
#endif
}

void startAxis(uint8_t i, MotionMode mode, int8_t direction, float cruise) {
  auto& ramp = ramps[i];
  ramp = {};
  ramp.mode = mode;
  ramp.request = direction;
  ramp.cruise = cruise;
  setDirection(i, direction);
  setEnable(axes[i], MANUAL_ENA_ENABLED_LEVEL);
  ramp.enabledMs = lastHeartbeatMs = millis();
  lastTargetReached = false;
  if (!activeMask) lastControlUs = micros();
  MANUAL_ATOMIC {
    pulses[i].phase = 0;
    pulses[i].rate = 0;
    activeMask |= 1U << i;
  }
}

void startTarget(uint8_t i, long target, float speedLimit) {
  const long position = manualMotionGetPosition(axes[i]);
  if (position == target) {
    Serial.print(F("ALREADY_AT_TARGET "));
    Serial.println(manualAxisName(axes[i]));
    return;
  }
  // Publish the target before startAxis enables this axis in the STEP interrupt.
  pulses[i].target = target;
  targetMask |= 1U << i;
  float cruise = manualNormalCruisePps(axes[i]);
  if (speedLimit > 0) cruise = min(cruise, speedLimit);
  startAxis(i, MotionMode::TARGET, target > position ? 1 : -1, cruise);
}

void finishAxis(uint8_t i, bool reached) {
  const uint8_t bit = 1U << i;
  MANUAL_ATOMIC {
    pulses[i].rate = 0;
    activeMask &= ~bit;
    targetMask &= ~bit;
  }
  ramps[i] = {};
  if (!reached) lastTargetReached = false;
  setEnable(axes[i], MANUAL_ENA_DISABLED_LEVEL);
  Serial.print(reached ? F("MOVE_COMPLETE ") : F("STOPPED "));
  Serial.println(manualAxisName(axes[i]));
}

void updateAxis(uint8_t i, unsigned long nowMs, float seconds) {
  auto& ramp = ramps[i];
  auto& pulse = pulses[i];
  const bool target = ramp.mode == MotionMode::TARGET;
  float acceleration = target ? MANUAL_NORMAL_ACCEL_PPS2 : MANUAL_CALIBRATION_ACCEL_PPS2;
  float deceleration = ramp.mode == MotionMode::JOG ? MANUAL_CALIBRATION_DECEL_PPS2 : MANUAL_NORMAL_DECEL_PPS2;
  float minTargetSpeed = MANUAL_MIN_TARGET_PPS;
#ifdef AGRIGANTRY_PANEL_JOG
  if (axes[i] != ManualAxis::Z) {
    if (target) {
      acceleration = PANEL_XY_TARGET_ACCEL_PPS2;
      deceleration = PANEL_XY_TARGET_DECEL_PPS2;
      minTargetSpeed = PANEL_XY_MIN_TARGET_PPS;
    } else if (ramp.mode == MotionMode::JOG) {
      acceleration = PANEL_XY_JOG_ACCEL_PPS2;
      deceleration = PANEL_XY_JOG_DECEL_PPS2;
    }
  } else if (ramp.mode == MotionMode::JOG) {
    acceleration = PANEL_Z_JOG_ACCEL_PPS2;
    deceleration = PANEL_Z_JOG_DECEL_PPS2;
  }
#endif
  if (!target && nowMs - lastHeartbeatMs >= MANUAL_JOG_HEARTBEAT_MS) ramp.request = 0;
  float desiredSpeed = 0;
  bool reached = false;
  if (nowMs - ramp.enabledMs >= MANUAL_ENABLE_SETTLE_MS) {
    if (target) {
      const int64_t remaining = static_cast<int64_t>(pulse.target) - manualMotionGetPosition(axes[i]);
      reached = remaining == 0;
      if (!reached) {
        const float brakingSpeed = sqrtf(2.0f * deceleration * fabsf(static_cast<float>(remaining)));
        desiredSpeed = min(ramp.cruise, max(minTargetSpeed, brakingSpeed));
      }
    } else if (ramp.request == pulse.direction) {
      desiredSpeed = ramp.cruise;
    }
  }
  if (ramp.speed < desiredSpeed) {
    ramp.speed = min(desiredSpeed, ramp.speed + acceleration * seconds);
  } else if (ramp.speed > desiredSpeed) {
    ramp.speed = max(desiredSpeed, ramp.speed - deceleration * seconds);
  }
  const uint16_t rate = ramp.speed <= 0.5f ? 0 : static_cast<uint16_t>(ramp.speed + 0.5f);
  MANUAL_ATOMIC { pulse.rate = rate; }
  if (rate) return;
  if (reached || !ramp.request) {
    finishAxis(i, reached);
  } else if (ramp.request != pulse.direction) {
    // Stop STEP completely before changing DIR. A fresh ramp begins on the
    // next control tick, providing at least one tick of direction setup.
    setDirection(i, ramp.request);
    MANUAL_ATOMIC { pulse.phase = 0; }
  }
}

}  // namespace

#ifdef ARDUINO_ARCH_AVR
ISR(TIMER1_COMPA_vect) { manualMotionTick(); }
#endif

void manualMotionBegin() {
#ifdef ARDUINO_ARCH_AVR
  TIMSK1 = 0;
#endif
  for (const auto& motor : MANUAL_MOTOR_PINS) {
    digitalWrite(motor.ena, MANUAL_ENA_DISABLED_LEVEL);
    pinMode(motor.ena, OUTPUT);
  }
  for (const auto& motor : MANUAL_MOTOR_PINS) {
    digitalWrite(motor.pul, LOW);
    pinMode(motor.pul, OUTPUT);
    digitalWrite(motor.dir, LOW);
    pinMode(motor.dir, OUTPUT);
  }
#ifdef ARDUINO_ARCH_AVR
  MANUAL_ATOMIC {
    TCCR1A = 0;
    TCCR1B = 0;
    TCNT1 = 0;
    OCR1A = static_cast<uint16_t>(F_CPU / MANUAL_STEP_TICK_HZ) - 1;
    TCCR1B = (1 << WGM12) | (1 << CS10);
    TIMSK1 = (1 << OCIE1A);
  }
#endif
}

void manualMotionTick() {
  const uint8_t active = activeMask;
  if (!active || stopSources || coordinateLimitReached) return;
  uint8_t due = 0;
  for (uint8_t i = 0, bit = 1; i < 3; ++i, bit <<= 1) {
    if (!(active & bit)) continue;
    auto& pulse = pulses[i];
    const uint16_t phase = pulse.phase + pulse.rate;
    if (phase < MANUAL_STEP_TICK_HZ) {
      pulse.phase = phase;
      continue;
    }
    pulse.phase = phase - MANUAL_STEP_TICK_HZ;
    const long position = pulse.position;
    if ((targetMask & bit) && position == pulse.target) continue;
    if ((position == LONG_MAX && pulse.direction > 0) || (position == LONG_MIN && pulse.direction < 0)) {
      coordinateLimitReached = true;
      return;
    }
    due |= bit;
  }
  if (!due) return;
  emitSteps(due);
  for (uint8_t i = 0, bit = 1; i < 3; ++i, bit <<= 1) {
    if (due & bit) pulses[i].position += pulses[i].direction;
  }
}

void manualMotionUpdate() {
  if (coordinateLimitReached) {
    manualMotionEmergencyStop();
    coordinateLimitReached = false;
    Serial.println(F("EMERGENCY_STOP POSITION_RANGE"));
    return;
  }
  if (stopSources || !activeMask) return;
  const unsigned long nowUs = micros();
  const unsigned long elapsedUs = nowUs - lastControlUs;
  if (elapsedUs < MANUAL_CONTROL_PERIOD_US) return;
  lastControlUs = nowUs;
  const float seconds = min(elapsedUs * 0.000001f, 0.01f);
  const unsigned long nowMs = millis();
  for (uint8_t i = 0; i < 3; ++i) {
    if (ramps[i].mode != MotionMode::IDLE) updateAxis(i, nowMs, seconds);
  }
}

bool manualMotionRequestJog(ManualAxis axis, int8_t direction) {
  if (!manualIsAxis(axis) || direction < -1 || direction > 1 || stopSources || targetMask) return false;
  const uint8_t i = indexOf(axis);
  auto& ramp = ramps[i];
#ifndef AGRIGANTRY_PANEL_JOG
  if (activeMask && (!(activeMask & (1U << i)) || (direction && direction != pulses[i].direction))) return false;
#endif
  if (ramp.mode == MotionMode::IDLE) {
    if (direction) startAxis(i, MotionMode::JOG, direction, manualCalibrationCruisePps(axis));
  } else {
    ramp.request = direction;
    if (direction) lastHeartbeatMs = millis();
  }
  return true;
}

bool manualMotionRequestTarget(ManualAxis axis, long target, float speedLimit) {
  if (!manualIsAxis(axis) || stopSources || activeMask) return false;
  startTarget(indexOf(axis), target, speedLimit);
  lastTargetReached = true;
  return true;
}

#ifdef AGRIGANTRY_PANEL_JOG
bool manualMotionRequestTargets(const long xyz[3]) {
  if (stopSources || activeMask) return false;
  for (uint8_t i = 0; i < 3; ++i) startTarget(i, xyz[i], 0);
  lastTargetReached = true;
  return true;
}
#endif

void manualMotionNoteHeartbeat() { lastHeartbeatMs = millis(); }

void manualMotionControlledStop() {
  // Brake from the current speed and count all remaining pulses.
  if (activeMask) lastTargetReached = false;
  for (auto& ramp : ramps) {
    if (ramp.mode != MotionMode::IDLE) {
      ramp.request = 0;
      if (ramp.mode == MotionMode::TARGET) ramp.mode = MotionMode::TARGET_BRAKING;
    }
  }
}

void manualMotionEmergencyStop(ManualStopSource source) {
  stopSources |= static_cast<uint8_t>(source);
  activeMask = 0;
  targetMask = 0;
  lastTargetReached = false;
  for (uint8_t i = 0; i < 3; ++i) {
    ramps[i] = {};
    pulses[i].rate = 0;
    setEnable(axes[i], MANUAL_ENA_DISABLED_LEVEL);
  }
}

void manualMotionClearEmergency() { if (!activeMask) stopSources = 0; }
bool manualMotionIsIdle() { return !activeMask; }
uint8_t manualMotionActiveMask() { return activeMask; }
bool manualMotionEmergencyActive() { return stopSources != 0; }
bool manualMotionSafetyStopActive() { return (stopSources & static_cast<uint8_t>(ManualStopSource::SAFETY)) != 0; }
bool manualMotionLastTargetReached() { return !activeMask && lastTargetReached; }

ManualAxis manualMotionActiveAxis() {
  for (uint8_t i = 0; i < 3; ++i) {
    if (activeMask & (1U << i)) return axes[i];
  }
  return ManualAxis::NONE;
}

long manualMotionGetPosition(ManualAxis axis) {
  if (!manualIsAxis(axis)) return 0;
  long position = 0;
  MANUAL_ATOMIC { position = pulses[indexOf(axis)].position; }
  return position;
}

void manualMotionGetPositions(long xyz[3]) {
  MANUAL_ATOMIC {
    for (uint8_t i = 0; i < 3; ++i) xyz[i] = pulses[i].position;
  }
}

void manualMotionSetPosition(ManualAxis axis, long position) {
  if (!manualIsAxis(axis) || activeMask) return;
  MANUAL_ATOMIC { pulses[indexOf(axis)].position = position; }
}

int16_t manualMotionGetVelocity() {
  const ManualAxis axis = manualMotionActiveAxis();
  return manualIsAxis(axis) ? static_cast<int16_t>(ramps[indexOf(axis)].speed) : 0;
}

void manualMotionPrintStatus() {
  Serial.print(F("MOTION active="));
  if (!activeMask) Serial.print('-');
  for (uint8_t i = 0; i < 3; ++i) {
    if (activeMask & (1U << i)) Serial.print(manualAxisName(axes[i]));
  }
#ifdef AGRIGANTRY_PANEL_JOG
  Serial.print(F(" | commanded_pps_X/Y/Z="));
  for (uint8_t i = 0; i < 3; ++i) {
    if (i) Serial.print('/');
    Serial.print(static_cast<int16_t>(pulses[i].rate) * pulses[i].direction);
  }
#else
  Serial.print(F(" | velocity="));
  Serial.print(manualMotionGetVelocity());
#endif
  Serial.print(F(" | estop="));
  Serial.println(stopSources ? F("YES") : F("no"));
}
