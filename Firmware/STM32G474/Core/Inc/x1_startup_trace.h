#ifndef X1_STARTUP_TRACE_H
#define X1_STARTUP_TRACE_H

#include <stdint.h>

enum { X1_TRACE_CAPACITY = 256, X1_TRACE_WINDOW_MS = 500 };
enum { X1_TRACE_Z_IRQ = 1, X1_TRACE_STEP_COMPARE = 2, X1_TRACE_BEGIN = 4, X1_TRACE_END = 8 };

typedef struct {
  uint32_t ms;
  int32_t raw;
  /* bits 0..5: B, A, Z, sampled STEP pad, X enable command, DIR pad */
  uint8_t pins, leg, events;
} X1TraceRow;

typedef struct {
  uint32_t job, span_ms, polls, max_gap_ms, dropped, count;
  uint32_t z_start, z_end, leg1_z, origin;
  unsigned referenced;
  X1TraceRow rows[X1_TRACE_CAPACITY];
} X1StartupTrace;

extern X1StartupTrace x1_startup_trace;
void X1_TraceStart(uint32_t job);
void X1_TraceLegReference(uint32_t job, uint32_t origin, uint32_t first_index);
void X1_TraceTick(void);
void X1_TraceObserve(unsigned events);

#endif
