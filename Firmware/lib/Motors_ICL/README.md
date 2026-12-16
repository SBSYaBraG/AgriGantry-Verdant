# Original iCL controller

**December 16, 2026** · Historical Arduino Mega build, PlatformIO
environment `megaatmega2560`. Its switch inputs, serial commands and motor
pins belong to the original wiring.

**For the installed printed enclosure use the [Mega panel build](../../README.md#build-the-installed-panel).**
The original sketch assigns X STEP to D51 and the Z alarm input to D33.
The installed panel uses D11 for X STEP and D33 for the vacuum gate.
The two images are incompatible with each other's wiring.

## Trace the original controller

1. [main.cpp](../../src/main.cpp) initializes serial, motion, switches and alarms.
   [Config.h](Config.h) sets 115200 baud and disables automatic homing at startup.
2. [CommandProcessor.cpp](CommandProcessor.cpp) parses relative moves,
   percentage targets and system commands. [PositionManager.cpp](PositionManager.cpp)
   tracks the commanded axis coordinates.
3. [MotorControl.cpp](MotorControl.cpp) drives the axes.
   [SystemOperation.cpp](SystemOperation.cpp) coordinates homing and uses
   the [limit switch code](LimitSwitch.cpp).
4. [ALM_Monitor.cpp](ALM_Monitor.cpp) monitors the four motor alarm inputs.
   The Mega has no direct readout of the iCL shaft encoders.

The [later AF-434 calibration build](../Motors_Manual/README.md#earlier-af-434-calibration-setup)
and the [printed electrical box](../Motors_Manual/README.md#printed-electrical-box-december-4)
each have a separate pin map.
