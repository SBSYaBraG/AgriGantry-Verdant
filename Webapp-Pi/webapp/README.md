# AgriGantry Dashboard

**December 16, 2026** · Use [`arduino-garden` on the Pi 5](../README.md#start-the-installed-garden) for the installed Mega gantry. The desktop launcher opens the [simulator](#run-on-windows). The SSH launcher defaults to the separate STM32 bench if you omit `--profile`.

The browser renders the optional 3D view from an optimized FarmBot Genesis v1.8 CAD model. The physical dashboard estimates travel from commanded pulses. The model cannot observe a slipped belt, a detached tool or a dropped seed.

- X: dual-motor gantry (`XL`, `XR`) along the bed length
- Y: cross-slide across the gantry
- Z: vertical extrusion and universal tool mount

## Physical garden on the Pi 5 and Arduino Mega

The physical Garden uses the measured machine file and one USB connection to the printed-panel Mega. The Pi converts millimeters to signed STEP positions. The Mega ramps the axes, sequences the two pump gates, monitors drive alarms and reports the completed position. Position is calculated from emitted STEP pulses. Seed attachment and final placement need visual confirmation.

### Fill in the machine file

The physical dashboard uses `~/.config/agrigantry/garden-machine.json` on the Pi. Create it before the first launch, including when importing the recorded survey. From `Webapp-Pi/webapp` in a Pi checkout, copy the template once. The commands preserve an existing file.

```bash
mkdir -p ~/.config/agrigantry
cp -n garden-machine.example.json ~/.config/agrigantry/garden-machine.json
nano ~/.config/agrigantry/garden-machine.json
```

| Field | How to measure it |
| --- | --- |
| `drive_pulses_per_rev` | Read the four installed iCL drive switch settings against their pulse table. X1 and X2 share D11 and require the same setting. X/Y advance 20 teeth × 2 mm = 40 mm/rev. Direct-coupled Z advances 4 starts × 2 mm = 8 mm/rev. |
| `signed_travel_mm` | **Save measured spans** fills in this signed XYZ list after teaching both ends. Used only when the operator explicitly aligns all three datum marks and selects **use saved spans**. |
| `bed_xy_mm` | Enter measured soil edges as `[min_x, min_y, max_x, max_y]` in mm from the machine zero marks. With this field empty, the saved AgriGantry survey uses the taught X span as an estimate and leaves 50.8 mm at each end of Y. Entered soil edges apply directly. |
| `spot_xy_mm` | An empty object uses the six cell centers. Rows 1–3 divide X into thirds. Columns A and B divide Y into halves. An optional entry such as `"B2": [x_mm, y_mm]` selects another point within that cell. |
| `seeder_dock_mount_mm`, `water_dock_mount_mm` | The seated UTM mating-face coordinates `[x,y,z]` for each socket. Enter measured coordinates or use **Save seeder dock here** / **Save water dock** at the stationary seat. |
| `seeder_tip_below_mount_mm` | Measure vertically from the mating face to the installed needle tip, including the actual tool body and mounted needle. The model assumes the tip and tool centerline align in X and Y. |
| `seed_pickup_mount_mm` | **Save seed pickup here** records mount XYZ in millimeters for the selected crop. Jogging the installed needle to the seed surface accounts for its actual offset. Guided lettuce moves and the real and dry pickups use this same position. |
| `seed_tray_tip_mm`, `release_tip_z_mm` | A machine can also store a tray or bed release as a tip coordinate. The Pi subtracts the installed tool reach once to obtain mount Z. Positive world Z points downward. |
| `taught_drop_mount_z_mm` | **Controls → Machine setup → One real seed → Teach a lower release height → Save release height here** stores the attached mount Z over the bed, vacuum off. This height applies to all six cells and takes precedence over the tip calculation. |
| `clearance_mount_z_mm`, `seeder_extract_x_mm`, `approach_z_mm` | Enter a safe horizontal travel height measured with the seeder attached, the signed X displacement out of the socket, and the positive vertical distance for the slow approach. |
| `water_clearance_mount_z_mm`, `water_extract_x_mm`, `water_approach_z_mm` | Enter the corresponding measurements for the watering tool. **Fetch parked tool** and **Return attached tool** work with both pumps off. |

The template leaves the four drive values blank. Fill in `x1`, `x2`, `y` and `z` first. The surveyed panel used **1,600 pulses/revolution on each drive**, giving 40 pulses/mm on X and Y and 200 on Z. Confirm the physical switch settings before reusing this survey.

The four values let you open machine setup. To preview all six targets offline, also supply `bed_xy_mm` or [import the survey](#reference-verify-and-plant) with its signed spans and `grid_uses_full_xy_travel` flag. In a Pi checkout with [the dependencies installed](#run-directly-on-the-pi), run this from the webapp directory.

```bash
.venv/bin/python run_arduino.py --check-machine
```

### Switch between the dashboard and the keyboard jog panel

Use laptop PowerShell from the repository root. Set `$PiTarget` in each terminal to the current Pi login and address. The example address can change. For the keyboard panel, [install the USB relay script](../../Firmware/lib/Motors_Manual/README.md#printed-electrical-box-december-4) first. To start the physical dashboard, open the printed **Phone dashboard** link. **Controls → Move gantry** has four X/Y arrows and two Z arrows. Hold one to move continuously and release to brake. These arrows also work while finding the zero marks. Once an axis is referenced, the Mega limits the move to that axis’s taught travel.

```powershell
$PiTarget = "gtrlvr@192.168.2.87"
python .\Webapp-Pi\webapp\tools\host_on_pi.py $PiTarget --profile arduino-garden --foreground
```

To switch to the desktop jog panel, finish the move and press **Ctrl+C** in that PowerShell. Wait for **Garden dashboard stopped**, then run the second command.

```powershell
python .\Firmware\scripts\panel_jog.py --keys --pi $PiTarget --port /dev/ttyACM0
```

Use **End session** in the jog panel to release USB. The window’s **×** only minimizes it. Run the first command again to return to the dashboard.

To keep the page hosted during a handoff, click **Release USB to jog panel**, wait for **USB released**, then run the jog-panel command in a second PowerShell. After **End session**, click **Reconnect dashboard**. The host remembers an intentional USB release through page reloads and web-only updates. To stop an older background instance directly, run `python .\Webapp-Pi\webapp\tools\host_on_pi.py $PiTarget --stop` while idle.

### Reference, verify and plant

**December 12 jog-panel calibration.** These are the recorded values. Check **Tool and seed positions** for later saves on the Pi. The saved travel magnitudes are X 698.875, Y 580.000 and Z 550.205 mm. The seated dock is at (692.925, 369.500, 537.095) mm. Lettuce uses tray well **C2** at **X 684.850, Y 261.400, Z 490.130 mm** from the physical zero marks. Both stationary saves gave that position. Guided alignment, dry pickup and real lettuce planting use the same saved point. [C2 pickup](../../data/manual_calibration/lettuce-c2-20261212.json)

To apply the update, finish the current route, park the seeder and switch off vacuum. End any desktop jog session using the Mega. If the dashboard is running in foreground PowerShell, press Ctrl+C there once the machine is idle. Run this command from the Farm-Bot checkout.

```powershell
python .\Webapp-Pi\webapp\tools\host_on_pi.py $PiTarget --profile arduino-garden --foreground --apply-panel-calibration
```

The Pi backs up its machine file before changing it. A first import installs the recorded spans, dock and guide. The [separate C2 record](../../data/README.md#which-calibration-does-the-pi-use) supersedes C3 in the original survey. On a Pi with that survey already installed, the C2 update keeps the existing spans, dock, bed release and other crops. Reapplying the same two records preserves subsequent C2 saves. The import leaves bed release height to the operator. Open the printed dashboard link. If XYZ still shows the correct reference, continue from there. If the reference was lost or the spans changed, align the three physical zero marks before applying the saved spans. [December 12 survey](../../data/manual_calibration/garden-reference-20261212.json)

On the Arduino dashboard, **Find the zero marks** provides a jog button for each physical mark. Use **Travel** in open space and **Fine** near the mark. Once all three marks line up, **At XYZ zero marks · use saved spans** restores the recorded dimensions. Raw jogs, coordinate input and teaching controls are under **Advanced**.

To park in the center, open **Controls → Move gantry → Axis position** and click **Home all to 50%**. All three axes move together to the midpoints of their current taught ranges. Start with the vacuum off and the mount clear of the tool bay and tray. The dashboard confirms completion when the Mega reports all three target positions.

To adjust a station on the running dashboard, open **Controls → Machine setup → Tool and seed positions**. For the dock, seat the mount and click **Save seeder dock here** before pulling the tool out. For lettuce, select **Lettuce · C2**, jog the attached needle to the desired XYZ at the surface, release the arrows and click **Save seed pickup here** with vacuum off. If you attached the seeder manually, first click **Seeder attached and clear** once it is out of the socket. Each save displays the new mount coordinates and writes them to the Pi. During a loop, use **Garden → Finish current route & end loop** on the originating dashboard, then teach when idle. Park the seeder and start the next loop in the same tab using the same XYZ references.

**Seeder moves** uses the installed machine profile. With the mount empty, go to travel height, align dock Y then X, approach the seeder, and tap **Seat seeder** in 1 mm increments until seated. **Pull seeder clear** withdraws 4 inches horizontally. With the seeder attached and clear after referencing, use **Go to travel height → Align Y with C2 → Align X with C2 → Hover over C2**. The hover ends 15 mm above the saved pickup. Each button sends one position command. The Pi checks travel, position and drive status. The Mega must report the target before the move completes. Both pumps stay off.

**Brake move** decelerates a setup jog or positioning move and keeps the reference after a clean brake. **Emergency stop** interrupts motion immediately. The dashboard checks the Mega’s live XYZ reference when it reconnects. If the board resets, firmware is flashed, or the keyboard panel starts its own session, align the three physical marks and choose **At XYZ zero marks · use saved spans**. The stored spans and dock remain available.

### First setup and reference checks

1. For supervised testing, use the Mega image built by `pio run -e megaatmega2560-panel-jog` from `Firmware`. Close any serial keyboard session using the same Mega. With the dashboard dependencies installed, start the physical profile on the Pi from `Webapp-Pi/webapp` using `.venv/bin/python run_arduino.py --garden --port /dev/ttyACM0`. Open the printed LAN address. The laptop deployment helper also accepts `--profile arduino-garden`.
2. Under **Controls → Machine setup → Advanced**, start with a small jog in free space. The + and − jog buttons follow raw pulse direction. On Z, + raises the mount. Compare commanded travel with a ruler in **both** directions and check the return to a fixed mark. One motor turn corresponds to 40 mm on X/Y and 8 mm on Z. An entered switch setting or a returned pulse count alone cannot verify that distance.
3. Set a repeatable machine zero and far end for each axis. Setting the far end moves that one axis to 50%. Z zero is the upper end. Save the measured spans. On a later connection, manually align the mount to the same three zero marks before using the saved spans, or teach the endpoints again. After a reference, **Go to target** takes a millimeter coordinate on the selected axis.
4. Measure or teach the seated docks and seed tray. Verify each tool's extraction direction and clearance independently. A new **Fetch** starts with an empty mount and the selected tool parked. A **Return** starts with the specified tool attached and physically clear of the socket.
5. [Check the pickup and teach the bed release](#first-physical-seed-and-the-six-spot-loop). With the seeder parked and the mount empty, open **Garden**, choose a seed, tap a spot, inspect **Target coordinates**, then select **Plant from parked seeder**. Keep the commanding dashboard open and connected. The Mega fetches the tool, applies vacuum at the selected tray, waits 1.5 s, lifts to clearance, moves to the cell's X and Y, lowers to the release depth, switches vacuum off, waits 1.5 s, raises the mount and parks the tool.
6. **Cycle complete** requires the Mega's terminal planting reply. **Stop**, loss of the operator heartbeat or loss of USB interrupts the move. A fault during a world move invalidates its physical reference. Inspect the tool and the bed before clearing a stop or freeing an interrupted spot. The Pi stores spot outcomes next to the machine file in `garden-machine.spots.json`. A service restart never replays a job.

The Mega saves brief vacuum-related ALM transitions and monitors a 12-second tail after shutoff. A sustained HIGH still latches a drive alarm. Water dispensing continues to use the manual panel's held-key control.

### First physical seed and the six-spot loop

Only use this command for a firmware update. Follow the [panel upload precautions](../../Firmware/lib/Motors_Manual/README.md#printed-electrical-box-december-4) first. With the gantry idle and the keyboard panel closed, this optional command installs the built Mega sketch using AVRDUDE on the Pi, verifies it and starts the matching dashboard. Run it in laptop PowerShell from the Farm-Bot repository. Open the printed **Phone dashboard** link. The Mega restarts, so align all three physical marks before clicking **At XYZ zero marks · use saved spans**. The saved spans and stations are on the Pi.

```powershell
python .\Webapp-Pi\webapp\tools\host_on_pi.py $PiTarget --profile arduino-garden --flash-mega --foreground
```

1. Lift clear and disable drive and pump power before changing the needle. Check the new tip has clearance for horizontal travel. With the seeder attached and out of its socket, choose **Controls → Machine setup → Tool and seed positions → Seeder attached and clear** after referencing. If it is parked and the mount is empty, use **Advanced → Fetch parked tool** with the mount at travel height.
2. Before a bed delivery, verify the release height. To teach it, move the attached tool to clearance with the vacuum off, align over the bed, then lower to the desired height. Choose **Controls → Machine setup → One real seed → Teach a lower release height → Save release height here**. Return to clearance before moving horizontally. This Z applies to all six cells. The keyboard panel’s 95% setting stays in its own trial.
3. Click **Go to travel height**, **Align Y with C2**, then **Align X with C2** as available. Lower toward the seed surface under visual supervision. Use **Lower tip 10 mm** only while there is clear space, then **Lower tip 1 mm**. **Completed nozzle jogs** counts each button separately when the Mega confirms the expected endpoint. The counts survive tab changes and page refreshes during the same Pi session. A completed **Hover over C2**, a new axis reference, or restarting the host starts a fresh count.
4. With the nozzle still at the seed surface and the vacuum off, use **Save seed pickup here** for lettuce C2 if you changed the contact. Select the crop physically in C2 and click **Pick up here & lift**. Vacuum starts, waits 1.5 s, and stays on during the vertical lift and inspection. **No seed · vacuum off** releases over the tray and preserves the reference after a clean cancellation.
5. With a seed visible, choose an empty cell, **Bed release height**, then **Seed visible · deliver**. The gate stays on through the XY move and Z descent. The Mega switches it off at the commanded XYZ, waits 1.5 seconds and rises to travel. An optional **Travel height · catch container** trial requires a container at that spot and leaves the saved bed release alone.

### Repeating six-spot planting

1. Start with the seeder parked, the mount empty and all three physical zero marks referenced. Open **Garden → Six-spot planting**. With the C2 update installed, lettuce uses the taught contact and the machine's saved bed release. The survey uses Z 321.700 mm for travel. If the seed level or needle changes, use **Tool and seed positions → Save seed pickup here** with the stationary nozzle at the seed surface and save the bed height as needed.
2. Select **Lettuce → Start six-spot planting**. The Pi fetches the seeder once and commands one pickup and drop per spot in A1, B1, A2, B2, A3, B3 order. Each pickup starts suction and dwells 1.5 seconds. Each delivery travels at clearance, aligns X and Y, lowers to the bed release height, switches suction off, dwells 1.5 seconds and rises. After all six, the Mega parks the tool. The empty mount returns to X/Y zero at travel Z and the next pass begins. A standalone trial is optional.
3. From a connected Garden dashboard, drag a calibrated crop onto a spot or select the crop and tap the spot. An unvisited spot takes the next available delivery. A spot already started in this pass takes its override on the following pass. Each cell receives one commanded drop per complete pass. The displayed gate state, last cutoff, and completed route refer to the Mega outputs and counted STEP pulses. Confirm actual seed retention and deposition by eye.
4. **Finish current route & end loop** on the originating dashboard finishes the current seed, parks the seeder and returns to X/Y zero at travel Z. **Emergency stop** interrupts immediately and cuts suction. The next start is an explicit operator action. Inspect any interrupted planting before clearing its spot.
#### Dry rehearsal

With the same starting conditions, expand **Dry rehearsal**, choose a route and click **Start dry loop**. The gantry moves and the pump stays off during each dry visit.

| Dry route | At the tray | At the bed |
| --- | --- | --- |
| **Lettuce · C2 saved pickup** | Lower to the saved lettuce contact, pause 1.5 seconds and lift. | Stay at travel height. |
| **C2 · hover only** | Make a shallow clearance check. With the recorded setup Z goes from 321.7 to 322.7 mm. | Stay at travel height. |
| A calibrated crop under **Rehearse pickup and bed release** | Lower to that crop's saved pickup. | Lower to the saved bed release height. |

The dry loop parks the tool after **each** visit. After six visits it returns to X/Y zero at travel Z and repeats. **Dragging a calibrated crop to an empty cell on the same dashboard queues a real delivery with vacuum** between dry visits. To finish, use **Finish current route & end loop**.

The setup button **Hover over C2** has a different purpose. It brings the nozzle to 15 mm above the saved pickup for fine adjustment. If the seed level changes, stop the loop and [save the new C2 contact](#reference-verify-and-plant) before another pickup.

#### Keeping a route running

You can switch to another tab or application while an automatic route runs. Leave the originating dashboard open. It answers the Pi's status messages twice per second even in the background. An owner disconnect or two seconds without its reply stops the route and clears its queue. A different tab cannot keep the owner's route alive. A held manual arrow brakes on focus loss.

#### Garden grid

**December 13 garden layout.** Rows 1, 2 and 3 run along X, starting at the end nearest X zero. Column A is on the Y-zero side and B is on the Y-maximum side. The December 12 survey measured 698.875 mm of X travel and 580.000 mm of Y travel. Gabriel reports that the dirt nearly spans X, so the default uses the taught X limits as an estimate. The estimated Y soil edges are 50.8 and 529.2 mm from Y zero, leaving two inches at each end and 478.4 mm for planting.

| Garden row | X from zero (mm) | Column A · Y 170.4 mm | Column B · Y 409.6 mm |
| --- | ---: | --- | --- |
| 1 | 116.48 | A1 | B1 |
| 2 | 349.44 | A2 | B2 |
| 3 | 582.40 | A3 | B3 |

Adjacent row centers are 232.96 mm apart along X and the two column centers are 239.20 mm apart along Y. These centers apply to the physical dashboard, dry rehearsals and real deliveries when using the survey defaults. The Pi rounds each target to the nearest STEP pulse. Measured soil edges can replace the estimate in `bed_xy_mm`. Per-spot targets remain in machine X/Y coordinates and must fall within their labeled cell. The seeder dock and tray well have separate taught XYZ coordinates.

## Run on Windows

From `Webapp-Pi/webapp`, start the desktop simulator in PowerShell.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run.py
```

For a one-click start after setup, open `start_dashboard.py` in VS Code and press **▶ Run Python File**. On a desktop the launcher opens the verified local dashboard in your default browser and prints the same URL. The default is <http://localhost:5000>. It checks the checkout and running Python build before reusing a server. If an earlier build is still running, it looks for a current instance or a free port. Each separately hosted instance has its own simulation state. Use `--no-browser` for a terminal-only launch. Press `Ctrl+C` in the hosting terminal to stop a server you started.

In **Controls**, select **Home all** to start X, Y and Z together, or home each axis individually. Each homing cycle finds both ends and finishes at 50% of travel. The X/Y pad moves across the bed and the Z arrows raise or lower the tool. Each tap travels 10, 25 or 50 mm as selected. **Show 3D** loads the CAD model and its perspective cube. **Stop** discards outstanding travel. **Clear stop** allows a new command.

In **Garden**, drag a seed to one of six spots or select the seed and tap a spot. This saves a plan on the simulator. To preview placement, home all three axes, choose the planned spot and press **Place seed**. Expand **Target coordinates** to adjust X, Y and Z in millimetres from home. X/Y stay inside the selected spot and Z stays within simulated tool travel. The default Z is mid-travel. At arrival the simulator marks the spot **Growing**. An interrupted move returns the seed to **Planned**. This preview has no connection to the physical gantry. Garden plans are shared across connected clients and last until the simulator restarts.

In **Garden**, select any **Growing** plant and click **Mark ready to harvest**. Readiness is manual and immediate in this simulation. **Mark harvested** frees the spot. Under **Alerts → Show more**, **Low moisture** and **Harvest ready** target the selected plant. **High temperature** applies to the whole bed, even when it is empty. For a quick demonstration, **Add demo radish** fills an empty spot, and **Preview growing** advances an existing plan. Both work with the simulator stationary. The Garden badge totals open tasks. **View spot** opens the exact plant. Use **Mark watered** to resolve its watering task.

The Controls badge counts XL, XR, Y and Z motor alarms. A motor alarm halts motion and homing. **Clear demo alerts** clears injected motor, temperature and moisture warnings. A ready crop stays ready until harvested. **Clear stop** releases a separately latched stop.

**Bed conditions** shows soil moisture, air temperature, soil pH and relative humidity. **Show sample readings** supplies examples. A check marks a value inside its inclusive demo range. A triangle marks a high or low value or an active plant moisture warning. A dash marks missing, unrated or offline information. The simulator uses 30–60% soil moisture, 18–28 °C, pH 6–7 and 40–70% air humidity as demonstration ranges. A dry spot gets a warning even if the bed-wide moisture sample is in range.

**Tutorial** opens a topic picker for movement and machine view, planting and harvest, watering and conditions, and stops and alarms. Each topic has three short slides. **All topics** returns to the picker. **Close tutorial** or **Esc** returns to the section and garden spot you were using.

## Run on Raspberry Pi or Linux

### Host the Gabriel dashboard over SSH

For the **Pi 5 garden**, use the [physical dashboard launch command](#switch-between-the-dashboard-and-the-keyboard-jog-panel). For the **Pi 3 STM32 bench**, this Windows PowerShell example starts telemetry from the `Webapp-Pi/webapp` folder. Substitute your SSH login and address.

```powershell
py -3 tools/host_on_pi.py pi@192.168.1.141 --profile stm32
```

Enter the Pi password at the OpenSSH prompt. Open the printed **Phone dashboard** URL from a device that can reach the Pi on the LAN. The Pi serves the UI, assets and controller data. The phone renders the 3D model. Access from cellular or another site requires a route back to this LAN, such as a private VPN.

The [profile guide](../README.md#choose-a-dashboard-profile) lists all five modes. The launcher installs dependencies in the Pi user's private virtual environment and checks the running build and profile before printing the URL. By default, a background server continues after SSH disconnects. To stop that server when idle, run `py -3 tools/host_on_pi.py pi@192.168.1.141 --stop` with the same Pi address. For a foreground host, press Ctrl+C and wait for shutdown.

| Profile | Link and identity | What the phone can verify |
| --- | --- | --- |
| Arduino Mega physical garden | Pi 5 USB and `WORLD?` firmware identity | Select a crop and spot, follow each planting phase, and see the Mega's completion or interruption. The Pi requests a fresh position and alarm snapshot every 250 ms. |
| STM32 Test 14 | `/dev/serial0`, 115200 8N1, `PING` → `PONG` plus a valid `STATUS` | New controller reply number, STM32 uptime, X1 encoder counts and the three MCU enable commands. **Check driver SPI** requests one idle register scan, including U4/X1 and U5/X2. The report retains the before/after FAULT bytes, nFAULT samples, SPI status bits and control-register readbacks. |
| STM32 Test 15, `paired-x` | Same COMM wiring and a fresh `PAIR?` response from the firmware | The same idle telemetry, one owner-armed X move, X1 encoder evidence and separate U4/U5 register results. |
| Arduino Mega | `/dev/ttyACM0`, 115200 8N1, `?` firmware identity | Gabriel's `AGRIGANTRY-MANUAL-CAL-v1` reports positions, calibration and motor alarms in `STATUS`. Arturo's `AF434-GANTRY-v1` reports axis positions. Alarm state is unknown when the report omits it. Use `run_arduino.py --port <device>` on the Pi for a different USB port. |

The telemetry-only profiles read about once per second and mark a serial timeout or disconnected port in the UI. A browser update never advances the controller sample number. `/api/status` also exposes the last sample time, last SPI scan time and connection state. Leave the serial port to the dashboard during this stage. Test 14 cancels an arm on any other command and interprets a non-newline byte during motion as a stop request.

The simulator has virtual jog, homing, planting and demo controls. The `arduino-garden` profile operates the physical gantry. The `stm32` and `arduino` launch profiles supply physical telemetry. The explicit `paired-x` profile adds the single Test 15 command described below. Absolute travel and axis percentage require a calibrated reference.

### Pi 3 bench result, November 24, 2026

The Gabriel dashboard answered from `192.168.1.141:5000` on the LAN. A Socket.IO client observed two distinct STM32 samples (73 and 74). The JavaScript, stylesheet, seed artwork and 3D model served by the Pi matched the Gabriel checkout byte for byte.

At 15:39:36 EST an explicit **Check driver SPI** request completed over the web connection. U4/X1, U5/X2, U6/Y and U7/Z each returned `SPI=OK`, initial/settled `FAULT=0x00/0x00`, `nFAULT=1/1/1`, `STATUS_BITS=0x00`, `CTRL1=0x0F` and `CTRL2=0x06`. Following the scan the firmware continued replying with X/Y/Z enables `0/0/0` and X1 encoder count `0`. This verifies Pi hosting, live COMM telemetry and independent SPI readbacks including the unloaded X2 driver. Paired-X motor activation and a physical Arduino presentation run are separate tests.

**Phone access passed.** Gabriel opened the Pi-hosted dashboard on his phone, saw the STM32 reply number advance about once per second, and confirmed the displayed driver scan matched the values above. The reply number tracks new UART status samples. The register values and nFAULT levels belong to the most recent driver scan. Seed selection and demo alert triggers are simulator features.

### Run the supervised X-axis test

**Historical Test 15 procedure.** Use the [matching Test 15 firmware and bench configuration](../../Firmware/STM32G474/README.md#current-scope). The current project includes later Test 17 work. Check the image identity before programming. A matching filename alone does not identify the tested revision.

Test 15 adds one supervised revolution through both X drivers. The bench has a motor and encoder on X1 and an empty X2 motor connector. Leave the Pi COMM leads on their existing pins. If board wiring, ST-LINK target leads or the MOTION_OK jumper needs changing, shut down the board-powered Pi and switch off the bench supply before moving those connections. The existing hardware interlock must permit motion for the physical revolution. Any phone with access to the bench dashboard can arm an idle test. The same phone session must submit the move, and anyone viewing the test can request Stop.

1. With ST-LINK USB on the Pi and its SWD leads on JP1, copy `Firmware/STM32G474/build/Debug/AgriGantry_Rev1_Bringup.elf` from the laptop to the Pi user's home directory as `agrigantry-test15.elf`. In the Pi SSH terminal, run the command below. `Verified OK` confirms the programmed flash matches the image. `Resetting Target` starts the application, with D5 off and all drivers asleep.

   ```bash
   openocd -f interface/stlink.cfg -c "transport select hla_swd" -f target/stm32g4x.cfg -c "program {$HOME/agrigantry-test15.elf} verify reset exit"
   ```
2. In local Windows PowerShell, from `Webapp-Pi/webapp`, start the paired profile. It replaces the Gabriel telemetry server on the Pi and prints the phone URL. The board stays idle when the app starts.

   ```powershell
   py -3 tools/host_on_pi.py pi@192.168.1.141 --profile stm32 --profile paired-x
   ```

3. Open the printed URL, select **Controls** and find **X-axis bench test**. The ready state is **Ready for one supervised shaft revolution.** Confirm the STM32 reply number advances and the idle enable values are `0/0/0`. This is a stopping point before any physical activation.
4. For a supervised run with the shaft clear, tap **Arm X**, then **Run one revolution** within 30 seconds. Keep that phone on the controls and watch X1. D5 lights during the pulse train and goes dark when the outputs turn off. **Stop X** interrupts a running test. Losing the operator connection or leaving the controls also requests a stop. If the Pi or its serial link fails, the STM32 stops when its UART heartbeat expires.
5. Read the result on the phone. Look for 3,200 pulses, about 4,000 signed X1 counts, one index and both driver reports. The direction in the earlier X1-only run gave −3,999. Expand **Driver readbacks** for register details or for an interrupted run. After completion the reply counter resumes and X/Y/Z should read `0/0/0`. The app displays partial travel on a stop. Reopening the page retrieves the last result. Neither reloading nor tapping twice repeats the command. The original `stm32` launch profile restores observation-only operation.

**Preparation on November 24, 2026.** The ARM build, 12 native firmware cases and 22 dashboard tests passed. The decoder also accepted the UART result format emitted by the compiled C tests.

**Phone-commanded revolution passed on hardware the same day.** Gabriel saw X1 rotate. The dashboard showed `DONE`, 3,200 pulses, −3,998 X1 encoder counts and one index crossing. The Pi retained a 19,856 ms motion window. Both X drivers verified their settings and returned 34 diagnostic samples each. X2 participated with its motor socket empty. Afterward, the controller reported X/Y/Z enable commands `0/0/0`, and Gabriel observed D5 off. [Full hardware result and driver readbacks](../../Firmware/STM32G474/README.md#test-15-hardware-result)

### Run directly on the Pi

From a checkout of `Webapp-Pi/webapp`, the last line starts the simulator. For the physical setup, follow the [garden runner instructions](#first-setup-and-reference-checks) after preparing the machine file.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python run.py
```

Open the `On the WiFi` address printed at startup from a phone or laptop on
the same network.

## Important files

| Task | Open |
| --- | --- |
| Launch a profile or switch USB ownership | [Pi launcher](tools/host_on_pi.py) · [Arduino runner](run_arduino.py) · [Pi profiles](../README.md#choose-a-dashboard-profile) |
| Follow an operator command | [Browser controls](static/js/app.js) · [Socket.IO events](app.py) · [Mega route handling](hardware/panel_garden.py) |
| Inspect dimensions and targets | [Machine template](garden-machine.example.json) · [Coordinate calculations](hardware/gantry_geometry.py) · [Calibration records](../../data/README.md) |
| Inspect the simulator | [Desktop runner](run.py) · [Simulation and server settings](config.py) |
| Inspect the browser model | [Three.js scene](static/js/scene3d.js) · [Optimized model](static/models/farmbot_model.glb) · [Model preparation](tools/prepare_farmbot_model.py) |
| Test without moving hardware | [Test commands](../../Firmware/test/README) · [Dashboard tests](tests/) |

The original Onshape export is intentionally not committed. To rebuild the
web model, install the model-only tools outside the runtime environment:

```powershell
py -m venv model-tools
.\model-tools\Scripts\python.exe -m pip install trimesh fast-simplification numpy
.\model-tools\Scripts\python.exe tools\prepare_farmbot_model.py `
  "C:\path\to\FarmBot Genesis v1.8 Beta.glb" `
  static\models\farmbot_model.glb
```

The preparation script removes electronics, wiring, plumbing, cameras, and
tiny fasteners. It also makes these deliberate visual simplifications:

- All drag chains are excluded. A real drag chain bends between fixed and
  moving endpoints; the CAD chain is rigid and cannot follow the axes
  correctly without a separate procedural animation.
- The raised bed, soil, and X tracks are displayed at 65% of the official
  model's X length for evaluation. Simulation coordinates remain 0..2800 mm,
  mapped proportionally onto the shorter visual tracks.
- The two X-axis belt runs that rise to the moving gantry motors are excluded.
  Two simple flat belts remain along the tracks. The Y-axis belt is unchanged.
- The central wooden post inside the raised-bed soil area is excluded because
  browser mesh simplification distorted it into an obstructive triangular
  wedge. The bed walls and all exterior structure remain.

Tools remain named groups, and the model uses the nested motion hierarchy
`Gantry_X -> Y_Carriage -> Z_Extension`.

## Optional 3D view

The 3D view is off by default. Its Three.js module, WebGL context, and GLB are
loaded only after **Show 3D** is selected. A one-sided grass plane below the model keeps the bottom camera view usable. **Hide 3D** returns to the bed overview. Switching to Garden or Tutorial pauses rendering while the simulator continues running.

When 3D is on, the navigation cube in the upper-right selects top, bottom,
front, back, left, and right camera views. Each of its eight corners selects
the matching diagonal/isometric view. Click a face or corner to snap the
camera. The cube rotates to match the chosen view and is completely hidden
while 3D is off.

## Raspberry Pi 3 note

The Flask server and simulation are light. The browser displaying the page is
responsible for rendering the 3D scene:

- If the Pi hosts the server and a laptop/phone opens the WiFi URL, the client
  device does nearly all graphical work.
- If Chromium runs directly on the Pi's HDMI display, the Pi must both host and
  render. Expect lower frame rates. Use a modest display resolution and avoid
  other heavy applications.

The scene renders only when something changes, caps display pixel density,
uses no shadows, and keeps the GLB small enough for local-network use.
