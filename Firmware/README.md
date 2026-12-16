# AgriGantry firmware

**December 16, 2026** · The installed gantry uses the **Arduino Mega 2560**
in the printed electrical box. Build `megaatmega2560-panel-jog` for both the
Windows keyboard panel and the Raspberry Pi 5 planting dashboard. The same
sketch understands both clients, one at a time.

The [STM32G474 Rev. 1 project](STM32G474/README.md) has its own CubeMX/CMake
build and a separate unloaded encoder test bench.

## Choose the right firmware target

**Select the environment explicitly.** [platformio.ini](platformio.ini)
defaults to `megaatmega2560-encoder-test`. A bare `pio run` builds the bench
image. An open source tab in the editor does not determine the target.

| PlatformIO environment | Entry point | Hardware and purpose |
| --- | --- | --- |
| **`megaatmega2560-panel-jog`** | [panel_jog_main.cpp](src/panel_jog_main.cpp) | Installed Mega, four iCL drives, water and vacuum gates. Keyboard jogging, taught points and Pi garden routes. |
| `megaatmega2560-manual-calibration` | [manual_calibration_main.cpp](src/manual_calibration_main.cpp) | Earlier AF-434 wiring. One-axis teaching, percentage positioning and sequential midpoint return. |
| `megaatmega2560` | [main.cpp](src/main.cpp) | Original [Motors_ICL](lib/Motors_ICL/README.md) controller with a different pin map and homing commands. Startup homing is disabled. |
| `megaatmega2560-encoder-test` | [encoder_test_main.cpp](src/encoder_test_main.cpp) | Isolated 17HS19 motor, TB6600 driver and AM26LV32E receiver. Records A/B and index counts. |

### Build the installed panel

From this `Firmware` directory, use a terminal with PlatformIO Core on PATH.

```powershell
pio run -e megaatmega2560-panel-jog
```

The output is `.pio/build/megaatmega2560-panel-jog/firmware.hex`. This command
only builds the image. An ordinary dashboard launch leaves the installed
sketch in place. For a deliberate firmware change, follow the
[printed-box upload procedure](lib/Motors_Manual/README.md#printed-electrical-box-december-4)
or the [Pi upload guide](../Webapp-Pi/webapp/README.md#first-physical-seed-and-the-six-spot-loop).
Flashing restarts the Mega. Check wiring and isolate drive and pump power
before changing the image.

## Verify the installed hardware

The `AGRIGANTRY_PANEL_JOG` build flag selects the printed enclosure's
[pin map](lib/Motors_Manual/ManualConfig.h). X1 and X2 share the D11 pulse
line. Their direction, enable and alarm lines remain independent.

| Motor | STEP | DIR | ENA | ALM |
| --- | --- | --- | --- | --- |
| X1 | D11 | D10 | D9 | D8 |
| X2 | D11 | D6 | D5 | D4 |
| Y | D28 | D29 | D30 | D31 |
| Z | D22 | D23 | D24 | D25 |

The water gate is **D32** and the vacuum gate is **D33**. HIGH activates a
gate. Startup leaves both LOW, STEP LOW and the active-LOW driver enables
HIGH. The sketch waits for a command. It performs no automatic homing.

### Pick one USB client

| Client | What it does |
| --- | --- |
| [Pi 5 garden dashboard](../Webapp-Pi/README.md) | `arduino-garden` opens USB at 115200 baud. `WORLD?` identifies `AGRIGANTRY-PANEL-WORLD-v1`. The Pi sends measured targets and tracks each reply. |
| [Windows keyboard panel](lib/Motors_Manual/README.md#printed-electrical-box-december-4) | `panel_jog.py --keys` uses an SSH relay when USB is on the Pi. `?` identifies `AGRIGANTRY-PANEL-JOG-v4`. It supports held keys, pumps, manual teaching and recording. |

Both identity strings belong to the panel sketch. Keep the serial monitor
closed while either client owns USB. [Switch clients without a port conflict](../Webapp-Pi/webapp/README.md#switch-between-the-dashboard-and-the-keyboard-jog-panel).

The keyboard trial uses its own percentage targets. The browser uses the
Pi's millimeter profile. Saving a point in the keyboard panel records it
locally. Use **Save seed pickup here** in the dashboard to change the Pi's
active tray point. [Where the measurements live](../data/README.md).

## Follow a planting command

1. The Pi's [geometry code](../Webapp-Pi/webapp/hardware/gantry_geometry.py)
   converts the dock, tray and bed coordinates into signed pulse targets.
   [PanelGarden](../Webapp-Pi/webapp/hardware/panel_garden.py) sends the route.
2. [panel_frame.h](src/panel_frame.h) implements the checksum.
   [panel_jog_main.cpp](src/panel_jog_main.cpp) dispatches the command,
   validates travel and advances through the motion and pump phases.
3. [ManualMotion.cpp](lib/Motors_Manual/ManualMotion.cpp) ramps each move
   and emits pulses. [panel_pump.cpp](src/panel_pump.cpp) controls the gates.
   A normal pickup and release each include a 1.5 s dwell. The vacuum stays
   on through the lift, horizontal transfer and descent to the drop target.
4. [ManualSafety.cpp](lib/Motors_Manual/ManualSafety.cpp) monitors the four
   ALM inputs. [panel_alarm_trace.cpp](src/panel_alarm_trace.cpp) retains
   samples around pump operation. Brief HIGH inputs during filtered vacuum
   operation are recorded. A sustained HIGH can still latch a stop after
   the 5 ms debounce interval.

Motion and pump messages have separate 350 ms timeouts. Following a stop,
inspect the drive, tool and carriage before clearing the fault. Restore any
lost references at the physical marks. A completed move reports the STEP
pulses the Mega emitted. The iCL drives keep their encoder readings internal.

## Earlier hardware and test results

- **AF-434 calibration.** The [earlier setup](lib/Motors_Manual/README.md#earlier-af-434-calibration-setup)
  uses [manual_keyboard_controller.py](scripts/manual_keyboard_controller.py)
  and its own wiring. Its `HOME ALL` moves X, Y and Z in turn. The printed
  panel's **Home All to 50%** moves three referenced axes together.
- **Mega encoder bench.** The [test guide](lib/Motors_Enc/README.md)
  describes the differential receiver, serial commands and waveform captures.
  [export_encoder_readings.ps1](scripts/export_encoder_readings.ps1) converts
  monitor logs into [CSV summaries](../data/encoder/arduino_exports/).
- **STM32G474 bench.** The Pi 3 uses COMM UART for runtime commands and
  ST-LINK/SWD for programming. See the [supervised phone test](STM32G474/README.md#test-15-hardware-result),
  [shaft feedback measurements](STM32G474/README.md#physical-ten-minute-index-mark-run)
  and [bidirectional waypoint check](STM32G474/README.md#physical-x1-waypoint-result).
  The ±4-count limit applies to a settled, energized shaft on this bench.

## Check changes offline

From the repository root, use the [dashboard Python environment](../README.md#try-the-dashboard-without-hardware)
and a C++17 `g++` on PATH. The native tests compile the panel sketch against
a simulated Arduino interface. They skip when `g++` is missing.

```powershell
.\Webapp-Pi\webapp\.venv\Scripts\python.exe -B -m unittest discover -s Firmware/scripts/tests
```

The suite includes [Pi-to-sketch route replay](../Webapp-Pi/webapp/tests/replay_panel_route.py),
drive alarms, loss of contact, USB protocol handling and pump timing.
See [the test guide](test/README) for the dashboard and browser suites and
[CHANGELOG.md](CHANGELOG.md) for dated changes and physical observations.
