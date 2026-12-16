// Minimal Arduino interface for running the panel's real command loop on a PC.
#pragma once
#include <algorithm>
#include <cstdint>
#include <deque>
#include <sstream>

using std::max;
using std::min;
constexpr uint8_t LOW = 0, HIGH = 1, OUTPUT = 1, INPUT_PULLUP = 2;
class __FlashStringHelper;
#define F(value) reinterpret_cast<const __FlashStringHelper*>(value)

struct TestSerial {
  std::deque<char> input;
  std::ostringstream output;
  void begin(unsigned long) {}
  int available() const { return static_cast<int>(input.size()); }
  int availableForWrite() const { return 63; }
  char read() {
    const char c = input.front();
    input.pop_front();
    return c;
  }
  void print(const __FlashStringHelper* value) { output << reinterpret_cast<const char*>(value); }
  void print(uint8_t value) { output << static_cast<unsigned>(value); }
  template<typename T> void print(T value) { output << value; }
  void println() { output << '\n'; }
  template<typename T> void println(T value) { print(value); println(); }
};

extern TestSerial Serial;
unsigned long millis();
unsigned long micros();
void pinMode(uint8_t pin, uint8_t mode);
void digitalWrite(uint8_t pin, uint8_t value);
int digitalRead(uint8_t pin);
void delayMicroseconds(unsigned int duration);
