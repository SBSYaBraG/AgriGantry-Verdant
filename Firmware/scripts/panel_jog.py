"""Jog the printed-panel Mega and optionally record a trial where this console runs."""

import argparse
from contextlib import contextmanager
import csv
from datetime import datetime, timezone
from itertools import count
import json
import os
from pathlib import Path
import queue
import re
import select
import shlex
import subprocess
import sys
import threading
import time

import serial


FIRMWARE_ID = "AGRIGANTRY-PANEL-JOG-v4"
KEYBOARD_V3_ID = "AGRIGANTRY-PANEL-JOG-v3"
KEYBOARD_V2_ID = "AGRIGANTRY-PANEL-JOG-v2"
DISTANCE_ONLY_ID = "AGRIGANTRY-PANEL-JOG-v1"
FIRMWARE_DIR = Path(__file__).resolve().parent.parent
LOG_DIR = (FIRMWARE_DIR.parent / "data" / "manual_calibration"
           if (FIRMWARE_DIR / "platformio.ini").is_file()
           else Path.home() / "agrigantry-runs" / "panel-jog")
HELP = (
    "x 10 or x -10 (also y and z), 1–200 pulses per move\n"
    "record starts a trial   |   end saves it   |   status   |   stop   |   clear   |   quit\n"
    "Ctrl+C during a move stops the drives. Both pumps stay off."
)


def command_for(line):
    words = line.split()
    if len(words) == 1 and words[0].lower() in ("status", "stop", "clear"):
        return words[0].upper()
    if len(words) == 2:
        name, arg = words
        if name.lower() in ("x", "y", "z") and re.fullmatch(r"[+-]?[0-9]{1,3}", arg):
            steps = int(arg)
            if 1 <= abs(steps) <= 200:
                return f"JOG {name.upper()} {steps}"
        if name.lower() == "mark" and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", arg):
            return f"MARK {arg}"
    raise ValueError(HELP)


def identify(port, require_keys=False):
    # USB open can reset the Mega. Incoming bytes can keep its bootloader
    # listening for a programmer. Give the sketch a quiet window to start.
    expected = tuple(identity.encode("ascii") for identity in (FIRMWARE_ID, KEYBOARD_V3_ID, KEYBOARD_V2_ID, DISTANCE_ONLY_ID))
    last_line = b""
    partial = bytearray()
    for attempt, timeout in enumerate((8.0, 1.5, 1.5)):
        if attempt:
            port.write(b"?\n")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            chunk = port.readline()
            if not chunk:
                continue
            # A USB read can time out partway through a line. Both expected
            # messages fit in 128 bytes; keep longer replies bounded for display.
            partial.extend(chunk[:128 - len(partial)])
            if not chunk.endswith(b"\n"):
                continue
            line = bytes(partial).removesuffix(b"\n").removesuffix(b"\r")
            partial.clear()
            if line:
                last_line = line
            if attempt and line in expected:
                identity = line.decode("ascii")
                if require_keys and identity == DISTANCE_ONLY_ID:
                    raise RuntimeError("The Mega is running panel v1. Upload the panel v4 HEX for held keys.")
                return identity
            if not attempt and line == b"PANEL_BOOT":
                break
    if last_line or partial:
        evidence = f"Last complete line {last_line!r}, trailing bytes {bytes(partial)!r}."
    else:
        evidence = "No reply reached the console at 115200 baud."
    raise RuntimeError(f"The selected port did not identify as {FIRMWARE_ID}. {evidence}")


