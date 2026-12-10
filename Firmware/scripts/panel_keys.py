"""Held-key control of the printed Mega panel from the operator's Windows laptop."""

import ctypes
from enum import Enum, auto
import sys
import time
from panel_jog import AlarmTrace, FIRMWARE_ID


# Match the earlier manual controller. Direction signs refer to STEP/DIR coordinates.
MOTION_KEYS = {
    "A": ("X", -1), "D": ("X", 1),
    "Left": ("Y", -1), "Right": ("Y", 1),
    "W": ("Z", 1), "S": ("Z", -1),
    "Up": ("Z", 1), "Down": ("Z", -1),
}
PUMP_KEYS = {"V", "H", "F"}
VIRTUAL_KEYS = {key: ord(key) for key in "ADWSOLRPVHFT"}
VIRTUAL_KEYS.update(Left=0x25, Up=0x26, Right=0x27, Down=0x28, Space=0x20, Esc=0x1B)
HEARTBEAT = 0.10
PICKUP_PHASES = {
    "CLEAR_TO_TOOL": "Moving Z to tool pickup clearance",
    "ALIGN_XY": "Aligning X and Y above the seeder",
    "APPROACH_Z": "Approaching the socket on Z",
    "SEAT_Z": "Seating the tool mount slowly",
    "EXTRACT_X": "Pulling the seeder clear on X",
    "SEED_HELD": "At Z 60% with vacuum on. Click Drop seed & return when ready.",
    "MOVE_TO_DROP_X": "Moving X to 40% with the seed",
    "MOVE_TO_DROP_Y": "Moving Y to 40% with the seed",
}
TRIAL_STAGES = {
    "Seeder": ("Approach seeder dock", "Seeder attached & clear", "Go to seed pickup",
               "Seed picked up", "Carry seed to drop", "Seed dropped",
               "Return seeder to dock", "Seeder docked"),
    "Water": ("Approach water dock", "Water tool attached & clear", "Go to watering spot",
              "Watering complete", "Return water tool to dock", "Water tool docked"),
}


class InputMode(Enum):
    PAUSED = auto()
    WAIT_FOR_RELEASE = auto()
    ACTIVE = auto()


def read_panel_keys(is_foreground, key_state, paused):
    """GetAsyncKeyState is desktop-wide. Only use a sample owned by this window."""
    if not is_foreground():
        return set(), False
    if paused:
        return set(), True
    if any(key_state(code) & 0x8000 for code in (0x11, 0x12, 0x5B, 0x5C)):
        return set(), False  # Ctrl, Alt or a Windows shortcut.
    down = {name for name, code in VIRTUAL_KEYS.items() if key_state(code) & 0x8000}
    return (down, True) if is_foreground() else (set(), False)


def key_directions(keys):
    # Aliases contribute one direction. Opposing directions cancel on that axis.
    directions = {MOTION_KEYS[key] for key in keys}
    result = []
    for axis in "XYZ":
        sign = int((axis, 1) in directions) - int((axis, -1) in directions)
        result.append({-1: "-", 0: "0", 1: "+"}[sign])
    return "".join(result)


class PumpKeys:
    """A separate key lease lets the pump stay on across motor starts and stops."""

    def __init__(self, session):
        self.session = session
        self.tool = None
        self.phase = "off"
        self.deadline = 0
        self.next_packet = 0
        self.last_fault = ""
        self.last_test_result = ""

    def command(self, phase, command, now):
        self.phase = phase
        self.deadline = now + 0.65
        self.next_packet = now + HEARTBEAT
        self.session.send("PUMP " + command)

    def off(self, now):
        if self.tool and self.phase != "stopping":
            self.command("stopping", "OFF", now)

    def update(self, down, pressed, now, allow_selection, interrupted):
        if self.tool and now >= self.deadline:
            raise RuntimeError("Pump reply timed out. Reopen controls after checking the panel.")
        selectors = down.intersection(("V", "H"))
        if (interrupted or len(selectors) > 1 or (selectors and "F" in down)
                or (self.session.stationary_vacuum_test and "H" in selectors)):
            self.off(now)
        elif (allow_selection and selectors.intersection(pressed) and self.phase in ("off", "armed")
              and (len(down) == 1 or (self.session.multi_axis and down <= selectors | MOTION_KEYS.keys()))):
            self.tool = "VACUUM" if "V" in selectors else "WATER"
            self.command("selecting", "ARM " + self.tool, now)
        elif self.phase in ("starting", "on"):
            if self.tool == "VACUUM" and self.session.vacuum_travel:
                if "F" in pressed or "H" in pressed:
                    self.off(now)
            elif "F" not in down:
                self.off(now)
        elif self.phase == "armed" and "F" in pressed and not selectors:
            self.command("starting", "ON " + self.tool, now)

        if self.tool and now >= self.next_packet:
            if self.phase == "stopping":
                self.session.port.write(b"PUMP OFF\n")
            elif self.phase in ("armed", "on"):
                self.session.port.write(b"PUMP KEEP\n")
            self.next_packet = now + HEARTBEAT

    def receive(self, parts, now):
        event = parts[1]
        if event in ("OFF", "DISARMED", "IDLE", "REJECTED"):
            self.tool = None
            self.phase = "off"
        elif event == "ACK" and self.phase in ("on", "armed"):
            self.deadline = now + 0.65
        elif len(parts) == 8 and parts[2] == self.tool:
            if event == "ARMED" and self.phase == "selecting":
                self.phase = "armed"
                self.deadline = now + 0.65
            elif event == "ON" and self.phase == "starting":
                self.phase = "on"
                self.deadline = now + 0.65


