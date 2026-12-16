# AgriGantry measurements

**December 16, 2026** · Use this archive to reproduce the geometry or
interpret an earlier test. For the machine's current coordinates, check
**Controls → Machine setup → Tool and seed positions** on the Pi dashboard.
A later teaching can legitimately differ from the files here.

## Which calibration does the Pi use?

The [SSH launcher](../Webapp-Pi/webapp/tools/host_on_pi.py) reads two
records when an operator requests `--apply-panel-calibration`.

| Record | Role |
| --- | --- |
| [December 12 survey](manual_calibration/garden-reference-20261212.json) | Four drive settings, signed travel, seated seeder dock and guide geometry. The survey still contains the earlier C3 tray point. |
| [December 12 C2 selection](manual_calibration/lettuce-c2-20261212.json) | Replaces the lettuce source with the measured **C2** mount XYZ and labels the guide C2. Both dry contact and real pickup use this point. |
| [December 11 survey](manual_calibration/garden-reference-20261211.json) | Earlier setup retained for compatibility with matching old measurements. Its endpoints belong to a different session. |

The importer checks drive settings, backs up the previous configuration
before changing it and tracks which records have already been applied.
The active file is `~/.config/agrigantry/garden-machine.json` on the Pi.
Saving C2 in the dashboard updates that file independently of the dock.
Relaunching with the same imported records preserves a later teaching.

**Bed release height is separate.** The C2 record says where to pick up
lettuce. It does not set where to release it. Check the installed needle,
seed level and bed before using a previous pickup or release height.
[Calibration and operating procedure](../Webapp-Pi/webapp/README.md#reference-verify-and-plant)

## Reproduce the December 12 measurements

The printed panel counts commanded pulses. The survey uses 1,600 pulses
per revolution on each drive. A 20-tooth pulley with 2 mm belt pitch moves
40 mm per revolution. The direct-coupled four-start screw with 2 mm pitch
moves 8 mm per revolution.

| Axis | Zero → far endpoint, raw pulses | Pulses/mm | Signed span, mm |
| --- | ---: | ---: | ---: |
| X | −28,024 → −69 | 40 | +698.875 |
| Y | +14,999 → −8,201 | 40 | −580.000 |
| Z | +106,316 → −3,725 | 200 | −550.205 |

World coordinates increase from each zero toward the far end. Z zero is the
upper mark and positive world Z goes down. Convert a raw reading using
`(reading − zero) × sign(far − zero) / pulses_per_mm`. For instance the
saved C2 raw Y of +4,543 gives `(4543 − 14999) × (−1) / 40 = 261.400 mm`.

| Station (mount coordinates) | X, mm | Y, mm | Z, mm | Evidence |
| --- | ---: | ---: | ---: | --- |
| Seeder seated in the bay | 692.925 | 369.500 | 537.095 | [Dock trial](manual_calibration/panel-jog-20261212T183309264288Z.csv) |
| Lettuce C2, nozzle at seed surface | 684.850 | 261.400 | 490.130 | [C2 trial](manual_calibration/panel-jog-20261212T183641517255Z.csv) · [Station saves](manual_calibration/panel-pickup-points.jsonl) |

Both XYZ triples describe the tool mount. The C2 teaching already includes
the fitted needle's reach. Subtracting its length again would shift the target.
Tray C2 and bed cells A1–B3 are separate coordinate sets. The
[default bed grid](../Webapp-Pi/webapp/README.md#repeating-six-spot-planting)
uses the X travel as an estimate and excludes 50.8 mm at each end of Y.
Measured soil edges can replace that estimate.

## Read the test files

| Path | How to interpret it |
| --- | --- |
| [manual_calibration/](manual_calibration/) | `panel-jog-*.csv` contains operator-selected trials. Read `event`, `stage`, signed XYZ pulse totals, elapsed time and the sample age where present. Marker labels record operator intent. |
| [panel-pickup-points.jsonl](manual_calibration/panel-pickup-points.jsonl) | One JSON record per saved keyboard point. Pair the pulse reading with the endpoints in that record. A point save is separate from starting a CSV with **R**. |
| [encoder/arduino_exports/](encoder/arduino_exports/) | Historical Mega/TB6600 count summaries from [monitor logs](../Firmware/logs/). Check the drive setting for the capture date before comparing counts per STEP. |
| [encoder/scope_exports/](encoder/scope_exports/) | Reserved for manually exported scope waveforms. Match the timestamp and label to the serial summary. |
| [STM32 startup trace](encoder/2026-11-25_Rev1_X1_unloaded_Test17_startup_uart.txt) | A specific Test 17 run that stopped on index spacing. Compare with the later [ten-minute run](../Firmware/STM32G474/README.md#physical-ten-minute-index-mark-run). |

The iCL panel cannot verify physical carriage travel or deposited seed count
from its pulse totals. Keep visual measurements alongside the relevant trial.
The STM32 bench measures an unloaded shaft. Its encoder Z signal is a
once-per-revolution index channel, unrelated to the gantry's vertical Z axis.
