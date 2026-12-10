#include "panel_alarm_trace.h"

#include "ManualConfig.h"

#ifdef ARDUINO_ARCH_AVR
#include <avr/interrupt.h>
#include <util/atomic.h>
#define TRACE_ATOMIC ATOMIC_BLOCK(ATOMIC_RESTORESTATE)
#else
#define TRACE_ATOMIC for (bool once = true; once; once = false)
#endif

namespace {
constexpr uint16_t sampleUs = 200;
constexpr uint32_t tailUs = 12000000UL;
constexpr uint8_t beforeCapacity = 32;
constexpr uint8_t afterCapacity = 192;

enum class Phase : uint8_t { IDLE, RUNNING, TAIL, READY };
struct Sample {
  uint32_t at;
  uint8_t levels;
};

volatile Phase phase = Phase::IDLE;
Sample before[beforeCapacity], after[afterCapacity];
uint8_t nextBefore, beforeCount, afterCount, lastLevels;
bool beforeWrapped;
uint32_t dropped, lastSampleAt, lastStoredAt, maxGap, offAt;
uint32_t tripAt;
int8_t tripMask;  // -1 means release or another non-ALM stop.
uint16_t extraStarts, reportIndex;
uint32_t lastPrintMs;

#ifdef ARDUINO_ARCH_AVR
// Read PIN registers without digitalRead's PWM side effects. The board variant
// supplies the ports and bits, so the diagnostic uses the installed pin map.
volatile uint8_t* inputPorts[MANUAL_MOTOR_COUNT + 1];
uint8_t inputBits[MANUAL_MOTOR_COUNT + 1];
#endif

uint8_t readLevels() {
  uint8_t mask = 0;
  for (uint8_t i = 0; i <= MANUAL_MOTOR_COUNT; ++i) {
#ifdef ARDUINO_ARCH_AVR
    if (*inputPorts[i] & inputBits[i]) mask |= 1U << i;
#else
    const uint8_t pin = i == MANUAL_MOTOR_COUNT ? PANEL_VACUUM_GATE : MANUAL_MOTOR_PINS[i].alm;
    if (digitalRead(pin)) mask |= 1U << i;
#endif
  }
  return mask;
}

void rememberBefore(uint32_t now, uint8_t levels) {
  before[nextBefore] = {now, levels};
  nextBefore = (nextBefore + 1) % beforeCapacity;
  if (beforeCount < beforeCapacity) ++beforeCount;
  else beforeWrapped = true;
  lastStoredAt = now;
}

void sampleInputs() {
  if (phase != Phase::RUNNING && phase != Phase::TAIL) return;
  const uint32_t now = micros();
  const uint8_t levels = readLevels();
  const uint32_t gap = now - lastSampleAt;
  if (gap > maxGap) maxGap = gap;
  lastSampleAt = now;
  if (phase == Phase::RUNNING) {
    // Refresh a quiet baseline so every retained pretrigger timestamp is
    // recent, including after long holds or a micros() rollover.
    if (levels != lastLevels || now - lastStoredAt >= 250000UL) rememberBefore(now, levels);
  } else {
    if (levels != lastLevels) {
      if (afterCount < afterCapacity) after[afterCount++] = {now, levels};
      else ++dropped;
    }
    if (now - offAt >= tailUs) {
#ifdef ARDUINO_ARCH_AVR
      TIMSK5 = 0;
      TCCR5B = 0;
#endif
      phase = Phase::READY;
    }
  }
  lastLevels = levels;
}

void printSample(const Sample& sample) {
  Serial.print(F("ALMTRACE,POINT,"));
  Serial.print(static_cast<long>(static_cast<int32_t>(sample.at - offAt)));
  Serial.print(',');
  Serial.println(sample.levels);
}
}  // namespace

#ifdef ARDUINO_ARCH_AVR
ISR(TIMER5_COMPA_vect) { sampleInputs(); }
#else
// Native simulations advance the same acquisition routine without AVR registers.
void panelAlarmTraceSampleTick() { sampleInputs(); }
#endif