class AlarmStatusWatch:
    """Use the installed v4 STATUS command while the vacuum gate is already off."""

    labels = ("X-left", "X-right", "Y", "Z")

    def __init__(self, trace):
        self.trace = trace
        self.running = False
        self.pending = self.reading = False
        self.native = False
        self.display = ""

    def start(self, now):
        if self.native or self.running:
            return
        self.started = self.next_poll = now
        self.running = True
        self.samples = []
        self.display = "Vacuum off. Watching four ALM inputs for 12 s using the installed firmware."
        print(self.display)

    def finish(self, reason):
        self.running = self.pending = self.reading = False
        n = len(self.samples)
        if n:
            counts = [sum(bool(mask & (1 << bit)) for _, mask in self.samples) for bit in range(4)]
            rises = [sum(not (a & (1 << bit)) and bool(b & (1 << bit))
                         for (_, a), (_, b) in zip(self.samples, self.samples[1:])) for bit in range(4)]
            times = [0.0] + [t for t, _ in self.samples]
            gap_ms = max(b - a for a, b in zip(times, times[1:])) * 1000
            rows = "\n".join(f"{name}  {num}/{n} samples HIGH, {rise} observed LOW-to-HIGH"
                             for name, num, rise in zip(AlarmTrace.names[:4], counts, rises))
            self.display = (f"ALM WATCH RESULT  |  {reason}\n{rows}\n"
                            f"First at +{1000 * times[1]:.0f} ms, last at +{times[-1]:.2f} s, "
                            f"largest gap {gap_ms:.0f} ms. Short pulses can fall between reads.")
        else:
            self.display = f"ALM WATCH RESULT  |  {reason}. No full four-pin status reply received."
        print(self.display)
        self.trace.record("ALM_WATCH_RESULT", self.display)

    def poll(self, port, now, idle, operator_status=False):
        if not self.running:
            return
        if self.pending:
            if now - self.sent >= 1:
                self.finish("Status reply timed out")
            return
        if now - self.started >= 12 or not idle:
            self.finish("Complete" if idle else "Activity resumed before the observation finished")
        elif not operator_status and now >= self.next_poll:
            self.pending = True
            self.sent = now
            self.next_poll = now + 0.1
            port.write(b"STATUS\n")

    def consume(self, line, now):
        if line.startswith("VACUUM ALM trace sample_us="):
            self.native = True
        if not self.pending:
            return False
        if line == "ALM_STATUS HIGH=fault LOW=normal":
            self.reading = True
            self.levels = {}
        if not self.reading:
            return False
        # A STATUS reply is emitted in one foreground call and ends at POSE,STATUS.
        # Actual asynchronous safety/stop events outside that reply still reach KeySession.
        if line.startswith("POSE,STATUS,"):
            self.pending = self.reading = False
            if len(self.levels) != 4:
                self.finish("Incomplete four-pin status reply")
                return True
            mask = sum(1 << i for i, name in enumerate(self.labels) if self.levels[name])
            t = now - self.started
            if not self.samples or mask != self.samples[-1][1]:
                msg = f"ALM WATCH  +{t:.3f} s  HIGH {AlarmTrace.high_pins(mask)}"
                print(msg)
            self.samples.append((t, mask))
            self.trace.record("ALM_WATCH_SAMPLE", f"after_off_ms={t*1000:.0f} mask={mask}")
        else:
            name, _, value = line.partition(": ")
            if name in self.labels and value.startswith(("OK |", "ALARM |")):
                self.levels[name] = value.startswith("ALARM |")
        return True


