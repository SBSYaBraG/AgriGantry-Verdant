/* USER CODE BEGIN Header */
/**
  ******************************************************************************
  * @file           : encoder_diag.h
  * @brief          : Encoder observation diagnostic interface.
  ******************************************************************************
  * @attention
  *
  * This diagnostic observes U13/TIM5 encoder signals only.  It never enables
  * a motor driver, changes MOTION_OK, performs an SPI transaction, or emits a
  * STEP pulse.
  *
  ******************************************************************************
  */
/* USER CODE END Header */

#ifndef ENCODER_DIAG_H
#define ENCODER_DIAG_H

#ifdef __cplusplus
extern "C" {
#endif

#include "main.h"

/*
 * Retained live capture values.  Read these through SWD while the firmware is
 * running (or after a Hot Plug halt); they are normal SRAM variables and are
 * cleared by reset.
 */
extern volatile uint32_t encoder_diag_signature;
extern volatile uint8_t encoder_diag_initialized;
extern volatile HAL_StatusTypeDef encoder_diag_timer_start_status;
extern volatile uint32_t encoder_diag_start_tick_ms;
extern volatile uint32_t encoder_diag_last_sample_tick_ms;
extern volatile uint32_t encoder_diag_raw_count;
extern volatile int32_t encoder_diag_signed_count;
extern volatile int32_t encoder_diag_last_delta;
extern volatile int8_t encoder_diag_direction;
extern volatile int8_t encoder_diag_last_motion_direction;
extern volatile uint32_t encoder_diag_sample_count;
extern volatile uint32_t encoder_diag_index_event_count;
extern volatile uint32_t encoder_diag_last_index_tick_ms;
extern volatile uint32_t encoder_diag_raw_count_at_last_index;
extern volatile uint8_t encoder_diag_index_pin_level;
extern volatile uint8_t encoder_diag_led_state;

/* Test 16 samples the TIM5 position at actual rising Z interrupts. */
#define ENCODER_INDEX_TRACE_CAPACITY 12U
extern volatile uint32_t encoder_index_trace_events;
extern volatile uint32_t encoder_index_trace_raw[ENCODER_INDEX_TRACE_CAPACITY];
void Encoder_Diagnostic_IndexTrace(uint8_t enable);

typedef struct {
  uint32_t raw, tick_ms;
} EncoderIndexEdge;

#define ENCODER_INDEX_HISTORY 8U
typedef struct {
  uint32_t events, current_raw;
  EncoderIndexEdge history[ENCODER_INDEX_HISTORY];
} EncoderIndexSnapshot;

/* Absolute event ordinals are one-based, including across uint32_t rollover. */
static inline EncoderIndexEdge Encoder_IndexEdgeAt(const EncoderIndexSnapshot *s, uint32_t ordinal)
{
  return s->history[(ordinal - 1U) % ENCODER_INDEX_HISTORY];
}

/* The count, event total and edge history are captured together. */
EncoderIndexSnapshot Encoder_Diagnostic_IndexSnapshot(void);

void Encoder_Diagnostic_Init(void);
void Encoder_Diagnostic_Service(void);
/* Start TIM5 and index capture without using the standalone diagnostic LED. */
void Encoder_Diagnostic_StartCounter(void);

#ifdef __cplusplus
}
#endif

#endif /* ENCODER_DIAG_H */