void panelAlarmTraceStart() {
  if (phase != Phase::IDLE) {
    if (extraStarts != UINT16_MAX) ++extraStarts;
    return;
  }
#ifdef ARDUINO_ARCH_AVR
  for (uint8_t i = 0; i <= MANUAL_MOTOR_COUNT; ++i) {
    const uint8_t pin = i == MANUAL_MOTOR_COUNT ? PANEL_VACUUM_GATE : MANUAL_MOTOR_PINS[i].alm;
    inputPorts[i] = portInputRegister(digitalPinToPort(pin));
    inputBits[i] = digitalPinToBitMask(pin);
  }
#endif
  nextBefore = beforeCount = afterCount = 0;
  dropped = maxGap = extraStarts = reportIndex = 0;
  beforeWrapped = false;
  tripMask = -1;
  TRACE_ATOMIC {
    lastSampleAt = micros();
    lastLevels = readLevels();
    rememberBefore(lastSampleAt, lastLevels);
    phase = Phase::RUNNING;
#ifdef ARDUINO_ARCH_AVR
    // Timer1 already generates STEP. Timer5 only interrupts; its compare
    // outputs stay disconnected from the GPIO pins.
    TCCR5A = TCCR5B = 0;
    TCNT5 = 0;
    OCR5A = static_cast<uint16_t>(F_CPU / 8UL / (1000000UL / sampleUs) - 1);
    TIFR5 = _BV(OCF5A);
    TIMSK5 = _BV(OCIE5A);
    TCCR5B = _BV(WGM52) | _BV(CS51);
#endif
  }
}

void panelAlarmTraceTrip(uint8_t highMask) {
  if (phase == Phase::RUNNING) {
    tripAt = micros();
    tripMask = highMask;
  }
}

void panelAlarmTraceGateOff() {
  if (phase != Phase::RUNNING) return;
  // The caller has just written D33 LOW. Record this boundary before UART I/O.
  TRACE_ATOMIC {
    offAt = micros();
    phase = Phase::TAIL;
    sampleInputs();
  }
  Serial.print(F("ALMTRACE,WAIT,"));
  Serial.println(tailUs / 1000);
}

void panelAlarmTracePrintConfig() {
  Serial.print(F("VACUUM ALM trace sample_us="));
  Serial.print(sampleUs);
  Serial.print(F(" tail_ms="));
  Serial.println(tailUs / 1000);
}

void panelAlarmTraceReport() {
  // The ISR freezes the buffer before READY. Acquire that publication before
  // reading multi-byte values. No serial work occurs in an interrupt.
  if (phase != Phase::READY) return;
#ifdef ARDUINO_ARCH_AVR
  asm volatile ("" ::: "memory");
#endif
  const uint32_t now = millis();
  if (now - lastPrintMs < 5 || Serial.availableForWrite() < 60) return;
  lastPrintMs = now;
  const uint16_t points = beforeCount + afterCount;
  if (reportIndex == 0) {
    Serial.print(F("ALMTRACE,BEGIN,"));
    Serial.print(sampleUs);
    Serial.print(',');
    Serial.print(points);
    Serial.print(',');
    Serial.print(beforeWrapped ? 1 : 0);
    Serial.print(',');
    Serial.print(dropped);
    Serial.print(',');
    Serial.println(maxGap);
  } else if (reportIndex <= beforeCount) {
    const uint8_t oldest = (nextBefore + beforeCapacity - beforeCount) % beforeCapacity;
    printSample(before[(oldest + reportIndex - 1) % beforeCapacity]);
  } else if (reportIndex <= points) {
    printSample(after[reportIndex - beforeCount - 1]);
  } else if (reportIndex == points + 1 && tripMask >= 0) {
    Serial.print(F("ALMTRACE,TRIP,"));
    Serial.print(static_cast<long>(static_cast<int32_t>(tripAt - offAt)));
    Serial.print(',');
    Serial.println(static_cast<uint8_t>(tripMask));
  } else {
    Serial.print(F("ALMTRACE,END,"));
    Serial.print(static_cast<unsigned long>(lastSampleAt - offAt));
    Serial.print(',');
    Serial.print(lastLevels);
    Serial.print(',');
    Serial.println(extraStarts);
    phase = Phase::IDLE;
    return;
  }
  ++reportIndex;
}
