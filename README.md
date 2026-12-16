# AgriGantry

AgriGantry is a three-axis raised-bed gardening prototype for a senior design project. An operator can
choose a crop and a bed spot in a browser. The machine can fetch the seeder,
pick up seeds by vacuum, carry them to the selected spot, release them and
return the tool to its bay.

**Project status · December 16, 2026** — The installed gantry uses a
**Raspberry Pi 5, Arduino Mega 2560 and four iCL drives**. The custom
STM32G474 Rev. 1 controller has a separate encoder-equipped motor bench.
Both systems share the dashboard code.

[Run the simulator](#try-the-dashboard-without-hardware) ·
[Operate the gantry](Webapp-Pi/webapp/README.md#physical-garden-on-the-pi-5-and-arduino-mega) ·
[Build the Mega firmware](Firmware/README.md) ·
[Review the bench results](Firmware/STM32G474/README.md#current-scope)

## How a seed reaches the bed

| Stage | What happens |
| --- | --- |
| Reference | The operator aligns X, Y and Z to physical marks and applies the saved travel spans. This establishes coordinates without moving the axes. |
| Plan | The Pi converts a garden spot and the taught tool and tray positions from millimeters into signed STEP targets. |
| Move | The Mega drives X1 and X2 from a shared STEP signal, controls Y and Z, sequences the vacuum gate and monitors drive alarms. |
| Verify | The dashboard shows controller replies, motion progress and the completion or interruption of a route. The operator checks tool attachment and seed delivery by eye. |

The current lettuce pickup is **C2 in the seed tray**. The six destinations
in the **garden bed** are A1/B1, A2/B2 and A3/B3. Row numbers advance along
X. Columns A and B divide Y. [See the layout and loop behavior](Webapp-Pi/webapp/README.md#repeating-six-spot-planting).

## Try the dashboard without hardware

From the repository root in Windows PowerShell, run the simulator locally.
It needs Python and the web dependencies. The Pi and motor controllers can
stay disconnected.

```powershell
Set-Location .\Webapp-Pi\webapp
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe start_dashboard.py
```

In **Controls**, select **Home all**. In **Garden**, choose a crop, tap a
spot and select **Place seed**. **Show 3D** opens the gantry view.
The simulator uses its own dimensions, sample conditions and alerts.

> **Before moving the physical machine**
>
> Use the `arduino-garden` dashboard profile and the
> `megaatmega2560-panel-jog` firmware. Check the mounting and clearances,
> especially near the electrical box. Keep the controller's USB port with
> one application at a time. **Dry rehearsal moves the hardware.**
> [Physical setup and USB handoff](Webapp-Pi/README.md)

## What works and what remains to verify

| System | Evidence | Limits |
| --- | --- | --- |
| Installed Mega gantry | Supervised manual positioning, seeder pickup, vacuum transfer, release and tool return. The water pump also ran under manual control. | The Mega counts emitted STEP pulses. It receives drive alarms but cannot read the iCL encoders. Seed count, water volume and physical placement still need observation. |
| Pi 5 garden dashboard | The operator used the live dashboard to teach stations, pick up seeds and run planting and rehearsal moves. [Offline route tests](Webapp-Pi/webapp/tests/test_panel_garden.py) cover the six-spot grid and queuing real deliveries during dry runs. | Use physical reference marks and supervise the machine. A completed route reports commanded motion. No sensor confirms that a seed landed. |
| Rev. 1 STM32 bench | The Pi 3 hosted a phone-commanded [X1 revolution](Firmware/STM32G474/README.md#test-15-hardware-result). In a later [ten-minute run](Firmware/STM32G474/README.md#physical-ten-minute-index-mark-run), all 18 unloaded returns settled at +3 encoder counts under torque. | Five extra raw index edges occurred. The 30-minute qualification and loaded gantry tests remain open. |

## Find the right files

| Topic | Guide |
| --- | --- |
| Mega build targets, wiring and controls | [Firmware](Firmware/README.md) · [Printed panel and keyboard](Firmware/lib/Motors_Manual/README.md) |
| Pi hosting, profiles and USB ownership | [Pi overview](Webapp-Pi/README.md) · [Dashboard operator guide](Webapp-Pi/webapp/README.md) |
| Dimensions, calibration and recorded runs | [Measurement archive](data/README.md) · [Coordinate conversion](Webapp-Pi/webapp/hardware/gantry_geometry.py) |
| Encoder and driver experiments | [Mega/TB6600 bench](Firmware/lib/Motors_Enc/README.md) · [STM32G474/DRV8461 bench](Firmware/STM32G474/README.md) |
| Browser model and lettuce image classification | [3D model preparation](Webapp-Pi/webapp/README.md#important-files) · [Vision experiment](AI/README.md) |
| Engineering history | [Dated firmware and system changes](Firmware/CHANGELOG.md) |

The next integration work is to verify physical placement against bed
measurements, evaluate motion under load and establish reliable position
feedback before unattended operation. Keep new test results separate from
simulation results and date hardware changes in the engineering history.
Keep generated builds, Python environments, credentials and trained model
artifacts outside Git. See the [repository ignore rules](.gitignore).