class AlarmTrace:
    """Interpret the timestamped Mega input samples from one vacuum run."""

    names = ("X1/D8", "X2/D4", "Y/D31", "Z/D25", "vacuum/D33")

    def __init__(self):
        self.display = ""
        self.points = None

    @classmethod
    def high_pins(cls, mask):
        return ", ".join(name for bit, name in enumerate(cls.names[:4]) if mask & (1 << bit)) or "none"

    def pin_result(self, bit, final):
        # The first/last HIGH can extend beyond the recorded interval.
        mask = 1 << bit
        high = bool(self.points[0][1] & mask)
        observed = int(high)
        start = None
        widths = []
        for at, levels in self.points[1:]:
            new_high = bool(levels & mask)
            if new_high == high:
                continue
            if new_high:
                start = at
                observed += 1
            elif start is not None:
                widths.append(at - start)
                start = None
            high = new_high
        note = ""
        if widths:
            lo, hi = min(widths), max(widths)
            note = f", ~{lo} us wide" if lo == hi else f", ~{lo}..{hi} us wide"
        if self.points[0][1] & mask:
            note += ", began HIGH"
        if final & mask:
            note += ", ended HIGH"
        if self.trip & mask and not observed:
            note += ", HIGH at cutoff only (width unresolved)"
        return f"{self.names[bit]}  {observed} sampled HIGH interval{'s' if observed != 1 else ''}{note}"

    def receive(self, fields):
        try:
            event = fields[1]
            values = [int(value) for value in fields[2:]]
            if event == "WAIT":
                delay_ms, = values
                self.points = None
                self.display = f"Vacuum off. Watching all four ALM inputs for {delay_ms / 1000:g} s."
                return self.display
            if event == "BEGIN":
                period, self.expected, self.wrapped, self.dropped, self.gap = values
                if not 1 <= self.expected <= 224:
                    raise ValueError
                self.points = []
                self.trip = 0
                self.display = "Reading the Mega's timestamped ALM samples."
                return f"VACUUM ALM TRACE  |  0 us = D33 switched off  |  nominal sample {period} us"
            if self.points is None:
                if event == "END":
                    self.display = "ALM TRACE RESULT  |  Incomplete. The start of the capture is missing."
                    return self.display
                return None
            if event == "POINT":
                at, mask = values
                if not 0 <= mask <= 31 or len(self.points) >= self.expected:
                    raise ValueError
                previous = self.points[-1] if self.points else None
                if previous and at < previous[0]:
                    raise ValueError
                self.points.append((at, mask))
                if previous is None:
                    return (f"  {at:+d} us  first sample: ALM HIGH {self.high_pins(mask)}; "
                            f"D33 {'HIGH' if mask & 16 else 'LOW'}")
                changes = [f"{name} {'HIGH' if mask & (1 << bit) else 'LOW'}"
                           for bit, name in enumerate(self.names) if (mask ^ previous[1]) & (1 << bit)]
                return f"  {at:+d} us  {', '.join(changes)}" if changes else None
            if event == "TRIP":
                at, self.trip = values
                return f"  {at:+d} us  pump cutoff check saw ALM HIGH {self.high_pins(self.trip)}"
            if event == "END":
                elapsed, final, extra = values
                if len(self.points) != self.expected or not 0 <= final <= 31:
                    raise ValueError
                rows = [self.pin_result(bit, final) for bit in range(4)]
                if self.wrapped:
                    rows.append("Earlier pre-cutoff history rolled out. Counts cover the retained window.")
                if self.dropped:
                    rows.append(f"{self.dropped} late changes omitted. Counts are lower bounds.")
                if extra:
                    rows.append(f"{extra} more vacuum starts before this report finished.")
                rows.append(f"{elapsed / 1e6:.3f} s after cutoff. Largest sample gap {self.gap} us.")
                self.points = None
                self.display = "ALM TRACE RESULT\n" + "\n".join(rows)
                return self.display
            raise ValueError
        except (ValueError, IndexError):
            self.points = None
            self.display = "ALM TRACE RESULT  |  Incomplete sample data. Pulse widths unavailable."
            return self.display


