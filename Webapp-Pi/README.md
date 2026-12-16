# AgriGantry on the Raspberry Pi

**December 16, 2026** · The installed garden uses the **Pi 5** to host a
Flask/Socket.IO dashboard and the **Mega 2560** to drive the machine over
USB. The phone or laptop renders the interface and optional 3D model.
The Pi computes destinations and checks controller replies. The Mega owns
pulse timing, pump outputs and the response to drive alarms.

[Operator guide](webapp/README.md#physical-garden-on-the-pi-5-and-arduino-mega) ·
[Build the panel firmware](../Firmware/README.md) ·
[Saved calibration](../data/README.md) ·
[Simulator](../README.md#try-the-dashboard-without-hardware)

## Choose a dashboard profile

| `host_on_pi.py --profile` | Controller connection | Use |
| --- | --- | --- |
| **`arduino-garden`** | Pi 5 → Mega USB, typically `/dev/ttyACM0` | Physical garden. Hold-to-jog arrows, reference marks, tool and seed teaching, planting and dry rehearsal. |
| `simulated` | None | Practice on a virtual garden with demo alerts and sample readings. `run.py` starts this mode locally. |
| `arduino` | Mega USB with earlier `AGRIGANTRY-MANUAL-CAL-v1` or `AF434-GANTRY-v1` firmware | Read controller telemetry from the earlier panels. |
| `stm32` | COMM UART, typically `/dev/serial0` | Rev. 1 telemetry and an on-demand four-driver SPI check. This is the SSH launcher's default. |
| `paired-x` | COMM UART with compatible Test 15 firmware | One explicitly armed X-axis bench move and driver readbacks. [Phone test result](../Firmware/STM32G474/README.md#test-15-hardware-result). |

## Start the installed garden

For an already configured machine, use Windows PowerShell **at the repository
root**. Set `$PiTarget` to the Pi's current SSH login and address. The
address below is an example. Keep the foreground terminal open while hosting.

```powershell
$PiTarget = "gtrlvr@192.168.2.87"
python .\Webapp-Pi\webapp\tools\host_on_pi.py $PiTarget --profile arduino-garden --foreground
```

Open the **Phone dashboard** URL printed in that terminal from a device on
the local network. The port can change. Check **Controller status** for a
live Mega reply before relying on the controls. The hosting command transfers
the dashboard code and can reuse a matching server. It leaves the Mega
firmware and saved calibration in place.

**First installation** needs SSH, Python 3 with virtual environments on the
Pi, access to the Mega USB port, a [panel sketch](../Firmware/README.md#build-the-installed-panel)
and [machine settings](webapp/README.md#fill-in-the-machine-file).
The optional `--apply-panel-calibration` imports the recorded spans, dock and
lettuce setup on a matching machine. `--flash-mega` programs the Mega with
a previously built image and resets it. Neither option is part of the normal
start command.

## Reference and run

1. With the machine stationary, check the tool state, clearances and live
   alarms. If XYZ is unreferenced, align all three physical marks first.
   **At XYZ zero marks · use saved spans** assigns coordinates without
   movement. **Home all to 50%** moves the referenced axes to their centers.
2. In **Controls → Machine setup → Tool and seed positions**, check the
   seated seeder dock and lettuce tray **C2** independently. Confirm travel
   clearance and the release height for the installed needle.
3. In **Garden**, choose a single delivery, **Start dry loop** or
   **Start six-spot planting**. A dry loop moves the gantry with suction
   off. Dragging a calibrated crop onto an empty spot during that loop
   queues a **real** pickup and delivery.
4. Keep the initiating dashboard open and connected. A manual jog brakes on
   focus loss. Automatic routes require the original dashboard's heartbeat.
   Use **Finish current route & end loop** for a planned stop or
   **Emergency stop** to interrupt immediately. Check the machine and any
   interrupted spot before restarting.

The [operator guide](webapp/README.md#repeating-six-spot-planting) covers
the six destinations, dry pickup depths, real deliveries and return to the bay.
A completed route reports commanded pulses and gate state. Check physical
seed pickup and release by eye.

## Switch to the keyboard jog panel

Only one program can own the Mega's serial port. First finish or stop the
route and check that the machine is idle with both pumps off.

- **Keep the dashboard open** — Click **Release USB to jog panel** and
  wait for **USB released**. Run the keyboard panel in a second terminal.
  Use **End session** there, then **Reconnect dashboard** in the browser.
- **Stop the foreground host** — Press Ctrl+C in the hosting terminal and
  wait for **Garden dashboard stopped**. Restart with the launch command
  above when the panel session ends.

From the repository root in the panel terminal, use the same SSH address.

```powershell
$PiTarget = "gtrlvr@192.168.2.87"
python .\Firmware\scripts\panel_jog.py --keys --pi $PiTarget --port /dev/ttyACM0
```

The [keyboard setup](../Firmware/lib/Motors_Manual/README.md#printed-electrical-box-december-4)
requires the USB relay script on the Pi. Closing the window with **×**
minimizes it. **End session** releases USB. Opening serial can reset the
Mega, so check the references after reconnecting.

## Where state lives

| Location | What survives a restart |
| --- | --- |
| `~/.config/agrigantry/garden-machine.json` on the Pi | Active drive scale, saved spans, tool stations, taught pickup and bed settings. |
| `~/.config/agrigantry/garden-machine.spots.json` on the Pi | Planting outcomes. Check interrupted jobs before clearing a spot. A restart does not resume motion. |
| [Calibration archive](../data/manual_calibration/) in this repository | Recorded surveys and keyboard trials. Live dashboard saves stay on the Pi. |
| Mega RAM | Current pulse counts and live reference state expire on reset. A saved span alone cannot establish the carriage location. |

## Read the implementation

- [host_on_pi.py](webapp/tools/host_on_pi.py) packages the app, manages the Pi process and applies optional calibration updates.
- [app.py](webapp/app.py) and [app.js](webapp/static/js/app.js) connect browser actions and controller status.
- [gantry_geometry.py](webapp/hardware/gantry_geometry.py) computes grid coordinates, tool heights and pulse targets.
- [panel_garden.py](webapp/hardware/panel_garden.py) handles serial ownership, station saves, loop order, heartbeats and results.
- [Earlier integration plan](MANUAL_CALIBRATION_INTEGRATION.md) and [legacy controller](README_LEGACY_CONTROLLER.md) preserve the previous design and protocol. The installed panel uses the `WORLD` commands documented in the [Mega guide](../Firmware/lib/Motors_Manual/README.md#read-the-physical-garden-firmware).