class KeySession:
    def __init__(self, port, trace, watch_alarms=False):
        self.port = port
        self.trace = trace
        self.previous = set()
        self.input_mode = InputMode.PAUSED
        self.wait_for_neutral = True
        self.active_key = None
        self.multi_axis = False  # Advertised by the panel in its STATUS reply.
        self.key_vector = None   # "000" while waiting for all axes to finish braking.
        self.deferred_axes = ""
        self.enabled_axes = 0
        self.brake_deadline = None
        self.releasing = False
        self.latched = False
        self.waiting_status = True
        self.ending_recording = False
        self.pose = None
        self.pose_received_at = None
        self.next_heartbeat = 0
        self.deadline = None
        self.pump = PumpKeys(self) if trace.firmware_id == FIRMWARE_ID else None
        # Older v4 images never advertise this option. Only a Mega reply confirms its state.
        self.vacuum_test = None
        self.vacuum_travel = False
        self.auto_vacuum_filter = False
        self.supports_home_all = False
        self.supports_seeder = False
        self.seeder_dock = None
        self.supports_plant = False
        self.z_depth_percent = False
        self.waiting_for_delivery = False
        self.plant_vacuum = False
        self.seed_pickup = None
        self.seed_save_deadline = None
        self.pickup_phase = ""
        self.test_reply_deadline = None
        self.alarm_watch = AlarmStatusWatch(trace) if watch_alarms and self.pump else None
        self.ranges = {}
        self.target_axis = None
        self.pending_zero = None
        self.notice = ""

    @property
    def moving(self):
        return self.key_vector is not None or bool(self.active_key or self.target_axis)

    @property
    def stationary_vacuum_test(self):
        return self.vacuum_test and not self.vacuum_travel

    @property
    def vacuum_mode_command(self):
        return "VACUUM_FILTER" if self.vacuum_travel else "VACUUM_TEST"

    def idle_controls(self):
        return (self.input_mode is InputMode.ACTIVE and self.pump is not None
                and not self.moving and not self.releasing and not self.pending_zero
                and not self.waiting_status and not self.wait_for_neutral
                and self.test_reply_deadline is None and self.seed_save_deadline is None)

    def positioning_ready(self):
        return self.idle_controls() and not self.latched and not self.stationary_vacuum_test

    def mark_stage(self, stage, now):
        if self.input_mode is InputMode.ACTIVE and self.trace.recording and not self.ending_recording:
            age_ms = "" if self.pose_received_at is None else round((now - self.pose_received_at) * 1000)
            self.trace.mark_stage(stage, self.pose, age_ms)

    def receive_pose(self, x, y, z, now):
        self.pose = int(x), int(y), int(z)
        self.pose_received_at = now

    def home_all_ready(self):
        return (self.supports_home_all and self.positioning_ready()
                and self.ranges_ready())

    def ranges_ready(self):
        return all(self.ranges.get(axis, ("EMPTY",))[0] == "READY" for axis in "XYZ")

    def can_save_dock(self):
        return self.supports_seeder and self.positioning_ready() and self.ranges_ready() and not self.pump.tool

    def at_pickup_height(self):
        if self.pose is None or self.ranges.get("Z", ("EMPTY",))[0] != "READY":
            return False
        _, zero, full = self.ranges["Z"]
        # At half a pulse the Mega rounds toward the 100% end, also for reversed Z.
        return self.pose[2] == (zero + full + int(full > zero)) // 2

    def save_seeder_dock(self, now):
        if self.can_save_dock():
            self.notice = ""
            self.send("SEEDER SET")
            self.status(now)

    def can_save_seed(self):
        return self.supports_plant and self.can_save_dock() and self.seeder_dock is not None

    def save_seed(self, now):
        if self.can_save_seed():
            self.seed_save_deadline = now + 1
            self.send("SEED SET")

    def pickup_ready(self):
        return (self.can_save_dock() and self.seeder_dock is not None and self.pose is not None
                and self.pose != self.seeder_dock and (self.supports_plant or self.at_pickup_height()))

    def start_seeder(self, now):
        if self.pickup_ready():
            self.pickup_phase = "Starting seeder pickup"
            self.request_position("SEEDER START", "SEEDER", False, now)

    def drop_is_below_clearance(self):
        stage, top, bottom = self.ranges.get("Z", ("EMPTY", 0, 0))
        return stage == "READY" and top > bottom

    def planting_ready(self):
        return (self.can_save_seed() and self.seed_pickup is not None and self.pose is not None and self.pose != self.seeder_dock
                and self.drop_is_below_clearance())

    def start_plant(self, command, now):
        if self.planting_ready() and command in ("PLANT PICK", "PLANT PARKED", "PLANT ATTACHED"):
            self.plant_vacuum = self.waiting_for_delivery = False
            self.pickup_phase = "Starting seed pickup"
            self.request_position(command, "PLANT", False, now)

    def can_deliver(self):
        return (self.input_mode is InputMode.ACTIVE and self.target_axis == "PLANT"
                and self.waiting_for_delivery and self.plant_vacuum and not self.latched and not self.releasing)

    def deliver(self):
        if self.can_deliver():
            self.waiting_for_delivery = False
            self.send("PLANT DELIVER")

    def clear_stop(self, now):
        if self.moving or self.releasing or self.waiting_status:
            return
        self.wait_for_neutral = True
        self.send("CLEAR")
        self.status(now)

    def home_all(self, now):
        if self.home_all_ready():
            self.request_position("HOME ALL", "XYZ", False, now)

    def can_toggle_vacuum_test(self):
        return (self.input_mode is InputMode.ACTIVE and not self.auto_vacuum_filter
                and self.vacuum_test is not None and self.test_reply_deadline is None
                and (self.vacuum_test or (self.idle_controls() and self.pump.tool is None
                                          and not (self.vacuum_travel and self.latched))))

    def toggle_vacuum_test(self, now):
        if self.can_toggle_vacuum_test():
            self.test_reply_deadline = now + 1
            self.send(self.vacuum_mode_command + (" OFF" if self.vacuum_test else " ON"))

    def position(self, axis, percent, teach, now):
        if not self.positioning_ready() or axis not in ("X", "Y", "Z") or not 0 <= percent <= 100:
            return
        stage = self.ranges.get(axis, ("EMPTY", 0, 0))[0]
        if teach:
            if self.pump.tool or percent not in (0, 100) or (percent == 100 and stage != "ZERO"):
                return
        elif stage != "READY":
            return
        command = f"{'TEACH' if teach else 'GOTO'} {axis} {percent}"
        self.request_position(command, axis, teach and percent == 0, now)

    def request_position(self, command, axis, zero_only, now):
        self.notice = ""
        if zero_only:
            self.pending_zero = axis
        else:
            self.target_axis = axis
        self.next_heartbeat = now + HEARTBEAT
        self.deadline = now + 0.65
        self.send(command)

    def send(self, command):
        self.port.write((command + "\n").encode("ascii"))
        if command != "HB":
            self.trace.record("COMMAND", command)

    def status(self, now):
        self.waiting_status = True
        self.deadline = now + 3
        self.send("STATUS")

    def release(self, now):
        if not self.moving:
            return
        if self.key_vector is not None:
            if not self.latched:
                self.send_keys("000", now)
            return
        if not self.releasing:
            self.releasing = True
            # Allow the running axis to finish its controlled brake.
            self.deadline = now + 2.0
            self.next_heartbeat = now + HEARTBEAT
            self.send("RELEASE")
        elif not self.latched and now >= self.next_heartbeat:
            # A lost first release must never be followed by a continue-moving HB.
            self.port.write(b"RELEASE\n")
            self.next_heartbeat = now + HEARTBEAT

    def send_keys(self, vector, now):
        if vector == self.key_vector:
            if now >= self.next_heartbeat:
                # Always repeat the full intent, including each released axis.
                self.port.write(f"KEYS {vector}\n".encode("ascii"))
                self.next_heartbeat = now + HEARTBEAT
            return
        if self.key_vector is None:
            self.deadline = now + 0.65
        self.key_vector = vector
        self.deferred_axes = ""
        self.brake_deadline = now + 2 if vector == "000" else None
        self.next_heartbeat = now + HEARTBEAT
        self.send(f"KEYS {vector}")

    def emergency(self, now):
        self.latched = True
        self.wait_for_neutral = True
        self.releasing = True
        self.deadline = now + 1
        self.send("!")

    def interrupt(self, now):
        self.wait_for_neutral = True
        if self.pump:
            self.pump.off(now)
        self.release(now)

    def pause_controls(self, now):
        if self.input_mode is not InputMode.PAUSED:
            self.input_mode = InputMode.PAUSED
            self.interrupt(now)

    def resume_controls(self):
        if self.input_mode is InputMode.PAUSED:
            self.input_mode = InputMode.WAIT_FOR_RELEASE

    def update(self, down, focused, now):
        if ((self.deadline is not None and now >= self.deadline)
                or (self.brake_deadline is not None and now >= self.brake_deadline)):
            raise RuntimeError("Mega reply timed out. Keyboard control stopped.")
        if self.test_reply_deadline is not None and now >= self.test_reply_deadline:
            raise RuntimeError("The Mega did not confirm the vacuum test setting.")
        if self.seed_save_deadline is not None and now >= self.seed_save_deadline:
            self.seed_save_deadline = None
            self.notice = "Seed pickup save unconfirmed. Check the connection and click Save to retry."
        if not focused:
            self.pause_controls(now)
        if self.input_mode is not InputMode.ACTIVE:
            # Keep retrying the brake and pump-off until acknowledged. An old
            # command may still be in flight when the operator switches apps.
            if self.pump:
                self.pump.update(set(), set(), now, False, True)
            self.release(now)
            if (self.input_mode is InputMode.WAIT_FOR_RELEASE and not down and not self.moving
                    and not self.releasing and not (self.pump and self.pump.tool)):
                self.previous = set()
                self.wait_for_neutral = False
                self.input_mode = InputMode.ACTIVE
            return

        previous_motion = self.previous.intersection(MOTION_KEYS)
        pressed = down - self.previous
        self.previous = down
        motion = down.intersection(MOTION_KEYS)
        if pressed.intersection(("Esc", "O")):
            self.emergency(now)
            return
        if self.target_axis == "PLANT":
            if self.releasing or down.intersection(MOTION_KEYS.keys() | PUMP_KEYS | {"Space", "T"}):
                self.release(now)
            elif now >= self.next_heartbeat:
                self.send("HB")
                if self.plant_vacuum:
                    self.port.write(b"PUMP KEEP\n")
                self.next_heartbeat = now + HEARTBEAT
            return
        if "T" in pressed and (self.vacuum_test or down == {"T"}):
            self.toggle_vacuum_test(now)
        interrupted = (not self.multi_axis and len(motion) > 1) or "Space" in down
        if self.pump:
            drive_stop = self.latched and not self.stationary_vacuum_test
            selecting_during_jog = self.key_vector is not None and not self.wait_for_neutral and not self.releasing
            self.pump.update(down, pressed, now, (self.idle_controls() or selecting_during_jog) and not drive_stop,
                             interrupted or drive_stop)
        if interrupted:
            self.interrupt(now)
            return
        if self.moving and self.releasing:
            self.release(now)
            return
        if self.target_axis:
            if motion:
                self.release(now)
            elif now >= self.next_heartbeat:
                self.send("HB")
                self.next_heartbeat = now + HEARTBEAT
            return
        if self.active_key:
            if self.active_key not in motion:
                self.release(now)
            elif not self.releasing and now >= self.next_heartbeat:
                self.send("HB")
                self.next_heartbeat = now + HEARTBEAT
            return
        if self.key_vector is not None:
            if self.latched or self.wait_for_neutral:
                self.release(now)
            else:
                self.send_keys(key_directions(motion), now)
            return
        if self.waiting_status or self.releasing or self.pending_zero:
            return
        if self.wait_for_neutral:
            # The operator may still be holding vacuum as the next axis becomes idle.
            self.wait_for_neutral = bool(down - PUMP_KEYS)
            return
        if not motion and "L" in pressed:
            self.clear_stop(now)
        elif not motion and "R" in pressed and not (self.pump and self.pump.tool):
            if self.trace.recording:
                self.ending_recording = True
            else:
                self.trace.start()
            self.status(now)
        elif not motion and "P" in pressed:
            self.status(now)
        elif (self.multi_axis and motion and not self.latched and not self.stationary_vacuum_test
              and self.test_reply_deadline is None and down <= MOTION_KEYS.keys() | PUMP_KEYS):
            vector = key_directions(motion)
            # A release can resolve a pair of opposing keys while initially idle.
            if vector != "000" and (motion.intersection(pressed) or
                                    (previous_motion - motion and key_directions(previous_motion) == "000")):
                self.send_keys(vector, now)
        elif (not self.latched and not self.stationary_vacuum_test and self.test_reply_deadline is None
              and not self.multi_axis and len(down - {"F"}) == 1 and motion.intersection(pressed)):
            self.active_key, = motion
            axis, direction = MOTION_KEYS[self.active_key]
            self.next_heartbeat = now + HEARTBEAT
            self.deadline = now + 0.6
            self.send(f"HOLD {axis} {direction}")

    def receive(self, line, now):
        if line == "PANEL_BOOT":
            raise RuntimeError("Mega reset. Reopen keyboard control to start from the new pulse origin.")
        if line == "CAP KEYS_XYZ":
            self.multi_axis = True
            return
        if line == "CAP VACUUM_TRAVEL":
            self.vacuum_travel = True
            return
        if line == "CAP AUTO_VACUUM_FILTER":
            self.auto_vacuum_filter = True
            return
        if line == "CAP SEED_WORKFLOW":
            self.supports_plant = True
            return
        if line == "CAP Z_DEPTH_PERCENT":
            self.z_depth_percent = True
            return
        if line == "CAP HOME_ALL":
            self.supports_home_all = True
            return
        if line == "CAP SEEDER_PICKUP":
            self.supports_seeder = True
            return
        if self.alarm_watch and self.alarm_watch.consume(line, now):
            if "latched=YES" in line or "estop=YES" in line:
                self.latched = True
            return
        if line.startswith(("ALARM_LATCHED", "EMERGENCY_STOP", "CLEAR_REJECTED")):
            self.latched = True
            self.wait_for_neutral = True
            self.release(now)
            if self.pump and (not self.stationary_vacuum_test or line.startswith("EMERGENCY_STOP")):
                self.pump.off(now)
            if line.startswith("CLEAR_REJECTED"):
                self.notice = "Stop is still latched. A drive ALM input is HIGH."
        elif line.startswith("EMERGENCY_CLEARED"):
            self.latched = False
            self.notice = "Stop cleared. Motion is idle."
        elif ("latched=YES" in line or "estop=YES" in line
              or (": ALARM |" in line and not self.vacuum_travel)):
            self.latched = True
        elif line.startswith("DELIVERY_REJECT "):
            self.notice = "Delivery declined. Check the current seed pickup stage."
            return
        elif line.startswith("ERR "):
            self.trace.response(line)
            raise RuntimeError(f"Mega rejected the keyboard command: {line}")

        parts = line.split(",")
        if parts[:2] == ["SEEDER_DOCK", "EMPTY"]:
            self.seeder_dock = None
        elif parts[:2] == ["SEEDER_DOCK", "READY"] and len(parts) == 5:
            self.seeder_dock = tuple(map(int, parts[2:]))
        elif parts[:2] == ["SEED_POINT", "EMPTY"]:
            self.seed_pickup = None
        elif parts[:2] in (["SEED_POINT", "REJECTED"], ["SEED_POINT", "OUTSIDE_TRAVEL"]):
            self.seed_save_deadline = None
            self.notice = ("Seed pickup lies outside the taught travel." if parts[1] == "OUTSIDE_TRAVEL" else
                           "Save the dock first. Stop at the seed, switch the vacuum off and check drive alarms.")
        elif parts[0] == "SEED_POINT" and len(parts) == 5 and parts[1] in ("SAVED", "READY"):
            self.seed_pickup = tuple(map(int, parts[2:]))
            if parts[1] == "SAVED":
                self.seed_save_deadline = None
                self.receive_pose(*self.seed_pickup, now)
                try:
                    path = self.trace.save_seed_pickup(self.seed_pickup, self.ranges, self.seeder_dock)
                    self.notice = f"Seed pickup saved to {path.name}."
                except OSError as error:
                    self.notice = f"Mega captured the point. Laptop copy failed: {error}. Click Save to retry."
        elif line.startswith("KEYS_REJECT "):
            self.key_vector = self.brake_deadline = self.deadline = None
            self.enabled_axes = 0
            self.latched = self.wait_for_neutral = True
            self.notice = "Motion rejected. Check drive ALM, release the keys, then press L."
            if self.pump:
                self.pump.off(now)
        elif ((len(parts) == 6 and parts[0] == "KEYS")
              or (len(parts) == 7 and parts[0] == "KEYS_WAIT")):
            requested = parts[1]
            applied, mask, x, y, z = parts[-5:]
            self.receive_pose(x, y, z, now)
            self.enabled_axes = int(mask)
            message = f"keys={applied} enabled_mask={mask}"
            if requested != applied:
                message += f" requested={requested} waiting_for_alm_low"
            self.trace.record("LIVE", message, ("XYZ", "", x, y, z))
            # A reply to an earlier chord must not keep the current command alive.
            if self.key_vector == requested and not self.latched:
                self.deferred_axes = "".join(axis for axis, want, got in zip("XYZ", requested, applied) if want != got)
                self.deadline = now + 0.65
                if requested == "000" and not self.enabled_axes:
                    self.key_vector = self.brake_deadline = self.deadline = None
                    self.trace.record("DONE", fields=("XYZ", "", x, y, z))
            return
        elif self.pump and len(parts) == 3 and parts[0] == self.vacuum_mode_command and parts[1] in ("ON", "OFF"):
            enabled = parts[1] == "ON"
            if enabled != self.vacuum_test and not self.auto_vacuum_filter:
                self.wait_for_neutral = True
            self.vacuum_test = enabled
            if parts[2] != "STATUS":
                self.test_reply_deadline = None
                self.notice = ("Vacuum mode declined. Stop the tools and axes and check for a latched stop."
                               if parts[2] == "REJECTED" else "")
        elif self.pump and line.startswith(("VACUUM TEST gate_ms=", "VACUUM FILTER gate_ms=")):
            self.pump.last_test_result = line
        elif self.pump and line.startswith("PUMP FAULT"):
            self.pump.last_fault = line
        elif self.pump and parts[0] == "TOOL" and len(parts) >= 2:
            if self.target_axis == "PLANT":
                if parts[1:3] == ["ON", "VACUUM"]:
                    self.plant_vacuum = True
                elif parts[1] in ("OFF", "IDLE", "DISARMED", "REJECTED"):
                    self.plant_vacuum = False
            if len(parts) == 8:
                self.receive_pose(*parts[4:7], now)
            self.pump.receive(parts, now)
            if (self.alarm_watch and len(parts) == 8 and parts[1:3] == ["OFF", "VACUUM"]
                    and parts[7] == "FAULT"):
                self.alarm_watch.start(now)
            if parts[1] == "ACK":
                return
            if parts[1] == "REJECTED":
                self.notice = ("Select vacuum for the stationary test." if self.stationary_vacuum_test
                               else "Pump command declined. Check drive alarms and select the pump again.")
        elif parts[0] == "RANGE" and len(parts) == 5:
            _, axis, stage, zero, full = parts
            self.ranges[axis] = (stage, int(zero), int(full))
            if self.pending_zero == axis:
                self.pending_zero = None
                self.deadline = None
        elif line.startswith("POSITION_REJECT "):
            self.waiting_for_delivery = False
            self.pending_zero = self.target_axis = None
            self.deadline = None
            self.notice = line.removeprefix("POSITION_REJECT ")
            self.wait_for_neutral = True
        if len(parts) == 7 and parts[0] == "POSE":
            _, event, axis, requested, x, y, z = parts
            self.receive_pose(x, y, z, now)
            if event == "PHASE" and self.target_axis == "PLANT":
                self.waiting_for_delivery = axis == "SEED_HELD"
                self.pickup_phase = PICKUP_PHASES.get(axis, axis.replace("_", " ").capitalize())
            if axis == "PLANT" and event in ("DONE", "ABORT", "CANCELLED"):
                self.plant_vacuum = self.waiting_for_delivery = False
                self.notice = ("Planting motion complete. Check the seed and parked tool." if event == "DONE"
                               else "Planting cycle stopped. Check the seed and tool before a new start.")
            if event == "PHASE" and self.target_axis == "SEEDER":
                self.pickup_phase = PICKUP_PHASES.get(axis, axis)
            if event == "DONE" and axis == "SEEDER":
                self.notice = "Pickup motion complete. Check that the seeder is attached and clear."
                if self.supports_plant and self.seed_pickup is None:
                    self.notice += "\nAt the seed, test suction, switch it off, then click Save seed pickup."
            if event == "CANCELLED" and axis == "SEEDER":
                self.notice = "Seeder pickup cancelled."
            if event == "LIVE":
                if self.moving and not self.releasing:
                    self.deadline = now + 0.6
                self.trace.record(event, fields=(axis, requested, x, y, z))
                return
            if event in ("DONE", "CANCELLED", "ABORT", "STOP"):
                self.active_key = self.target_axis = None
                self.key_vector = self.brake_deadline = None
                self.enabled_axes = 0
                self.releasing = False
                self.wait_for_neutral = True
                self.latched |= event in ("ABORT", "STOP")
                if not self.waiting_status:
                    self.deadline = None
            elif event == "STATUS":
                self.waiting_status = False
                if not self.moving and not self.releasing:
                    self.deadline = None
        event = self.trace.response(line)
        if event == "STATUS" and self.ending_recording:
            self.trace.finish("TRIAL_END")
            self.ending_recording = False