class Trace:
    def __init__(self, directory, firmware_id=FIRMWARE_ID):
        self.directory = directory
        self.firmware_id = firmware_id
        self.alarm_trace = AlarmTrace()
        self.stream = None
        self.writer = None
        self.stage = ""

    @property
    def recording(self):
        return self.stream is not None

    def start(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        for collision in count():
            suffix = f"_{collision:03d}" if collision else ""
            path = self.directory / f"panel-jog-{stamp}{suffix}.csv"
            try:
                self.stream = path.open("x", newline="", encoding="utf-8")
                break
            except FileExistsError:
                continue
        self.writer = csv.writer(self.stream)
        self.stage = ""
        self.started_at = time.monotonic()
        self.writer.writerow(("utc", "event", "label_or_axis", "requested_steps",
                              "x_steps", "y_steps", "z_steps", "message", "elapsed_ms",
                              "stage", "pose_age_ms"))
        self.record("TRIAL_START", self.firmware_id)
        print(f"Recording ON. {path}")

    def finish(self, event, reason=""):
        if self.recording:
            path = self.stream.name
            try:
                self.record(event, reason)
            finally:
                self.stream.close()
                self.stream = self.writer = None
                self.stage = ""
            print(f"Recording OFF. {path}")

    def mark_stage(self, stage, pose, pose_age_ms):
        if self.recording:
            self.stage = stage
            self.record("STAGE", "Operator marker", ("", "", *(pose or ("", "", ""))), pose_age_ms)
            print(f"Trial stage: {stage}")

    def save_seed_pickup(self, pose, ranges, dock):
        """Archive an explicit teach even with trial recording off. For reference only."""
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / "panel-pickup-points.jsonl"
        point = {
            "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "point": "seed_pickup", "xyz_pulses": pose, "seated_dock_xyz": dock,
            "taught_endpoints": {axis: [zero, full] for axis, (state, zero, full) in ranges.items()
                                 if state == "READY"},
            "source": "operator save with axes stopped and pumps off",
        }
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(point) + "\n")
        return path

    def record(self, event, message="", fields=None, pose_age_ms=""):
        if not self.recording:
            return
        timestamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        elapsed_ms = round((time.monotonic() - self.started_at) * 1000)
        self.writer.writerow((timestamp, event, *(fields or ("", "", "", "", "")),
                              message, elapsed_ms, self.stage, pose_age_ms))
        self.stream.flush()

    def response(self, line):
        parts = line.split(",")
        if parts[:2] == ["SEED_POINT", "SAVED"] and len(parts) == 5:
            self.record("SEED_PICKUP_SAVED", fields=("SEED", "", *parts[2:]))
            print(f"Mega saved the seed pickup position at X={parts[2]} Y={parts[3]} Z={parts[4]} pulses")
            return "SEED_PICKUP_SAVED"
        if parts[0] == "ALMTRACE":
            self.record("ALM_TRACE", line)
            message = self.alarm_trace.receive(parts)
            if message:
                print(message)
            return ""
        if parts[0] == "TOOL" and len(parts) == 8:
            _, event, tool, duration_ms, x, y, z, reason = parts
            record_event = "PUMP_STATUS" if reason == "STATUS" else "PUMP_" + event
            detail = f"{event} gate_ms={duration_ms}" if reason == "STATUS" else f"gate_ms={duration_ms} {reason}"
            self.record(record_event, detail, (tool, "", x, y, z))
            print(f"{tool} {event}   {duration_ms} ms   X={x} Y={y} Z={z}   {reason}")
            return event
        if parts[0] == "POSE" and len(parts) == 7:
            _, event, label, requested, x, y, z = parts
            self.record(event, fields=(label, requested, x, y, z))
            print(f"{event} {label}   X={x}   Y={y}   Z={z} pulses")
            return event
        self.record("PUMP_FAULT" if line.startswith("PUMP FAULT") else "MEGA", line)
        print(line)
        return ""


def exchange(port, trace, command):
    # The host waits for the final Mega reply before it accepts another move.
    port.write((command + "\n").encode("ascii"))
    trace.record("COMMAND", command)
    jogging = command.startswith("JOG ")
    deadline = time.monotonic() + 4
    next_heartbeat = time.monotonic()
    while time.monotonic() < deadline:
        if jogging and time.monotonic() >= next_heartbeat:
            port.write(b"HB\n")
            next_heartbeat = time.monotonic() + 0.1
        line = port.readline().decode("ascii", errors="replace").strip()
        if not line:
            continue
        event = trace.response(line)
        if line == "PANEL_BOOT":
            raise RuntimeError("Mega reset. End this trace and re-establish the physical reference.")
        if line.startswith(("ERR ", "CLEAR_REJECTED")):
            return
        if ((jogging and event in ("DONE", "ABORT"))
                or (command.startswith("MARK ") and event == "MARK")
                or (command == "STATUS" and event == "STATUS")
                or (command in ("STOP", "!") and event == "STOP")
                or (command == "CLEAR" and line.startswith("EMERGENCY_CLEARED"))):
            return
    raise RuntimeError(f"Missing completion for {command}. Check the panel before resuming.")


