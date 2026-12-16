# Mega panel and manual motion

**December 16, 2026** · The printed electrical box runs one Mega sketch with two ways to operate it. [Build the panel target](../../README.md#build-the-installed-panel) once. Give [one client at a time](../../../Webapp-Pi/README.md#switch-to-the-keyboard-jog-panel) access to USB.

| Choose | Coordinates and saved settings |
| --- | --- |
| [Keyboard panel](#printed-electrical-box-december-4) | Teach travel and stations for the current session. The desktop seed trial travels at Z 60% and releases at X 40%, Y 40%, Z 95%. The laptop records station saves and optional CSV trials. |
| [Pi 5 dashboard](../../../Webapp-Pi/webapp/README.md#physical-garden-on-the-pi-5-and-arduino-mega) | Reference the machine, use measured millimeters and select one of six bed cells. The Pi saves the seated dock, lettuce C2 pickup and bed release height independently. |

[Earlier AF-434 wiring](#earlier-af-434-calibration-setup) has its own environment and keyboard program.

## Read the physical garden firmware

The printed box uses the `megaatmega2560-panel-jog` environment. To follow one lettuce planting request from the Garden tab to the bed, read these files in order.

| Question | Where to look |
| --- | --- |
| What did the operator choose? | The Garden form is in [index.html](../../../Webapp-Pi/webapp/templates/index.html). In [app.js](../../../Webapp-Pi/webapp/static/js/app.js), `chooseSpot()` selects a crop and spot. Submitting the form sends the planting request. [panel_setup.html](../../../Webapp-Pi/webapp/templates/panel_setup.html) holds the reference, jog and station controls. |
| Where is that spot? | [garden-machine.example.json](../../../Webapp-Pi/webapp/garden-machine.example.json) names the measurements. In [gantry_geometry.py](../../../Webapp-Pi/webapp/hardware/gantry_geometry.py), `spot()` finds the cell in millimeters and `route()` converts each mount target to signed pulses. A taught mount Z already accounts for the needle. For tip-based measurements the Pi subtracts tool reach once. |
| What crosses the USB cable? | [run_arduino.py](../../../Webapp-Pi/webapp/run_arduino.py) starts the physical profile with `--garden`. [app.py](../../../Webapp-Pi/webapp/app.py) delivers the browser event to [panel_garden.py](../../../Webapp-Pi/webapp/hardware/panel_garden.py). Follow `_request()` for the outbound route and `_line()` for acknowledgement, alarms and the completed spot. |
| What does the Mega do next? | In [panel_jog_main.cpp](../../src/panel_jog_main.cpp), `processLine()` receives the command, `worldCommand()` decodes it and `startPlant()` checks the live travel bounds. `startPlantAction()` advances through the tool, seed, vacuum, drop and return. [panel_frame.h](../../src/panel_frame.h) checks the command's CRC before dispatch. |
| How does a target move the hardware? | [ManualConfig.h](ManualConfig.h) is the pin map. [ManualMotion.cpp](ManualMotion.cpp) ramps each move and `manualMotionTick()` emits STEP edges. [panel_pump.cpp](../../src/panel_pump.cpp) controls the MOSFET gates, [ManualSafety.cpp](ManualSafety.cpp) latches drive alarms, and [panel_alarm_trace.cpp](../../src/panel_alarm_trace.cpp) records alarm transitions around vacuum use. |
| Which parser is open in the IDE? | [ManualProtocol.cpp](ManualProtocol.cpp) and [ManualProtocol.h](ManualProtocol.h) belong to the earlier manual-calibration build. The printed box processes its serial commands in `panel_jog_main.cpp`. |

For example, **if** an X drive is set to 1,600 pulses/rev, a 10 mm X move takes `10 × 1600 / (20 × 2) = 400` pulses. Both X drives receive those same pulses on D11. [Pi 5 setup and commissioning](../../../Webapp-Pi/webapp/README.md#physical-garden-on-the-pi-5-and-arduino-mega) · [B2 software replay](../../../Webapp-Pi/webapp/tests/replay_panel_route.py)

### Vacuum and six-spot planting on the Mega

`WORLD CAPS` advertises `ATTACHED_SOW` on the garden firmware that supports the repeating planting pass. The Pi sends one bounded `WORLD PICK`, six individual `WORLD SOW` routes, and one `WORLD PARK`. Each sow uses the same 12 pulse fields as `WORLD PLANT` and finishes at the destination XY and travel Z with the seeder attached. The Pi then commands the empty return to the referenced X/Y zero at travel Z. Both endpoints and vacuum events are checked before counting a delivery.

During pickup, lift, horizontal travel and descent, the Pi supplies both the motion heartbeat and pump keepalive. The Mega checks all three destination pulse counts before D33 goes LOW for a normal drop. It waits 1.5 seconds at pickup and 1.5 seconds after release. During filtered vacuum operation the phase transition takes one snapshot of the alarm inputs. A brief HIGH defers that transition. The existing 5 ms sustained drive-alarm latch and 350 ms link watchdogs still stop the operation. `WORLD_VACUUM` reports the commanded gate. `TOOL,OFF,VACUUM` gives the gate duration, XYZ pulses and cutoff reason.

## Printed electrical box (December 4)

Use the `megaatmega2560-panel-jog` target with the printed enclosure. The
operator confirmed the following Mega connections.

| Drive | PUL (yellow) | DIR (blue) | ENA (green) | ALM (white) |
| --- | --- | --- | --- | --- |
| X1 | D11 | D10 | D9 | D8 |
| X2 | D11 | D6 | D5 | D4 |
| Y | D28 | D29 | D30 | D31 |
| Z | D22 | D23 | D24 | D25 |

One edge on D11 reaches both X drives. D7 is unused. D32 is the water gate and
D33 is the vacuum gate. Both gates are active HIGH and share the Mega ground
reference. Panel v4 preloads both gates LOW. The current keyboard controls
toggle the selected vacuum pump and run water while its key is held. External gate pulldowns
provide the off state while the Mega pins are high impedance during reset.
The iCL convention from the existing setup is LOW to enable and HIGH for
alarm. The first physical jog checks the direction of each axis and whether
the two X sides travel together.

**Build and upload.** From `Firmware`, run
`pio run -e megaatmega2560-panel-jog`. The image is
`.pio/build/megaatmega2560-panel-jog/firmware.hex`. For the first upload,
isolate the 24 V feeds to the motors and pumps and leave the Pi/USB Mega
powered. On a Pi with the compiled HEX and AVRDUDE, identify the Mega with
`ls -l /dev/serial/by-id/`, then use its actual device path in
`avrdude -p m2560 -c wiring -P <Mega-device> -b 115200 -D -U flash:w:firmware.hex:i`.
Wait for flash verification. Use the panel image for this enclosure.

**Jog from the laptop while the Mega stays plugged into the Pi.** Set
`$PiTarget` to the current SSH address in each PowerShell session. The
keyboard routes run on the laptop. The Pi needs Python 3, PySerial and the
USB relay. From the repository root, prepare the relay once or update it
after a change to `panel_jog.py` with the dashboard and panel idle.

```powershell
$PiTarget = "gtrlvr@192.168.2.87"
python -m pip install -r .\Firmware\scripts\requirements-manual.txt
ssh $PiTarget "mkdir -p ~/agrigantry-panel-jog && python3 -c 'import serial'"
scp .\Firmware\scripts\panel_jog.py "$($PiTarget):agrigantry-panel-jog/panel_jog.py"
```

If the Pi reports `No module named 'serial'`, install the Raspberry Pi OS
`python3-serial` package and repeat the relay check before opening USB.

For the optional distance console, in the laptop's `Firmware` directory run
`python scripts/panel_jog.py --pi <user@pi-host> --port /dev/ttyACM0`.
The Pi forwards the Mega's USB serial bytes over SSH. Opening the port can reset
the Mega. The laptop listens for `PANEL_BOOT` for up to eight seconds, then
sends `?`. The distance console recognizes panel firmware v1 through v4, reads the
four alarms and displays `panel>` with recording off. If identification times out,
the console reports the last reply it saw or that it received no reply.
Starting or ending a recording leaves the USB connection open.
You can also run the script directly on the USB host by omitting `--pi`.

**Drive with held keys.** Exit an open `panel>` prompt with `quit`. Upload the
current `megaatmega2560-panel-jog` image once. The Windows laptop then opens
the keyboard window with the following command from the repository root.

```powershell
python .\Firmware\scripts\panel_jog.py --keys --pi $PiTarget --port /dev/ttyACM0
```

The current image identifies as `AGRIGANTRY-PANEL-JOG-v4`. The window opens
with keyboard controls paused and reads the drive status. Click **Resume
controls** and release all control keys. Hold **A/D** for X−/X+ (both X
motors), **Left/Right** for Y−/Y+, and **W/S** for Z+/Z−. **Up/Down** also
drive Z+/Z−. When the window shows **Combine axis keys**, hold keys for two or
three axes together. For example, **D + Right** moves X+ and Y+. Add **W** for
Z+, or release **D** to brake just X while Y continues. Opposing keys on the
same axis brake that axis. W and Up both mean Z+ and count as one request.
The Mega waits 200 ms after enabling each axis. X and Y accelerate at
1,600 pulses/s² during jogging and Z at 4,400 pulses/s². Held-key cruise speeds are X 2,500,
Y 2,000 and Z 3,000 pulses/s. Taught Z moves can reach 3,600 pulses/s.
Releasing a direction key brakes its axis when no other key requests that
direction. Reversal brakes to zero before changing DIR. **Space** or switching
windows disarms the pump and brakes all moving axes. Each axis disables after
stopping. From receipt of a release at full jog speed, X takes about 1.14 s
and 1,420 pulses to brake. Y takes about 0.91 s and 910 pulses. Z brakes at 10,000 pulses/s², about 0.30 s and 450
commanded pulses. Travel on the actual machine also depends on communication
delay and whether the carriage follows the motor. A tap shorter than the enable delay can produce zero pulses.
Free jogging covers the full travel, even beyond a taught percentage. Keep the axis in view.

**To type in another app, use Alt+Tab, Pause controls or the title-bar ×.**
Switching away pauses the controls. The × also minimizes the panel to the taskbar.
Pausing brakes motion, cancels any pickup in progress and turns off either pump.
A seed held by vacuum can drop. The USB session stays open with its taught
endpoints, saved points and any active recording. Restore the same panel from
the taskbar, click **Resume controls**, release the keys and then press a fresh
command. The red **Stop** button also works while paused.

Click **End session** to disconnect. Opening a new USB session can reset the
Mega, which zeros its commanded coordinates and clears the taught ranges.
A fresh connection also clears the keyboard panel’s live dock and seed pickup
points. The Pi dashboard keeps its own [machine file](../../../Webapp-Pi/README.md#where-state-lives).

On taught X/Y moves, including alignment above the tool bay, acceleration is
2,400 pulses/s² and planned deceleration is 2,000 pulses/s². With enough travel,
X cruises at 3,000 pulses/s and begins braking about 2,250 pulses before its
target. Y cruises at 2,500 pulses/s and begins braking about 1,563 pulses out.
On short moves the remaining distance limits speed before cruise. The timer
counts the final STEP to the target. An iCL alarm and an operator emergency stop
can both cut the pulse train immediately.

**Esc**, **O** or the red **Stop** latches an immediate stop. After the
axes stop and the drive alarms clear, click **Clear stop**. In the earlier
panel, click **Resume controls** if paused, release the keys, then tap **L**.
The Mega acknowledges the clear and waits for a fresh motion command.
The laptop sends a heartbeat every 100 ms while the
key is held and repeats the release request at the same interval until the drive stops.
The Mega reports commanded STEP counts. Confirm shaft and carriage movement by observation.
For simultaneous jogging the console sends the complete X/Y/Z intent with each
change and repeats it every 100 ms. The Mega reports which drives are still
enabled and one snapshot of the three commanded pulse counts. If the window
reports **Single-axis firmware detected**, it uses the older one-axis controls.
Each axis has its own endpoint teaching controls and percentage slider.
**Home All to 50%** moves all taught axes to center together once all three
ranges are ready.
The Mega latches a stop after 350 ms of lost motion contact, including during braking.
The window also stops the session if the
Mega stops replying. Recording starts **OFF**. At rest with both tools disarmed,
press **R** before the first pickup move and again after returning the tool to save a
complete trial. You can record an entire run with manual keys. The CSV includes
the starting position, any taught ranges, movement, XYZ pulse counts, and tool
transitions. **P** reads status while idle.

### Hold a pump

With the keyboard window focused, select one tool at a time and wait for **armed**.

- **Vacuum (D33).** Tap and release **V**, then tap **F** once to pick up.
  Release F and jog any combination of axes, or use a taught **Go** move.
  Tap **F** again at the drop point. The gate goes LOW and the tool disarms.
  Start the next pickup with **V** again.
- **Water (D32).** Tap and release **H**, then hold **F** while watering.
  Release **F** to shut off and disarm water.
- **Vacuum alarm filtering.** With the current image, arming vacuum enables
  the filter while D33 is still LOW. An ALM pulse can be logged while suction
  continues. An input that stays HIGH across the 5 ms drive-alarm check stops
  the axes and the pump. A new jog or reversal waits for LOW inputs and a fresh
  held-key packet. Disarming vacuum ends the automatic filter. Water cuts off
  on a single sampled HIGH. The window offers the manual **T** switch only for
  earlier firmware that requires it.

The Mega handles selection, activation and timeout separately. Motor heartbeats
cannot keep a pump running. A 350 ms loss of pump messages, a drive fault,
or an emergency stop turns it off. Losing window focus sends an off command.
The trial CSV records the Mega's XYZ pulse counts at each transition and the
gate-on duration in milliseconds at shutoff. Measuring water volume or verifying
that the vacuum holds a seed requires a physical observation. A lost connection
can interrupt a CSV before the final off report reaches the laptop.

The alarm-reporting v4 build prints `PUMP ALM inputs` at startup status and
when you press **P**. If an alarm cuts the pump, look for `PUMP FAULT` in the
terminal or under **Last report** in the keyboard window. For example,
`PUMP FAULT VACUUM | ALM HIGH X1 (D8) | ALM LATCHED none` means the Mega saw
X1 HIGH at cutoff and no drive alarm had latched at that instant. A drive input
held HIGH for 5 ms can latch on a later poll. Multiple inputs appear together.
The window keeps the last report for the session. Recording is optional.

### Capture the vacuum alarm pattern

For an earlier pin-reporting v4 image, close the previous keyboard
window and run this in the laptop's Farm-Bot PowerShell. The Pi uses its existing USB relay.

```powershell
python .\Firmware\scripts\panel_jog.py --keys --alm-watch --pi $PiTarget --port /dev/ttyACM0
```

Leave the axes idle and the optional ALM mode OFF. Tap and release **V**, wait
for **armed**, then use F as shown in the window. If the pump cuts out, release
the keys and leave the window open until **ALM WATCH RESULT**.
The original **PUMP FAULT** line identifies the raw input at cutoff. The laptop then
requests four-pin status over the existing connection about every 100 ms for 12 s.
Only one request can be outstanding. The terminal timestamps each change in the observed
set of HIGH inputs. The result shows each pin's HIGH samples, observed LOW-to-HIGH
transitions and the actual spacing of replies. Times are relative to receipt of the
vacuum-off report. The four reads within each status reply happen in sequence.
If the operator starts a new tool or motion command, observation ends early.
An all-LOW observation after cutoff leaves the duration of the original HIGH unknown.
This mode waits for D33 to switch off before requesting status because a full status
reply occupies the Mega's foreground serial loop. The independent pump heartbeat,
cutoff and normal motion-key handling still run as before. Use **R** only if a CSV is wanted.

The locally built higher-resolution panel image announces
`VACUUM ALM trace sample_us=200 tail_ms=12000` in status. With this image, the same
window automatically uses Mega timestamps and stops issuing periodic status requests.
Timer5 samples X1/D8, X2/D4, Y/D31, Z/D25 and the D33 logic level at a nominal 5 kHz
from just before vacuum activation until 12 s after its first shutoff. Timer1 generates STEP.
Time zero in the report marks the firmware timestamp just after writing D33 LOW.
The terminal prints observed level changes and the separate input sample used by the
pump cutoff. The window keeps **ALM TRACE RESULT**, which includes each pin's observed
HIGH intervals, measured widths and the largest sampling gap. A HIGH seen only by
the cutoff check has an unresolved width. A pulse entirely between samples can be missed.

The Mega retains the most recent 32 pre-cutoff snapshots (including a quiet baseline
every 250 ms), the first 192 post-cutoff changes and the final levels. It reports
rolled prehistory, omitted changes and additional vacuum starts. Leave the controls
idle through the result for one uninterrupted trial. USB sends the frozen trace after
acquisition. D33 reports the logic command to the MOSFET. Verifying suction or
voltage at the pump requires a separate physical measurement.

The iCL manual documents a generic ALM fault output and assigns the five-second
diagnostic blink codes to the red drive LED. A repeating electrical pattern establishes
timing at the Mega input. The cause of that pattern requires separate evidence.
[STEPPERONLINE iCL Series User Manual, §§3.1.3 and 3.3](https://files.omc-stepperonline.com/iCL_Series_User_Manual.pdf#page=7)

### Stationary vacuum hold test

These instructions apply to the earlier stationary-test image. Its window
shows **Stationary vacuum ALM test** and hold-to-run vacuum. The current
travel image advertises `CAP AUTO_VACUUM_FILTER` and uses the V and F controls
described above. Both images use the same Pi USB relay.

1. With both tools off and the axes idle, press **T** or click the stationary
   test button. Wait for it to show **ON**. The stationary test locks
   motor and positioning commands and the water gate.
2. Tap and release **V**, wait for **armed**, then hold **F** while observing suction.
   Drive alarms are still sampled and latched for motor protection. Release **F**
   to shut off D33. The window and terminal show `VACUUM TEST gate_ms=…`, the
   ALM inputs observed HIGH during the hold, and latched drive alarms at the end.
   Gate time measures the Mega's command. Check actual suction at the nozzle.
3. Press **T** or click the same button to restore the normal cutoff. Releasing
   **F** leaves test mode selected for another supervised hold. Switching the
   option off while F is down disarms the pump and requires a fresh selection.
   Any latched drive alarm still needs inspection and a deliberate **L** after
   the inputs return LOW before jogging.

Focus loss, **Space**, emergency stop and the independent pump heartbeat still
shut off the pump. A reset, a new console handshake, an emergency stop or loss
of the pump heartbeat restores the normal mode. The 200 µs pin trace continues
for 12 s after release and the CSV remains opt-in.

### Teach travel and run a tool trial

1. Jog one axis to a usable endpoint and release the movement key. For X
   and Y, click **Set 0%** at the end you choose as zero. For Z, click
   **Mark first end** at either the raised end or the bed end.
2. Jog to the opposite usable end, release, and click **Set 100% & center**
   for X or Y, or **Mark other end & center** for Z. That click records the
   endpoint and moves the axis to 50%. Leave clearance from hard stops.
   The minimum span is 100 commanded pulses. On this gantry positive Z
   pulses lift the nozzle. Once both ends are taught, the Mega reports the
   upper Z end as 0% and the lower end as 100% in either teaching order.
3. Set an axis slider anywhere from 0 to 100 and click **Go**. For example,
   move to 95%, then set the slider to 5% and click **Go** again. Manual keys
   remain available beyond 95% for docking. A taught percentage estimates
   position from emitted pulses. Reteach after a Mega reset, after an active
   axis loses drive enable during a fault or emergency stop, or if the carriage
   moves independently of the pulses.
4. Once all three ranges are ready, open **Position / Home** and click
   **Home All to 50%** from a point with clearance for movement on all three axes.
   Each axis that needs travel starts in the same move, uses its own speed ramp,
   then disables at its midpoint. The axes can finish at different times.
   An already centered axis stays still. Space brakes the move. A wider dock
   or tool may require a manual lift or withdrawal before centering.

### Pick up the seeder

The updated Mega advertises `CAP SEEDER_PICKUP`. Use **Position / Home**
to teach the three axis ranges. Leave both pumps disarmed.

1. With the seeder still parked in its socket, jog the tool mount into the
   seated pickup position. Leave X where it is, release the jog keys, and
   click **Save seated seeder dock**. The window displays the XYZ pulse
   counts read by the Mega. This also works immediately after manually
   returning the tool, before you withdraw the mount.
2. Leave the seeder in its socket and withdraw the empty mount. From any clear
   starting position, the standalone pickup lifts to Z 50% if it is lower.
   A mount already above this height crosses at its current height and only
   descends after X and Y align with the socket.
3. Click **Start seeder pickup**. X and Y align above the saved socket while
   Z holds its travel coordinate. Z approaches to 3,000 pulses above the seat,
   then seats at up to 500 pulses/s. X pulls 3,806 pulses in the negative
   direction at up to 800 pulses/s with Y and Z fixed. The pickup motion
   ends there. Verify visually that the seeder is attached and clear of both
   retaining sides. Manual controls are available again when the move ends.
4. The red **Stop** button or **Esc** latches an immediate stop. **Space** or
   switching windows brakes and cancels the remaining moves. A drive fault
   or 350 ms of lost motion contact stops the sequence on the Mega. Inspect
   the tool and axes after an interruption. **L** clears a latched stop
   when the drive ALM inputs are healthy. The next pickup needs a fresh click.

Saving the dock is independent of teaching X zero. A new connection, Mega
reset, endpoint teach or latched stop clears the saved dock. Reteach missing
ranges and save the seated point again if the reference was cleared. A moved
fixture or a carriage shifted by hand also calls for a fresh reference.
Both pump gates stay off during pickup. To keep a CSV, press **R** at rest
before starting. The Mega supplies `PHASE` rows for `ALIGN_XY`, `APPROACH_Z`,
`SEAT_Z` and `EXTRACT_X` with the commanded coordinates at each transition.
Press **R** again at rest to finish the recording.

### Teach and plant one seed

1. Click **Resume controls**. Teach both ends of X, Y and Z for this session.
   Each axis goes to its midpoint after the second endpoint. Z measures depth,
   so the commanded move from 60% to 95% lowers the nozzle toward the bed.
   The plant command checks this direction before starting.
2. Seat the mount on the parked seeder, save the dock, then withdraw the
   empty mount and leave the seeder in the bay. Use **Start seeder pickup** to
   test fetching just the tool. Verify that the seeder is attached and clear.
3. Manually jog the nozzle to a seed. Tap **V**, release, then tap **F** to
   test suction. Tap **F** again to switch it off. Keep the axes still and
   click **Save seed pickup**, directly below **Save seated seeder dock** in
   **Position / Home**. Saving reads the current XYZ from the Mega. Each save
   also appends a reference to `data/manual_calibration/panel-pickup-points.jsonl`
   on the laptop. After a reset, teach the new setup in its own coordinates.
4. Check that the tool can cross the bed at **Z 60%** and that the nozzle
   clears the bed surface at the intended **X 40%, Y 40%, Z 95%**. Start from
   a position with room to move Z. Select the control for the physical tool state.

**If an older panel says to teach Z top first**, keep the current session open.
With the tool parked and the empty mount clear, mark the raised working end
with **Z → Set 0%**, then jog to the lower working end and click **Z → Set
100% & center**. This preserves X and Y. Teaching an endpoint clears the live
dock and seed points, so save the seated dock and the stationary seed pickup
again before planting. The firmware advertising `CAP Z_DEPTH_PERCENT` accepts
either Z end first.

| Control | Action |
| --- | --- |
| **Start seeder pickup** | Fetches the parked seeder and stops after extracting it from the socket. |
| **Pick up seed** | With the seeder attached, travels to the saved seed, applies vacuum, then raises Z to 60% and waits there with suction on. |
| **Drop seed & return** | Continues from that wait. X reaches 40%, then Y reaches 40%. Z stays at 60% through both moves. The nozzle then lowers to Z 95% and releases the seed. |
| **Full run → With seeder attached** | Picks up the seed, delivers it and returns the tool in one run. Use this when the tool is still attached after teaching. |
| **Full run → From parked seeder** | With the mount empty, fetches the tool first, then performs the same planting and return. |

After release the Mega raises Z to 60% before moving across to the tool bay,
approaches the socket from the extraction side, lowers to the saved seated Z,
slides the seeder back in on X, then withdraws the empty mount to Z 60%.
The nozzle stays still for 1.5 seconds after vacuum turns on at pickup and
for 1.5 seconds after it turns off at release. For the drop, Z moves from
60% to 95% in one move at its normal speed, with acceleration and endpoint
deceleration. Final approaches to the seed and the tool socket use the slower
contact speed. The Mega
reports STEP counts and vacuum gate state. Confirm the seed is held or
released and the tool is retained by the socket by observation.

Keep the panel in focus for automatic travel and the staged hold.
**Space** or focus loss cancels the route and turns off suction. The red
**Stop** also latches the drives. After inspecting the machine, **Clear stop**
re-enables operator commands when the alarm inputs are healthy. A fresh click
starts a run. The motion and pump heartbeats remain active during the staged
wait. A lost link or latched drive alarm stops the run.

### Update the Mega and launch the panel

Use **End session** in the old panel while the gantry is idle and both pumps
are off. Isolate the motor and pump supplies before flashing. Keep USB
power on the Mega. Use the [panel build](../../README.md#build-the-installed-panel)
and set `$PiTarget` as above. Copy the new image from the repository root.

```powershell
scp .\Firmware\.pio\build\megaatmega2560-panel-jog\firmware.hex "$($PiTarget):agrigantry-panel-jog/firmware-seeder-controls.hex"
```

Upload from the Pi SSH terminal and wait for AVRDUDE to verify the image.

```bash
cd ~/agrigantry-panel-jog && avrdude -p m2560 -c wiring -P /dev/ttyACM0 -b 115200 -D -U flash:w:firmware-seeder-controls.hex:i
```

After flash verification, launch the panel from the repository root in the same local PowerShell.

```powershell
python .\Firmware\scripts\panel_jog.py --keys --pi $PiTarget --port /dev/ttyACM0
```

### Mark a seeder or watering trial

Press **R** when the gantry is at rest with both pumps disarmed. Open **Seeder
markers** or **Water markers**. Click an approach or travel marker before
jogging. Click a completion marker when you see the seed or tool reach that
state. Repeating a stage records another timestamp, so a second pickup attempt
can be distinguished from the first.

| Seeder markers in order | Water markers in order |
| --- | --- |
| Approach seeder dock | Approach water dock |
| Seeder attached & clear | Water tool attached & clear |
| Go to seed pickup | Go to watering spot |
| Seed picked up | Watering complete |
| Carry seed to drop | Return water tool to dock |
| Seed dropped | Water tool docked |
| Return seeder to dock | |
| Seeder docked | |

The clicks annotate the laptop CSV. Keep using the motion keys and pump keys
to operate the machine. A `STAGE` row includes the chosen `stage`, the most
recently reported XYZ pulse coordinates and `pose_age_ms`, the age of that
sample when clicked. Later rows inherit the stage at receipt. Use the Mega's
timestamps relative to vacuum release for buffered ALM edges. One recording
can cover both tools. At the end, stop motion, disarm the pumps and press **R**
to save the trial. Recording stays off until the next **R**.

### Example tool sequence

| Trial stage | Operator action |
| --- | --- |
| Start and collect the vacuum tool | Press **R** at idle. Jog into its dock, then jog X until the tool clears the retaining sides. |
| Pick up a seed | Raise Z to the observed clearance (proposed 40–50%), go to the seed pickup X/Y, then lower toward the verified pickup height (proposed 90%). Tap **V**, release it, wait for **armed**, then tap **F**. |
| Place the seed | With vacuum on, raise Z, move X/Y to the bed spot and lower to the release height. Tap **F** again to drop and disarm. |
| Exchange tools | Raise clear, return and secure the vacuum tool. Move to the observed exchange Z (proposed 80% only if clear), align Y to the water tool and jog X to free it. |
| Water and return | Raise clear, position X/Y over the chosen spot, then lower. Select water and hold F for the desired interval. Release F, clear the bed, and return and secure the tool. Press **R** at idle to finish. |

The percentages in the table are starting estimates. The operator chooses
the actual dock and bed coordinates on the gantry. The keyboard supports
overlapping jogs. Each **Go** moves one taught axis. The keyboard trial delivers
to X 40%, Y 40% and Z 95%. Watering uses the manual pump control.

After applying drive power, type `status`. All four ALM inputs should read OK.
If a stop latched while drive power was off, `clear` releases it only after
the inputs are healthy. From a point with clearance, use `y 10` followed by
`y -10` for a small out-and-back check. A completed jog returns the selected
drive enables to their disabled state. Check that Z holds its physical position
when disabled before using it to carry a tool.

Enter one signed relative move at a time (X, Y or Z, 1–200 pulses, 300 pulses/s
maximum). The controller starts with no automatic move. Ctrl+C stops the drives
during a move. A drive alarm or a 350 ms heartbeat timeout also stops the move.
Coordinates are the signed STEP pulses emitted since Mega reset. The iCL ALM
signals report drive alarms.

**Record a pickup trial in the distance console.** At the `panel>` prompt, enter `record` once before
the simulated vacuum-tool, seed-pick and drop sequence. Jog normally, then enter
`end`. Each trial gets its own CSV with initial and final X/Y/Z coordinates,
the axis and signed pulse request for every jog, the position reached on completion
or interruption, and elapsed milliseconds. Subtract two positions to recover the
commanded travel between them. The sequence can be reviewed without naming any
waypoints. Confirm actual engagement, pickup and release by observation. A reset
or exit during recording closes the trace as interrupted.

The laptop command saves into the Gabriel project's `data/manual_calibration/`
while you work. A standalone console on the Pi uses `~/agrigantry-runs/panel-jog/`
when run outside the checkout. `--log-dir` overrides the destination. Ordinary
jogs before or after a trial create no CSV. The typed distance console only
issues motion, status and recording commands. Live pumps and absolute
positioning are available in the v4 keyboard window.

## Earlier AF-434 calibration setup

This is an intentionally separate Mega 2560 firmware for manually measuring
the travel of the ICL drivers on the earlier panel. It uses Arturo's
four-driver wiring, not `Motors_ICL`'s older pin assignments:

| Axis / motor | PUL | DIR | ENA | ALM |
|---|---:|---:|---:|---:|
| X-left | 9 | 8 | 22 | 26 |
| X-right | 7 | 6 | 23 | 27 |
| Y | 5 | 4 | 24 | 28 |
| Z | 3 | 2 | 25 | 29 |

### Safety model

- Build only `megaatmega2560-manual-calibration`. It excludes `main.cpp` and
  `encoder_test_main.cpp`.
- Startup leaves every driver disabled and all PUL pins low.
- A HIGH ALM input, `O`/`Esc`, or lost jog heartbeat latches a stop and disables
  all drivers.
- While calibrating, one axis may jog only while its keyboard key is held.
- After calibration, jogging is locked. Use percentage commands or `HOME`.
- `HOME` moves to the measured software 50% midpoint; it never drives into a
  physical endpoint and is not automatic homing.
- `HOME ALL` returns X, then Y, then Z to their 50% midpoints. It refuses to
  start unless all three axes were calibrated in this same power session.

### Calibration flow

1. Select an axis, start calibration, and jog it carefully to either endpoint.
2. Release the key. After two seconds, press Enter to confirm that endpoint.
3. Press the opposite jog direction. Before its first step the controller sets
   that confirmed endpoint to 0% and counts pulses toward the other end.
4. At the far endpoint, release, wait two seconds, and press Enter again.
5. The measured pulse count is the 0–100% travel range for this power session.

This build stores travel ranges and positions in RAM. A power cycle requires a
new manual reference.

### Build and run

From `Firmware`:

```powershell
pio run -e megaatmega2560-manual-calibration -t upload
python -m pip install -r scripts/requirements-manual.txt
python scripts/manual_keyboard_controller.py --port COM9
```

Keyboard controls: `F1`/`F2`/`F3` select X/Y/Z, `C` begins calibration,
`A`/`D` jog X, Left/Right jog Y, `W`/`S` jog Z, Enter confirms an endpoint,
and `1`–`5` request 10/25/50/75/90% on the selected calibrated axis.

`H` returns the selected calibrated axis to 50%. `G` sends `HOME ALL`.

### Position feedback

The iCL drives report alarms. The Mega estimates position from emitted pulses
and needs physical references after a reset. The separate [STM32 Rev. 1
bench](../../STM32G474/README.md#physical-x1-waypoint-result) measured A/B
feedback and index events on an unloaded shaft. Gantry stall detection and
automatic hard-stop homing still require machine-level validation.