def run_keyboard(port, trace, watch_alarms=False):
    if sys.platform != "win32":
        raise RuntimeError("Run --keys in Windows PowerShell on the laptop. Use --pi for the Mega's USB port.")
    import tkinter as tk
    from tkinter import ttk
    from ctypes import wintypes

    window = tk.Tk()
    window.title("AgriGantry manual control")
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.argtypes = ()
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
    user32.GetAsyncKeyState.restype = ctypes.c_short

    def is_foreground():
        active = user32.GetForegroundWindow()
        # Tk's client HWND is inside the native toplevel frame (GA_ROOT = 2).
        return bool(active and window.winfo_ismapped() and active == user32.GetAncestor(window.winfo_id(), 2)
                    and window.focus_displayof() is not None)

    session = KeySession(port, trace, watch_alarms)
    failure = None

    def pause_window():
        nonlocal failure
        try:
            session.pause_controls(time.monotonic())
        except Exception as error:
            failure = error
            window.destroy()

    def toggle_controls():
        if session.input_mode is InputMode.PAUSED:
            if is_foreground():
                session.resume_controls()
        else:
            pause_window()

    def minimize_session():
        pause_window()
        if failure is None:
            window.iconify()

    window.protocol("WM_DELETE_WINDOW", minimize_session)

    frame = ttk.Frame(window, padding=20)
    frame.grid()
    header = ttk.Frame(frame)
    header.grid(sticky="ew")
    header.columnconfigure(0, weight=1)
    ttk.Label(header, text="Hold to move, release to stop", font=("TkDefaultFont", 14, "bold")).grid(
        row=0, column=0, sticky="w")
    pause_button = ttk.Button(header, text="Resume controls", takefocus=False, command=toggle_controls)
    pause_button.grid(row=0, column=1, padx=(12, 0), sticky="e")
    ttk.Button(header, text="End session", takefocus=False, command=window.destroy).grid(
        row=0, column=2, padx=(6, 0))
    ttk.Label(frame, text="X   A / D       Y   ← / →       Z   W / S  (or ↑ / ↓)").grid(sticky="w", pady=8)
    ttk.Label(frame, text="Space   Brake       Esc or O   Emergency stop       L   Clear").grid(sticky="w")
    ttk.Label(frame, text="R   Start / end recording       P   Read status").grid(sticky="w")
    chord_hint = ttk.Label(frame)
    chord_hint.grid(sticky="w")
    axis_controls = {}
    stage_buttons = []
    sequence_bar = ttk.Frame(frame)
    sequence_bar.grid(sticky="ew", pady=(6, 0))
    stop = tk.Button(sequence_bar, text="Stop", takefocus=False, bg="#a32626", fg="white",
                     command=lambda: session.emergency(time.monotonic()))
    stop.grid(row=0, column=1, padx=8, ipadx=12)
    def stop_on_press(_event):
        session.emergency(time.monotonic())
        return "break"
    stop.bind("<ButtonPress-1>", stop_on_press)
    clear = ttk.Button(sequence_bar, text="Clear stop", takefocus=False,
                       command=lambda: session.clear_stop(time.monotonic()))
    clear.grid(row=0, column=4, padx=(6, 0))
    clear.state(["disabled"])
    if session.pump:
        pickup_button = ttk.Button(sequence_bar, text="Start seeder pickup", takefocus=False,
                                   command=lambda: session.start_seeder(time.monotonic()))
        pickup_button.state(["disabled"])
        pickup_button.grid(row=0, column=0, sticky="w")
        pick_seed = ttk.Button(sequence_bar, text="Pick up seed", takefocus=False,
                               command=lambda: session.start_plant("PLANT PICK", time.monotonic()))
        pick_seed.grid(row=0, column=2, sticky="w")
        deliver = ttk.Button(sequence_bar, text="Drop seed & return", takefocus=False,
                             command=session.deliver)
        deliver.grid(row=0, column=3, padx=(5, 0))
        full_run = ttk.Frame(sequence_bar)
        full_run.grid(row=1, column=0, columnspan=5, sticky="w", pady=(5, 0))
        ttk.Label(full_run, text="Full run").pack(side="left", padx=(0, 5))
        full_parked = ttk.Button(full_run, text="From parked seeder", takefocus=False,
                                 command=lambda: session.start_plant("PLANT PARKED", time.monotonic()))
        full_attached = ttk.Button(full_run, text="With seeder attached", takefocus=False,
                                   command=lambda: session.start_plant("PLANT ATTACHED", time.monotonic()))
        full_parked.pack(side="left")
        full_attached.pack(side="left", padx=5)
        for button in (pick_seed, deliver, full_parked, full_attached):
            button.state(["disabled"])
        pickup_hint = ttk.Label(frame, wraplength=650, justify="left")
        pickup_hint.grid(sticky="w")
        pump_hint = ttk.Label(frame)
        pump_hint.grid(sticky="w", pady=6)
        test_button = ttk.Button(frame, takefocus=False,
                                 command=lambda: session.toggle_vacuum_test(time.monotonic()))
        test_button.state(["disabled"])
        test_button.grid(sticky="w")
        tabs = ttk.Notebook(frame, takefocus=False)
        tabs.grid(sticky="ew", pady=6)
        positions = ttk.Frame(tabs, padding=8)
        tabs.add(positions, text="Position / Home")
        for row, axis in enumerate(("X", "Y", "Z")):
            label = tk.StringVar()
            ttk.Label(positions, textvariable=label, width=16).grid(row=row, column=0, sticky="w")
            zero = ttk.Button(positions, text="Set 0%", takefocus=False,
                              command=lambda a=axis: session.position(a, 0, True, time.monotonic()))
            full = ttk.Button(positions, text="Set 100% & center", takefocus=False,
                              command=lambda a=axis: session.position(a, 100, True, time.monotonic()))
            value = tk.IntVar(value=50)
            slider = tk.Scale(positions, from_=0, to=100, resolution=1, orient="horizontal",
                              length=145, variable=value, takefocus=False, label="Target %")
            go = ttk.Button(positions, text="Go", takefocus=False,
                            command=lambda a=axis, p=value: session.position(a, p.get(), False, time.monotonic()))
            for col, widget in enumerate((zero, full, slider, go), 1):
                widget.grid(row=row, column=col, padx=3)
            axis_controls[axis] = label, zero, full, go
        home_button = ttk.Button(positions, text="Home All to 50%", takefocus=False,
                                 command=lambda: session.home_all(time.monotonic()))
        home_button.grid(row=3, column=0, columnspan=2, sticky="w", pady=(6, 0))
        home_button.state(["disabled"])
        home_hint = ttk.Label(positions)
        home_hint.grid(row=3, column=2, columnspan=3, sticky="w", padx=4)
        save_dock = ttk.Button(positions, text="Save seated seeder dock", takefocus=False,
                               command=lambda: session.save_seeder_dock(time.monotonic()))
        save_dock.state(["disabled"])
        save_dock.grid(row=4, column=0, columnspan=2, sticky="w", pady=(5, 0))
        dock_text = ttk.Label(positions)
        dock_text.grid(row=4, column=2, columnspan=3, sticky="w", padx=4)
        save_seed = ttk.Button(positions, text="Save seed pickup", takefocus=False,
                               command=lambda: session.save_seed(time.monotonic()))
        save_seed.grid(row=5, column=0, columnspan=2, sticky="w", pady=(3, 0))
        save_seed.state(["disabled"])
        seed_text = ttk.Label(positions)
        seed_text.grid(row=5, column=2, columnspan=3, sticky="w", padx=4)
        for tool, stages in TRIAL_STAGES.items():
            markers = ttk.Frame(tabs, padding=8)
            tabs.add(markers, text=f"{tool} markers")
            ttk.Label(markers, text="Press R to record. Click a stage to label the trial.").grid(
                row=0, column=0, columnspan=3, sticky="w", pady=(0, 5))
            for i, stage in enumerate(stages):
                button = ttk.Button(markers, text=stage, takefocus=False,
                                    command=lambda name=stage: session.mark_stage(name, time.monotonic()))
                button.grid(row=1 + i // 3, column=i % 3, sticky="ew", padx=2, pady=2)
                button.state(["disabled"])
                stage_buttons.append(button)
    display = tk.StringVar()
    ttk.Label(frame, textvariable=display, justify="left").grid(sticky="w", pady=(12, 0))
    if session.pump:
        fault_text = tk.StringVar()
        ttk.Label(frame, textvariable=fault_text, justify="left",
                  foreground="#9b261e", wraplength=490).grid(sticky="w")
        trace_text = tk.StringVar()
        ttk.Label(frame, textvariable=trace_text, justify="left", wraplength=490).grid(sticky="w")
    partial = bytearray()

    def tick():
        nonlocal failure
        try:
            now = time.monotonic()
            for _ in range(32):
                if hasattr(port, "in_waiting"):  # Direct PySerial port
                    data = port.read(min(port.in_waiting, 4096))
                else:  # Lines already buffered by the SSH reader
                    data = port.readline(timeout=0)
                if not data:
                    break
                partial.extend(data)
                while b"\n" in partial:
                    line, _, rest = partial.partition(b"\n")
                    partial[:] = rest
                    session.receive(line.decode("ascii").rstrip("\r"), now)
                if len(partial) > 512:
                    raise RuntimeError("Invalid serial reply from Mega.")
            down, focused = read_panel_keys(is_foreground, user32.GetAsyncKeyState,
                                            session.input_mode is InputMode.PAUSED)
            session.update(down, focused, now)
            pause_button.configure(text="Resume controls" if session.input_mode is InputMode.PAUSED
                                   else "Pause controls")
            clear.state(["!disabled" if session.latched and not (session.moving or session.releasing
                        or session.waiting_status) else "disabled"])
            if session.alarm_watch:
                idle = not (session.moving or session.releasing or session.pending_zero or session.pump.tool)
                session.alarm_watch.poll(port, now, idle, session.waiting_status)
            chord_hint.configure(text=("Combine axis keys. Release one to brake that axis."
                                       if session.multi_axis else
                                       "Single-axis firmware detected." if not session.waiting_status else ""))
            if session.input_mode is not InputMode.ACTIVE:
                if session.input_mode is InputMode.PAUSED:
                    state = "Controls paused. Click Resume controls to jog. × minimizes the panel."
                else:
                    state = "Release all control keys to resume."
                if session.moving or session.releasing:
                    state += "\nWaiting for the axes to stop."
                if session.latched:
                    state += "\nStop latched. Check the drives, then click Clear stop."
            elif session.stationary_vacuum_test:
                state = "Stationary vacuum test. Drive ALM is monitored. Axis motion is locked."
                if session.latched:
                    state += "\nA drive stop is latched."
            elif session.latched:
                state = "Stop latched. Check the drives, release the keys, then click Clear stop or tap L."
            elif session.waiting_status:
                state = "Reading drive status…"
            elif session.releasing:
                state = "Stopping"
            elif session.key_vector is not None:
                commanded = [axis + sign for axis, sign in zip("XYZ", session.key_vector)
                             if sign != "0" and axis not in session.deferred_axes]
                braking = [axis for i, axis in enumerate("XYZ")
                           if session.key_vector[i] == "0" and session.enabled_axes & (1 << i)]
                state = "Moving " + ", ".join(commanded) if commanded else ("Waiting" if session.deferred_axes else "Stopping")
                if braking:
                    state += "   Braking " + ", ".join(braking)
                if session.deferred_axes:
                    state += "\nWaiting for healthy ALM inputs to start " + ", ".join(session.deferred_axes)
            elif session.active_key:
                state = f"Moving {MOTION_KEYS[session.active_key][0]}"
            elif session.target_axis == "XYZ":
                state = "Home All · moving to the taught midpoints"
            elif session.target_axis in ("SEEDER", "PLANT"):
                state = session.pickup_phase
            elif session.target_axis:
                state = f"Moving {session.target_axis} to target"
            else:
                state = "Ready"
            pose = "Reading position…" if session.pose is None else "X  {}     Y  {}     Z  {}  pulses".format(*session.pose)
            lines = [state, pose, f"Recording {'ON' if trace.recording else 'OFF'}"]
            if trace.recording and trace.stage:
                lines.append(f"Trial stage: {trace.stage}")
            for button in stage_buttons:
                button.state(["!disabled" if session.input_mode is InputMode.ACTIVE
                              and trace.recording and not session.ending_recording else "disabled"])
            if session.pump:
                for button in (pick_seed, full_parked, full_attached):
                    button.state(["!disabled" if session.planting_ready() else "disabled"])
                deliver.state(["!disabled" if session.can_deliver() else "disabled"])
                pickup_button.state(["!disabled" if session.pickup_ready() else "disabled"])
                save_seed.state(["!disabled" if session.can_save_seed() else "disabled"])
                if session.seed_pickup is not None:
                    seed_text.configure(text="Saved seed pickup XYZ: {}   {}   {} pulses".format(*session.seed_pickup))
                else:
                    seed_text.configure(text="Test suction at the seed, turn it off and save without moving.")
                save_dock.state(["!disabled" if session.can_save_dock() else "disabled"])
                if session.seeder_dock is None:
                    dock_text.configure(text="Save with the mount seated, before the X pull.")
                else:
                    dock_text.configure(text="Dock XYZ: {}   {}   {}".format(*session.seeder_dock))
                if session.target_axis in ("SEEDER", "PLANT"):
                    pickup_hint.configure(text=session.pickup_phase)
                elif session.waiting_status:
                    pickup_hint.configure(text="")
                elif not session.supports_plant:
                    pickup_hint.configure(text="Update the Mega to use the staged seed controls.")
                elif session.ranges.get("Z", ("EMPTY",))[0] == "READY" and not session.drop_is_below_clearance():
                    pickup_hint.configure(text="Planting is blocked because Z 95% is above 60%. "
                                               "Teach Z top first, then bottom. Save the dock and seed again.")
                elif session.seeder_dock is None:
                    z_hint = ("Mark the two Z ends in either order." if session.z_depth_percent else
                              "Teach Z 0% at the top and 100% at the bottom.")
                    pickup_hint.configure(text=z_hint + " Once all axes are taught, seat the mount and save the dock.")
                elif session.seed_pickup is None:
                    pickup_hint.configure(text="Start seeder pickup with an empty mount. Then teach the nozzle position at the seed.")
                else:
                    pickup_hint.configure(text="Pick up seed starts with the tool attached. Release is at X 40%, Y 40%, Z 95%. Travel height is Z 60%.")
                home_button.state(["!disabled" if session.home_all_ready() else "disabled"])
                if not session.supports_home_all and not session.waiting_status:
                    home_hint.configure(text="Requires the Home All Mega firmware.")
                elif not session.ranges_ready():
                    home_hint.configure(text="Teach both ends of each axis first.")
                else:
                    home_hint.configure(text="X, Y and Z move together. Check tool clearance.")
                pump_hint.configure(text=("Vacuum: tap V, release, then tap F to turn on. Tap F again to drop.\n"
                                          "Water: tap H, release, then hold F. Release F to stop watering."
                                          if session.vacuum_travel else
                                          "Tap V or H, release it, then hold F for the selected pump."))
                if session.test_reply_deadline is not None:
                    test_label = "Waiting for Mega"
                elif session.vacuum_test is None:
                    test_label = "Unavailable on this firmware" if not session.waiting_status else "Reading Mega"
                else:
                    test_label = "ON" if session.vacuum_test else "OFF"
                mode_label = "Filter brief ALM for vacuum travel" if session.vacuum_travel else "Stationary vacuum ALM test"
                if session.auto_vacuum_filter:
                    test_button.grid_remove()
                    lines.append(f"Vacuum ALM filter · automatic on arm · {test_label}")
                else:
                    test_button.configure(text=f"T   {mode_label}  ·  {test_label}")
                    test_button.state(["!disabled" if session.can_toggle_vacuum_test() else "disabled"])
                if session.plant_vacuum:
                    lines.append("Vacuum on · planting")
                else:
                    lines.append(f"{session.pump.tool} · {session.pump.phase}" if session.pump.tool else "Pumps off")
                if session.pump.last_test_result:
                    lines.append(session.pump.last_test_result)
                if session.pump.last_fault:
                    fault_text.set("Last report\n" + session.pump.last_fault)
                trace_text.set(trace.alarm_trace.display or (session.alarm_watch.display if session.alarm_watch else ""))
            if session.notice:
                lines.append(session.notice)
            display.set("\n".join(lines))
            for index, (axis, (label, zero, full, go)) in enumerate(axis_controls.items()):
                stage, origin, end = session.ranges.get(axis, ("EMPTY", 0, 0))
                depth_axis = axis == "Z" and session.z_depth_percent
                if depth_axis and zero.cget("text") != "Mark first end":
                    zero.configure(text="Mark first end")
                    full.configure(text="Mark other end & center")
                if stage == "READY" and session.pose is not None:
                    label.set(f"{axis}    {100 * (session.pose[index] - origin) / (end - origin):.1f}%")
                else:
                    first_end = "first end set" if depth_axis else "0% set"
                    label.set(f"{axis}    {first_end if stage == 'ZERO' else 'untaught'}")
                ready = session.positioning_ready()
                zero.state(["!disabled" if ready and not session.pump.tool else "disabled"])
                full.state(["!disabled" if ready and not session.pump.tool and stage == "ZERO" else "disabled"])
                go.state(["!disabled" if ready and stage == "READY" else "disabled"])
            window.after(15, tick)
        except Exception as error:
            failure = error
            window.destroy()

    # A deactivation event catches a quick Alt+Tab between key samples.
    def blur():
        if not is_foreground():
            pause_window()

    window.bind("<Deactivate>", lambda event: pause_window() if event.widget is window else None)
    window.bind("<FocusOut>", lambda _event: window.after_idle(blur))
    window.bind("<Button-1>", lambda _event: window.focus_set())
    window.after_idle(window.focus_set)
    try:
        session.status(time.monotonic())
        window.after(0, tick)
        window.mainloop()
    finally:
        try:
            if session.moving or (session.pump and session.pump.tool) or failure:
                session.send("!")
            elif session.vacuum_test or session.test_reply_deadline is not None:
                session.send(session.vacuum_mode_command + " OFF")
        finally:
            trace.finish("TRIAL_INTERRUPTED", str(failure or "keyboard session ended"))
    if failure:
        raise RuntimeError(str(failure)) from failure
