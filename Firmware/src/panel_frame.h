#pragma once
#include <stdint.h>

// CRC-16/CCITT-FALSE over the ASCII command up to the asterisk. An incomplete
// numeric field can still be a valid number, so field counting alone is insufficient.
inline uint16_t panelFrameCrc(const char* start, const char* end) {
  uint16_t crc = 0xFFFF;
  for (const char* p = start; p != end; ++p) {
    crc ^= static_cast<uint16_t>(static_cast<uint8_t>(*p)) << 8;
    for (uint8_t bit = 0; bit < 8; ++bit) {
      crc = (crc & 0x8000) ? (crc << 1) ^ 0x1021 : (crc << 1);
    }
  }
  return crc;
}