def jog_console(port, directory):
    identity = identify(port)
    print(f"Identified {identity}.")
    trace = Trace(directory, identity)
    print(f"Recording OFF. {HELP}")
    reason = "console closed"
    try:
        exchange(port, trace, "STATUS")
        while True:
            line = input("panel> ").strip()
            action = line.lower()
            if action == "quit":
                break
            if action == "record":
                if trace.recording:
                    print("Already recording this trial.")
                else:
                    trace.start()
                    exchange(port, trace, "STATUS")  # Capture the starting pose, including earlier offsets.
            elif action == "end":
                if trace.recording:
                    exchange(port, trace, "STATUS")
                    trace.finish("TRIAL_END")
                else:
                    print("Recording is off.")
            elif line:
                try:
                    command = command_for(line)
                except ValueError as error:
                    print(error)
                    continue
                exchange(port, trace, command)
    except (KeyboardInterrupt, EOFError):
        reason = "console interrupted"
        exchange(port, trace, "!")
    except Exception as error:
        reason = str(error)
        # A lost reply or log error must never cause a motion retry.
        try:
            port.write(b"!\n")
        except (OSError, RuntimeError):
            pass
        raise
    finally:
        trace.finish("TRIAL_INTERRUPTED", reason)


def open_usb(port_name):
    return serial.Serial(port_name, 115200, timeout=0.05, write_timeout=0.3,
                         exclusive=True if os.name == "posix" else None)


def relay_usb(port, source, output):
    """On the Pi, forward USB bytes through this SSH session, including host heartbeats."""
    output.write(b"PANEL_USB_READY\n")
    output.flush()
    while True:
        ready, _, _ = select.select([source, port], [], [])
        if source in ready:
            data = source.read1(512)
            if not data:
                return
            port.write(data)
        if port in ready:
            data = port.read(port.in_waiting or 1)
            if data:
                output.write(data)
                output.flush()


class SshSerial:
    """A line-oriented port for the same console and 350 ms Mega watchdog across SSH."""

    def __init__(self, process):
        self.process = process
        self.incoming = queue.Queue()
        self.reader = threading.Thread(target=self.read_output, daemon=True)
        self.reader.start()

    def read_output(self):
        try:
            for line in self.process.stdout:
                self.incoming.put(line)
        finally:
            self.incoming.put(None)

    def readline(self, timeout=0.05):
        try:
            line = self.incoming.get(timeout=timeout)
        except queue.Empty:
            return b""
        if line is None:
            raise RuntimeError("The Pi USB session closed.")
        return line

    def write(self, data):
        self.process.stdin.write(data)
        self.process.stdin.flush()


@contextmanager
def open_pi_usb(target, port_name):
    # The panel bundle is copied to the Pi user's home directory.
    command = "python3 -u ./agrigantry-panel-jog/panel_jog.py --usb-relay --port " + shlex.quote(port_name)
    with subprocess.Popen(["ssh", "-T", "--", target, command],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        port = SshSerial(process)
        try:
            if port.readline(timeout=120).strip() != b"PANEL_USB_READY":
                raise RuntimeError("The panel USB relay did not open. Check the Pi terminal for the SSH error.")
            yield port
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            port.reader.join(timeout=1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, help="Mega COM port or /dev/serial/by-id/... on the Pi")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--pi", help="Reach the Pi's USB port over SSH and save selected trials on this computer")
    mode.add_argument("--usb-relay", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--log-dir", type=Path, default=LOG_DIR)
    parser.add_argument("--keys", action="store_true", help="Hold A/D, Left/Right, or W/S in the keyboard window")
    parser.add_argument("--alm-watch", action="store_true", help="Watch drive inputs after a vacuum fault with the installed panel v4")
    args = parser.parse_args()
    if args.alm_watch and not args.keys:
        parser.error("--alm-watch requires --keys")
    try:
        if args.usb_relay:
            if os.name != "posix":
                raise RuntimeError("The USB relay runs on the Pi.")
            with open_usb(args.port) as port:
                relay_usb(port, sys.stdin.buffer, sys.stdout.buffer)
        else:
            connection = open_pi_usb(args.pi, args.port) if args.pi else open_usb(args.port)
            with connection as port:
                if args.keys:
                    from panel_keys import run_keyboard
                    identity = identify(port, require_keys=True)
                    print(f"Identified {identity}.")
                    run_keyboard(port, Trace(args.log_dir, identity), watch_alarms=args.alm_watch)
                else:
                    jog_console(port, args.log_dir)
    except (OSError, RuntimeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
