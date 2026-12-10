#ifndef X1_CLOSED_LOOP_H
#define X1_CLOSED_LOOP_H
#include "x1_drive.h"

typedef struct {
  int32_t goal_counts, measured, error;
  uint32_t pulses, index_events, index_duplicates, peak_error, adjustments, trim, ms;
} X1LegResult;

typedef enum {
  X1_Z_CLEAN, X1_Z_SAME_MARK, X1_Z_BURST, X1_Z_REPEAT, X1_Z_SPACING, X1_Z_MISSING
} X1IndexEvent;

typedef enum { X1_STANDARD_MOVE, X1_U4_RETURN_CAPTURE, X1_U5_RETURN_CAPTURE, X1_U5_ENDURANCE,
               X1_U4_MARK_BENCH, X1_U4_WAYPOINTS } X1MoveMode;

typedef struct {
  X1IndexEvent event;
  unsigned leg;
  uint32_t batch, edge_gap_ms, duplicates;
  uint32_t max_mark_edges, max_mark_ms, max_mark_offset;
  int32_t anchor, previous, latest, position;
} X1IndexEvidence;

typedef struct {
  X1Job job;
  X1Reason reason;
  unsigned run, completed_legs, active_leg, partial_burst, completed_pulses;
  int fault_chip; /* 0 means unspecified, 1 = U4, 2 = U5. */
  bool referenced, mark_bench, waypoints;
  uint32_t origin, elapsed_ms, max_frame_ms;
  uint32_t index_intervals;
  int32_t min_index_spacing, max_index_spacing;
  X1IndexEvidence index_evidence;
  int32_t under_torque, after_release;
  X1DriverSample live[2], final[2];
  X1DriverMonitor monitor[2];
  unsigned nfault_mask;
  X1LegResult leg[2 * X1_MAX_CYCLES];
  unsigned drive_chip; /* Chip-select index. Feedback always comes from the X1 encoder socket. */
} X1Run;
extern X1Run x1_run;
const char *X1_IndexEventName(X1IndexEvent event);
bool X1_ModeAllowsJob(X1Job job, X1MoveMode mode);
void X1_RunPositionJob(X1Job job, bool (*stop_requested)(void), X1MoveMode mode);
#endif
