"""Run the bounded X-axis encoder bench from a foreground Pi terminal."""

import argparse
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple


DEVICE = "/dev/serial0"
class Profile(NamedTuple):
    axis: str
    query: str
    identity: str
    report: bytes
    confirmation: str


ORIGINAL = Profile("X10", "TEN?", "TEN X v=1", b"TENLOG\n", "RUN 10")
FAST = Profile("X10F", "TENFAST?", "TENFAST X10F v=1 pps=2000", b"TENFLOG\n", "RUN FAST 10")
ACK = "MOVE X10 START"
READY = "TEN X v=1 state=READY"
USED = "TEN X v=1 state=USED"
STATUS = re.compile(r"STATUS uptime_ms=(\d+) ENA_X=0 ENA_Y=0 ENA_Z=0 ENC_X1=(-?\d+)")


def package(elf):
    dest = elf.parent / "agrigantry-test16.pyz"
    with zipfile.ZipFile(dest.with_suffix(".tmp"), "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.write(Path(__file__), "__main__.py")
        bundle.write(elf, "test16.elf")
    dest.with_suffix(".tmp").replace(dest)
    print(dest)


class Link:
    def __init__(self, port, log):
        self.port, self.log = port, log
        self.buffer = bytearray()

    def write(self, data):
        if self.port.write(data) != len(data):
            raise OSError("Incomplete UART write.")

    def line(self, timeout):
        end = time.monotonic() + timeout
        while True:
            cut = self.buffer.find(b"\n")
            if cut >= 0:
                line = self.buffer[:cut].rstrip(b"\r").decode("ascii")
                del self.buffer[:cut + 1]
                if line:
                    self.log(line)
                    return line
            elif len(self.buffer) > 512:
                raise ValueError("Oversized or unterminated UART line.")
            if time.monotonic() >= end:
                return None
            self.buffer.extend(self.port.read(self.port.in_waiting or 1))

    def command(self, command, timeout=1.5):
        self.write(command.encode("ascii") + b"\n")
        return self.line(timeout)


def require_idle(link):
    match = STATUS.fullmatch(link.command("STATUS") or "")
    if not match:
        raise ValueError("Expected a fresh STATUS with all three enables at zero and a numeric X1 encoder.")
    return int(match[2])


def idle_window(link, label):
    origin = require_idle(link)
    offsets = [0]
    for _ in range(5):
        time.sleep(0.2)
        offset = (require_idle(link) - origin) & 0xFFFFFFFF
        offsets.append(offset if offset < 0x80000000 else offset - 0x100000000)
    span = max(offsets) - min(offsets)
    link.log(f"IDLE {label} span_counts={span} samples=6")
    return span


def install(link, profile=ORIGINAL):
    known = {"PAIR X v=1 state=READY", "PAIR X v=1 state=USED"}
    if profile == FAST:
        known.add("PAIR X v=1 state=TEN_USED")
    if link.command("PAIR?") not in known:
        raise ValueError("Expected the known paired-X controller on COMM before programming.")
    with zipfile.ZipFile(sys.argv[0]) as bundle:
        data = bundle.read("test16.elf")
    link.log("Test 16 ELF SHA-256 " + hashlib.sha256(data).hexdigest())
    # Use a controlled local filename. OpenOCD's program command verifies and resets only the MCU.
    with tempfile.TemporaryDirectory() as folder:
        (Path(folder) / "test16.elf").write_bytes(data)
        proc = subprocess.run(["openocd", "-f", "interface/stlink.cfg", "-c", "transport select hla_swd",
                               "-f", "target/stm32g4x.cfg", "-c", "program test16.elf verify reset exit"],
                              cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=90)
    link.log(proc.stdout.strip())
    proc.check_returncode()
    # Wait for a new runtime reply after reset. Only this read-only probe is retried.
    time.sleep(0.3)
    for _ in range(3):
        ready = profile.identity + " state=READY"
        if link.command(profile.query, 0.7) == ready:
            return ready
    raise ValueError(f"OpenOCD finished but {profile.axis} did not report READY on COMM.")


def read_run(link, live, profile=ORIGINAL):
    rows = []
    start = time.monotonic()
    deadline = start + (300 if live else 4)
    next_beat = start
    progress_deadline = start + 35
    next_turn = 1
    sent = 0
    while time.monotonic() < deadline:
        now = time.monotonic()
        if live and now >= progress_deadline:
            raise TimeoutError("No turn progress for 35 seconds. Ending supervision.")
        if live and now >= next_beat:
            link.write(b"~")
            sent += 1
            next_beat = now + 0.2
        line = link.line(0.05)
        if line is None:
            continue
        if line == "END10" and not live:
            return rows
        if line.startswith(f"RESULT {profile.axis} "):
            if live:
                link.log(f"HOST heartbeats_sent={sent} progress_markers={next_turn - 1}")
            live = False  # STM32 has already dropped the gates and put the drivers to sleep.
            deadline = time.monotonic() + 4
        elif live:
            if line != f"REV {next_turn}" or next_turn > 10:
                raise ValueError(f"Unexpected live progress: {line}")
            next_turn += 1
            progress_deadline = time.monotonic() + 35
        rows.append(line)
    raise TimeoutError("Incomplete controller report. Reopen the same profile to retrieve its stored result.")


def evidence(lines, live_progress, profile=ORIGINAL):
    """Evaluate the retained report. A short, duplicated or malformed capture cannot pass."""
    groups = {"RESULT": [], "DRV": [], "TURN": [], "INDEX": [], "LINK": [], "REV": []}
    for line in lines:
        words = line.split()
        kind = words[0]
        if kind not in groups:
            raise ValueError(f"Unexpected UART line: {line}")
        if kind == "REV":
            groups[kind].append(int(words[1]))
        else:
            parts = words[1:] if kind == "LINK" else words[2:]
            groups[kind].append((words[1], dict(p.split("=", 1) for p in parts)))
    if len(groups["RESULT"]) != 1 or len(groups["LINK"]) != 1 or [k for k, _ in groups["DRV"]] != ["X1", "X2"]:
        raise ValueError("Missing or duplicated STM32 summary, driver or link readback.")
    axis, end = groups["RESULT"][0]
    if axis != profile.axis:
        raise ValueError("Unexpected result profile.")
    issues, details = [], []
    if end["run"] != "DONE":
        return False, [f"STOPPED: {end['run']} after {end['steps']} STEP pulses. See both DRV lines and LINK."]
    ab, z = int(end["enc_delta"]), int(end["z_delta"])
    if int(end["steps"]) != 32000 or end["ab_range"] != "OK" or abs(ab + 40000) > 200:
        issues.append("total STEP or A/B count outside the bench window")
    if z != 10:
        issues.append(f"expected 10 index edges, captured {z}")
    turns = groups["TURN"]
    if [n for n, _ in turns] != [str(n) for n in range(1, 11)]:
        raise ValueError("Incomplete or unordered turn records.")
    if live_progress and groups["REV"] != list(range(1, 11)):
        issues.append("live UART progress sequence incomplete")
    deltas = [int(row["ab"]) for _, row in turns]
    if sum(int(row["z"]) for _, row in turns) != z:
        issues.append("index total differs from the ten turn windows")
    low = min(int(row["min100"]) for _, row in turns)
    high = max(int(row["max100"]) for _, row in turns)
    times = [int(row["ms"]) for _, row in turns]
    if profile == FAST:
        duration = int(end["ms"])
        details.append(f"Measured fast ten-turn motion: {duration / 1000:.3f} s.")
        if not (16000 <= times[-1] <= duration <= 30000):
            issues.append("fast ten-turn duration outside the 16–30 s bench window")
    if (any(abs(v + 4000) > 200 for v in deltas) or high >= 0 or
            any(int(r["min100"]) > int(r["max100"]) for _, r in turns) or
            not all(a < b for a, b in zip([0] + times, times))):
        issues.append("unexpected turn timing, count or direction")
    indices = groups["INDEX"]
    if [n for n, _ in indices] != [str(n) for n in range(1, min(z, 12) + 1)]:
        raise ValueError("Incomplete or unordered index-edge records.")
    pos = [int(row["ab"]) for _, row in indices]
    spacing = [b - a for a, b in zip(pos, pos[1:])]
    if any(abs(v + 4000) > 4 for v in spacing):
        issues.append("index spacing differs from -4000 by more than 4 counts")
    for name, driver in groups["DRV"]:
        if not (driver["cfg"] == "1" and driver["ctrl1"] == "0x8F" and driver["n"] == "322" and
                driver["fault"] == "0xC000" and (int(driver["diag2"], 16) & 0xFF63) == 0xC000 and
                driver["reg"] == "0x02" and driver["raw"] == driver["diag2"] and driver["hal"] == "0"):
            issues.append(name + " driver checks incomplete or flagged")
    link = groups["LINK"][0][1]
    if (int(link["beats"]) == 0 or int(link["max_gap_ms"]) >= 1200 or
            int(link["rx_errors"]) != 0 or int(link["tx_errors"]) != 0):
        issues.append("heartbeat or UART error")
    details.append(f"A/B {ab:+d} total (error {ab + 40000:+d}). Turns {min(deltas)} to {max(deltas)}. "
                   f"100-step samples {low} to {high} (ideal -125). Final sample offset {ab - sum(deltas):+d}.")
    details.append(f"Z edges {z}. Per turn " + "/".join(r["z"] for _, r in turns) +
                   (f". Index spacing {min(spacing)} to {max(spacing)} counts." if spacing else "."))
    if len(indices) < z:
        details.append(f"The first {len(indices)} of {z} index positions fit the trace.")
    if issues:
        details.append("REVIEW: " + ", ".join(issues))
    return not issues, details


def session(link, allow_install, profile=ORIGINAL):
    require_idle(link)
    state = link.command(profile.query)
    if state is None and allow_install:
        state = install(link, profile)
    idle_span = 0
    if state == profile.identity + " state=USED":
        link.log("Retrieving the stored attempt.")
        link.write(profile.report)
        rows = read_run(link, False, profile)
        live_progress = False
    elif state == profile.identity + " state=READY":
        require_idle(link)
        print("Free X1 bench shaft, X2 socket empty, existing run interlock in place. "
              "D5 will light during motion. Ctrl+C requests stop.", flush=True)
        if input(f"Type {profile.confirmation} to start, or Enter to exit: ").strip() != profile.confirmation:
            link.log("Exited before arming.")
            return 0
        idle_span = idle_window(link, "before")
        try:
            if link.command(f"ARM {profile.axis}") != f"ARMED {profile.axis} window_ms=30000":
                raise ValueError("The STM32 did not acknowledge the ten-turn arm.")
            if link.command(f"MOVE {profile.axis}") != f"MOVE {profile.axis} START":
                raise ValueError("Missing move acknowledgement. The move will not be retried.")
            rows = read_run(link, True, profile)
            live_progress = True
        except KeyboardInterrupt:
            link.write(b"!")
            link.log("Stop requested. Waiting for the retained STM32 result.")
            time.sleep(1.6)
            link.port.reset_input_buffer()
            link.buffer.clear()
            if link.command(profile.query) != profile.identity + " state=USED":
                require_idle(link)
                link.log("No ten-turn run was recorded.")
                return 130
            link.write(profile.report)
            rows = read_run(link, False, profile)
            live_progress = False
        except BaseException:
            # An unacknowledged MOVE may already have started. Never replay it.
            link.write(b"!")
            raise
        time.sleep(0.5)  # Let the unloaded shaft settle after holding torque is released.
        idle_span = max(idle_span, idle_window(link, "after"))
    else:
        raise ValueError(f"Ten-turn test unavailable ({state!r}). The move allowance may already be used.")
    require_idle(link)
    ok, detail = evidence(rows, live_progress, profile)
    if idle_span:
        ok = False
        detail.append("REVIEW: X1 counts changed with the enables low. Check for shaft movement or signal noise.")
    for item in detail:
        link.log(item)
    name = "TEST 16 FAST" if profile == FAST else "TEST 16"
    if not ok:
        link.log(name + " REVIEW")
    elif live_progress:
        link.log(name + " WITHIN BENCH LIMITS")
    else:
        link.log("RETAINED MOTION WITHIN BENCH LIMITS. See the original Pi log for idle and live-link observations.")
    return 0 if ok else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--package", type=Path, metavar="ELF", help="build the transferable .pyz on the laptop")
    group.add_argument("--install", action="store_true", help="install and verify the bundled ELF if the requested profile is absent")
    parser.add_argument("--fast", action="store_true", help="select ten turns with a 2,000 STEP/s cruise")
    args = parser.parse_args()
    if args.package:
        package(args.package)
        return 0
    import serial  # The Pi dashboard's existing virtual environment supplies pyserial.
    if shutil.which("fuser") and subprocess.run(["fuser", DEVICE], capture_output=True).returncode == 0:
        raise OSError(f"{DEVICE} is busy. Close its serial terminal or stop the dashboard that owns it, then retry.")
    folder = Path.home() / "agrigantry-runs"
    folder.mkdir(exist_ok=True)
    profile = FAST if args.fast else ORIGINAL
    prefix = "test16-fast-" if args.fast else "test16-"
    path = folder / (prefix + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ.txt"))
    print(f"Bench log: {path}", flush=True)
    with path.open("x", encoding="utf-8", buffering=1) as record:
        def log(line):
            record.write(line + "\n")
            print(line, flush=True)
        port = serial.Serial(port=None, baudrate=115200, timeout=0.04, write_timeout=0.25, exclusive=True)
        port.dtr = port.rts = False
        port.port = DEVICE
        with port:
            port.reset_input_buffer()
            try:
                return session(Link(port, log), args.install, profile)
            except KeyboardInterrupt:
                log("Interrupted. Supervision ended. Run again without --install to retrieve the stored result.")
                return 130
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                log(f"Incomplete bench session: {exc}")
                return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, ImportError) as exc:
        sys.exit(str(exc))
