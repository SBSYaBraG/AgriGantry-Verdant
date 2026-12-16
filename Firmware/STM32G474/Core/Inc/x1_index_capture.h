#ifndef X1_INDEX_CAPTURE_H
#define X1_INDEX_CAPTURE_H

#include <stdbool.h>
#include <stdint.h>

enum { X1_CAPTURE_SAMPLES = 128, X1_CAPTURE_EDGES = 32 };

typedef struct {
  uint32_t before, after; /* Core cycles bracketing the GPIOA read. */
  int32_t position;      /* TIM5 relative to the alignment origin. */
  uint32_t pins;         /* GPIOA IDR bits 0/1/2 are B/A/Z. */
} X1PinSample;

typedef struct {
  X1PinSample pins;
  uint32_t max_gap;      /* Worst gap between polls since the preceding saved row. */
} X1PollRow;

typedef struct {
  X1PinSample pins;
  uint32_t leg, total;   /* Cumulative rising EXTI count for this boot. */
  uint32_t tick_ms;
  int32_t index_position; /* Exact earlier TIM5 read used by the safety checker. */
} X1RiseRow;

typedef struct {
  uint32_t next, count;
  X1PollRow poll[X1_CAPTURE_SAMPLES];
} X1PadWindow;

typedef struct {
  uint32_t job, clock_hz, origin, base_events;
  volatile uint32_t trigger;
  uint32_t edges, lost_edges;
  X1RiseRow rise[X1_CAPTURE_EDGES];
  X1PadWindow window[2]; /* First return crossing, then latest powered history. */
} X1IndexCapture;

extern X1IndexCapture x1_index_capture;
bool X1_IndexCapturePrepare(uint32_t job);
void X1_IndexCaptureBegin(uint32_t origin);
void X1_IndexCaptureRise(uint32_t count, uint32_t leg);
void X1_IndexCaptureWait(void);
void X1_IndexCaptureFinish(void);

#endif
