#ifndef X1_DRIVE_H
#define X1_DRIVE_H
#include "x1_position.h"
typedef struct {
  uint16_t raw[4];
  uint8_t hal[4], valid;
  uint16_t setting[4]; /* CTRL1, CTRL2, TRQ_DAC, CTRL13. The disabled chip uses CTRL1 only. */
  uint8_t setting_valid, setting_hal;
  uint32_t reads;
} X1DriverSample;
enum { X1_POLICY_REGS = 5 };
typedef struct {
  uint16_t policy[X1_POLICY_REGS], supply_raw;
  uint8_t policy_checked, policy_hal, supply_hal, min_code, max_code;
  uint32_t supply_samples, policy_rereads;
} X1DriverMonitor;
X1Reason X1_DriveCheckPolicy(unsigned chip, unsigned index, X1DriverMonitor *monitor);
X1Reason X1_DriveSampleSupply(unsigned chip, X1DriverMonitor *monitor);
X1Reason X1_DrivePrepare(unsigned active_chip, X1DriverSample samples[2], int *fault_chip);
X1Reason X1_DriveEnable(unsigned active_chip, bool (*stop_requested)(void), int *fault_chip);
X1Reason X1_DriveRead(unsigned chip, unsigned reg, X1DriverSample *sample);
X1Reason X1_DriveVerifySetting(unsigned chip, unsigned slot, X1DriverSample *sample);
void X1_DriveSleep(void);
#endif
