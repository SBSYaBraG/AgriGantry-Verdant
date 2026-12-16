# STM32G474 Rev1 bring-up firmware

This is the STM32CubeMX/CMake project for the AgriGantry Rev1 controller based
on an STM32G474. It is intentionally separate from the Arduino Mega
PlatformIO project in `Firmware/` so neither controller can be built or
flashed by accident.

## Current scope

**December 16, 2026** · This project records the custom controller bench.
For the installed gantry, use the [Mega panel firmware](../README.md#build-the-installed-panel).
The two builds have different drive electronics, motion protocols and pulse scales.

The last [four-leg waypoint check](#physical-x1-waypoint-result) passed all
four endpoints. The two approaches to +1,000 counts settled at +1,002 and
+1,001. The final held position was +1 count and the post-release sample
was +8. The ±4-count requirement applies to the 100 ms settling interval
under torque. It does not bound every moving sample or the unpowered shaft.
[Driver monitoring](#drv8461-features-used-on-the-x-bench) · [Ten-minute index results](#physical-ten-minute-index-mark-run)

The dated results below describe several different firmware revisions.
Build paths, archived images and recovery folders refer to the corresponding
lab runs. Check the revision and image identity before reproducing a test.

U4/X1 completed 18 unloaded round trips, 15 revolutions each way, on one encoder reference. All 18 returns settled at +3 counts. Five extra raw Z rises were recorded. The earlier U5 comparison passed one slow round trip with the same X1 encoder. [Ten-minute U4 measurements](#physical-ten-minute-index-mark-run) · [What the shaft loop proves](#shaft-position-feedback-and-machine-coordinates) · [U5 comparison](#test-17-u5-return-result)

Test 17 passed unloaded X1 positioning at limits of 200, 500, 1,000, 2,000 and 3,000 STEP/s. Ten one-turn round trips at up to 1,000 STEP/s returned within +2 to +3 encoder counts of a single zero. At 3,000 STEP/s two returns settled at +4 and +3. On a separate 3⅛-turn move each way, all four measured index intervals were exactly 4,000 counts. The STM32 also stopped on an explicit UART Stop and on a 1,200 ms heartbeat gap, with all three enable commands LOW afterward. The first endurance attempt stopped on the encoder index at 5 min 50 s. A later startup trace recorded a brief A/B reversal between two Z rises three counts and 47 ms apart. The latest endurance retry reproduced the three-count separation at 46 ms. Both drivers reported clear FAULT and DIAG2 registers. The 30-minute qualification remains open. [Endurance retry](#test-17-one-revolution-z-observation) · [Startup trace](#test-17-measured-startup-index-edges) · [Earlier powered repeat](#test-17-powered-startup-index-repeat) · [Stationary result](#test-17-stationary-index-result-and-startup-capture) · [Endurance stop and recheck](#test-17-endurance-index-stop) · [Ten round trips](#test-17-ten-round-trip-result) · [Index spacing](#test-17-index-spacing-result) · [3,000 STEP/s result](#test-17-top-speed-result) · [2,000 STEP/s result](#test-17-fast-speed-result) · [1,000 STEP/s result](#test-17-medium-speed-result) · [500 STEP/s result](#test-17-repeatability-result) · [Full turn at 200 STEP/s](#test-17-full-turn-result) · [Nudge](#test-17-hardware-result) · [UART Stop](#test-17-uart-stop-result) · [Heartbeat loss](#test-17-heartbeat-loss-result)

Test 16 adds a ten-revolution X-axis encoder and communications check to the one-turn Test 15 firmware. One motor and encoder connect at X1. Both X drivers receive the shared STEP train and report their status independently. Test 15 passed on the bench. In the first Test 16 hardware run the cumulative encoder error stayed at +1 count through all ten turns. The terminal flagged a one-count change with the outputs disabled after the run. [Test 16 hardware result](#test-16-hardware-result)

Gabriel commit `2c145b9` contains the tested Test 15 source. The known-good Test 14 recovery folder in the dedicated bring-up project is `Test_Baselines/Test14_PiX1Revolution_Pass`. Its ELF SHA-256 is `B642ECFAABB45DAFB4AC1C729F6C937B3497343B2F332CEB48795081A396473A`.

## Test 17 — X1 closed-loop position control

Speed, return accuracy, index spacing and endurance on this unloaded X1 setup are stages of Test 17.

The single unloaded motor and its encoder connect at X1. The STM32 latches TIM5 once after rotor alignment. Each job moves outward and returns to that same encoder reference for every pair. Positive STEP travel corresponds to decreasing TIM5 counts on the measured wiring. One turn is 3,200 STEP pulses and 4,000 counts. This is a relative shaft reference on a table. Gantry travel and homing need a physical reference.

### CubeMX and build

The generated Gabriel project assigns PE3 (`STEP_X`) to TIM20_CH2 on AF6. TIM20 runs from the 16 MHz APB2 timer clock with prescaler 15, up counting, initial ARR 999 and repetition count 0. Channel 2 uses PWM mode 2, compare 996, high polarity and reset idle state. Both break inputs and automatic output are disabled. `MX_GPIO_Init()` sets the three enables and three sleep commands LOW before the timer setup. CubeMX briefly assigns AF6 with the timer and outputs disabled. `PiUart_Init()` then parks PE3 LOW before accepting UART commands. A closed-loop job restores AF6 and starts bounded pulses after the driver checks. D5 is off at idle, lights after alignment for the out/back sequence, then goes off at shutdown. [Generated timer setup](Core/Src/tim.c) · [STEP control](Core/Src/x1_step_timer.c)

From the firmware directory, with CMake, Ninja and Arm GNU tools on PATH, use:

```powershell
cmake --preset Debug -B build/Test17-Index-Debug
cmake --build build/Test17-Index-Debug --clean-first
python tools/closed_loop_bench.py package build/Test17-Index-Debug/AgriGantry_Rev1_Bringup.elf
```

Packaging checks the CubeMX pin and label, timer settings, channel, initialization order and linked symbols. The on-target `CL?` independently checks the configured timer and encoder before an arm is accepted. The earlier image and complete Test 16 source are preserved in the standalone bring-up project's `Test_Baselines/Test16_TenTurns_X1/Test16_firmware.zip`. Its original Pi program is also in that archive.

The reviewed November 24 Test 17 Debug image uses 48,080 B of flash and 4,936 B of RAM. The clean build completed with zero warnings and errors. All 22 firmware/runner host tests and 23 dashboard regression tests passed. The SHA-256 of the ELF inside `build/Test17-Debug/agrigantry-test17.pyz` is `8088D978DC11A61B4B769A18698CA53EEE40936E9E8C80FA80701FE9534E092D`. For this image, `x1_run` is at `0x2000059C` in SRAM and occupies `0x660` bytes. `CLLOG` retrieves its decoded report over COMM.

### Test 17 hardware result

On November 24 the Pi terminal reported `CLRESULT id=1 reason=DONE legs=2 pulses=803 pending=0 chip=0 ref=1 ms=5381` for the unloaded X1 `nudge`. The firmware limited the job to 200 STEP pulses/s and used a single encoder reference captured after rotor alignment. Each endpoint met the ±4-count settling limit for 100 ms under torque.

| Leg | Target (counts) | Measured (counts) | Error (counts) | STEP pulses | Peak tracking error (counts) | Z edges |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Outward | −500 | −503 | −3 | 400 | 5 | 1 |
| Return | 0 | +2 | +2 | 403 | 5 | 1 |

Both legs took 2,590 ms. The STM32 adjusted the pulse rate on 112 outward frames and 91 return frames. The released position was +3 counts at 100 ms, a one-count shift from the held endpoint. The Pi's separate idle-to-idle displacement was −6 counts, measured from before rotor alignment. The one Z crossing on each leg is consistent with crossing the same marker in each direction. The short excursion yielded zero complete same-direction Z-to-Z intervals.

The runner verified both X drivers' FAULT and DIAG2 checks and U4/U5 configuration readbacks. U4 reported `CTRL1=0x8F`, U5 reported `CTRL1=0x0F`, and the nFAULT mask was zero. The STM32 counted 26 heartbeats, a maximum gap of 234 ms, a maximum control frame of 10 ms and zero UART RX/TX errors. The final STATUS showed all three enables LOW.

### Test 17 UART Stop result

**Physical PASS.** On November 24 the Pi armed job 2 for a one-turn outward move at up to 200 STEP/s. After receiving a live encoder sample of −137 counts, the runner sent the UART Stop byte (`!`). The STM32 returned `reason=STOPPED legs=0 pulses=111 pending=2`. It confirmed 111 pulses in finished timer groups. The interrupted group could have delivered up to two additional pulses. The final encoder sample under torque was −138 counts and the sample 100 ms after release was −134. The reported +3,862-count endpoint error is the distance left to the −4,000-count target when Stop interrupted the move. Peak tracking error during motion was four counts.

The Pi received the result 126 ms after sending Stop. That interval includes the shutdown register reads, the release sample and UART reporting. Each X driver had 19 live reads, final FAULT and DIAG2 frames of `0xC000` and successful shutdown transfers. The nFAULT mask and both UART error counters were zero. Final STATUS showed X/Y/Z enable commands `0/0/0`, and the controller reported `state=LATCHED timer=1 enc=1 id=2`.

### Test 17 heartbeat loss result

**Physical PASS.** During job 3 the Pi deliberately withheld heartbeats while it continued reading COMM. The STM32 recorded five heartbeats, then a gap of exactly 1,200 ms. It interrupted the first outward leg and returned `CLRESULT id=3 reason=LINK_LOST legs=0 pulses=316 pending=2 chip=0 ref=1 ms=2049`. It confirmed 316 STEP pulses in completed timer groups, with up to two additional pulses possible in the interrupted group. Peak tracking error was five encoder counts. The shaft was at −395 counts under torque and −389 at the 100 ms release sample.

The Pi printed 1.155 s from the moment it began withholding heartbeats to receipt of the result, including shutdown reads. The STM32 timed its 1.200 s deadline from the last heartbeat it received. The maximum control frame was 10 ms, the nFAULT mask was zero, and UART RX/TX errors were zero. Post-run STATUS showed X/Y/Z enable commands `0/0/0`, followed by `state=LATCHED timer=1 enc=1 id=3`. The next attended job is `turn`, one full revolution outward and back at up to 200 STEP/s after an explicit `clear` and fresh arm.

### Test 17 full turn result

**Physical PASS.** Unloaded X1 completed job 4 in 33.381 s at a 200 STEP/s limit. The outward leg settled at −3,999 counts against a −4,000 target. The return settled at +3 counts against zero, equivalent to 0.27° at 4,000 counts per revolution. Both met the ±4-count tolerance. The encoder read +3 again 100 ms after the drivers released. Each leg crossed the Z index once. The controller issued 3,201 and 3,204 confirmed STEP pulses, respectively, and recorded peak tracking errors of six and seven counts during travel.

Both drivers returned clear FAULT and DIAG2 registers. The nFAULT mask and UART RX/TX errors were zero. Post-run STATUS showed all three enable commands LOW. The runner's separate idle displacement of −8 counts compares the shaft position before alignment to its position after shutdown. The closed-loop move used the reference captured after alignment. Repeated jobs can measure whether idle displacement accumulates.

### X1 repeatability at 500 STEP/s

Use the same unloaded X1 bench and the Test 17 firmware already on the STM32. This stage starts in the opposite direction from job 4. It commands three one-turn round trips at up to 500 STEP/s in a single job. The encoder target alternates between +4,000 and zero. The shaft reference is captured once, so an error on one return stays visible on the next.

1. Power the bench and let the Pi boot. On the laptop, open the launcher in the Gabriel checkout and use **Run Python File** in VS Code. Windows OpenSSH may prompt for the Pi password during the transfer and again for the terminal session. The default SSH address is `pi@192.168.1.141`. If it changes, pass the new SSH destination as the launcher's argument. [Open the launcher](tools/start_x1_repeatability.py)
2. The launcher sends two Python modules in a console-only archive. The Pi checks that COMM is free, the timer and encoder are ready, and the motor enable commands are LOW. Type `RUN X1` at the Pi runner's prompt to start. Keep the terminal open. D5 lights during the move and goes off at shutdown. Ctrl+C requests a stop. The archive contains no firmware image.
3. Read the outward and return error for each pair at the bottom of the terminal. Each endpoint must stay within ±4 counts (±0.36°) for 100 ms under torque. The peak tracking error compares the shaft to its moving target throughout the job and can exceed four counts. The released position is a separate sample 100 ms after shutdown. The runner reports PASS only after endpoint, index, driver, communication and disabled-output checks. All raw UART lines, including those hidden in the brief display, are in the printed `~/agrigantry-runs/test17-*.txt` file.

Local simulation completed six legs in 42.141 s, with 19,200 confirmed pulses, three returns to zero and a peak tracking error of two counts.

### Test 17 repeatability result

**Physical PASS, November 25.** Gabriel ran the profile from the open Pi SSH terminal using the previously installed package and `run custom --steps -3200 --pps 500 --cycles 3`. The STM32 reported `CLRESULT id=1 reason=DONE legs=6 pulses=19222 pending=0 chip=0 ref=1 ms=42141`. All six endpoints satisfied the ±4-count settling criterion against one post-alignment reference.

| Round trip | Outward encoder (target +4,000) | Return encoder (target 0) | Outward STEP pulses | Return STEP pulses |
| --- | ---: | ---: | ---: | ---: |
| 1 | +4,002 | +1 | 3,204 | 3,203 |
| 2 | +4,002 | 0 | 3,203 | 3,204 |
| 3 | +4,002 | 0 | 3,204 | 3,204 |

Each leg took 6.990 s and crossed the index once. Peak tracking error was seven counts outward and five on return. All three returns were within one count under torque. The last held position was zero, and the sample 100 ms after torque release read +7 counts (0.63°). That shift was inside the runner's eight-count release limit. The separate +4-count idle displacement starts at the pre-alignment reading.

U4 and U5 each reported 843 live diagnostic reads. The live FAULT and DIAG2 frames were `0xC000` on both drivers, the nFAULT mask was zero and the final SPI HAL results were all zero. The STM32 recorded 203 heartbeats, a maximum gap of 241 ms, a 10 ms maximum control frame and zero UART RX/TX errors. Post-run STATUS showed all three enable commands LOW.

### Test 17 medium speed result

**Physical PASS, November 25.** The Pi terminal reported `CLRESULT id=2 reason=DONE legs=4 pulses=12811 pending=0 chip=0 ref=1 ms=15361` for `run medium`. X1 completed two full-turn round trips at a 1,000 STEP/s limit using one encoder reference.

| Round trip | Outward encoder (target −4,000) | Return encoder (target 0) | Outward STEP pulses | Return STEP pulses |
| --- | ---: | ---: | ---: | ---: |
| 1 | −3,999 | +3 | 3,200 | 3,204 |
| 2 | −3,999 | +2 | 3,204 | 3,203 |

All four endpoints settled within ±4 counts. Each leg took 3.790 s and recorded one index crossing. Peak tracking errors in leg order were 7, 6, 6 and 5 counts. The final held position was +2 and the 100 ms release sample was +3, a change of one count. The separate idle displacement of −5 counts uses the pre-alignment reading.

Each X driver reported 307 live diagnostic reads with clear FAULT and DIAG2 data. The nFAULT mask, shutdown SPI HAL results and UART RX/TX errors were all zero. The STM32 received 74 heartbeats with a maximum gap of 235 ms and recorded a 10 ms maximum control frame. Final STATUS showed all three enable commands LOW.

### Test 17 fast speed result

**Physical PASS, November 25.** The unloaded X1 completed two full-turn round trips at a 2,000 STEP/s limit. The terminal reported `CLRESULT id=3 reason=DONE legs=4 pulses=12814 pending=0 chip=0 ref=1 ms=9641`.

| Round trip | Outward encoder (target −4,000) | Return encoder (target 0) | Outward STEP pulses | Return STEP pulses |
| --- | ---: | ---: | ---: | ---: |
| 1 | −3,999 | +3 | 3,200 | 3,204 |
| 2 | −4,000 | +3 | 3,205 | 3,205 |

Each leg took 2.360 s and recorded one index crossing. Peak tracking errors in leg order were 7, 7, 7 and 6 counts. The largest settled error was three counts (0.27°). The final held and 100 ms release samples both read +3. The separate idle-to-idle displacement was zero counts.

U4 reported 195 live diagnostic reads and U5 reported 187. Both returned clear FAULT and DIAG2 frames and successful shutdown transfers. The nFAULT mask and UART RX/TX error counts were zero. The STM32 recorded 47 heartbeats with a maximum gap of 235 ms and a maximum control frame of 10 ms. The final STATUS showed all three enable commands LOW. The next attended profile is `run icl`, two full-turn round trips at up to 3,000 STEP/s.

### Test 17 top speed result

**Physical PASS, November 25.** With a 3,000 STEP/s limit, the unloaded X1 completed two full-turn round trips on one encoder reference. The STM32 reported `CLRESULT id=4 reason=DONE legs=4 pulses=12814 pending=0 chip=0 ref=1 ms=8561`.

| Round trip | Outward encoder (target −4,000) | Return encoder (target 0) | Outward STEP pulses | Return STEP pulses |
| --- | ---: | ---: | ---: | ---: |
| 1 | −3,999 | +4 | 3,200 | 3,205 |
| 2 | −3,999 | +3 | 3,205 | 3,204 |

The first return settled exactly at the allowed +4-count boundary. Peak errors during motion were 6, 6, 7 and 6 counts in leg order. Each leg took 2.090 s and crossed the encoder index once. With one crossing per leg, this run yielded zero same-direction index intervals. The next profile, `run index`, moves 10,000 nominal STEP pulses (3⅛ revolutions) each way at up to 500 STEP/s to measure the spacing. Firmware accepts 3,984–4,016 encoder counts between consecutive same-direction index pulses.

The last encoder reading under torque was +3. The firmware lowered the X enable, parked STEP, read the driver diagnostics and put the drivers to sleep. After another 100 ms the encoder still read +3, giving zero net shift between samples. Idle displacement across the whole job was also zero. U4 and U5 each reported 171 live diagnostic reads, clear FAULT and DIAG2 data and successful final HAL transfers. The nFAULT mask and UART error counts were zero. The STM32 recorded 42 heartbeats, a maximum heartbeat gap of 235 ms and a maximum control frame of 10 ms. Final STATUS showed all three enables LOW.

### Test 17 index spacing result

**Physical PASS, November 25.** The unloaded X1 ran 3⅛ revolutions outward and back at a 500 STEP/s limit. Each direction crossed three Z marks, yielding two complete intervals in each direction. The STM32 reported `CLINDEX intervals=4 min=4000 max=4000`. Every interval matched the encoder's nominal 4,000 counts per revolution.

| Leg | Target (counts) | Settled position (counts) | Confirmed STEP pulses | Z crossings |
| --- | ---: | ---: | ---: | ---: |
| Outward | −12,500 | −12,503 | 10,000 | 3 |
| Return | 0 | +2 | 10,003 | 3 |

Job 5 reported `reason=DONE legs=2 pulses=20003 pending=0 chip=0 ref=1 ms=41381`. Both endpoints met the ±4-count requirement. Peak tracking error during motion was seven counts on each leg. Each leg took 20.590 s. The final reading was +2 under torque and +2 at the 100 ms release check. The Pi separately measured −1 count of idle displacement from before alignment to after shutdown.

U4 and U5 each reported 827 live diagnostic reads and clear FAULT and DIAG2 data. All final SPI transfers succeeded, the nFAULT mask and UART RX/TX error counts were zero, and final STATUS showed X/Y/Z enables LOW. The STM32 recorded 199 heartbeats with a maximum gap of 235 ms and a maximum control frame of 10 ms.

### Test 17 ten-round-trip result

**Physical PASS, November 25.** Job 7 used the same STM32 controller, one-turn travel and 1,000 STEP/s limit as the earlier two-round-trip run. The Pi's `repeat` profile increased the job to ten round trips. The STM32 captured the zero once after rotor alignment and used it for all ten returns. The earlier Test 16 experiment monitored ten revolutions in one direction and recorded a cumulative error of +1 count at each completed revolution. [Earlier two-round-trip result](#test-17-medium-speed-result) · [Test 16 hardware result](#test-16-hardware-result)

| Round trip | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Return position relative to zero (counts) | +3 | +2 | +3 | +3 | +3 | +3 | +3 | +3 | +3 | +2 |

The outward target was −4,000 counts. Nine outward legs settled at −3,999 and the seventh reached −4,000. All 20 endpoints met the ±4-count criterion. The returns stayed in a one-count band with no accumulating error. The final position was +2 under torque and +2 at the 100 ms release check. The separate idle-to-idle displacement across the session was zero.

The terminal showed `CLRESULT id=7 reason=DONE legs=20 pulses=64075 pending=0 chip=0 ref=1 ms=76001`. Every leg recorded STEP rate adjustments during travel and zero endpoint trim pulses. Peak tracking error was seven counts. Each leg took 3.790 s and crossed the index once. U4 and U5 each reported 1,523 live diagnostic reads with clear FAULT and DIAG2 data. Final SPI transfers succeeded, the nFAULT mask and UART error counts were zero, and the final X/Y/Z enables were LOW. The maximum control frame was 10 ms and the longest gap across 365 heartbeats was 241 ms.

### Test 17 endurance index stop

**Physical run interrupted, November 25.** The original image reported `CLRESULT id=8 reason=INDEX legs=6 pulses=69296 pending=0 chip=0 ref=1 ms=350431`. Three outward legs settled at −12,502 on a −12,500 target and three returns settled at +2. Leg 7 stopped at −11,603 counts with four raw rising Z edges. Its reported +897 counts are the remaining distance to its endpoint at shutdown. Peak tracking error during that leg was eight counts. The 13 recorded index intervals all measured 4,000 counts. Both X drivers returned clear FAULT and DIAG2 data. UART RX/TX errors and the nFAULT mask were zero, the maximum control frame was 10 ms, and final STATUS showed all three enables LOW. The post-release sample moved from −11,603 to −11,593 (+10 counts) after the interruption. Thirty-minute endurance and thermal performance are still unverified.

The original checker retained the latest edge and the total number of interrupts. Two edges in one control interval triggered `INDEX` before spacing was calculated. A native replay injected one additional rising edge at −11,603 on leg 7. It reproduced six completed legs, four raw Z edges on leg 7 and 13 intervals of exactly 4,000. The physical record lacks the timestamps and individual edge positions needed to distinguish electrical interference from a local recrossing of the index.

The revision captures the latest two raw Z edges with their TIM5 counts and millisecond ticks. It accepts one additional edge at a mark **only** after the mark itself has been established by a 3,984–4,016-count interval on the same leg. The extra edge must be within two A/B counts and 10 ms of that original mark. It remains visible in the raw count and cannot advance the spacing or missing-index reference. A repeat at the first unverified mark, further repeats at the same mark, an unresolved burst, wrong spacing, or a missing index still latches a stop. The existing encoder range and settling limits, driver checks and shutdown sequence apply. [Index qualification](Core/Src/x1_closed_loop.c) · [Raw edge capture](Core/Src/encoder_diag.c)

Each `CLLEG` reports raw edges in `z` and qualified duplicates in `zd`. `CLINDEX` reports accepted full intervals, the total duplicates in `dup`, and the most recent anomaly. `kind=CLEAN` means the qualifier recorded none. `SAME_MARK` identifies an accepted repeat. Stops distinguish `BURST`, `REPEAT`, `SPACING` and `MISSING`. The same line includes the leg, raw interrupts in that frame, the accepted anchor, the two most recent raw edge positions, their time difference (`dt`, milliseconds) and the sampled shaft position. For a missing mark with `batch=0`, the edge fields describe prior capture history. `--brief` shows this line on the terminal and keeps the full report in the Pi log.

**Software verification.** The four-pair replay now completes eight legs and logs one same-mark repeat with 16 intervals of exactly 4,000. The simulated 18-pair soak completes 36 legs with 72 such intervals. Separate tests stop on a third edge, a first-mark repeat, a late repeat, a conflicting pair, bad spacing and a missing mark following an accepted duplicate. The clean Debug build completed all 38 actions with zero warnings and errors, using 49,280 B flash and 5,144 B RAM. All 28 firmware/runner test methods and 23 dashboard regression tests passed. The packaged ELF SHA-256 is `63a05ffe804df5025b669fb5a0efb61e6789cabe98aceefd538391c6ebb23034`. In this revision `x1_run` begins at `0x200005A8` and occupies `0x724` bytes. The earlier tested ELF and Pi package remain in `build/Test17-Debug/`.

**Supervised recheck.** Transfer the revised package and install it as described below. Run `~/.local/share/agrigantry-gabriel/venv/bin/python ~/agrigantry-test17-index.pyz run index-recheck --brief`, then type `RUN X1` at its prompt. Four pairs at the same 10,000 STEP travel and 200 STEP/s limit take about 6 min 45 s and cover the leg that stopped. Review `CLRESULT`, `CLINDEX`, the eight settled endpoints and final STATUS before repeating the full soak. Record any qualified extra edge as a signal observation. Recurring extra edges or a new stop warrant reviewing the raw capture and the physical Z signal at U13.

### Test 17 index recheck stopped on departure

On November 25, the Pi acknowledged `ARMED CL steps=10000 pps=200 cycles=4 previous=0` and `MOVE CL START`. Job 1 stopped after 361 ms and five confirmed STEP pulses. It completed zero legs and had zero pending pulses. The first two raw Z rising edges were at −2 and −5 counts, 49 ms apart. The next control sample saw the shaft at −6. The terminal reported `CLINDEX intervals=0 min=0 max=0 dup=0 kind=SPACING leg=1 batch=1 anchor=-2 prev=-2 last=-5 dt=49 pos=-6`. Final STATUS showed `ENA_X=0 ENA_Y=0 ENA_Z=0 ENC_X1=-2`.

Three counts separate these edges. A full-turn interval should span 3,984–4,016 counts. The same-mark exception requires a full interval already observed on that leg, and the pair also exceeds its two-count and 10 ms limits. Replaying these two samples through the production C checker reproduced every field of the `CLINDEX` line. This run stopped before any endpoint measurement. The terminal establishes two detected rising edges near startup. A local shaft recrossing and an electrical transition on Z are both possible.

**Stationary check for the installed index build.** Leave the controller latched and the shaft untouched. From the Pi SSH terminal, take three live SWD samples over ten seconds with the existing ST-LINK. The linked ELF places `uwTick` at `0x20000078` and `encoder_diag_index_event_count` at `0x20000554`. The STM32G474 TIM5 counter is at `0x40000C24`. These SRAM addresses apply to the index build with ELF SHA-256 `63a05ffe804df5025b669fb5a0efb61e6789cabe98aceefd538391c6ebb23034`.

```bash
openocd -f interface/stlink.cfg -c 'transport select hla_swd' -f target/stm32g4x.cfg -c 'init; foreach ms {0 5000 5000} {sleep $ms; echo "IDLE tick=[mrw 0x20000078] Z=[mrw 0x20000554] AB=[mrw 0x40000C24]"}; shutdown'
```

An advancing `tick` confirms that firmware interrupts ran during the observation. Equal A/B samples can miss brief intervening motion. A flat `tick` makes the idle result inconclusive.

### Test 17 stationary index result and startup capture

**Physical PASS at rest, November 25.** With X1 disabled and the previous stop latched, Gabriel reported these live SWD readings.

| Elapsed | STM32 tick | Cumulative Z edges | Raw TIM5 A/B count |
| --- | --- | --- | --- |
| 0 ms | `0x6AFD5` | 4 | `0xFFFFFFFE` (−2) |
| 5,024 ms | `0x6C375` | 4 | `0xFFFFFFFE` (−2) |
| 10,050 ms | `0x6D717` | 4 | `0xFFFFFFFE` (−2) |

The running STM32 recorded zero new rising Z interrupts in that interval. The three A/B snapshots agreed. The previous failed job sampled its starting Z count after the 100 ms powered alignment hold. Both edges associated with `SPACING` therefore arrived after leg 1 started. The idle observation leaves the source of the extra edge under power unresolved.

The November 25 supervised capture used the installed Test 17 index image, the existing UART motion runner and the Pi-connected ST-LINK. The commanded excursion was 64 STEP outward and 64 back, about 7.2° each way, with a 200 STEP/s speed limit. This gave the same initial acceleration as the failed recheck. The native controller and Pi verifier completed the profile in 1.981 s in simulation. The physical result is recorded below. The four-round-trip recheck and 30-minute endurance qualification are still open.

1. In local Windows PowerShell copy the host tool with `scp "C:\Users\sbsya\Documents\GitHub\Farm-Bot\Firmware\STM32G474\tools\capture_x1_startup.py" pi@192.168.1.141:capture_x1_startup.py`.
2. On the same unloaded bench and boot, acknowledge the reviewed `INDEX` stop from Pi SSH with `~/.local/share/agrigantry-gabriel/venv/bin/python ~/agrigantry-test17-index.pyz clear`. The STM32 confirms the enable and sleep outputs are LOW before clearing its software latch.
3. Run `~/.local/share/agrigantry-gabriel/venv/bin/python ~/capture_x1_startup.py` in Pi SSH. After the SWD reader is ready, type `RUN X1` at the normal UART prompt. D5 lights during motion and returns off after shutdown. Ctrl+C requests a stop.

Each `CAP EDGE` shows the rising-interrupt timestamp and signed raw A/B position captured by the STM32. `CAP PHASE`, `CAP STEP` and `CAP PATH` are SWD samples. `pulses` counts completed STEP bursts in units of pulses. Its first nonzero sample can follow the first physical edge. `CAP PATH` includes recent STM32 ticks, shaft readings and the sampled PA2 level. `CAP END` gives the maximum sample gap, phase coverage and any lost edge records. The recorder can recover the two most recent interrupts between polls and marks larger gaps as incomplete. The capture contains digital observations at the MCU. Electrical pulse shape and sub-sample shaft reversals require another measurement.

Raw SWD samples go to `~/agrigantry-runs/x1-startup-*.log`. The existing Pi runner saves its UART report in `~/agrigantry-runs/test17-*.txt`. The observer was checked locally against simulated close edges, missed edges, a halted MCU and the wrong address layout. All 28 existing firmware/runner tests passed. [Capture tool](tools/capture_x1_startup.py)

### Test 17 powered startup index repeat

**Physical stop, November 25.** Job 2 stopped on `INDEX` after 321 ms, including preparation and shutdown reads. Leg 1 ran for 120 ms and issued three confirmed STEP pulses with zero pending. Its target was −80 encoder counts. At the stop the shaft was at −1 relative to its aligned starting position. Neither leg finished.

| Evidence | Reading |
| --- | --- |
| STM32 index check | `kind=REPEAT leg=1 batch=1 anchor=-1 prev=-1 last=-1 dt=28 pos=-1`. Two fresh rising interrupts on that leg. Zero full-revolution intervals and zero accepted duplicates. |
| Edge timestamps retained by the STM32 | 1,314,470 and 1,314,498 ms, both at raw TIM5 position −9. These agree with the independent UART record. |
| Idle Z level and cumulative edge count | Before arming, the counter read 4. After shutdown, 83 SWD samples spanning 2.733 s read PA2 LOW, counter 7, TIM5 −2, ENA_X LOW. The two edges on leg 1 account for two of the three new interrupts. The trace does not establish the phase of the other interrupt. |
| Shutdown | Held −1, released +6 relative to alignment. Both drivers returned `0xC000` on FAULT and DIAG2, final HAL results were successful, the nFAULT mask and UART error counts were zero, and final X/Y/Z enables were LOW. |

PA2 is a rising-edge EXTI input. The ISR increments `encoder_diag_index_event_count` once per detected edge. Each leg takes a fresh baseline. A fixed count at idle records zero additional edges. The observed pair is consistent with recrossing the index within one A/B count or an extra electrical transition. Simultaneous A/B/Z waveforms during the first powered steps would help distinguish them.

The SWD reader missed powered alignment and accepted inconsistent reads during motion, including a backward tick and a repeated value of 65,536 across unrelated fields. Its large “missed edge” totals are invalid. The raw files on the Pi are `~/agrigantry-runs/test17-20261125T164141537831Z.txt` (UART) and `~/agrigantry-runs/x1-startup-20261125T164140948426Z.log` (SWD).

The revised Pi recorder checks a known word in the SRAM block, the job identity and profile, and the order of ticks and event counts before updating its history. A rejected sample marks the SWD trace incomplete. Locally, all 30 host tests passed, including a replay of corrupt reads with a 28 ms pair and a separate genuine three-edge burst across counter rollover. The revision has been tested on the host only.

### Test 17 on-chip startup trace

The previous job stopped after three STEP pulses. This build records up to the first 500 ms of the same 64-STEP outward and return profile at up to 200 STEP/s. It captures A/B position between successive Z rises on the unloaded X1 under the existing driver, index, interlock and heartbeat checks. [Physical result](#test-17-measured-startup-index-edges)

The existing 1 ms SysTick samples PA0/B, PA1/A and PA2/Z together from GPIOA IDR, the TIM5 count, PE2/DIR, PE3/STEP and the PF9 enable command. The existing rising-edge interrupt also records each Z event using the exact TIM5 position and HAL tick used by the position controller. A HIGH STEP pulse lasts 4 µs. The trace therefore also reads the TIM20 channel 2 compare flag and counts each observed compare separately from the sampled STEP level. This profile issues at most two pulses per 10 ms control frame with at least 4.75 ms between hardware compares. The recorder checks the flag before each new burst can clear it and at timer shutdown. A compare timestamp is the time the firmware observed the timer event. It does not measure electrical pulse width at the driver.

The recorder starts before driver preparation. It freezes at 500 ms or at job exit after the existing release observation, whichever comes first. Changes and tagged events occupy up to 256 rows in STM32 RAM. The Pi retrieves them over COMM after all three enables read LOW, including when the job stops on `INDEX`. `TRHEAD` includes the initial and final cumulative Z counts, the exact leg-1 baseline and the alignment origin. `TR` rows give elapsed ms, signed raw TIM5, pin bits (B, A, Z, STEP, ENA, DIR from bit 0) and event flags (1 = Z rising IRQ, 2 = TIM20 compare, 4 = start, 8 = end). All rows go in the normal Pi log. The terminal summarizes the first eight rises and compares the interval and both positions of a single-edge leg-1 `REPEAT` or `SPACING` stop with the STM32 result. Missing rows, reported overflow, inconsistent IRQ totals or incomplete coverage require review.

**Operator steps.** Keep the same unloaded X1, X2 socket empty, supervised test interlock, Pi COMM cable and Pi-connected ST-LINK. In local Windows PowerShell copy the new package to its own filename.

```powershell
scp "C:\Users\sbsya\Documents\GitHub\Farm-Bot\Firmware\STM32G474\build\Test17-Startup-Debug\agrigantry-test17.pyz" pi@192.168.1.141:agrigantry-startup.pyz
```

In the Pi SSH terminal, use the existing bench environment.

```bash
py=~/.local/share/agrigantry-gabriel/venv/bin/python
"$py" ~/agrigantry-startup.pyz install && "$py" ~/agrigantry-startup.pyz run startup --brief
```

Installation checks the idle enable commands, programs and verifies over SWD, resets the STM32, and checks for a fresh ready state. The runner checks trace support before prompting. Enter `RUN X1` when ready. D5 is off at idle, lights after alignment and goes off when the motion ends. An early index stop can make the light very brief. Review `CLRESULT`, `CLINDEX`, `Startup trace` and `Between leg-1 Z rises` in the printed log or the saved `~/agrigantry-runs/test17-*.txt`. To reread the retained trace from that boot, run `"$py" ~/agrigantry-startup.pyz startup-log`.

A count that moves away and returns between the matching edges supports a resolved shaft reversal. A flat sampled count leaves sub-count motion, transitions between samples and electrical noise as possibilities. A short run that finishes without a repeat validates only that excursion. An oscilloscope or logic analyzer would be needed to resolve edge shape or finer timing.

**Local verification.** The clean Debug build completed 39 actions with zero warnings or errors, using 50,872 B flash and 8,272 B RAM. All 33 firmware/runner/observer tests and 23 dashboard tests passed. With the production C controller and modeled inputs, two cases both produced `REPEAT` at −1 count with `dt=28` ms and a Z total of 4 → 7. The trace distinguished a flat sampled count from a one-count excursion and return. The nominal modeled job completed 128 pulses in 1.981 s.

The verified ELF is `build/Test17-Startup-Debug/AgriGantry_Rev1_Bringup.elf`, SHA-256 `287063b7f1c5a5f960f648a49fa1f996f64a15ac943dd5085709c68cd1bfe167`. The Pi archive contains the identical ELF. The previous index image is preserved in `build/Test17-Index-Debug`. RAM addresses are build-specific. Use the UART trace commands with the new image. [STM32 recorder](Core/Src/x1_startup_trace.c) · [Pi runner](tools/closed_loop_bench.py)

### Test 17 measured startup index edges

**Physical stop, November 25.** The STM32 reported `reason=INDEX legs=0 pulses=5 pending=0` after 361 ms. The trace covered 462 ms including shutdown, with 66 retained rows, a maximum sample gap of 1 ms and zero dropped rows. The five observed STEP compare times were 265, 295, 315, 335 and 345 ms from trace start. The cumulative Z counter went from 0 to 5.

| Trace time | MCU X enable | Raw TIM5 at Z rise | Observation |
| --- | --- | --- | --- |
| 77 ms | HIGH | −7 | During powered alignment, 188 ms before the first STEP compare. Leg 1 subsequently started with one Z edge already counted. |
| 295 and 342 ms | HIGH | −7 and −10 | These two rises triggered `kind=SPACING`. Between them A/B reached −11, then returned at least one count toward the first reading. With the alignment origin at −5, the controller reported the same pair at −2 and −5. |
| 345 ms, twice | LOW | −10 both times | Two additional interrupts arrived after the enable command fell. The clock tick gives 1 ms resolution. |

Z rose at raw −7 both during alignment and again at 295 ms. At 338 ms Z was HIGH at −10, at 340 ms LOW at −11, and at 342 ms HIGH again at −10. The latter rise is consistent with the shaft re-entering the same index window on a reversal. The two shutdown interrupts shared a 1 ms tick and every retained sample at that tick read Z HIGH and raw −10. The trace cannot resolve the electrical transitions between those samples. [Raw Pi UART report](../../data/encoder/2026-11-25_Rev1_X1_unloaded_Test17_startup_uart.txt)

Both drivers returned live FAULT and DIAG2 frames of `0xC000`. The nFAULT mask and UART error counters were zero. Peak tracking error on the partial leg was two counts. Position shifted ten counts after torque release, from −5 to +5 relative to the alignment reference. Final STATUS showed X/Y/Z enables LOW and raw X1 position 0. The short move ended before reaching an endpoint. The 30-minute endurance run is still pending.

### Test 17 one-revolution Z observation

The installed firmware also supports the original Test 15 single-direction move. It commands 3,200 STEP pulses and reports the signed TIM5 A/B change and the number of rising Z edges between the end of alignment and the end of travel under torque. An extra or missing Z edge goes into the result and the pulse train continues. This routine observes encoder feedback without applying position corrections. It retains the fixed pulse budget, hardware interlock, driver fault and temperature checks, operator Stop and the 1,200 ms COMM heartbeat timeout. Both X drivers use the existing paired configuration. Only X1 has a motor and encoder on this bench.

With X1 unloaded and the X2 socket empty, run the launcher in local Windows PowerShell.

```powershell
py -3 "$HOME\Documents\GitHub\Farm-Bot\Firmware\STM32G474\tools\start_x1_repeatability.py" --observe-turn
```

The launcher transfers the Pi console over SSH. It uses the firmware already installed on the STM32. At the `RUN X` prompt, confirming the move acknowledges a previously recorded `INDEX` latch only after verifying the idle outputs and matching job ID. A different latched stop requires inspection. The Pi sends `ARM X`, waits for the exact acknowledgement, issues `MOVE X` once and renews the heartbeat every 200 ms. D5 lights during travel for about 20 s. Ctrl+C requests a stop. A second invocation on the same boot reads the stored paired result.

`steps=3200` confirms the commanded pulse count. On this wiring the comparison is `enc_delta` near −4,000 and `z_delta=1` for one smooth crossing. The profile reports totals for the travel window. The angular positions of individual Z edges and transitions after release are outside that report. The Pi retains the result, both driver readbacks and the final STATUS in its printed log file. Local runs of the compiled firmware with zero, one and three modeled Z edges all completed 3,200 pulses and returned the corresponding raw totals. [Pi console](tools/closed_loop_bench.py) · [Original Test 15 physical result](#test-15-hardware-result)

On November 25 the operator observed `z_delta=6` during one commanded revolution. After a bench power cycle, the same command gave `z_delta=1`, the expected count for one turn. The cause of the extra rising edges remains open.

To switch from the completed one-turn command to the closed-loop endurance run, wait for D5 to go off and press and release S1 once. This resets the STM32 and clears the one-turn routine’s `LEGACY_USED` state. Keep the Pi powered. In Pi SSH run `~/.local/share/agrigantry-gabriel/venv/bin/python ~/agrigantry-test17-console.pyz run soak --brief` and enter `RUN X1` when prompted. The profile runs 18 round trips with index and driver checks active. The Pi saves the report if the run completes or trips a check.

**November 25 endurance retry.** After S1, the Pi confirmed `READY timer=1 enc=1 id=0` and the STM32 accepted the 18-round-trip job. It stopped on leg 1 after 361 ms with five confirmed STEP pulses, zero pending and zero completed legs. The two Z rising edges occurred at positions −2 and −5 relative to alignment, 46 ms apart. The final status showed all three enables LOW and raw X1 position −3. The endurance and endpoint criteria were never reached. The run log is under `~/agrigantry-runs/test17-20261125T173930*.txt` on the Pi.

```text
CLRESULT id=1 reason=INDEX legs=0 pulses=5 pending=0 chip=0 ref=1 ms=361
CLLEG 1 goal=-12500 enc=-5 err=12495 peak=2 pulses=5 trim=0 adj=1 z=2 ms=160 zd=0
CLDRV X1 live=C000/C000 n=7 mask=7 final=C000/C000/C000/C040 valid=F hal=0/0/0/0
CLDRV X2 live=C000/C000 n=5 mask=7 final=C000/C000/C000/C040 valid=F hal=0/0/0/0
CLINDEX intervals=0 min=0 max=0 dup=0 kind=SPACING leg=1 batch=1 anchor=-2 prev=-2 last=-5 dt=46 pos=-5
CLEND held=-5 released=5 nfault_mask=0 frame_ms=10 beats=2 gap=153 rx=0 tx=0
```

The moving reference and A/B measurement differed by at most two counts in the measured frames. The 12,495 counts are the distance from −5 to the interrupted target of −12,500. Both drivers reported zero FAULT, DIAG1 and DIAG2 data at shutdown, including clear overcurrent and thermal bits. The last frame is DIAG3. Its `0x40` is `NHOME`, which means the driver's internal microstep indexer is away from its electrical home position. All eight final SPI transactions returned HAL_OK. The longest measured control frame was 10 ms, the maximum heartbeat gap was 153 ms and both UART error counters were zero. The sample 100 ms after release was +10 counts (0.9°) from the last held sample. This exceeds the runner's eight-count post-release criterion for completed moves and occurred after the index stop. [TI DRV8461 tables 7-36 through 7-39](https://www.ti.com/lit/ds/symlink/drv8461.pdf#page=75)

A local replay of the two observed edges through the compiled C index check also gave `SPACING`. A comparison using two edges 4,000 counts apart gave one accepted interval. The earlier 47 ms startup trace showed the measured shaft position reverse briefly at the index window. This retry reproduces the three-count spacing. The ordinary endurance profile records the edge positions and time gap. The sampled pin-by-pin trace runs only in the 64-STEP startup profile. [Earlier startup trace](#test-17-measured-startup-index-edges) · [Firmware index check](Core/Src/x1_closed_loop.c)

The short comparison on the unloaded X1 bench reversed the departure direction of the recorded 64-STEP startup test. In the existing Pi SSH session, the console's `clear` action acknowledged the reviewed software stop with enables and sleep outputs LOW. The command was `run custom --steps -64 --pps 200 --cycles 1 --brief`, followed by `RUN X1` at the prompt. The targets were +80 A/B counts (7.2°) and then zero. A local native run exercised the latch clear and this signed job through the STM32 command handler and Pi verifier.

### Test 17 reverse-first startup result

**Physical PASS, November 25.** Job 2 completed both legs in 1,982 ms with 136 confirmed STEP pulses and zero pending. The shaft settled at +82 counts on the +80 target and +1 count on return to zero, both inside the ±4-count band. Peak moving-reference error was five counts. The 100 ms post-release reading was +8 relative to the job origin, a shift of +7 counts from the held endpoint. The Pi reported that driver and UART checks passed and all three enables were LOW at shutdown. Raw X1 position was −3 before alignment and 0 after the job. The separate idle-to-idle change was +3 counts.

```text
CLRESULT id=2 reason=DONE legs=2 pulses=136 pending=0 chip=0 ref=1 ms=1982
CLINDEX intervals=0 min=0 max=0 dup=0 kind=CLEAN leg=0 batch=0 anchor=0 prev=0 last=0 dt=0 pos=0
```

This short departure completed with the index check active. Each leg covered 0.02 revolution, so zero full Z-to-Z intervals is expected. The follow-up command was `run custom --steps -10000 --pps 200 --cycles 1 --brief` on the same boot. Its target magnitude and speed matched the interrupted endurance leg. Starting in the opposite direction, X1 aimed for +12,500 A/B counts and then zero, covering 3⅛ revolutions each way. In a native run with one modeled rising edge per index crossing, the checker recorded four intervals of 4,000 counts in about 101 seconds.

### Test 17 reverse-first full travel and return index stop

**Physical result, November 25.** Job 3 acknowledged `steps=-10000 pps=200 cycles=1 previous=2`. The outward leg completed in 50.590 s, settled one count past the +12,500 target, and saw three raw Z rises. Both full intervals measured exactly 4,000 A/B counts. On the return, the shaft moved 504 counts toward zero before the controller latched `INDEX/REPEAT`. The two raw Z rising events landed in one control frame at +11,998 on the same millisecond tick. The stop sample was +11,997. All three enables ended LOW. The Pi saved the driver and position data in `~/agrigantry-runs/test17-20261125T175507*.txt`.

```text
CLRESULT id=3 reason=INDEX legs=1 pulses=10410 pending=0 chip=0 ref=1 ms=53071
CLLEG 1 goal=12500 enc=12501 err=1 peak=8 pulses=10003 trim=0 adj=3240 z=3 ms=50590 zd=0
CLLEG 2 goal=0 enc=11997 err=11997 peak=5 pulses=407 trim=0 adj=93 z=2 ms=2280 zd=0
CLDRV X1 live=C000/C000 n=1061 mask=7 final=C000/C000/C000/C040 valid=F hal=0/0/0/0
CLDRV X2 live=C000/C000 n=1060 mask=7 final=C000/C000/C000/C040 valid=F hal=0/0/0/0
CLINDEX intervals=2 min=4000 max=4000 dup=0 kind=REPEAT leg=2 batch=2 anchor=11998 prev=11998 last=11998 dt=0 pos=11997
CLEND held=11997 released=12006 nfault_mask=0 frame_ms=10 beats=255 gap=235 rx=0 tx=0
```

The 11,997 counts are the distance still to go on the interrupted return. Peak moving-reference error was eight counts outward and five on the return. Both drivers had clear FAULT and DIAG2 data and all final SPI reads succeeded. The final DIAG3 value was `NHOME` on both drivers. No active nFAULT or UART errors were recorded. The maximum control frame was 10 ms and the maximum heartbeat gap was 235 ms. The shaft shifted +9 counts (0.81°) in the 100 ms after release. That happened after the stop and exceeds the eight-count completed-move release criterion by one count.

**Firmware audit.** Each leg creates a new `IndexWindow`. Its first edge sets an anchor. The firmware can accept a single near-duplicate only after a full valid interval on that leg. Outward interval totals survive the reversal for reporting. The first return anchor therefore had no validated return interval when its second edge arrived. PA2 is configured for rising-edge EXTI. Its interrupt handler calls the HAL handler once, and the callback increments the raw Z count once per invocation. A coherent snapshot retains the two latest positions and millisecond timestamps. `dt=0` resolves only the recorded tick. This job's report does not retain the absolute outward edge positions or a waveform of the return pulse. [Index check](Core/Src/x1_closed_loop.c) · [Raw edge capture](Core/Src/encoder_diag.c)

**Offline verification.** Replaying the two recorded return positions through the compiled C check reproduced every field of `CLINDEX`, including the sampled +11,997 position. A separate end-to-end model issued the same signed motion command twice in separate runs. One modeled edge per crossing completed two legs. Adding one callback at the first return crossing produced `REPEAT leg=2 batch=2 prev=11998 last=11998 dt=0` and left the outputs disabled. The absolute outward positions in the model were synthetic. The bench data identify the software decision. A sub-millisecond capture of A/B and both transitions on Z at the receiver output, correlated with the STM32 event count on the return crossing, would distinguish a repeated electrical transition from duplicated interrupt handling. The return and 30-minute endurance remain unqualified.

### Test 17 capture of the X1 return index

**November 25, prepared for the bench.** Job 3 established that outward travel reached its target and that both full Z intervals were 4,000 encoder counts. The unresolved observation is the pair of index interrupts on the first return crossing. This profile repeats the same −10,000 STEP outward request at up to 200 STEP/s, then returns to zero. Each leg covers 3⅛ motor revolutions. A complete run takes about 101 seconds. An index stop still ends the run immediately.

**FarmBot reference.** FarmBot’s AVR quadrature decoder derives direction and position from encoder A/B. On the encoder-equipped path its movement code checks measured direction against commanded direction and maintains a decaying missed-step score. Its Pi software receives raw and scaled encoder positions separately from the reported axis position. The AVR decoder reviewed here uses A/B and their optional complements. It supplies no Z-index policy to transplant onto this receiver. Our TIM5 x4 tracking and the independent once-per-revolution check answer different questions. [FarmBot A/B decoder](https://github.com/FarmBot/farmbot-arduino-firmware/blob/52053ec86e6cef1a39340439dfdfaf9cb2337a60/src/MovementEncoder.cpp#L130-L175) · [FarmBot movement check](https://github.com/FarmBot/farmbot-arduino-firmware/blob/52053ec86e6cef1a39340439dfdfaf9cb2337a60/src/Movement.cpp#L1934-L2000) · [FarmBot OS position reports](https://github.com/FarmBot/farmbot_os/blob/65b5c05d62578df67de175a27e655e121620c22d/lib/firmware/inbound_side_effects.ex#L79-L92)

**What the STM32 records.** One read of GPIOA samples B/A/Z on PA0/PA1/PA2, followed by the TIM5 position. Two Cortex-M4 cycle timestamps bracket these reads. The existing rising-only PA2 interrupt separately retains its cumulative event number, leg, millisecond tick, the exact position used by the safety checker and a fresh sample of the pads and position. The first 32 interrupts have individual records and an overflow counter flags any additional events. The foreground keeps a rolling 128-row history of digital changes, a baseline every 0.5 ms when polling, and a sample after each new observed interrupt count. It freezes this window 12 ms after the first return IRQ and uses a second rolling window for later travel. An early stop preserves the available history. The Pi retrieves the captured IRQ and pin rows after the enable drops.

The 16 MHz core clock gives 62.5 ns per timestamp tick. GPIO polling has a variable interval, including gaps during UART and SPI service. Each retained row includes the worst polling gap since the previous row. The Pi checks the cycle clock against the HAL millisecond timestamps from SysTick across interrupts. A sampled HIGH–LOW–HIGH sequence establishes that the STM32 saw those logic levels at its input. Unobserved transitions, motion below one A/B count and analog signal quality require separate evidence. The AM26LV32E, cable and encoder cannot be individually diagnosed from a single MCU pad.

**Motion protection.** Only the explicit capture arm accepts this one profile. The runner checks the image's `ZCAP?` response before offering the arm prompt. At execution the firmware checks the cycle clock before driver preparation. The existing controller handles direction, current, feedback, the external enable gate, driver faults, UART heartbeat and shutdown. During this capture the core polls between control frames with interrupts enabled. TIM20 generates STEP and TIM5 continues decoding A/B. Ordinary closed-loop jobs retain their sleep-between-interrupts behavior. [Recorder](Core/Src/x1_index_capture.c) · [Pi decoder](tools/closed_loop_bench.py)

**Operator steps.** Use the same unloaded X1 setup, X2 socket empty, existing supervised interlock and free shaft. Keep the ST-LINK on the Pi and COMM available. In **local Windows PowerShell**, transfer the package once.

```powershell
scp "$env:USERPROFILE\Documents\GitHub\Farm-Bot\Firmware\STM32G474\build\Test17-Return-Debug\agrigantry-test17.pyz" pi@192.168.1.141:agrigantry-zcap.pyz
```

In the existing **Pi SSH terminal**, install and verify through the Pi-connected ST-LINK, then start the supervised console.

```bash
py=~/.local/share/agrigantry-gabriel/venv/bin/python
"$py" ~/agrigantry-zcap.pyz install && "$py" ~/agrigantry-zcap.pyz run return-capture --brief
```

Type `RUN X1` at the prompt to authorize this single out-and-back. D5 lights after alignment during motion and goes off at shutdown. Ctrl+C requests a stop. The Pi checks idle enables, saves the motion and capture rows in the printed log under `~/agrigantry-runs/`, and reports the IRQ interval, sampled Z levels and observed A/B range when a close pair occurs. An `INDEX` result stays latched for review. On the same boot and job, `"$py" ~/agrigantry-zcap.pyz return-log` rereads the capture while idle.

**Local verification.** Clean Debug build, 40 actions, zero warnings and errors, 53,136 B flash and 14,496 B RAM. All 39 firmware/runner tests and 23 dashboard regressions passed locally. The native plant completed the clean reverse-first job. Injecting a second IRQ 300 µs later at +11,998 reproduced the return stop both with an intermediate LOW level and with every sampled level HIGH. The decoded reports distinguished those cases. Other cases covered a stop on the outward leg, an allowed duplicate after a valid pitch, refusal before driver enable on clock failure, firmware identity before arming and retrieval of the stopped job without a second move.

The verified ELF is `build/Test17-Return-Debug/AgriGantry_Rev1_Bringup.elf`, SHA-256 `e3dee8a8c3ccecd529524e8c26912027bd9336314c4fef0c0ac12763c2b3cb0f`. The archive contains the identical ELF. In this build the retained `x1_index_capture` is at `0x200011E0` (size `0x182C`), and `x1_run` is at `0x20002A30` (size `0x724`). The previous physical image in `build/Test17-Startup-Debug/` was reverified by SHA-256. The physical capture is recorded below. The 30-minute endurance qualification is open.

### Test 17 measured Z burst on the first return crossing

**November 25 bench result.** The supervised capture on the unloaded X1 completed the outward leg. The STM32 recorded Z at +3,995, +7,995 and +11,995 A/B counts, giving two pitches of exactly 4,000. On the first return crossing it serviced three rising interrupts at +11,998 counts. GPIOA independently sampled PA2 HIGH at each interrupt and LOW between the first and second, and again between the second and third. The intervals between interrupt samples were 255.56 µs and 415.19 µs, spanning about 671 µs. In both intervals the sampled TIM5 position ranged from +11,998 to +11,999. The largest reported polling gap near the crossing was 145.56 µs. These times measure the spacing between interrupt observations. Pulse widths and analog signal shape remain unmeasured.

```text
CLRESULT id=1 reason=INDEX legs=1 pulses=10410 pending=0 chip=0 ref=1 ms=53074
CLINDEX intervals=2 min=4000 max=4000 dup=0 kind=BURST leg=2 batch=3 anchor=12501 prev=11998 last=11998 dt=0 pos=11997
ZHEAD id=1 hz=16000000 origin=-6 base=1 trigger=4 rows=128 tail=0 edges=6 lost=0
```

The index checker stops on more than two raw events in one control frame, before attempting to qualify their spacing. This run therefore tripped `BURST`. The previous run tripped `REPEAT` on two events at the same return position. The digital samples establish that the index level changed at the MCU while its A/B reading stayed within one count (0.09° at 4,000 counts/rev). Local motion across a mark boundary and electrical chatter in the feedback path can both give this observation. The capture cannot isolate the encoder, cable or receiver as the cause. [Index check](Core/Src/x1_closed_loop.c)

Final STATUS showed `ENA_X=0 ENA_Y=0 ENA_Z=0`. The stop record assigned no driver chip. The brief terminal view omitted the individual driver-register rows, so thermal and SPI results for this run were not independently verified. The return stopped and the endurance result remains open.

### Test 17 U5 motor comparison with X1 encoder feedback

The reference run on J3/U4 produced a three-edge Z burst at the first return crossing. For this comparison the motor's four-wire coil plug moves to J4/U5. The eight-wire encoder stays on X1, the shaft is unloaded, and the return trajectory, nominal 0.30 A full-scale phase current and index checks are the same. Ten earlier full-turn round trips at up to 1,000 STEP/s met all 20 endpoint criteria in 76.001 s. The approximately three-minute Test 16 ran ten turns in one direction. The failing reference traveled 3⅛ turns each way at up to 200 STEP/s, starting in the opposite direction from the ten round trips. It reached the first return mark after about 53 s. Those tests exercise different crossings. [Ten returns](#test-17-ten-round-trip-result) · [Unidirectional run](#test-16-hardware-result) · [U4 capture](#test-17-measured-z-burst-on-the-first-return-crossing)

The October 23 Fusion schematic and routed board (`Control_Board_Simulation.fsch` and `.fbrd`) identify J3 as U4 and J4 as U5. Both four-pin sockets use A+, A−, B+, B− in pins 1 through 4. Both chips share STEP, DIR, nSLEEP and the U9 enable gate. Separate chip selects control the individual EN_OUT bits. On the eight-pin X1 encoder connector, U13 receiver channel 3 drives PA2/Z, and TIM5 reads PA0/B and PA1/A. The separate eight-pin X2 connector puts Z through U12 channel 2 to PB9, A through U13 to PB7, and B through U12 to PB6. This comparison uses the same X1 feedback path throughout. The existing CubeMX assignments cover all its signals.

**Firmware and readbacks.** After the standard disabled wake and settling delay, the U5 comparison also configures J4's driver with its internal reference and current DAC under the external disable. It verifies U5 CTRL13 at register `0x10` = `0x12`, CTRL11 = `0x19`, and CTRL2 = `0x06`. Before raising PF9 it verifies U5 CTRL1 = `0x8F`, U4 CTRL1 = `0x0F`, both nFAULT inputs HIGH and the stop condition clear. The controller monitors both drivers, A/B, raw Z events and COMM supervision during motion. A stop drops the shared external enable, captures the driver registers while awake, and returns both drivers to sleep. The prior U4, Y and Z output assignments are preserved.

**Run from the bench.** Keep the existing unloaded motor, validated supply settings and Pi-connected ST-LINK. In local Windows PowerShell, copy the new bundle while the Pi is online.

```powershell
scp "$env:USERPROFILE\Documents\GitHub\Farm-Bot\Firmware\STM32G474\build\Test17-U5-Debug\agrigantry-test17.pyz" pi@192.168.1.141:agrigantry-u5.pyz
```

In the Pi SSH terminal, install and verify the ELF. This action resets the STM32 to idle. The separate `encoder-idle` action below can be used for a stationary reference on the original wiring. It reads TIM5 and the accumulated rising-edge count eleven times over about two seconds with the three enable and three sleep commands LOW.

```bash
py=~/.local/share/agrigantry-gabriel/venv/bin/python
"$py" ~/agrigantry-u5.pyz install
"$py" ~/agrigantry-u5.pyz encoder-idle
```

Once the image verifies and the Pi is idle, run `sudo poweroff`, wait for the Pi to shut down, switch off the 24 V PSU output and let the board rails discharge. Move only the four-wire coil plug from J3 to J4. Leave J3 empty and the encoder in the eight-pin X1 socket. Keep the existing interlock wiring. Restore power, reconnect over SSH and run the following.

```bash
~/.local/share/agrigantry-gabriel/venv/bin/python ~/agrigantry-u5.pyz run return-x2 --brief
```

The runner samples the stationary X1 encoder again before prompting. With the shaft untouched, a Z total of 4 followed by 4 means zero new edges. New idle edges are evidence from before coil energization. An empty response at the prompt cancels the move. Type `RUN X2` to authorize one reverse-first trip, −10,000 STEP outward and back at up to 200 STEP/s. D5 lights during motion and turns off after shutdown. Ctrl+C requests a stop. A completed pair takes about 101 seconds. The firmware accepts this U5 arm only for this fixed profile. Each activation requires a fresh arm. The 18-pair endurance job uses U4.

The runner checks `ZCAP2?` before arming, sends `ARM Z2 -10000 200 1 <previous-id>`, and starts the acknowledged job with `MOVE CL`. It saves the motion report, actual PA2 samples and interrupt timings under `~/agrigantry-runs/`. Look for `drive=U5 encoder=X1` in `CLRESULT`. A clean full pair should have two completed legs, endpoints within ±4 counts, full same-direction Z intervals near 4,000 counts and parked outputs. Review any recorded same-mark duplicates even when the controller finishes. The expected configuration line is `CLCFG u5=C08F/C006/C019/C012 u4=C00F masks=F/1 hal=0/0`. If the same burst occurs, the observation spans both motor-output paths and the X1 feedback chain is common to them. If U5 runs cleanly, repeat the U4 comparison with `run return-capture --brief` on the same firmware after a powered-down return to J3. A single clean run after a power cycle or connector reseat cannot isolate U4. The 30-minute qualification remains open.

**Local verification.** A clean Debug build completed 40 actions with zero warnings or errors, using 53,764 B flash and 14,496 B RAM. The matched U4 and U5 native runs completed on clean feedback. Three modeled Z rises at one return mark produced `INDEX/BURST` on each motor-output selection. Additional cases exercised a wrong U5 current readback, U4 unexpectedly reporting EN_OUT set, a U5 thermal warning, refusal of the wrong firmware or motor confirmation, and stationary Z totals. All 42 firmware and Pi runner tests and 23 dashboard regressions passed. The new ELF and bundle are in `build/Test17-U5-Debug/`. The ELF SHA-256 is `49fb2888a6959bf88a24d67f2bf84d3cf53c6533b19a33510c2295bbbbe53bbe`. The earlier physical U4 image in `build/Test17-Return-Debug/` still hashes to `e3dee8a8c3ccecd529524e8c26912027bd9336314c4fef0c0ac12763c2b3cb0f`.

### Test 17 U5 return result

**Physical PASS, November 25.** The operator's Pi SSH terminal showed `drive=U5 encoder=X1`, `reason=DONE` and `PASS job 1`. The same unloaded motor traveled 3⅛ turns outward and back using J4/U5 and the X1 encoder socket. The STM32 completed both legs in 101.400 s with 20,007 confirmed STEP pulses and zero pending. The settled errors were +1 count at the outward target and +1 at the original zero, within the ±4-count endpoint limit. Peak tracking error during travel was 8 counts. At 100 ms after release the shaft read +7 relative to the aligned origin, a +6-count change from its held position. The final idle displacement relative to the reading before alignment was zero.

The recorder retained six Z rising interrupts with zero overflow. Outward edges were at +3,994, +7,994 and +11,994 counts. The first return edge was at +11,997, one count from the earlier U4 burst location. Four same-direction index intervals measured exactly 4,000 counts. The index checker reported `dup=0 kind=CLEAN`. It recorded a single IRQ in the first 12 ms from that return edge. The largest GPIO polling gap near this crossing was 2,041.69 µs. IRQ counts and sampled pin levels describe the digital input seen by the STM32. The Pi verified the driver checks, UART checks, and final X/Y/Z enables LOW.

```text
CLRESULT id=1 reason=DONE legs=2 pulses=20007 pending=0 chip=0 ref=1 ms=101400 drive=U5 encoder=X1
CLINDEX intervals=4 min=4000 max=4000 dup=0 kind=CLEAN leg=0 batch=0 anchor=0 prev=0 last=0 dt=0 pos=0
```

The X1 encoder and receiver tracked this slow reversal with U5 driving. The earlier U4 stop included repeated transitions at the STM32 index pin. Moving the motor to U5 also involved a power cycle and a coil-connector reseat. U4 hardware diagnosis remains open. The operator chose to keep the motor on J4 for the endurance run before any further driver swap.

### Test 17 U5 endurance with X1 encoder feedback

**November 25. Both physical attempts stopped on the X1 encoder index.** Leave the unloaded motor coils on J4/U5, J3 empty, and the eight-wire encoder on X1/U13. `soak-x2` uses the original U4 endurance trajectory. It commands +10,000 STEP outward and a return to the same aligned zero, 18 times at up to 200 STEP/s. This gives targets of −12,500 and 0 encoder counts for 36 legs over about 30 minutes. The short U5 comparison above used the opposite initial direction. The nominal U5 phase current setting is 0.30 A full scale.

The Pi checks `SOAK2?` and the reported driver and encoder before prompting. The STM32 accepts `ARM S2 10000 200 18 <previous job ID>` for one `MOVE CL`. It configures U5 and reads back U4's disabled output before raising the shared X enable. Each endpoint must settle within ±4 encoder counts for 100 ms under torque. The STM32 checks Z spacing, following error, driver registers and fault pins, Stop and heartbeat throughout the job. It drops the enable before acquiring shutdown SPI frames, then puts the drivers to sleep. The short-capture commands still provide submillisecond pin traces for a separate comparison. The endurance log records per-leg Z totals and any failing edge's position, spacing or batch, without continuous pin polling.

1. With the board idle, check the PSU's **actual output current**, voltage and CV/CC indicator. The reported moving reading of 0.09–0.10 A at 24 V corresponds to roughly 2.2–2.4 W for the Pi and control board together. The reported peak had an unresolved decimal place. If the running display reaches about 1.1 A repeatedly or the supply unexpectedly enters current limit, stop and inspect the setup. The driver regulates coil current separately. Record any observed peak with its units, operating phase and voltage.
2. From local Windows PowerShell, copy the new package. The distinct filename preserves the short-run package.

   ```powershell
   scp "$env:USERPROFILE\Documents\GitHub\Farm-Bot\Firmware\STM32G474\build\Test17-U5-Soak-Debug\agrigantry-test17.pyz" pi@192.168.1.141:agrigantry-u5-soak.pyz
   ```

3. In the existing `pi@farm` SSH terminal, install the verified image through the Pi's ST-LINK and start the console. Installation resets the STM32 to idle. Keep 24 V on with this wiring.

   ```bash
   py=~/.local/share/agrigantry-gabriel/venv/bin/python
   "$py" ~/agrigantry-u5-soak.pyz install && "$py" ~/agrigantry-u5-soak.pyz run soak-x2 --brief
   ```

4. After the console identifies J4/U5 and the X1 encoder, enter `RUN X2`. D5 lights during the move. The console prints each leg and saves the full UART transcript under `~/agrigantry-runs/`. Stay with the bench. Ctrl+C requests Stop, and loss of the Pi heartbeat trips the firmware at 1.2 s. At the end, retain `CLRESULT`, `CLINDEX`, both `CLDRV` rows, `CLCFG`, `CLEND`, final `STATUS` and the Pi verdict. A complete pass requires `reason=DONE legs=36 drive=U5 encoder=X1` across the corresponding fields and a `PASS job` from the Pi. If it trips, retain the log before resetting. The same-boot `report` command rereads the retained motion report while idle.

**Local verification.** The Debug build completed 40 actions with zero warnings or errors, using 53,956 B flash and 14,496 B RAM. All 44 firmware/Pi runner tests and 23 dashboard tests passed. The native simulation completed all 36 legs in 1,821.457 simulated seconds. Separate U5 injections produced `INDEX/BURST` on leg 7, `THERMAL_WARNING` on leg 20 and `LINK_LOST` on leg 3. Each stopped with the gate LOW. The packaged ELF matched the local ELF byte for byte, SHA-256 `a5911032f4c7a8bb4ccf850a55f79db4a82c0c37af76cf86b5e77b7673801cb6`. Both earlier U4 and U5 capture images were reverified.

### Test 17 U5 endurance stops near zero

**Physical result, November 25.** The unloaded J4/U5 motor used the eight-pin X1 encoder. The operator started the same 36-leg endurance profile twice. Both idle observations showed zero new Z edges and no sampled A/B movement over about two seconds. Between attempts the operator ran the installer again. OpenOCD verified the same image and reset the STM32, so both motion reports have job ID 1. The Pi recorded the runs separately under `~/agrigantry-runs/` at UTC prefixes `test17-20261125T191406` and `test17-20261125T191522`.

| Attempt and leg | Target → measured (encoder counts) | Confirmed STEP pulses | Raw Z rises | Observation |
| --- | --- | ---: | ---: | --- |
| First, leg 1 | −12,500 → −1 | 3 | 2 | `REPEAT` at −1, twice, 28 ms apart. The leg ran 120 ms and the whole job lasted 337 ms. |
| Second, leg 1 | −12,500 → −12,503 | 10,000 | 4 | Settled −3 counts from target in 50,590 ms. Peak moving error was 8 counts. |
| Second, leg 2 | 0 → +2 | 10,003 | 5 | Settled +2 counts from the original zero in 50,590 ms. One extra Z edge qualified at the same mark. Peak moving error was 8 counts. |
| Second, leg 3 | −12,500 → −6 | 7 | 3 | `SPACING` after an anchor at −2 and two new rises at −5 in the same millisecond tick. The leg ran 160 ms. |

The second job stopped after 101.557 s and 20,010 confirmed STEP pulses. The first two legs yielded six complete index intervals of exactly 4,000 A/B counts. On leg 3, the separation from the anchor at −2 to the edge at −5 was three counts, equivalent to 0.27° of shaft angle. The controller sampled −6 when it stopped. The interrupted leg's `err=12494` is the remaining distance to the target. Its peak moving-reference error was three counts.

On both attempts U5's configuration read back `C08F/C006/C019/C012` and U4 read `C00F`. Each driver's live FAULT/DIAG2 frames were `C000/C000`, and the final FAULT/DIAG1/DIAG2/DIAG3 frames were `C000/C000/C000/C040` with four successful HAL results. `nfault_mask=0`, UART RX/TX errors were zero and final X/Y/Z enable commands were LOW. The maximum frame time was 10 ms on both attempts. Maximum heartbeat gaps were 118 and 236 ms respectively.

**Firmware interpretation.** Each leg opens a fresh index window. A second rise at the same count is rejected before a full interval has qualified on that leg. The first pair was also 28 ms apart, beyond the 10 ms same-mark allowance. On the third leg, the first rise of the new pair was three counts from the anchor. This exceeded the two-count same-mark allowance and fell below the 3,984-count minimum pitch. Here `dt=0` describes the two newest events at −5 sharing a millisecond timestamp. A local replay through the compiled project index checker reproduced `REPEAT` and `SPACING` using the observed counts. [Index qualification](Core/Src/x1_closed_loop.c)

The stops can occur with either coil driver and cluster near an index crossing as the outward move begins. The physical origin of the repeated Z transitions is open. A short capture of the differential Z input at the X1 connector and the corresponding U13 logic output, correlated with A/B direction if available, could separate an incoming repeat from one introduced in the receiver path. A/B motion within one count can remain unresolved. The completed round trip qualified for position tracking. The 30-minute endurance test stopped early both times.

### Rerunning the original U4 round trips and ten turns

**November 25.** Both archived runners contain the same ELF bytes as their corresponding on-disk Debug images. Their SHA-256 hashes match the original build records. Test 17 stopped on the first return. Test 16 completed ten continuous turns with +3 counts of total A/B error and two repeated Z positions. [Round-trip measurements](#u4-round-trip-rerun-stopped-on-the-first-return) · [Ten-turn measurements](#u4-ten-turn-rerun-recorded-two-repeated-index-positions)

| Original test | Motion and encoder evidence | Earlier physical result | ELF SHA-256 |
| --- | --- | --- | --- |
| Test 17, `repeat` | Ten one-turn outward/return pairs. Each leg ramps up and brakes, with a 1,000 STEP/s speed limit and 2,000 STEP/s² acceleration. The STM32 checks Z during motion and requires each endpoint to stay within ±4 A/B counts for 100 ms. | 76.001 s, all 20 endpoints in tolerance, returns +2 or +3 counts. The subsequent 200 STEP/s endurance run on that same image stopped on `INDEX`. | `8088d978dc11a61b4b769a18698ca53eee40936e9e8c80fa80701fe9534e092d` |
| Test 16, `X10` | Ten turns in one direction. The first and last 400 of 32,000 STEP pulses provide the acceleration and deceleration. The STM32 monitors A/B, drivers and the Pi link during motion. The runner checks the recorded Z total and spacing afterward. | 166.160 s, −39,999 A/B counts and ten Z edges. One count of motion in the disabled-output idle window gave the overall verdict `TEST 16 REVIEW`. | `29a6ada16fd7cfa1f11cdd4ebc5a73eacdcdbfdc6a580d1412788fce6e683ce1` |

1. With the motor already stopped, run `mkdir -p ~/u4-baselines && sudo poweroff` in Pi SSH. After Linux shuts down, switch off the 24 V PSU and wait for the board power LEDs to go dark. Move only the four-wire coil plug from J4/U5 to J3/U4. Keep the eight-wire encoder on X1, J4 empty and the shaft unloaded. Use the established supervised run interlock and current setting. Restore power. If the Pi was already off, create the same directory after boot.
2. Copy both original packages and the standalone **Test 16** ELF from Windows PowerShell. The separate Pi directory keeps the endurance packages available.

   ```powershell
   $b = "$env:USERPROFILE\Documents\GitHub\Farm-Bot\Firmware\STM32G474\build"
   scp "$b\Test17-Debug\agrigantry-test17.pyz" "$b\Test16-Debug\agrigantry-test16.pyz" "$b\Test16-Debug\AgriGantry_Rev1_Bringup.elf" pi@192.168.1.141:u4-baselines/
   ```

3. Reconnect to Pi SSH. The Test 17 installer checks idle COMM, programs the embedded ELF through the Pi's ST-LINK, verifies it, and checks the timer, encoder and idle enables. At the separate motion prompt enter `RUN X1`. D5 lights during motion. Ctrl+C requests a stop. The full report is in the `~/agrigantry-runs/test17-*.txt` file printed by the **run** command. Look for `reason=DONE legs=20` and the endpoint errors. If an `INDEX` stop occurs, keep the report before proceeding to a different image.

   ```bash
   cd ~/u4-baselines
   py=~/.local/share/agrigantry-gabriel/venv/bin/python
   "$py" ./agrigantry-test17.pyz install && "$py" ./agrigantry-test17.pyz run repeat
   ```

4. After the first result is recorded and all enables read zero, the following commands install the original Test 16 ELF and start its runner. Test 17 also implements `TEN?`, so the older runner's optional `--install` alone can reuse the running Test 17 firmware. Explicit SWD programming gives this test its own original image. Enter `RUN 10` when prompted. The historical paired-driver routine enables U4 and the empty U5. Inspect `RESULT X10`, the `TURN` and `INDEX` rows, and the final verdict in the printed `~/agrigantry-runs/test16-*.txt` file. A completed pulse train can still have extra or missing Z events.

   ```bash
   "$py" ./agrigantry-test17.pyz status &&
   openocd -f interface/stlink.cfg -c 'transport select hla_swd' -f target/stm32g4x.cfg -c 'program AgriGantry_Rev1_Bringup.elf verify reset exit' &&
   sleep 1 && "$py" ./agrigantry-test16.pyz
   ```

Compare the number of Z events and their spacing against the A/B travel in each run. The profiles differ in speed, distance between reversals and when they evaluate Z. A clean rerun establishes repeatability for that profile. The 30-minute endurance result and the cause of the extra edges remain open. [Original round trips](#test-17-ten-round-trip-result) · [First endurance stop](#test-17-endurance-index-stop) · [Original ten turns](#test-16-hardware-result)

#### U4 round-trip rerun stopped on the first return

**Physical result, November 25.** The Pi terminal showed the archived Test 17 firmware accepting `steps=3200 pps=1000 cycles=10`. Job 1 stopped on `INDEX` after 7.621 s and 6,398 confirmed STEP pulses, with zero pending. One of the 20 planned legs completed.

| Leg | Target (A/B counts) | Last position | Peak tracking error | STEP pulses | Raw Z rises | Elapsed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Outward, settled | −4,000 | −3,999 | 6 | 3,199 | 1 | 3.790 s |
| First return, interrupted | 0 | −6 | 5 | 3,199 | 2 | 3.630 s |

The stop position was six counts (0.54°) from the aligned zero. The return never completed its 100 ms settling check. `CLINDEX intervals=0 min=0 max=0` means the checker recorded zero full index intervals. The terminal report lacks the times and positions of the two return-leg edges. It cannot isolate the connector or receiver. The same short motion and same firmware had previously completed all ten round trips.

U4 and U5 returned clear live FAULT and DIAG2 data over 152 and 151 samples respectively. The nFAULT mask and UART RX/TX error counts were zero. The torque-held and released positions were −6 and −9 counts. All three enable commands read LOW after the stop.

The independent Test 16 one-way run above records each index position through ten turns with the existing wiring. Its expected total is ten Z rises with about 4,000 counts between marks. If investigating the cable afterward, compare the same motion profile after a power cycle with the cable untouched and then after a powered-down reseat. A previous power cycle alone changed a one-turn result from six Z rises to one. The Fusion schematic shows X1 pin 8 carries `ENC5V_MX1`, pin 7 is PGND, and pins 2 and 1 carry Z+ and Z−. Shut down the Pi, switch off the 24 V supply and allow the board rails to discharge before handling that harness.

#### U4 ten-turn rerun recorded two repeated index positions

**Physical result, November 25, archived Test 16.** OpenOCD verified the image and the operator entered `RUN 10`. The Pi recorded `RESULT X10 run=DONE steps=32000 enc_delta=-39997 z_delta=11 ab_range=OK ms=166160`, followed by the verdict `TEST 16 REVIEW`. The run is saved on the Pi at `~/agrigantry-runs/test16-20261125T195317923955Z.txt`.

| Measurement | Observed result |
| --- | --- |
| Shaft tracking | Target −40,000 A/B counts. Cumulative errors after turns 1–10 were +3, +3, +3, +4, +3, +4, +4, +3, +4 and +3 counts. The final error corresponds to 0.27° at 4,000 counts per revolution. |
| Z rising edges | Relative A/B positions in order were −4,000, −8,000, −12,000, −16,000, −20,000, −24,000, **−28,000, −28,000**, −32,000, **−36,000, −36,000**. Nine distinct positions gave 11 recorded events. Eight consecutive spacings were −4,000 and two were zero. The final A/B sample was three counts short of the next nominal mark at −40,000. |
| Drivers and Pi link | Both drivers reported verified configuration, 322 diagnostic samples each, FAULT and DIAG2 raw frames `0xC000` (zero register data) and HAL status zero. The Pi saw ten progress markers. The STM32 recorded 689 heartbeats, a maximum gap of 249 ms and zero UART errors. |
| Shutdown | X/Y/Z enable commands all read LOW. Six idle readings before the move and six after it each spanned zero counts. |

The Test 16 interrupt callback samples the TIM5 counter at each recorded index interrupt. The Pi calculates spacing from consecutive reported positions. The two zero-count spacings occurred during one-way commanded travel, independently of the Test 17 return trajectory and its live index check. The record lacks sub-count shaft motion and the differential Z waveform, so it cannot distinguish a physical recrossing of the mark from an electrical transition in the encoder signal path.

For a connector comparison, keep Test 16 installed and use the same J3/U4 motor, X1 encoder and run settings. First shut down the Pi, switch the 24 V supply off, leave the connector untouched and restore power after the rails discharge. Reconnect over SSH and run `~/.local/share/agrigantry-gabriel/venv/bin/python ~/u4-baselines/agrigantry-test16.pyz`, then enter `RUN 10`. If the repeat reproduces the extra edges, use the same power sequence and reseat the eight-wire X1 plug while the rails are off. Repeat the same command and compare the two time-stamped logs. A single clean run after a restart or reseat has limited diagnostic value for an intermittent event.

For a fresh Test 16 run with the encoder continuously powered, wait for motion to finish, the enables to read LOW and the Pi shell prompt to return. Test 16 permits one motion attempt per STM32 boot. When `TEN?` returns `TEN X v=1 state=USED`, the runner prints `Retrieving the stored attempt.` and reads `TENLOG`. A new Pi log file from that retrieval contains the prior motion. With the ST-LINK connected to the Pi, this command restarts the STM32 application and checks its identity on COMM:

   ```bash
   openocd -f interface/stlink.cfg -c 'transport select hla_swd' -f target/stm32g4x.cfg -c init -c 'reset run' -c shutdown &&
   sleep 1 && ~/.local/share/agrigantry-gabriel/venv/bin/python ~/u4-baselines/agrigantry-test16.pyz
   ```

Look for `TEN X v=1 state=READY`, then enter `RUN 10` at the runner's prompt. `MOVE X10 START` acknowledges a new motion attempt. OpenOCD's `shutdown` closes the programming tool. If the application still reports `USED`, retain the OpenOCD output and the first `STATUS` and `TEN X` lines for diagnosis.

### Test 16 fresh ten-turn pass and faster comparison

On November 25 the original U4/J3 image acknowledged a fresh `MOVE X10 START` and reported `run=DONE steps=32000 enc_delta=-39999 z_delta=10 ab_range=OK ms=166160`. The Pi log is `~/agrigantry-runs/test16-20261125T202351858070Z.txt`. Each of the ten revolutions had one Z edge. Relative positions were −2, −4,002, −8,002 through −36,002, with all nine intervals exactly −4,000 counts. A/B travel per turn ranged from −4,001 to −3,998 counts. The endpoint was one count (0.09°) from the ten-turn target. The six idle samples on each side of the move spanned zero counts.

X1 and X2 each reported 322 diagnostic sample pairs, CTRL1 `0x8F`, FAULT and DIAG2 `0xC000`, and HAL status zero. The STM32 counted 689 heartbeats, the longest gap was 246 ms, and UART RX/TX errors were 0/0. All three enable commands ended LOW. The runner reported `TEST 16 WITHIN BENCH LIMITS`. Together with the preceding 11-edge run this establishes that the extra Z transitions are intermittent. Neither run identifies which component or mechanical behavior produced them.

The separate `X10F` profile commands the same 32,000 forward pulses on the unloaded shaft. TIM20_CH2 generates one bounded, active-high 4 µs STEP at a time. The rate rises from 400 to 2,000 STEP/s over half a turn, cruises for nine turns, and falls over the last half-turn. Nominal pulse periods sum to 17.623 s, before firmware and SPI overhead. The terminal reports the measured duration and flags a fast run outside 16–30 s. This is a fixed-distance encoder diagnostic. The closed-loop out-and-back test has its own endpoint and index checks.

The firmware checks both nFAULT inputs and the Pi stop/heartbeat around each pulse. One SPI read occurs every 25 pulses, covering both FAULT and DIAG2 registers on both X drivers every 100 pulses. A/B checkpoints remain 100 pulses apart. The first 12 Z positions and the total Z count are retained. An extra Z mark appears in the final verdict, including when the motion completes. A missing timer compare or a timer timeout stops the movement, reports the observed edge count and disables the gates. Both X configurations use the existing current settings. The STM32 returns X/Y/Z enables and STEP LOW on shutdown.

Keep the bench powered with the unloaded motor on J3/U4, X1 encoder attached, J4 motor socket empty, and ST-LINK on the Pi. From local Windows PowerShell, copy the package:

```powershell
scp "$env:USERPROFILE\Documents\GitHub\Farm-Bot\Firmware\STM32G474\build\Test16-Fast-Debug\agrigantry-test16.pyz" pi@192.168.1.141:agrigantry-test16-fast.pyz
```

In the existing Pi SSH terminal, run:

```bash
~/.local/share/agrigantry-gabriel/venv/bin/python ~/agrigantry-test16-fast.pyz --fast --install
```

The runner checks the idle status, installs and verifies the image through ST-LINK if needed, then waits for `RUN FAST 10`. D5 lights during motion. Ctrl+C requests a stop. A later invocation with `--fast` retrieves that profile’s stored attempt. Look for the live `MOVE X10F START`, ten progress markers and `TEST 16 FAST WITHIN BENCH LIMITS`. The Pi saves the report in `~/agrigantry-runs/test16-fast-*.txt`.

The clean Debug preset build in `build/Test16-Fast-Debug` used 55,512 B flash and 14,496 B RAM, with zero build warnings or errors. The ELF SHA-256 is `eebd9c667479a66abb141cd6649d7794e8271f21b107d0a060b04307e3702598`. The packaged ELF and runner matched their source files byte for byte. All 48 firmware/runner tests and 23 dashboard regressions passed locally. Coverage includes the rate ramps, raw duplicate Z, timer timeouts before and after a pulse, failed SPI, thermal warning, stop and link loss. The archived Test 16 and Test 17 ELFs retain their original hashes.

#### Fast ten-turn hardware result

**Physical PASS, November 25.** The Pi SSH terminal showed a fresh `MOVE X10F START`, ten live turn markers, and `RESULT X10F run=DONE steps=32000 enc_delta=-39998 z_delta=10 ab_range=OK ms=20538`. The verdict was `TEST 16 FAST WITHIN BENCH LIMITS`. The ten turns took 20.538 s, compared with 166.160 s on the archived profile. The fast-run log is under `~/agrigantry-runs/test16-fast-20261125T203920*.txt`.

| Measurement | Observed |
| --- | --- |
| A/B travel | −39,998 counts against −40,000 expected. Net error +2 counts (0.18°). Individual turns ranged from −4,001 to −3,999. |
| Z index | One edge on each turn. The first was at −2 counts and the tenth at −36,002. All nine intervals were exactly −4,000 counts. |
| Idle and shutdown | Before and after motion, each set of six disabled-output readings spanned zero counts. Final X/Y/Z enables were 0/0/0. |
| Drivers and link | Both X drivers reported 322 diagnostic sample pairs, CTRL1 `0x8F`, FAULT and DIAG2 `0xC000`, and HAL status zero. All 85 heartbeats were received, the longest gap was 281 ms, and UART RX/TX errors were 0/0. |

#### Test 17 high-speed reversal comparison

The manual-calibration firmware specifies 2,500 STEP/s for X calibration and 3,000 STEP/s for normal X moves. The onboard U4 uses 3,200 STEP pulses per revolution, so 3,000 STEP/s corresponds to a nominal 56.25 rpm. The separate TB6600 encoder bench used 1,600 pulses per revolution. The physical iCL drive's pulses per revolution still need confirmation before asserting the same shaft speed. [Manual-axis speed settings](../lib/Motors_Manual/ManualConfig.h) · [TB6600 encoder settings](../lib/Motors_Enc/README.md)

The attended test keeps the J3/U4 motor unloaded and the X1 encoder connected. On the existing firmware, two round trips of 10,000 STEP each way at up to 3,000 STEP/s cross several Z marks in both directions. U5's bridge stays masked. Each outward encoder target is −12,500 counts and both returns use the same zero. Each endpoint must settle within ±4 counts for 100 ms. The firmware checks Z during movement and reports its stop reason, interval count and observed spacing. The profile passed the existing Pi runner against the native firmware model in 17.441 s.

After Test 16, the completed one-shot move puts `CL?` in `LEGACY_USED`. The motion evidence is already in the Pi log. In Pi SSH, reset the STM32 through the Pi-connected ST-LINK and start the existing closed-loop runner. Keep the PSU on and the wiring in place.

```bash
openocd -f interface/stlink.cfg -c 'transport select hla_swd' -f target/stm32g4x.cfg -c init -c 'reset run' -c shutdown &&
sleep 1 && ~/.local/share/agrigantry-gabriel/venv/bin/python ~/agrigantry-zcap.pyz run custom --steps 10000 --pps 3000 --cycles 2 --brief
```

Enter `RUN X1` at the prompt. D5 lights during motion. Ctrl+C requests a stop. Look for `reason=DONE legs=4`, the two return errors, `CLINDEX` and the Pi verdict. An `INDEX` stop leaves the detailed record in the printed `test17-*.txt` log.

#### High-speed reversal results on two boots

**Physical results, November 25.** Both attempts used U4/J3, the X1 encoder and the 3,000 STEP/s profile above. Each followed an STM32 reset and appears as job 1 in its own Pi log under `~/agrigantry-runs/`.

| Measurement | First attempt, log beginning `test17-20261125T204602` | Second attempt, log beginning `test17-20261125T204650` |
| --- | --- | --- |
| Move | `INDEX` at 251 ms, three confirmed STEP pulses, zero pending, zero completed legs | `DONE` in 17.441 s, 40,012 confirmed pulses, zero pending, four completed legs |
| Encoder Z | First leg, `kind=REPEAT batch=2 prev=-1 last=-1 dt=4`. Zero completed intervals. | 12 complete intervals, all exactly 4,000 counts. Zero qualified extra edges. |
| Encoder A/B | Both Z events had the same measured position, −1 count from the aligned start. | Both outward endpoints were −12,503 on a −12,500 target. Both returns were +3 counts on a zero target. Peak error during motion was 10 counts. The shaft still read +3 at the 100 ms post-release sample. |
| Shutdown | X/Y/Z enable commands all read LOW after the stop. | Pi verdict `PASS`. Driver and UART checks passed, all three enables ended LOW. Idle-to-idle displacement across alignment, movement and release was −3 counts. |

On the first attempt, the STM32 recorded two rising Z events four milliseconds apart before the shaft had traversed one index interval. Firmware requires a previously validated interval before accepting a near-coincident repeat at a mark. This explains the startup stop. The two sampled positions alone cannot identify whether the shaft recrossed the index within a count or the encoder signal path produced an extra transition. The second run met every settled endpoint and Z-spacing check. The bench PSU displayed about 0.09 A at 24 V, or about 2.16 W input for the board and Pi together. U4 regulates its winding currents with a nominal 0.30 A full-scale setting. Phase current was not independently measured.

**Same-boot follow-up.** After the passing attempt, leave the PSU and controller running. From Pi SSH run three more supervised starts of the identical trajectory at 25 s start-to-start intervals. Each job captures a fresh shaft reference after alignment. The Pi also compares the disabled encoder position across completed jobs. The sequence ends on the first failed check and saves its report.

```bash
~/.local/share/agrigantry-gabriel/venv/bin/python ~/agrigantry-zcap.pyz run custom --steps 10000 --pps 3000 --cycles 2 --jobs 3 --period 25 --brief
```

Enter `RUN X1` once to authorize all three jobs. From the observed 17.441 s duration, a complete series should take about 67 s. D5 lights during motion and the enables drop between jobs.

#### Three high-speed starts on the same MCU boot

**Physical PASS, November 25.** The SSH terminal showed `PASS job 2`, `PASS job 3` and `PASS job 4` in the series log beginning `~/agrigantry-runs/test17-20261125T205305`. X1 completed six round trips and 12 legs at a 3,000 STEP/s limit on J3/U4. Each job reported four completed legs, 40,012 confirmed pulses, zero pending pulses and 17.441 s elapsed. Both outward errors in every job were −3 counts. All six returns settled at +3 counts and all three 100 ms post-release samples were +3. Each job recorded a 10-count peak following error during travel, 12 Z intervals of exactly 4,000 counts and zero accepted duplicate marks. All driver and UART checks passed and X/Y/Z enables read LOW after every job. The raw idle encoder count began at −3 and ended at −3 after each job, giving zero observed net idle displacement across this series.

TIM5 combines A and B into one signed position. At MCU initialization, the firmware clears TIM5 and the Z event total. At each job, it captures a fresh A/B origin after the motor aligns. Every outward and return leg in that job uses that same origin. Each leg snapshots the running Z edge total and considers only new edges. A first Z rise can occur within a few STEP pulses if the shaft starts near the physical index mark. In the earlier stopped attempt two new edges arrived at relative position −1, four milliseconds apart, before the controller had a verified Z-to-Z interval on that leg. The physical source of the second edge remains unresolved. [Counter initialization and Z interrupt](Core/Src/encoder_diag.c) · [Job reference and index checks](Core/Src/x1_closed_loop.c)

In a local replay, the firmware admitted a single first edge at −1 with either zero or four prior Z events, and classified the recorded two-edge pattern as `REPEAT` with both starting totals. With clean simulated edges the deployed Pi runner accepted the continuous 36-leg endurance profile starting from both raw A/B = 0, Z = 0 and raw A/B = −3, Z = 4. Both modeled runs took 30 min 21.441 s. The hardware results above cover the short high-speed series.

**Next supervised run.** After job 4, run the original U4 endurance trajectory on the existing boot. This keeps one post-alignment reference and keeps U4 enabled across 18 round trips of 10,000 STEP each way at the original 200 STEP/s limit. It repeats the conditions where the long run previously stopped. At `pi@farm` run:

```bash
~/.local/share/agrigantry-gabriel/venv/bin/python ~/agrigantry-zcap.pyz run soak --brief
```

At the prompt enter `RUN X1`. D5 lights during motion. Ctrl+C requests a stop. A completed endurance run reports `reason=DONE legs=36`. The Pi saves a report for an early stop as well.

#### Job 5 startup burst and latch recovery

On the same boot as jobs 2–4, U4 accepted the 18-round-trip endurance command at 200 STEP/s. On leg 1 the STM32 reported `reason=INDEX legs=0 pulses=2 pending=0`. It counted three new rising Z edges in one update (`kind=BURST batch=3`). The last two occurred at the same relative A/B position of −2 counts, 1 ms apart. No full index interval or endpoint had been reached. The post-stop `STATUS` showed all three enable commands LOW. A second invocation reported `state=LATCHED timer=1 enc=1 id=5` and exited before arming. These are one physical attempt and one refused retry. The physical origin of the extra Z transitions is unresolved. The Pi saved the motion report in `~/agrigantry-runs/test17-20261125T210352*.txt`.

The `clear` action acknowledges the reviewed software stop. The STM32 accepts it only when all enable and sleep commands are LOW. It keeps the result available and requires a fresh arm for a move. On the same powered board, run the following from Pi SSH, waiting for `CL CLEARED` before the second command.

```bash
~/.local/share/agrigantry-gabriel/venv/bin/python ~/agrigantry-zcap.pyz clear
~/.local/share/agrigantry-gabriel/venv/bin/python ~/agrigantry-zcap.pyz run startup --brief
```

Type `RUN X1` to authorize the short 64-STEP outward and return test. It captures STEP events, A/B counts and Z interrupts during the first 500 ms so another early burst can be examined. The 30-minute endurance run is still open.

#### Physical startup repeats and position-based index checks

On November 25 the Pi received `CL CLEARED`, then `READY`, before each new attempt. Both short moves reproduced the endurance stop on J3/U4 with the X1 encoder. Each 422 ms trace had a maximum sample gap of 1 ms and zero dropped rows. The last `STATUS` after each attempt showed X/Y/Z enable commands LOW.

| Physical job | STEP compares | Raw Z evidence | Firmware decision |
| --- | ---: | --- | --- |
| 6 | 2 | The total started at 68. One rise during powered alignment established 69 before leg 1. Five leg-1 rises occurred at raw TIM5 = −8 at 297, 303, 303, 304 and 304 ms. The sampled A/B excursion between these rises was at most one count. | `INDEX/BURST`, batch 5, zero legs completed |
| 7 | 3 | The total started at 74 and the leg started at 75. Two new rises occurred at raw TIM5 = −8 at 297 and 299 ms. Every intervening sampled A/B position was −8. | `INDEX/REPEAT`, batch 2, zero legs completed |

Both jobs took their local A/B origin at raw −6. The extra interrupts therefore occurred at relative −2 counts. The original check rejects repeated first marks and batches larger than two interrupts per control update. The earlier return capture independently sampled PA2 LOW between rising interrupts. These measurements establish repeat transitions near one shaft angle. Distinguishing shaft recrossing from transitions in the electrical signal requires an additional measurement. [Earlier PA2 capture](#test-17-measured-z-burst-on-the-first-return-crossing)

**CubeMX audit.** The standalone and Gabriel project copies have byte-identical `.ioc` and generated `tim.c` files. TIM20_CH2 on PE3 uses 16 MHz divided by 16 for a 1 µs tick. The STEP routine uses PWM2 with a 4 µs HIGH interval and a bounded pulse count. TIM5 reads PA0/B and PA1/A in hardware x4 mode. PA2/Z uses rising-edge EXTI2. The HAL clears the pending interrupt before calling the single application callback that increments the Z count. The short and endurance profiles use the same timer, encoder and interrupt paths. [CubeMX settings](AgriGantry_Rev1_Bringup.ioc) · [Interrupt handler](Core/Src/stm32g4xx_it.c) · [Encoder callback](Core/Src/encoder_diag.c)

**New U4 bench mode.** `mark-start`, `mark-10m` and `mark-30m` use a separate `ARM MK` command. Each leg records its first Z edge as a provisional mark. Further rises may belong to that mark if each is within four A/B counts of the first, within 50 ms of the first, and the controller has observed no departure from the four-count band. The group is limited to eight raw rises including the first. The bounds cover the five-rise cluster above and the previously measured three-count, 47 ms recrossing. The eight-edge interrupt history retains the individual positions and times for the control update. Overflow, a ninth rise, a late repeat, or a repeat after an observed departure trips the latch. Every distinct subsequent mark must be 3,984–4,016 counts farther in the commanded direction. Missing marks also stop the move. Each accepted extra rise is reported as a raw-signal warning. Position uses TIM5 A/B throughout. The existing strict profiles still use their original trip criteria. [Index classification](Core/Src/x1_closed_loop.c) · [Pi verification](tools/closed_loop_bench.py)

| Bench command | Movement on the unloaded X1 shaft | Local firmware model |
| --- | --- | --- |
| `run mark-start --brief` | 64 STEP outward and back, up to 200 STEP/s. Records startup timing. | Replays of jobs 6 and 7 finished both legs. The warnings reported four and one extra Z rises, respectively. This distance cannot validate a full index pitch. |
| `run mark-10m --brief` | 48,000 STEP (15 revolutions) each way, 18 round trips, up to 3,000 STEP/s with acceleration and deceleration. | 10 min 15.441 s, 36 legs, 1,728,000 pulses. The clean model recorded 540 marks and 504 within-leg intervals of 4,000 counts. |
| `run mark-30m --brief` | The original endurance trajectory, 10,000 STEP each way, 18 round trips, up to 200 STEP/s. | 30 min 21.441 s, 36 legs, 360,000 pulses. |

Each job takes one position reference after alignment and uses it for every return. The STM32 still requires every endpoint to settle within ±4 counts for 100 ms and monitors following error, driver faults and temperature indications, timer timing, operator Stop and the Pi heartbeat. The Pi reports position and raw Z quality separately. A `Raw Z WARNING` remains a signal-quality observation even when position is verified. Only the three fixed U4 bench commands accept the new policy. The ordinary custom command keeps its 10,000-STEP travel limit.

**Operator procedure.** Keep the X1 shaft free, J3/U4 connected, the existing bench wiring and the ST-LINK on the Pi. Copy the new package once from local Windows PowerShell.

```powershell
scp "$env:USERPROFILE\Documents\GitHub\Farm-Bot\Firmware\STM32G474\build\Test17-Mark-Debug\agrigantry-test17.pyz" pi@192.168.1.141:agrigantry-mark.pyz
```

In the existing Pi SSH terminal, install the image while idle and run the short check.

```bash
py=~/.local/share/agrigantry-gabriel/venv/bin/python
"$py" ~/agrigantry-mark.pyz install && "$py" ~/agrigantry-mark.pyz run mark-start --brief
```

Enter `RUN X1` at the prompt. D5 lights after alignment and goes off at shutdown. After the terminal prints `Position verified for job`, start the longer attended test with the command below and enter `RUN X1` at its separate prompt. Keep SSH open. Ctrl+C requests a stop. A fault latches the STM32 and preserves its report.

```bash
"$py" ~/agrigantry-mark.pyz run mark-10m --brief
```

**Build and verification.** A clean Debug preset build in `build/Test17-Mark-Debug` finished all 40 actions using 56,880 B of flash and 14,568 B of RAM with zero compiler or linker warnings or errors. All 52 firmware/Pi runner tests and 23 dashboard regressions passed locally. Fault injection included a hidden out-of-band edge midway through one batch, history overflow, excess/late repeats, a missing full-turn index, thermal warning and link loss. The packaged ELF and both Python modules matched the build and source byte for byte. ELF SHA-256 is `f1a005743556d68237a3f423486b8f9a40e0461d00ce5e3fe4574c922d24ef68`. The earlier Test 16 fast and Test 17 return-capture ELF hashes still match their documented baselines. The short and ten-minute physical results follow.

#### Physical ten-minute index-mark run

On November 25 the Pi installed the U4 bench image over its USB ST-LINK and SWD. OpenOCD verified the image (ELF SHA-256 `f1a005743556d68237a3f423486b8f9a40e0461d00ce5e3fe4574c922d24ef68`) and reset the STM32. It selected 1,800 kHz for a 2,000 kHz request and rounded the last erase range through `0x0800DFFF`. The new firmware answered `READY timer=1 enc=1 id=0` with X/Y/Z enables LOW. Both jobs below ran on this boot with the X1 motor and encoder on the unloaded bench.

| Physical observation | Short check, job 1 | Ten-minute check, job 2 |
| --- | --- | --- |
| Command | `mark-start`, 64 STEP each way, up to 200 STEP/s | `mark-10m`, 48,000 STEP (15 revolutions) each way, up to 3,000 STEP/s |
| Completion | `DONE`, 2 legs in 1.982 s, 135 confirmed STEP pulses | `DONE`, 36 legs in 615.441 s, 1,728,162 confirmed STEP pulses, zero pending |
| Settled outward error / return error | 0 / +2 counts | 0 to +2 counts outward. All 18 returns were +3 against one fixed origin |
| Peak error while tracking / position 100 ms after torque release | 4 / +2 counts | 11 / +4 counts |
| Measured Z rises | 5 raw, 2 marks across the two legs, 3 extra. Each leg covered 0.02 turn. | 545 raw, 540 marks across 540 nominal turns of travel, 5 extra |
| Full same-direction distances between Z marks | No full interval in this move | All 504 intervals measured exactly 4,000 A/B counts. The first mark of each of the 36 legs established that leg's reference |

The short startup capture covered the first 500 ms with a 1 ms maximum sample gap and zero dropped rows. A Z rise during alignment at 79 ms preceded the measured leg. The first outward leg then saw two rises at 299 and 306 ms, both at raw TIM5 = −6. The largest repeated-edge group over the short job contained three rises, the maximum span was 7 ms, and the largest difference in A/B count at the recorded rises was zero. The return reached +2 counts under torque and stayed there after release.

In the short test one mark doubled and one tripled. In the ten-minute summary, five extras and a largest group of three imply either three double marks and one triple, or one double mark and two triples. Thus 536 or 537 of the 540 marks produced exactly one rise. The displayed total and maximum leave the exact split open.

On the endurance run the largest group contained three raw rises. The maximum group span was 5 ms and the maximum difference in A/B count at the repeated rises was zero. The last recorded repeat was on leg 16, at relative A/B = −5. The raw-signal warning remains open. The completed run demonstrates repeatable unloaded shaft positioning without accumulating return error. At 4,000 counts/rev the +3-count held offset is 0.27° and the +4-count released offset is 0.36°. The final idle reading was +2 counts relative to the idle reading before powered alignment. That comparison uses a different origin from the held/released values.

Both drivers reported 12,315 live diagnostic reads each in job 2. The final FAULT, DIAG1 and DIAG2 bytes were zero on both, all four shutdown HAL results per driver were zero, and the firmware observed no active nFAULT or thermal warning/shutdown. The final DIAG3 raw frame was `0xC042` on both. In TI DRV8461 datasheet SLOSE98A, Table 7-39, data bit 6 is `NHOME`, the driver's electrical indexer position. Bit 1 is reserved. Bit 2 (`NPOR`) read zero, which TI defines as a prior VCC undervoltage-lockout indication. This record does not date that event. The FAULT register's active UVLO bit was clear. [TI DRV8461 datasheet, pp. 73–75](https://www.ti.com/lit/ds/symlink/drv8461.pdf)

The maximum control-frame interval was 10 ms. The Pi sent 2,955 heartbeats with a maximum gap of 239 ms. RX and TX errors were both zero, both jobs passed the Pi runner's driver and link checks, and final X/Y/Z enable commands were LOW. The separate slow 30-minute profile remains pending. The Pi transcripts are in `~/agrigantry-runs/` under `test17-20261125T213248285177Z.txt` (install), `test17-20261125T213252558752Z.txt` (short) and `test17-20261125T213345748323Z.txt` (ten minutes).

#### Shaft position feedback and machine coordinates

The STM32 takes one A/B position reference after powered rotor alignment at the start of each job. All outward and return targets in that job share that zero. TIM5 counts both edges of both quadrature signals. The phase order gives direction. Z is the once-per-revolution cross-check. A/B supplies the position used for corrections throughout each move. [Quadrature configuration](Core/Src/tim.c) · [Job origin and STEP control](Core/Src/x1_closed_loop.c)

| Quantity on X1 | Per shaft revolution | Nominal shaft angle | Encoder equivalent |
| --- | ---: | ---: | ---: |
| A/B count, 1,000 encoder cycles with x4 decoding | 4,000 counts | 0.09° | 1 count |
| Full motor step | 200 full steps | 1.8° | 20 counts |
| STEP pulse at the tested 1/16 setting | 3,200 pulses | 0.1125° | 1.25 counts on average |

Every 10 ms the controller compares the planned shaft position on its acceleration/cruise/deceleration trajectory with measured A/B position. Lag increases the commanded pulse rate and lead reduces it, within a bounded correction. TIM20 sends whole STEP pulses, each HIGH for 4 µs. Fractional commands accumulate between updates. On this wiring positive commanded travel decreases the TIM5 count. [Position controller](Core/Src/x1_position.c) · [Timer pulse generator](Core/Src/x1_step_timer.c)

At a target of zero, readings of +1, −1 or +3 counts are already inside the ±4-count acceptance band. The controller holds torque, issues zero trim pulses while inside the band, and accepts the endpoint after 100 consecutive ms in band. At +5 counts, four microsteps in the direction that lowers the encoder count would nominally span the entire five-count error. The firmware meters whole pulses and reads the encoder again each frame. Trimming ends once the acceptance criterion is met. The trim is limited to 40 pulses per leg and a 2 s endpoint window. A microstep is a commanded electrical increment. The encoder reading determines how much the rotor actually moved. The job ends by disabling the drive and sampling the shaft again 100 ms later.

**Physical evidence.** The earlier ten one-turn round trips logged pulse-rate adjustments on all 20 legs and zero endpoint trim pulses. The 10-minute run requested 36 × 48,000 = 1,728,000 nominal pulses of travel and recorded 1,728,162 confirmed pulses summed over both directions. The difference of 162 is an aggregate command adjustment. It gives no signed position error or count of lost steps. The measured errors were 0 to +2 counts outward and +3 on every return to the same zero (0.27°). Peak moving error was 11 counts. The final reading after torque release was +4. The five extra raw Z rises and 504 full index intervals of exactly 4,000 counts are reported separately. [Ten-round-trip evidence](#test-17-ten-round-trip-result) · [Ten-minute evidence](#physical-ten-minute-index-mark-run)

**Bidirectional positioning.** The physical waypoint check measured +1,002 and +1,001 on opposite approaches to +1,000 under one origin. Recovery from an imposed error under load and the independent 30-minute slow endurance profile remain open. [Physical waypoint results](#physical-x1-waypoint-result)

For a machine coordinate, establish a repeatable physical home, keep that origin valid across motion commands and re-establish it after loss of position. An operator-aligned reference can serve when using manual homing. A saved travel length describes the size of the axis. A Z mark gives shaft phase and repeats every revolution. If the actual transmission moves the carriage `L` mm per motor revolution, the nominal distance for one count is `L/4000` mm and ±4 counts corresponds to ±`L/1000` mm at the shaft-equivalent scale. Calibrate `L` and independently measure actual carriage position at several targets approached from both directions under the intended load. This checks scale, backlash and slip downstream of the shaft encoder. With both X motors installed, also check that the two sides stay square. The ten-minute X1 result establishes unloaded shaft repeatability. Carriage accuracy in millimetres, repeatability of machine home and paired-X tracking remain to be measured.

#### What X1 measures and how it compares with an industrial axis

The 17HS19-2004-ME1K has a 1.8° bipolar stepper and a separately powered incremental magnetic encoder. The two motor windings create the field that pulls the rotor toward a commanded angle. In a shaft-mounted magnetic encoder, a magnetic target rotates with the shaft and stationary electronics sense its changing field. The encoder can therefore register a shaft movement during initial alignment even with zero STEP pulses. Conversely, if the driver advances its electrical position while the shaft sticks, the commanded position advances and A/B can stay still. The manufacturer's drawing identifies the motor, encoder resolution and connections. It leaves the sensing IC and magnet geometry unspecified. See STEPPERONLINE drawing *17HS19-2004-ME1K*, November 26, 2021, encoder connection table.

The eight encoder wires carry supply, return and differential pairs A+/A−, B+/B− and Z+/Z−. U13 converts the pairs to 3.3 V logic. On X1, PA1 is A (TIM5_CH2), PA0 is B (TIM5_CH1) and PA2 is Z (EXTI2). The order of the A/B transitions distinguishes rotation direction. The four transitions per cycle give 4,000 count increments per mechanical turn. Z identifies a recurring shaft angle. The STM32 retains the A/B position continuously throughout a job, including the return through a previously visited coordinate. After a reset, a repeatable physical reference is needed to recover a bed coordinate. [Timer configuration](Core/Src/tim.c) · [Encoder inputs and index capture](Core/Src/encoder_diag.c)

| Engineering question | X1 on this bench | What would establish it on the raised bed |
| --- | --- | --- |
| Does feedback physically change the next command? | The STM32 compares planned and measured shaft position every 10 ms, changes the STEP rate on the ramp and can send corrective pulses at a stop. The DRV8461 regulates winding current internally. | Apply a repeatable disturbance under representative load and record peak error, recovery time, trim and any trip. |
| Does it return to a target? | All 18 ten-minute returns to one origin measured +3 counts under torque. All 36 endpoints passed ±4 counts for 100 ms. Peak moving error was 11 counts. | Revisit multiple measured carriage positions from both directions after homing. Compare independently measured travel, backlash and two-sided X alignment. |
| How does this compare with a commercial drive? | AgriGantry can report signed tracking error, corrections and a specific stop reason to the Pi. Leadshine's iCL series integrates a magnetic encoder and drive and exposes alarms including following error and overcurrent. | Characterize maximum load and speed, settling, thermal duty and response to faults over the intended operating range. A nested position/velocity/current servo is another common architecture. Choosing gains or quoting encoder resolution alone cannot establish carriage accuracy. |

The iCL comparison comes from Leadshine's *iCL Series Integrated Closed Loop Stepper Motor User Manual*, §§1.1, 3.1.3 and 3.3. Its encoder and drive are a separate product. The measured AgriGantry limit applies to the unloaded X1 shaft while energized. [Measured position and Z results](#physical-ten-minute-index-mark-run) · [Position control and trim limits](Core/Src/x1_position.c)

#### DRV8461 features used on the X bench

This is the 28-pin **DRV8461SPWPR** SPI variant. The Pi sends a bounded request and heartbeats over COMM. The STM32 owns the encoder, STEP timing, driver SPI and shutdown. Each X chip has its own chip select and active-low nFAULT. Shared X enable is held LOW during configuration. U4 alone is selected for torque in the waypoint profile. The inactive U5 continues to supply diagnostic evidence with its bridge disabled. [STM32 supervision](Core/Src/x1_closed_loop.c) · [Driver transactions](Core/Src/motor_test.c)

| Driver capability | Firmware use and reason |
| --- | --- |
| Internal reference and regulated winding current | VREF is tied to PGND on this PCB. The active driver reads back CTRL13 at address `0x10` as `0x12`, selecting the internal 3.3 V reference. CTRL11 at `0x0E` reads `0x19`. Using TI's nominal 1.12 V/A gain gives `3.3 × (26/256) ÷ 1.12 ≈ 0.299 A` full scale. Actual winding current and electrical efficiency require measurements. |
| Step size, decay and bridge control | CTRL2 `0x06` sets 1/16 microstepping. CTRL1 `0x8F` on the active chip and `0x0F` on the inactive chip retain Smart Tune Ripple Control for current decay. The bridge-enable bit differs. STEP advances once per rising edge. Firmware rechecks the critical enable, microstep, reference and DAC registers during motion. |
| Fault and temperature evidence | Both nFAULT pins are polled. The priority SPI sequence samples FAULT and DIAG2 on both chips and rotates the critical configuration readbacks. It decodes overcurrent, supply and charge-pump undervoltage, SPI protocol faults, thermal warning and shutdown, and reported open-load/stall flags. At shutdown the MCU drops ENA first and captures FAULT, DIAG1, DIAG2 and DIAG3 before sleep. DIAG1 identifies affected bridge transistors. OTW/OTS are threshold flags. Temperature in °C and thermal margin require an external measurement. |
| Supply voltage monitor | The read-only CTRL14 register at `0x3C` supplies a five-bit VM code in bits 7–3. Code 11 nominally corresponds to 24 V. The STM32 retains the most recent raw SPI frame, minimum/maximum valid codes and valid sample count per chip. This provides context for supply changes. The fast undervoltage response belongs to the driver protection circuitry. |
| Optional behavior that can change a bench result | Five read-only checks on **each** X chip confirm latched overcurrent/thermal shutdown (CTRL3), sensorless stall detection disabled (CTRL4), rising-edge STEP with open-load detection and automatic microstepping disabled (CTRL9), standstill current reduction disabled (CTRL12) and Auto Torque disabled (ATQ_CTRL10). These choices keep the pulse scale and hold current known and support an intentionally empty U5 socket. A mismatched setting produces a latched `CONFIG` stop. |

For every Test 17 closed-loop profile in this build, the five policy registers and an initial supply sample are read before enable. During movement, the priority SPI service runs at nominal 20 ms intervals. Between those reads the STM32 uses one free frame at nominal 100 ms intervals, cycling through VM on U4/U5 and then one policy register on U4/U5. This gives each chip roughly one VM sample per 0.4 s and a complete policy sweep per 2 s of sustained motion. The rotation continues across waypoints. A HAL failure or malformed header stops the job. A valid fault-bearing header also stops it and retains its evidence. Each `CLDRV` row reports `policy` frames in CTRL3/CTRL4/CTRL9/CTRL12/ATQ_CTRL10 order, `checks` for the initial five, `pmon` for successful policy rereads, `vm`, `vmrange`, `vmn` and `monhal`. TI's own register description for CTRL13 gives `0x10` in §7.5.2.13 and the device readback supports it. [TI datasheet, SPI variant and register descriptions](https://www.ti.com/lit/ds/symlink/drv8461.pdf)

Sensorless stall learning and Auto Torque need a representative load, current and speed range. Standstill power saving trades heat against available holding torque, especially on a vertical axis. Open-load detection needs a defined operating condition and a connected winding. A custom microstep table, interpolation and silent-step tuning each change the drive behavior and would need fresh acoustic or motion measurements for a specific requirement. The unloaded bench establishes a fixed-current baseline for those decisions. A/B following error already provides an independent mechanical check. Running an unloaded motor at 0.30 A cannot establish efficiency or thermal margin at the rated load. [TI datasheet, feature descriptions and operating modes](https://www.ti.com/lit/ds/symlink/drv8461.pdf)

#### How SPI3 selects a motor driver

U4/X1, U5/X2, U6/Y and U7/Z share SCLK (PC10), MOSI (PC12, STM32 to driver SDI) and MISO (PC11, driver SDO to STM32). The STM32 generates a 1 MHz clock from its 16 MHz peripheral clock divided by 16. SCLK idles LOW, data is sampled on the falling edge, and the most significant bit goes first. Each driver has its own active-low chip select. PE4 selects X1, PE5 selects X2, PD0 selects Y and PA15 selects Z. A deselected DRV8461 ignores the clock and incoming data and releases SDO to high impedance. This permits one STM32 SPI peripheral to exchange data with four chips in turn. [Generated SPI3 setup](Core/Src/spi.c) · [TI DRV8461 §7.4.1, pp. 67–68](https://www.ti.com/lit/ds/symlink/drv8461.pdf#page=67)

For example, to read U4's CTRL2, the STM32 pulls PE4 LOW and sends `45 00` over 16 clock cycles. The first byte combines the read bit (`0x40`) with the CTRL2 register address (`0x05`). In the same 16 cycles U4 returns the status byte and register contents. The observed `C0 06` means the six reported fault bits were clear and CTRL2 contained `0x06`, the tested 1/16-step setting. PE4 then returns HIGH. Selecting PE5 instead addresses the same register in U5. During X motion, TIM20 sends STEP pulses and DIR sets direction. SPI carries configuration and diagnostic data while TIM5 counts encoder A/B. [Firmware read transaction](Core/Src/motor_test.c) · [Four-driver scan](Core/Src/multi_driver_diag.c)

#### Test 17 bidirectional waypoint check

**Supervised procedure.** The X1 shaft approaches +1,000 counts (90°) first from zero and then from +3,000 (270°), while U4 holds torque and the STM32 keeps the same encoder origin. The four goals are +1,000, +3,000, +1,000 and 0. The nominal path totals 4,800 microsteps, with a 1,000 STEP/s ceiling and acceleration and deceleration on each leg. The runner prints measured position, signed error, trim pulses and the signed difference between the two +1,000 readings (approach from above minus approach from below). Each endpoint must independently meet ±4 counts for 100 ms. Two passing approaches could differ by up to eight counts. This short route can cross a Z mark on the way out and back or miss the mark entirely depending on initial shaft phase. The longer endurance run supplies the index-pitch evidence.

Use the existing free-shaft setup with the motor coils on J3/U4, encoder on X1, U5/J4 empty and the established interlock and PSU settings. Keep ST-LINK on the Pi. Transfer the package from **local Windows PowerShell**.

```powershell
scp "$env:USERPROFILE\Documents\GitHub\Farm-Bot\Firmware\STM32G474\build\Test17-Waypoint-Debug\agrigantry-test17.pyz" pi@192.168.1.141:agrigantry-waypoint.pyz
```

From the **Pi SSH terminal**, the first action checks that the STM32 is idle, programs and verifies via SWD, and verifies the fresh firmware state. The second action checks the new capability on COMM. Motion requires typing `RUN X1` when prompted. D5 lights during the sequence and turns off after shutdown. Ctrl+C requests a stop. The Pi saves the full UART record in `~/agrigantry-runs/test17-*.txt`.

```bash
py=~/.local/share/agrigantry-gabriel/venv/bin/python
"$py" ~/agrigantry-waypoint.pyz install && "$py" ~/agrigantry-waypoint.pyz run waypoints --brief
```

**Local verification.** The clean CMake Debug build completed all 40 actions with zero compiler/linker warnings or errors, using 58,224 bytes of flash and 14,624 bytes of RAM. All 54 host tests passed. The ideal plant finished all four endpoints at the commanded counts with 4,800 pulses. In a second model a 12-microstep displacement near the return to +1,000 produced a 15-count peak error. The controller delivered nine endpoint trim pulses, held +1,003, and finished at +1 count against zero. Tests also exercised unsafe register settings before enable, a changed protection mode during motion, invalid supply replies, HAL timeout and thermal warning. [Subsequent physical measurements](#physical-x1-waypoint-result)

The Debug ELF is `build/Test17-Waypoint-Debug/AgriGantry_Rev1_Bringup.elf` (SHA-256 `9f423b8b68e292908e3d0d69f0ab35e52c7a0afff82283ebfb1a166b5a8f404d`). The runner in the same directory is `agrigantry-test17.pyz` (SHA-256 `d7e94f86fd6b60c35d658425a5d04b8253fddccf4d7f7b76867abfa5daa66121`). The bundle contents matched the executable and both Python sources. The previous ten-minute ELF and package in `build/Test17-Mark-Debug` matched their recorded hashes.

#### Physical X1 waypoint result

**PASS, November 25, 2026.** The Pi terminal reported `CLRESULT id=1 reason=DONE legs=4 pulses=4808 pending=0 chip=0 ref=1 ms=7387 drive=U4 encoder=X1 policy=MARK1 route=WP1`. The operator observed D5 on during the sequence. The farthest endpoint was +3,002 counts (270.18° from the powered job origin). The shaft then retraced its path to +1 count under torque. The sequence took 7.387 s.

| Leg | Target (counts) | Measured under torque | Signed error | Endpoint trim pulses |
| --- | ---: | ---: | ---: | ---: |
| From zero | +1,000 | +1,002 | +2 | 0 |
| Farthest point | +3,000 | +3,002 | +2 | 0 |
| Return through the first target | +1,000 | +1,001 | +1 | 0 |
| Back to job origin | 0 | +1 | +1 | 0 |

Each endpoint met the ±4-count, 100 ms criterion. The signed difference between the two approaches to +1,000 was −1 count (−0.09°). Peak tracking error during motion was 6 counts (0.54°). The reported 4,808 confirmed pulses are summed across both directions. The sample taken 100 ms after release was +8 counts, a shift of +7 from the held +1. The runner's post-release limit is eight counts of **change**. Z recorded zero raw rises and zero intervals. The shaft covered only three quarters of a revolution before reversing, so the starting phase can leave the index outside the whole excursion. This run contributed no new Z-spacing measurement.

| Driver evidence | U4 / X1 | U5 / X2 |
| --- | --- | --- |
| Live FAULT / DIAG2 frames, diagnostic reads | `C000/C000`, 147 | `C000/C000`, 147 |
| CTRL3 / CTRL4 / CTRL9 / CTRL12 / ATQ_CTRL10 frames | `C038/C049/C010/C020/C008` | `C038/C049/C010/C020/C008` |
| Initial checks / successful policy rereads | 5 / 18 | 5 / 17 |
| Last VM frame, min–max ADC code, valid samples | `C058`, 11–11, 19 | `C060`, 12–12, 19 |

The supply monitor codes stayed one ADC bin apart throughout the recorded samples. The active configuration readback was `C08F/C006/C019/C012` on U4. U5 returned `C00F` for its disabled bridge. Neither driver signaled a fault or thermal warning, and the final SPI reads returned HAL_OK. The maximum control-frame interval was 12 ms. The Pi recorded 36 heartbeats, a maximum gap of 239 ms, and zero UART RX or TX errors. Final STATUS showed ENA X/Y/Z all LOW. These readings validate this unloaded, two-direction shaft test. The loaded carriage and the slow 30-minute thermal run are separate measurements.

### Supervised bench stages

Use the existing X1-only bench, clear shaft travel, X2 socket empty, 24 V supply and the previously verified current limit. Use power-off for wiring or jumper changes. The external MOTION_OK gate must permit motion for the attended motor test. Firmware cannot sense the jumper. A missing gate can produce the same missing-feedback result as a disconnected encoder. The package uses the existing Pi virtual environment and expects exclusive access to COMM. Stop the process using that port before starting the terminal session.

1. Transfer the revised package from Windows. From this firmware directory, use `scp build/Test17-Index-Debug/agrigantry-test17.pyz pi@192.168.1.141:agrigantry-test17-index.pyz` with the Pi's current SSH address. The distinct remote filename preserves the previous package.
2. From the Pi SSH terminal, run `~/.local/share/agrigantry-gabriel/venv/bin/python ~/agrigantry-test17-index.pyz install`. This checks idle COMM, flashes via the Pi's USB ST-LINK, verifies, restarts the STM32 and checks `READY timer=1 enc=1 id=0` and three LOW enables. Installation ends there. A separate `status` invocation is read-only.
3. Use the same Python/package prefix with `run nudge`. Only typing `RUN X1` at the prompt arms this job. Expect about 1/8 turn outward and back, nominal goals −500 and 0 encoder counts. Look for `CLRESULT reason=DONE`, two settled `CLLEG` rows, both driver records and final idle enables of zero. Small corrections can change the issued pulse count.
4. Run each subsequent profile separately and review its result before increasing speed. `turn` is one full out/back pair at up to 200 pulses/s. `reverse` starts in the opposite direction at 500. `medium`, `fast` and `icl` do two pairs at 1,000, 2,000 and 3,000 pulses/s. `index` travels 10,000 STEP outward and back at 500 pulses/s to cross multiple index marks in each direction. `repeat` does ten one-turn out/back pairs at 1,000 pulses/s with a common zero. The latter checks cumulative return error. Qualify each speed on this motor and current setting.
5. Run `run stop-test` and `run link-test` separately, under supervision. After the encoder shows motion, the first sends a stop byte. The second deliberately withholds heartbeats while the Pi continues reading. Expect `STOPPED` and `LINK_LOST`, respectively, a partial first leg, disabled outputs and a latched controller. The STM32's heartbeat deadline is 1.2 s. The host prints the time to the result message, which includes shutdown SPI reads. Use **Ctrl+C** for an operator stop at any point during a normal run. Read the retained report with `report` and inspect idle outputs with `status`. After inspection, `clear` acknowledges the software latch while the outputs are disabled. The next run needs a fresh arm.
6. After the individual stages and stop behavior pass on hardware, a foreground attended schedule uses the same runner. For example, `run medium --jobs 4 --period 600` starts one job at minutes 0, 10, 20 and 30. A fault, reboot detected between jobs, missed interval, excessive idle drift or incomplete reply suspends the series. Each job releases torque and latches a new local origin. The Pi also checks returns against the first released position in the session. This example exercises intermittent duty. Continuous-duty heating needs its own attended run and external temperature readings. A fixed-high MOTION_OK jumper cannot independently cut motor permission if the MCU hangs.

For a **continuous attended thermal run** after the shorter stages pass, `run soak` holds U4 enabled for 18 outward/return pairs of 10,000 STEP at up to 200 pulses/s, roughly 30 minutes, using the same encoder zero throughout. Record the 24 V input current, supply behavior and measured U4/motor surface temperatures at the start, periodically and at the end using an accessible measurement point. Keep the bench stop available. Both thermal flags and the 0.30 A setting stay supervised throughout. Duty, current and external temperature readings define what that run qualifies.

### Control and evidence

- Every nominal 10 ms the STM32 compares a ramped reference with measured A/B position. Bounded proportional correction adjusts the pulse command while moving. Endpoint trim is capped at 80 pulses/s and 40 pulses per leg. A leg must remain within ±4 encoder counts (±0.36° nominal shaft angle) for 100 ms under torque. Tracking checks include absent or reversed motion over a 32-pulse observation, large/persistent following error, runaway position, completion timeout, index chatter or missing index over a full turn plus margin. Each leg and the complete job have finite travel. Timely updates, hold current and measured shaft accuracy need hardware confirmation.
- TIM20 generates finite groups of up to 30 PWM2 pulses using its repetition counter and one-pulse mode. STEP stays LOW until the compare, goes HIGH for 4 µs, and returns LOW at the update. DIR settles for at least 312 µs before an edge at the fastest setting. Each group occupies at most 9.5 ms. A stopped foreground cannot leave a free-running STEP clock. A frame longer than 15 ms stops the test. The DRV8461SPWPR specifies 970 ns minimum high/low time and 200 ns DIR setup/hold. These figures describe generated timing, pending electrical measurement at PE3.
- U4 uses the tested internal reference, nominal 0.30 A full-scale and 1/16 microstep setting. The shared enable stays LOW during configuration. Immediately before raising it, the program verifies U4 CTRL1 `0x8F`, U5 CTRL1 `0x0F`, both nFAULT pins and operator supervision. It rechecks U4 CTRL1/CTRL2/TRQ_DAC/CTRL13 and U5 CTRL1 during the job. U5 shares STEP, DIR, sleep and ENA with U4 but its individual bridge stays masked. Y and Z remain disabled. The legacy paired-X commands retain their original behavior.
- While awake, the program polls both nFAULT inputs and reads one SPI register per scheduled diagnostic slot. With 20 ms slots, each driver gets FAULT and DIAG2 about every 100 ms during a long leg, and critical control settings rotate through the fifth slot. On exit the external X enable drops first. The timer parks, and both drivers' FAULT, DIAG1, DIAG2 and DIAG3 frames are captured while awake before returning to sleep. TI's SPI-variant fault register distinguishes overcurrent, supply/charge-pump undervoltage, SPI protocol, stall indication and open load. DIAG2 distinguishes thermal warning and shutdown. An unclassified active nFAULT, a bad SPI header or HAL transfer error also ends the run. Surface temperature in °C requires an external measurement. Mechanical stall behavior requires the installed mechanism.
- `CLRESULT` includes the run ID, stop reason, completed legs, confirmed pulses in finished timer groups and the maximum additional pulses possible in an interrupted group (`pending`). `CLLEG` gives each signed encoder target, measurement, final and peak tracking error, confirmed pulses, trim pulses, adjusted frames, index events and elapsed time. `CLINDEX` shows the number of same-direction Z-to-Z intervals and their minimum and maximum spacing in encoder counts. Reversals start a new interval. `CLDRV` preserves live frames and shutdown frames with valid masks, HAL status and read counts. `CLCFG` gives the last critical readbacks. `CLEND` separates the last position under torque from the sample 100 ms after sleep, and reports nFAULT, timing and link statistics. The Pi records raw lines in `~/agrigantry-runs/test17-*.txt`. Its eight-count release/drift screen is a proposed bench criterion. The report stays in STM32 SRAM until a new run or reset.
- At 115200 8N1 the terminal uses `CL?`, `ARM CL <signed STEP travel> <max pulses/s> <cycles> <previous run ID>`, then `MOVE CL`. The accepted range is 64–10,000 STEP in either direction, 100–3,000 pulses/s and 1–20 out/back pairs. For example, `run custom --steps -800 --pps 200 --cycles 2` requests two quarter-turn out/back pairs starting in reverse. An arm expires after 30 seconds and is consumed by one start. The Pi sends `~` every 200 ms and watches STM32 progress. `!` stops. `CLLOG` reads retained results. No automatic motion follows reset. A new job after successful completion can be explicitly rearmed without a reset.

## Historical Test 16 build

Use these commands from the archived Test 16 source when reproducing that build.

```powershell
cmake --preset Debug -B build/Test16-Debug
cmake --build build/Test16-Debug
py -3 tools/encoder_bench.py --package build/Test16-Debug/AgriGantry_Rev1_Bringup.elf
```

The separate Debug build directory preserves the locally tested Test 15 ELF in `build/Debug/`. Build products are ignored by Git. The Python package includes the new ELF and the Pi terminal program.
For Test 15 the laptop built the ELF, and OpenOCD on the Pi programmed and verified it through USB ST-LINK/V2 and JP1 SWD. [Pi-hosted programming and dashboard procedure](../../Webapp-Pi/webapp/README.md#run-the-supervised-x-axis-test)

## Test 16 ten-revolution encoder check

**Bench setup.** Use the existing X1 motor and encoder with the shaft free for ten turns in the same direction, X2 socket empty, the external run interlock in its tested position, and the Pi's USB ST-LINK connected to JP1. Keep the previous bench voltage and current limit. Make wiring or jumper changes with power off. Reset leaves D5 off and the motor outputs disabled.

1. In local Windows PowerShell, send the prepared package to the Pi. Substitute the address used by your SSH session if it changed.

   ```powershell
   scp "$HOME\Documents\GitHub\Farm-Bot\Firmware\STM32G474\build\Test16-Debug\agrigantry-test16.pyz" pi@192.168.1.141:
   ```

2. In the foreground Pi SSH terminal, run the package with the existing dashboard Python environment.

   ```bash
   ~/.local/share/agrigantry-gabriel/venv/bin/python ~/agrigantry-test16.pyz --install
   ```

   The runner opens COMM at 115200 8N1 and requires a fresh idle status. If Test 15 answers, `--install` lets OpenOCD program, verify and reset the STM32 through SWD. The runner checks that the new image reports `TEN X v=1 state=READY`. An installed Test 16 image is reused. If this boot already ran Test 16, the runner retrieves its report without arming. If the port is busy, `fuser -v /dev/serial0` identifies its owner. Close that serial session or stop the identified dashboard before using the terminal test.

3. Type `RUN 10` only when ready. The runner samples the idle encoder, sends `ARM X10` followed by `MOVE X10`, and keeps the 200 ms heartbeat going. D5 lights during the pulse train. The terminal prints `REV 1` through `REV 10`. Allow about three minutes. Ctrl+C sends a single stop byte, ends supervision and attempts to retrieve the result. The firmware accepts one move of any profile per boot. It shuts down on completion, expired supervision (1.2 s), a fault input, a failed SPI check, driver thermal warning/shutdown, or failed A/B tracking. The Pi also stops sending heartbeats if a turn progress report takes 35 s.

4. Save the path printed under `Bench log`. The Pi writes the OpenOCD output when used, raw UART lines, timestamps relative to movement, and its assessment to `~/agrigantry-runs/test16-*.txt`. The MCU retains a response to `TENLOG` until reset. To retrieve an interrupted run, keep the MCU powered and run the same package again without `--install`.

**Measurements.** The pulse train contains 32,000 rising edges at the Test 15 current and timing, with one 400-step acceleration ramp and one 400-step deceleration ramp. X1/X2 use the internal reference and `TRQ_DAC=0x19` (nominal 0.30 A full-scale per phase). The STM32 checks both nFAULT inputs throughout the move and reads FAULT and DIAG2 on each driver every 100 steps. A completed run expects 322 sample pairs per driver including preparation. Each `DRV` line retains the configuration readback, sample count, most recent FAULT/DIAG2 frames and last transfer status.

| Output | Interpretation |
| --- | --- |
| `TURN` | Each of the ten 3,200-step windows reports signed A/B change, Z count, minimum and maximum signed A/B change over its 32 groups of 100 steps, and elapsed milliseconds since the first pulse window. Nominal values are −4,000 per turn and −125 per group. Wrong or absent direction at step 400, or a completed turn outside −4,000 ±200, stops the test. |
| `INDEX` | A rising-edge interrupt samples TIM5 at each Z event. The first 12 relative positions and the full event count are retained. A healthy ten-turn result expects ten Z edges and about −4,000 counts between successive edges. An edge near a turn boundary can shift between adjacent rows. The Pi flags spacing errors greater than four counts for review. This is a bench screening threshold. |
| `RESULT X10` | Issued pulses, signed total encoder delta, total Z and elapsed time include partial travel on abort. The completed-train A/B window is −40,000 ±200. The log also prints exact total error and any count change between the last 100-step sample and release. |
| `HOST`, `LINK`, `STATUS` | The Pi counts heartbeats sent and progress markers received. The STM32 reports accepted heartbeats, largest gap and UART errors during motion. A heartbeat in flight at completion can account for a one-count difference. Fresh idle status checks all three enable commands after shutdown. |
| `IDLE before/after` | The Pi takes six disabled-output encoder readings over approximately one second before and after the move. A changing count is flagged for review. Shaft settling and electrical interference can both move the reading. |

Raw observations can identify drift, missing or extra index edges and communication interruptions. Electrical waveforms and absolute driver temperature require separate instruments. The empty X2 socket provides communication and driver-state evidence only.

**Software verification, November 24, 2026.** A clean Debug build completed all 35 build steps with zero warnings or errors, 33,252 bytes of flash and 3,160 bytes of RAM. The ELF at `build/Test16-Debug/AgriGantry_Rev1_Bringup.elf` has SHA-256 `29A6ADA16FD7CFA1F11CDD4EBC5A73EACDCDBFDC6A580D1412788FCE6E683CE1`. The packaged ELF and runner matched the local files byte for byte. All 26 compiled native scenarios, 10 Pi-runner tests and 23 dashboard tests passed. The modeled ten-turn run took 166,160 ms. Fault injections covered slip, reverse or missing feedback, missing/extra index events, SPI and UART failure, thermal indication and operator stop.

## Test 16 hardware result

**November 24, 2026. Motion, index and communications checks passed. Overall runner verdict `TEST 16 REVIEW`.** The operator's Pi terminal showed `RESULT X10 run=DONE steps=32000 enc_delta=-39999 z_delta=10 ab_range=OK ms=166160`. Gabriel saw D5 on during motor movement. The Pi recorded the run in `/home/pi/agrigantry-runs/test16-20261124T230938930362Z.txt`. OpenOCD reported `Verified OK`, reset the target, and the new firmware answered `READY`.

The table uses the retained `TURN` and `INDEX` records. Each turn is 3,200 commanded STEP pulses. Cumulative error is the measured signed count minus the expected −4,000 counts per completed turn. Each turn contained one rising Z edge. Turn duration comes from successive STM32 turn timestamps.

| Turn | A/B change | Cumulative error (counts) | A/B per 100 STEP, min to max | A/B position at Z | Turn duration (s) |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | -3,999 | +1 | -129 to -119 | -162 | 18.254 |
| 2 | -4,000 | +1 | -129 to -121 | -4,162 | 16.256 |
| 3 | -4,000 | +1 | -130 to -120 | -8,162 | 16.256 |
| 4 | -4,000 | +1 | -129 to -121 | -12,162 | 16.256 |
| 5 | -4,000 | +1 | -129 to -121 | -16,162 | 16.256 |
| 6 | -4,000 | +1 | -129 to -121 | -20,162 | 16.256 |
| 7 | -4,000 | +1 | -129 to -121 | -24,162 | 16.256 |
| 8 | -4,000 | +1 | -130 to -121 | -28,162 | 16.256 |
| 9 | -4,000 | +1 | -129 to -121 | -32,162 | 16.256 |
| 10 | -4,000 | +1 | -130 to -120 | -36,162 | 17.858 |

The signed error reached +1 count on turn 1 and stayed there through turn 10. The final measurement matched the sum of the ten windows. One count corresponds to 0.09° of nominal shaft rotation and 0.0025% of this commanded travel. All nine consecutive index spacings were exactly −4,000 counts. Every sampled 100-step interval had the expected direction, with a range of −130 to −119 about the ideal −125. The eight cruise turns each took 16.256 s. The firmware reports Z positions and elapsed times at turn boundaries.

| Check | Hardware observation |
| --- | --- |
| Programming and target power | The Pi's ST-LINK reported 3.247 V before programming. OpenOCD selected 1,800 kHz for a 2,000 kHz SWD request and verified the image. This voltage sample preceded motion. |
| U4/X1 and U5/X2 SPI | Both returned `cfg=1 ctrl1=0x8F n=322 fault=0xC000 diag2=0xC000 reg=0x02 hal=0 raw=0xC000`. Both completed all expected FAULT/DIAG2 checks. No sampled fault, thermal warning or thermal shutdown was reported. X2 participated electrically with its motor socket empty. |
| Pi ↔ STM32 UART | All ten progress markers arrived. The Pi sent 690 heartbeats and the STM32 counted 689 during motion. The largest gap was 249 ms against the 1,200 ms cutoff. The STM32 reported zero RX and TX errors. One heartbeat can cross the end of the counting window. The log does not identify that byte individually. |
| Shutdown and idle | Before arming, the six encoder samples were all 0. After releasing torque, the six were −40,001, −40,001, −40,001, −40,000, −40,000 and −40,000. A subsequent status read was −40,001. Every reported post-run X/Y/Z enable command was 0. |

**Reason for review.** The runner flags any nonzero span between disabled-output samples. The post-run span was one count within about one second. Small shaft movement after release and electrical jitter near an encoder transition are both possible. This capture cannot distinguish their contributions. The motion data show no accumulating turn-to-turn error on this run. Driver temperature in °C, PSU current under load and encoder waveforms were outside the recorded measurements.

## Layout

| Path | Purpose |
| --- | --- |
| `Core/` | Application code and STM32CubeMX-generated peripheral code. |
| `Drivers/` | Versioned STM32 HAL and CMSIS dependencies required to build. |
| `cmake/` | CubeMX CMake integration and Arm toolchain configuration. |
| `AgriGantry_Rev1_Bringup.ioc` | STM32CubeMX pin/peripheral configuration. |
| `CMakePresets.json` | Debug and Release CMake build presets. |

## Test 15 configuration and shutdown

The CubeMX configuration and generated peripheral code come from the verified Test 14 baseline. The Fusion schematic and routed board (`Control_Board_Simulation.fsch` and `.fbrd`) show the following connections. The existing pin assignments cover the test.

| Connection | Both X drivers | U4/X1 | U5/X2 |
| --- | --- | --- | --- |
| Motion and power control | PE3 STEP, PE2 DIR, PE6 nSLEEP, PF9 enable through the external MOTION_OK AND gate | PE4 chip select, PF10 nFAULT | PE5 chip select, PC13 nFAULT |
| Reference and feedback | VREF connected to PGND on each IC | TIM5 on PA0/B and PA1/A, PA2 index | Motor connector empty in this test |

SPI3 uses PC10/11/12. The Pi uses USART1 on PC4/5 at 115200 8N1. Boot initializes GPIO, SPI3, TIM5, USART1 and the encoder. ENA and sleep start LOW, STEP starts LOW, chip selects start HIGH and D5 is off in idle. The MCU has no separate measurement of the external MOTION_OK level.

1. An explicit paired move keeps the shared enable LOW, holds nSLEEP LOW for at least 1 ms, wakes only X and waits at least 30 ms. Both nFAULT inputs and the settled FAULT and DIAG2 registers must pass.
2. With a separate chip select per driver, the firmware checks disabled CTRL1, writes and verifies `CTRL1=0x0F`, `CTRL13[0x10]=0x12` and `CTRL11[0x0E]=0x19`, and checks `CTRL2=0x06`. The internal 3.3 V reference and torque DAC produce about 0.30 A nominal full-scale **phase current**. The bench PSU displays combined input current at 24 V.
3. With PF9 still LOW, each chip must read back `CTRL1=0x8F`. The MCU then raises PF9. U9 also requires the external MOTION_OK signal. These enable conditions and the default-disabled open-load detection are documented in the TI DRV8461SPWPR data sheet, table 7-29 and the CTRL9, CTRL11 and CTRL13 register descriptions. The test uses the reset setting for open-load detection and stops on a reported open-load flag. [TI DRV8461 data sheet](https://www.ti.com/lit/ds/symlink/drv8461.pdf)
4. After 100 ms of alignment, the STM32 captures the starting encoder and index counts. It issues 3,200 rising STEP edges in 1/16-step mode. The first and last 400 pulses ramp around 2,400 cruise pulses. STEP is nominally HIGH for 2 ms and LOW for 10 to 1 to 10 ms, plus software and diagnostic overhead. D5 is solid during the pulse train. Both nFAULT pins and the stop input are checked during alignment and around each pulse. Independent FAULT and DIAG2 reads repeat every 100 pulses. A fault, malformed SPI response, HAL error, temperature warning/shutdown, stop or lost supervision ends the test.
5. The STM32 captures final counts, drops PF9, STEP, DIR and sleep, deselects the chips and turns D5 off before it reports the result. Y and Z stay disabled. The result includes the actual number of rising edges, signed X1 encoder delta, index delta and separate last driver readbacks. The enable readbacks describe the enabled stage of the test. They remain available for inspection after shutdown.

## Pi command and result

The Pi owns COMM during a run. Its idle status polls and scans pause while the move is in progress. Test 15 advertises itself through the read-only `PAIR?` command. The phone's **Arm X** reserves the test locally for 30 seconds. **Run one revolution** makes the Pi verify readiness, send `ARM X`, wait for its acknowledgement and send `MOVE X` once. The STM32 accepts one attempt per boot across the paired and original X1-only protocols.

During motion the Pi sends a `~` supervision byte approximately every 200–250 ms. The firmware checks expiry at 1,200 ms. **Stop X**, leaving the controls, or loss of operator presence requests a stop. A broken UART or a stopped Pi cuts off the supervision bytes. Reconnecting retrieves `RESULT` without replaying a move. Normal `PING`, `STATUS`, `SCAN` and the existing `ARM X1` / `MOVE X1` scope remain available.

The paired reply contains one `RESULT X` line, then `DRV X1` and `DRV X2`. Each driver row reports configuration checks, last CTRL1, diagnostic sample count, raw FAULT and DIAG2 frames and the last SPI register, HAL status and raw response. A verified revolution requires 3,200 issued pulses, an absolute X1 delta of 3,800–4,200 counts, exactly one Z index pulse and valid diagnostics from both chips. The sign identifies the encoder direction. U5's register readbacks cover its command path. Mechanical travel, temperature under sustained load and a second shaft remain separate measurements.

## November 24 build and programming results

The Debug preset completed a clean ARM build with 35 build steps, zero compiler/linker warnings or errors, 31,560 bytes of flash and 2,880 bytes of RAM. Output is `build/Debug/AgriGantry_Rev1_Bringup.elf`. ELF SHA-256 is `45C37253DBCB93A5152D5F4F50DFA46C4D486723FE2E0A0D0E7F234CDFB8372E`.

Twelve native tests compiled the actual motor and UART C files against modeled hardware I/O. They exercised one full trajectory, refused preconditions, X2 register and enable readback mismatches, X2 SPI timeout or malformed header, thermal and open-load reports, X2 nFAULT, operator stop and missing supervision. A failed X2 enable readback produced zero pulses even after U4 accepted EN_OUT. The Python dashboard suite passed 22 tests. The Pi parser also decoded ten result transcripts from the compiled C fixture.

**Test 15 programming passed.** Gabriel reported that the Pi-hosted OpenOCD write, verification and STM32 reset completed successfully over the existing USB ST-LINK/V2 and JP1 SWD wiring. He also reported the recurring adapter-speed message. The earlier recorded run on this probe requested 2,000 kHz and selected 1,800 kHz. OpenOCD reports its selection when setting the SWD clock, which can happen again during reset. Verification compares the programmed flash contents with the image. [Dashboard instructions](../../Webapp-Pi/webapp/README.md#run-the-supervised-x-axis-test)

## Test 15 hardware result

**PASS on November 24, 2026.** Gabriel commanded one X-axis revolution from the phone and observed X1 rotate. The phone screenshot and the Pi dashboard's retained result agree on `DONE`, 3,200 issued STEP pulses, an X1 encoder change of −3,998 counts and one index pulse. The magnitude was two counts below the nominal 4,000. The dashboard status endpoint on port 5001 also returned `phase=finished`, `verified=true` and an STM32-reported motion window of 19,856 ms.

| Driver | Bench connection | Configuration | Enabled CTRL1 readback | Diagnostic samples | Last raw FAULT / DIAG2 | Last SPI transaction |
| --- | --- | --- | --- | --- | --- | --- |
| U4 / X1 | Motor and encoder connected | Verified | `0x8F` | 34 | `0xC000` / `0xC000` | Register `0x02`, HAL `0`, raw `0xC000` |
| U5 / X2 | Motor socket empty | Verified | `0x8F` | 34 | `0xC000` / `0xC000` | Register `0x02`, HAL `0`, raw `0xC000` |

The raw frames contain status byte `0xC0` and register data `0x00`. Both drivers completed the checks without a reported fault or thermal warning. Post-run telemetry reply 235 showed X/Y/Z enable commands `0/0/0`, the live X1 counter at −4,013 and uptime 551,320 ms. The live counter includes motion outside the measured window. The −3,998 result is the difference between the count captured after alignment and the count just before disabling the drivers.

Gabriel observed D5 off after the run. The firmware commands PD12 HIGH immediately before the first pulse and LOW during shutdown. The recorded 19,856 ms brackets those commands. There was no optical observation during motion or recorded PD12 waveform. A later SWD read of GPIOD's output data register (`0x48000C14`, bit 12) gives the current output latch only. [Pulse train and D5 command](Core/Src/motor_test.c#L643)
