"""Supervise bounded X1 closed-loop moves from the Pi terminal."""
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

from encoder_bench import DEVICE, Link, require_idle

RETURN_CAPTURE_JOB = (-10000, 200, 1)
ENDURANCE_JOB = (10000, 200, 18)
MARK_START = (64, 200, 1)
WAYPOINT_JOB = (-2400, 1000, 2)
WAYPOINT_COUNTS = (1000, 3000, 1000, 0)
LONG_BENCH_JOB = (48000, 3000, 18)
PROFILES = {
    "startup": (64, 200, 1),
    "nudge": (400, 200, 1),
    "turn": (3200, 200, 1),
    "reverse": (-3200, 500, 1),
    "reverse-repeat": (-3200, 500, 3),
    "medium": (3200, 1000, 2),
    "fast": (3200, 2000, 2),
    "icl": (3200, 3000, 2),
    "index": (10000, 500, 1),
    "return-capture": RETURN_CAPTURE_JOB,
    "return-x2": RETURN_CAPTURE_JOB,
    "index-recheck": (10000, 200, 4),
    "repeat": (3200, 1000, 10),
    "soak": ENDURANCE_JOB,
    "soak-x2": ENDURANCE_JOB,
    "waypoints": WAYPOINT_JOB,
    "mark-start": MARK_START,
    "mark-10m": LONG_BENCH_JOB,
    "mark-30m": ENDURANCE_JOB,
    "stop-test": (3200, 200, 1),
    "link-test": (3200, 200, 1),
}
STATE = re.compile(r"CL X1 v=1 state=(READY|LATCHED|LEGACY_USED) timer=([01]) enc=([01]) id=(\d+)")
ENDPOINT_BAND = 4
PROFILE_ARMS = {"return-capture": "ZC", "return-x2": "Z2", "soak-x2": "S2",
                "waypoints": "WP", "mark-start": "MK", "mark-10m": "MK", "mark-30m": "MK"}


def add_console_files(bundle):
    runner = Path(__file__).resolve()
    bundle.write(runner, "__main__.py")
    bundle.write(runner.with_name("encoder_bench.py"), "encoder_bench.py")


def package(elf):
    # A project without CubeMX's timer initializer still builds for regression
    # testing. Never package that image for the physical bench.
    root = Path(__file__).resolve().parents[1]
    ioc = (root / "AgriGantry_Rev1_Bringup.ioc").read_text()
    main = (root / "Core/Src/main.c").read_text()
    tim = (root / "Core/Src/tim.c").read_text()
    init = re.search(r"void\s+MX_TIM20_Init\(void\)\s*\{(.*?)^\}", tim, re.M | re.S)
    generated = init[1] if init else ""
    settings = {"htim20.Init.Prescaler": "15", "htim20.Init.Period": "999",
                "htim20.Init.CounterMode": "TIM_COUNTERMODE_UP", "htim20.Init.RepetitionCounter": "0",
                "sConfigOC.OCMode": "TIM_OCMODE_PWM2", "sConfigOC.Pulse": "996",
                "sConfigOC.OCPolarity": "TIM_OCPOLARITY_HIGH", "sConfigOC.OCIdleState": "TIM_OCIDLESTATE_RESET"}
    if not (re.search(r"^PE3\.Signal=(S_)?TIM20_CH2$", ioc, re.M) and "PE3.GPIO_Label=STEP_X" in ioc
            and re.search(r"MX_TIM20_Init\(\);.*?PiUart_Init\(\);", main, re.S) and "GPIO_AF6_TIM20" in tim
            and re.search(r"HAL_TIM_PWM_ConfigChannel\(\s*&htim20,\s*&sConfigOC,\s*TIM_CHANNEL_2\s*\)", generated)
            and all(re.search(re.escape(field) + r"\s*=\s*" + value + r"[uUlL]*\s*;", generated)
                    for field, value in settings.items())):
        raise ValueError("Generate TIM20_CH2 PWM2 on PE3 in the Gabriel CubeMX project, then rebuild.")
    symbols = subprocess.check_output(["arm-none-eabi-nm", "--defined-only", str(elf)], text=True)
    if not all(re.search(rf"^[0-9a-fA-F]+ [Tt] {sym}$", symbols, re.M)
               for sym in ("MX_TIM20_Init", "X1_RunPositionJob")):
        raise ValueError("ELF does not contain both the timer initializer and the position controller.")
    dest = elf.parent / "agrigantry-test17.pyz"
    tmp = dest.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        add_console_files(z)
        z.write(elf, "test17.elf")
        z.writestr("SHA256", hashlib.sha256(elf.read_bytes()).hexdigest())
    tmp.replace(dest)
    print(dest)


def state(link):
    match = STATE.fullmatch(link.command("CL?") or "")
    if not match:
        raise ValueError("No closed-loop firmware identity on COMM.")
    return match[1], (match[2], match[3]), int(match[4])


def install(link):
    with zipfile.ZipFile(sys.argv[0]) as bundle:
        if "test17.elf" not in bundle.namelist():
            raise ValueError("This console package only runs the firmware already on the STM32.")
        image = bundle.read("test17.elf")
        digest = hashlib.sha256(image).hexdigest()
        if digest != bundle.read("SHA256").decode():
            raise ValueError("Packaged ELF checksum mismatch.")
    require_idle(link)
    identity = link.command("TEN?")
    if identity not in {f"TEN X v=1 state={s}" for s in ("READY", "USED", "OTHER")}:
        raise ValueError("Expected the known STM32 application on COMM before programming.")
    link.log("Programming STM32 over SWD. SHA-256 " + digest)
    with tempfile.TemporaryDirectory() as folder:
        (Path(folder) / "test17.elf").write_bytes(image)
        proc = subprocess.run(["openocd", "-f", "interface/stlink.cfg", "-c", "transport select hla_swd",
                               "-f", "target/stm32g4x.cfg", "-c", "program test17.elf verify reset exit"],
                              cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=90)
    link.log(proc.stdout.strip())
    proc.check_returncode()
    for _ in range(4):
        time.sleep(0.25)
        try:
            controller = state(link)
        except ValueError:
            continue
        if controller == ("READY", ("1", "1"), 0):
            require_idle(link)
            return
        raise ValueError(f"Post-flash configuration check failed: {controller}")
    raise ValueError("No fresh closed-loop identity after programming.")


def fields(line, skip=1):
    return dict(item.split("=", 1) for item in line.split()[skip:])


def observe_idle_encoder(link):
    samples = []
    for i in range(11):
        if i:
            time.sleep(0.2)
        reply = link.command("ENC?") or ""
        match = re.fullmatch(r"ENC X1 tick=(\d+) ab=(-?\d+) z=(\d+) level=([01])", reply)
        if not match:
            raise ValueError("Expected an X1 encoder sample with all enables and sleep commands LOW.")
        tick, ab, z, level = map(int, match.groups())
        if samples and not 0 < (tick - samples[-1][0]) % 2**32 < 2**31:
            raise ValueError("STM32 tick stopped or restarted during idle observation.")
        samples.append((tick, ab, z, level))
    start_tick, start_ab, start_z, _ = samples[0]
    end_tick, _, end_z, last_level = samples[-1]
    offsets = [((count - start_ab + 2**31) % 2**32) - 2**31 for _, count, _, _ in samples]
    link.log(f"Idle X1 for {(end_tick - start_tick) % 2**32} ms, drivers asleep: "
             f"A/B change {offsets[-1]:+d}, sampled span {max(offsets) - min(offsets)} counts. "
             f"Z total {start_z} to {end_z}, new edges {(end_z - start_z) % 2**32}, last pin level {last_level}.")


def collect(link, deadline, live, challenge=None):
    end = time.monotonic() + deadline
    beat = 0.0
    last_reply = time.monotonic()
    challenged_at = None
    rows = []
    while time.monotonic() < end:
        now = time.monotonic()
        if live and now - last_reply >= 3.0:
            raise TimeoutError("STM32 stopped reporting live progress.")
        if live and challenged_at is not None and now - challenged_at > 2.5:
            raise TimeoutError("Expected the controller to stop after the bench challenge.")
        if live and now >= beat and challenged_at is None:
            link.write(b"~")
            beat = now + 0.2
        line = link.line(0.04)
        if line is None:
            continue
        if line == "CL NONE" and not live: return []
        if line == "ENDCL" and not live: return rows
        if live and line.startswith(("CLPROG ", "CLLIVE ")):
            last_reply = time.monotonic()
            if challenge and challenged_at is None and line.startswith("CLLIVE ") and abs(int(fields(line)["enc"])) >= 32:
                challenged_at = last_reply
                if challenge == "stop-test":
                    link.log("Operator stop challenge: sending one stop byte.")
                    link.write(b"!")
                else:
                    link.log("Supervision challenge: withholding heartbeats while continuing to read COMM.")
            continue
        if line.startswith("CLRESULT "):
            if rows:
                raise ValueError("Unexpected second result header.")
            if challenge and challenged_at is None:
                raise ValueError(f"Motion ended before the planned challenge: {line}")
            if challenged_at is not None:
                link.log(f"Challenge to result message: {time.monotonic() - challenged_at:.3f} s (includes shutdown reads).")
            live = False
            end = time.monotonic() + 4
        elif not rows or not line.startswith(("CLLEG ", "CLMARK ", "CLDRV ", "CLINDEX ", "CLCFG ", "CLEND ")):
            raise ValueError(f"Unexpected closed-loop report: {line}")
        rows.append(line)
        if len(rows) > 47:
            raise ValueError("Oversized closed-loop report.")
    raise TimeoutError("No complete closed-loop report before the deadline.")


def verify(rows, job, expected_id, drive="U4", *, mark_bench=False, waypoints=False):
    if not rows: raise ValueError("Missing closed-loop result.")
    header = fields(rows[0])
    if int(header["id"]) != expected_id:
        raise ValueError("Result belongs to a different job.")
    if header.get("drive", "U4") != drive or header.get("encoder", "X1" if drive == "U4" else None) != "X1":
        raise ValueError("Motor driver or encoder socket disagrees with the requested test.")
    if header.get("policy") != ("MARK1" if mark_bench else None):
        raise ValueError("Index policy in the result disagrees with the armed job.")
    if header.get("route") != ("WP1" if waypoints else None) or (waypoints and (job != WAYPOINT_JOB or not mark_bench)):
        raise ValueError("Waypoint route disagrees with the armed job.")
    if header["reason"] == "INDEX":
        detail = next((line for line in rows if line.startswith("CLINDEX ")), "Index evidence unavailable.")
        raise ValueError(f"STM32 stopped on the X1 encoder index. {detail}")
    if header["reason"] != "DONE":
        raise ValueError(f'STM32 stopped with {header["reason"]} on chip {header["chip"]}. See retained frames.')
    steps, _, cycles = job
    goals = WAYPOINT_COUNTS if waypoints else (int(-steps * 5 / 4), 0) * cycles
    leg_count = len(goals)
    if (header["ref"] != "1" or int(header["legs"]) != leg_count or
            int(header["pending"]) or len(rows) != leg_count + 6 + int(mark_bench)):
        raise ValueError("Missing completed legs, encoder reference or confirmed pulse count.")
    total = indices = duplicates = peak_tracking_error = expected_intervals = 0
    endpoint_errors, trims = [], []
    start_count = longest_leg = 0
    for i, line in enumerate(rows[1:leg_count + 1], 1):
        if not line.startswith(f"CLLEG {i} "): raise ValueError("Missing or reordered leg.")
        leg = fields(line, 2)
        goal = goals[i - 1]
        travel = abs(goal - start_count)
        longest_leg = max(longest_leg, travel)
        start_count = goal
        measured, err = int(leg["enc"]), int(leg["err"])
        if int(leg["goal"]) != goal or measured - goal != err:
            raise ValueError(f"Leg {i} target or reported error disagrees with its encoder reading.")
        if abs(err) > ENDPOINT_BAND:
            raise ValueError(f"Leg {i} ended at {measured} for a target of {goal}. "
                             f"Error {err:+d} counts exceeds the +/-{ENDPOINT_BAND} limit.")
        endpoint_errors.append(err)
        if waypoints:
            trims.append(int(leg["trim"]))
        peak_tracking_error = max(peak_tracking_error, int(leg["peak"]))
        # An index edge within a few counts of a reversal may fall on either side.
        raw_z = int(leg["z"])
        repeats = int(leg.get("zd", 0))  # Original Test 17 firmware reported raw edges only.
        z = raw_z - repeats
        if raw_z < 0 or not 0 <= repeats <= z * (7 if mark_bench else 1):
            raise ValueError(f"Leg {i} duplicate count disagrees with its raw index count.")
        indices += z
        duplicates += repeats
        expected_intervals += max(z - 1, 0)
        if (travel >= 4000 or waypoints) and abs(z - travel / 4000) > 1:
            raise ValueError(f"Leg {i} index count needs review.")
        total += int(leg["pulses"])
    if total != int(header["pulses"]): raise ValueError("Pulse totals disagree.")
    if longest_leg >= 4000 and not indices:
        raise ValueError("No index recorded during the full-turn excursions. Review before repeating.")
    for chip, row in enumerate(rows[-5:-3], 1):
        if not row.startswith(f"CLDRV X{chip} "): raise ValueError("Missing driver record.")
        d = fields(row, 2)
        live = [int(v, 16) for v in d["live"].split("/")]
        final = [int(v, 16) for v in d["final"].split("/")]
        if (int(d["mask"], 16) & 5 != 5 or d["valid"] != "F" or d["hal"] != "0/0/0/0" or
                len(live) != 2 or len(final) != 4 or any(v >> 8 != 0xC0 for v in live + final) or
                (live[0] | final[0] | final[1]) & 0xFF or (live[1] | final[2]) & 0x6B):
            raise ValueError("Incomplete shutdown SPI evidence.")
        if waypoints or "policy" in d:
            required = {"policy", "checks", "pmon", "vm", "vmrange", "vmn", "monhal"}
            if not required.issubset(d):
                raise ValueError(f"X{chip} driver monitoring record is incomplete.")
            config = [int(v, 16) for v in d["policy"].split("/")]
            masks = (0x06, 0x10, 0x89, 0x80, 0x80)
            vm = int(d["vm"], 16)
            low, high = map(int, d["vmrange"].split("/"))
            last = (vm & 0xff) >> 3
            if (d["checks"] != "5" or (waypoints and int(d["pmon"]) < len(masks)) or len(config) != len(masks) or
                    any(raw >> 8 != 0xc0 or raw & mask for raw, mask in zip(config, masks)) or
                    vm >> 8 != 0xc0 or d["monhal"] != "0/0" or int(d["vmn"]) < (2 if waypoints else 1) or
                    not 0 <= low <= last <= high <= 31):
                raise ValueError(f"X{chip} protection settings or supply sample evidence needs review.")
    other = "u4" if drive == "U5" else "u5"
    if rows[-2] != f"CLCFG {drive.lower()}=C08F/C006/C019/C012 {other}=C00F masks=F/1 hal=0/0":
        raise ValueError("Current, microstep, reference or output-enable readbacks disagree.")
    if not rows[-3].startswith("CLINDEX "):
        raise ValueError("Missing index spacing record.")
    index = fields(rows[-3])
    expected_index = "SAME_MARK" if duplicates else "CLEAN"
    if int(index.get("dup", 0)) != duplicates or index.get("kind", "CLEAN") != expected_index:
        raise ValueError("Index qualification evidence disagrees with the completed legs.")
    if mark_bench:
        if not rows[leg_count + 1].startswith("CLMARK "):
            raise ValueError("Missing raw Z group evidence.")
        mark = fields(rows[leg_count + 1])
        edges, span, offset = (int(mark[key]) for key in ("max_edges", "max_ms", "max_offset"))
        if (int(index["intervals"]) != expected_intervals or
                (duplicates == 0 and (edges, span, offset) != (0, 0, 0)) or
                (duplicates and not (2 <= edges <= min(8, duplicates + 1) and
                                     0 <= span <= 50 and 0 <= offset <= 4 and
                                     1 <= int(index["batch"]) <= 8 and
                                     abs(int(index["last"]) - int(index["anchor"])) <= offset and
                                     0 <= int(index["dt"]) <= span))):
            raise ValueError("Raw Z groups or verified pitches disagree with the measured legs.")
        minimum_ms = {LONG_BENCH_JOB: 600000, ENDURANCE_JOB: 1800000}.get(job, 0)
        if int(header["ms"]) < minimum_ms:
            raise ValueError("Reported duration falls short of the endurance test.")
    elif duplicates and (int(index["batch"]) not in (1, 2) or not 0 <= int(index["dt"]) <= 10 or
                       int(index["prev"]) != int(index["anchor"]) or
                       abs(int(index["last"]) - int(index["anchor"])) > 2):
        raise ValueError("Extra Z edge was outside the same-mark qualification window.")
    if ((longest_leg >= 8000 and int(index["intervals"]) == 0) or
            (int(index["intervals"]) and not 3984 <= int(index["min"]) <= int(index["max"]) <= 4016)):
        raise ValueError("Index spacing needs review.")
    if not rows[-1].startswith("CLEND "): raise ValueError("Missing release observation.")
    tail = fields(rows[-1])
    if (int(tail["held"]) != measured or abs(int(tail["held"])) > ENDPOINT_BAND or int(tail["nfault_mask"]) or
            int(tail["rx"]) or int(tail["tx"]) or int(tail["frame_ms"]) > 15 or
            int(tail["beats"]) < 1 or int(tail["gap"]) >= 1200):
        raise ValueError("Release, link or timing evidence needs review.")
    if abs(int(tail["released"]) - int(tail["held"])) > 8:
        raise ValueError("Encoder shifted more than eight counts after release. Schedule paused for review.")
    if waypoints:
        endpoints = "\n".join(f"  Goal {goal:+d}    measured {goal + err:+d}    error {err:+d}    trim {trim} pulses"
                              for goal, err, trim in zip(goals, endpoint_errors, trims))
        spread = endpoint_errors[2] - endpoint_errors[0]
        endpoints += f"\n  +1000 approached from above minus from below: {spread:+d} counts."
    else:
        outward = ", ".join(f"{err:+d}" for err in endpoint_errors[::2])
        returns = ", ".join(f"{err:+d}" for err in endpoint_errors[1::2])
        endpoints = f"  Outward                {outward}\n  Back at the same zero   {returns}"
    index_summary = f"\nExtra raw Z edges qualified at a verified mark: {duplicates}." if "dup" in index else ""
    if mark_bench:
        index_summary = (f"\nRaw Z WARNING: {duplicates} extra rising edges near index marks."
                         if duplicates else "\nRaw Z: no extra rising edges during the measured legs.")
        index_summary += (f" Distinct marks: {indices} from {indices + duplicates} raw rises."
                          f" Full mark-to-mark intervals verified: {expected_intervals}.")
    return (f"Settled errors in counts (limit +/-{ENDPOINT_BAND})\n"
            f"{endpoints}\n"
            f"Peak tracking error during the job was {peak_tracking_error} counts. "
            f"Position 100 ms after release was {int(tail['released']):+d} counts.{index_summary}")


def verify_stop(rows, challenge, expected_id):
    if not rows or not rows[0].startswith("CLRESULT ") or not rows[-1].startswith("CLEND "):
        raise ValueError("Missing stop evidence.")
    head, tail = fields(rows[0]), fields(rows[-1])
    expected = "STOPPED" if challenge == "stop-test" else "LINK_LOST"
    if (head["reason"] != expected or int(head["id"]) != expected_id or
            int(head["legs"]) != 0 or not 0 < int(head["pulses"]) < 3200 or
            not 0 <= int(head["pending"]) <= 30 or head["ref"] != "1" or int(tail["nfault_mask"])):
        raise ValueError(f"Unexpected {challenge} evidence: {rows[0]}")
    if challenge == "link-test" and not 1200 <= int(tail["gap"]) <= 1250:
        raise ValueError("Heartbeat expiry timing needs review.")


def read_startup_trace(link, expected_id, index=None):
    header = link.command("CLTRACE") or ""
    if not header.startswith("TRHEAD "):
        raise ValueError("No saved STM32 startup trace.")
    info = {k: int(v) for k, v in fields(header).items()}
    if info["id"] != expected_id or not 1 <= info["rows"] <= 256:
        raise ValueError("Unexpected startup trace job or length.")
    rows = []
    for _ in range(info["rows"]):
        line = link.line(1.5) or ""
        if not line.startswith("TR "):
            raise ValueError("Incomplete UART startup trace.")
        data = fields(line)
        row = {k: int(v, 16 if k == "pins" else 10) for k, v in data.items()}
        if not (0 <= row["ms"] <= info["span"] and 0 <= row["pins"] < 64 and
                0 <= row["ev"] < 16 and 0 <= row["leg"] <= 2 and
                -2**31 <= row["raw"] < 2**31) or (rows and row["ms"] < rows[-1]["ms"]):
            raise ValueError("Invalid STM32 startup trace row.")
        rows.append(row)
    if link.line(1.5) != "ENDTRACE":
        raise ValueError("Missing end of startup trace.")
    step_times = [r["ms"] for r in rows if r["ev"] & 2]
    edges = [i for i, r in enumerate(rows) if r["ev"] & 1]
    link.log(f"Startup trace: {info['span']} ms, {len(edges)} Z rising IRQs, "
             f"{len(step_times)} STEP compares, max sample gap {info['gap']} ms, dropped {info['dropped']}.")
    if (not (rows[0]["ev"] & 4) or rows[0]["ms"] != 0 or not (rows[-1]["ev"] & 8) or
            rows[-1]["ms"] != info["span"] or not info["polls"] or info["gap"] > 1 or info["dropped"] or
            len(edges) != ((info["z1"] - info["z0"]) & 0xffffffff)):
        raise ValueError("Startup trace coverage incomplete. Review the saved rows.")
    link.log(f"Z counter {info['z0']} -> {info['z1']}. Leg-1 baseline "
             + (str(info["leg1z"]) if info["ref"] else "unreached"))
    if not info["ref"] or not all(any(r["leg"] == leg and r["pins"] & 16 for r in rows) for leg in (0, 1)):
        raise ValueError("Trace did not cover powered alignment and departure.")
    if step_times:
        link.log("First STEP compare times (ms): " + ", ".join(map(str, step_times[:8])))
    previous = None
    match_required = index and index["kind"] in ("REPEAT", "SPACING") and index["leg"] == "1" and index["batch"] == "1"
    matched = False
    for number, i in enumerate(edges, 1):
        r = rows[i]
        bits = r["pins"]
        total = (info["z0"] + number) & 0xffffffff
        after_baseline = 0 < ((total - info["leg1z"]) & 0xffffffff) < 2**31
        leg1 = info["ref"] and r["leg"] == 1 and (bits & 16) and after_baseline
        if number <= 8:
            link.log(f"Z rise #{total} at {r['ms']} ms: TIM5={r['raw']} A={(bits >> 1) & 1} B={bits & 1} "
                     f"Z={(bits >> 2) & 1} ENA={(bits >> 4) & 1} leg={r['leg']}.")
        if previous is not None and leg1:
            origin = rows[previous]["raw"]
            travel = [((s["raw"] - origin + 2**31) % 2**32) - 2**31 for s in rows[previous:i+1]]
            dt = r["ms"] - rows[previous]["ms"]
            same_pair = (match_required and dt == int(index["dt"]) and
                         (info["origin"] + int(index["prev"]) - origin) % 2**32 == 0 and
                         (info["origin"] + int(index["last"]) - r["raw"]) % 2**32 == 0)
            if number <= 8 or same_pair:
                link.log(f"Between leg-1 Z rises: {dt} ms, sampled A/B excursion {min(travel):+d}..{max(travel):+d} counts.")
            if same_pair:
                matched = True
                link.log("This pair matches the STM32 INDEX stop positions and timing.")
        previous = i if leg1 else None
    if match_required and not matched:
        raise ValueError("Could not match the INDEX stop pair within this startup capture.")
    return len(step_times)


def read_return_capture(link, expected_id, index_stop=None):
    header = link.command("ZCAP") or ""
    if not header.startswith("ZHEAD "):
        raise ValueError("No retained X1 return capture on this boot.")
    info = {k: int(v) for k, v in fields(header).items()}
    if (info["id"] != expected_id or not 0 <= info["edges"] <= 32 or
            not 0 <= info["rows"] <= 128 or not 0 <= info["tail"] <= 128 or
            not 0 <= info["trigger"] <= info["edges"]):
        raise ValueError("Wrong job or invalid return capture header.")

    def read_rows(tag, count):
        rows = []
        for _ in range(count):
            line = link.line(1.5) or ""
            if not line.startswith(tag + " "):
                raise ValueError(f"Incomplete {tag} capture.")
            row = {k: int(v) for k, v in fields(line).items()}
            if (not 0 <= row["lo"] <= row["hi"] <= 0xffffffff or not 0 <= row["pins"] <= 7 or
                    (rows and row["lo"] < rows[-1]["hi"])):
                raise ValueError(f"Invalid {tag} timestamp or pad levels.")
            rows.append(row)
        return rows

    rises = read_rows("ZIRQ", info["edges"])
    pads = read_rows("ZPAD", info["rows"] + info["tail"])
    windows = (pads[:info["rows"]], pads[info["rows"]:])
    if link.line(1.5) != "ENDZCAP":
        raise ValueError("Missing end of return capture.")
    if info["hz"] != 16000000 or info["lost"]:
        raise ValueError(f"Capture clock {info['hz']} Hz, lost {info['lost']} IRQ records.")
    for i, edge in enumerate(rises, 1):
        if edge["total"] != (info["base"] + i) % 2**32 or edge["leg"] not in (1, 2):
            raise ValueError("Nonconsecutive Z IRQ evidence.")
    first_return = next((i for i, e in enumerate(rises, 1) if e["leg"] == 2), 0)
    if first_return != info["trigger"]:
        raise ValueError("Return trigger and edge list disagree.")
    outward = [e["pos"] for e in rises if e["leg"] == 1]
    link.log(f"Z capture job {expected_id}: outward IRQ positions {outward}.")
    if not first_return:
        link.log("Return crossing was never recorded. The log retains the available pad history.")
    else:
        first = rises[first_return - 1]
        link.log(f"First return Z IRQ at {first['pos']:+d} counts.")
        window = [p for p in pads if p["hi"] >= first["lo"] - 160000 and p["lo"] <= first["hi"] + 192000]
        if window:
            link.log(f"Largest polling gap near that crossing: {max(p['gap'] for p in window)/16:.2f} us.")
        else:
            link.log("The saved pad window missed that crossing.")
        if first_return == len(rises) or rises[first_return]["lo"] - first["lo"] > 192000:
            link.log("No second return IRQ within 12 ms of the first.")
    matched = False
    for first, second in zip(rises, rises[1:]):
        gap = second["lo"] - first["lo"]
        ticks = (second["ms"] - first["ms"]) % 2**32
        if abs(gap - ticks * 16000) > 32000:
            raise ValueError("Cycle and millisecond clocks disagree across two Z IRQs. Review their raw times.")
        stop_pair = (index_stop is not None and index_stop["kind"] in {"REPEAT", "SPACING"} and
                     second["leg"] == int(index_stop["leg"]) and
                     (first["pos"], second["pos"]) == (int(index_stop["prev"]), int(index_stop["last"])) and
                     ticks == int(index_stop["dt"]))
        if stop_pair:
            matched = True
            link.log(f"IRQ totals {first['total']} and {second['total']} match the STM32 INDEX stop.")
        if not stop_pair and (first["leg"] != second["leg"] or gap > 1600000):
            continue
        between = [p for p in pads if first["hi"] < p["lo"] and p["hi"] < second["lo"]]
        observed_low = any((p["pins"] & 4) == 0 for p in between)
        link.log(f"Leg {first['leg']} IRQ pair: {gap/16:.2f} us apart at {first['pos']:+d}, "
                 f"{second['pos']:+d} counts. Z at IRQ reads: {first['pins'] >> 2}/{second['pins'] >> 2}.")
        if observed_low:
            link.log("PA2 was sampled LOW between the IRQs.")
        elif not any(w and w[0]["lo"] <= second["lo"] and w[-1]["hi"] >= first["hi"] for w in windows):
            link.log("This pair falls outside the retained pad windows. Only the IRQ readings are available.")
        else:
            link.log("No intervening LOW sample. A shorter pulse could have fallen between reads.")
        positions = [first["pos"], first["padpos"], *(p["pos"] for p in between), second["pos"], second["padpos"]]
        link.log(f"Observed A/B position over the pair: {min(positions):+d} to {max(positions):+d} counts.")
    if index_stop is not None and index_stop["kind"] in {"REPEAT", "SPACING"} and not matched:
        raise ValueError("The retained IRQ list could not identify the reported INDEX pair.")


def run_one(link, job, previous_id, challenge=None, *, trace=False, arm="CL"):
    status, hardware, current = state(link)
    if status != "READY" or hardware != ("1", "1") or current != previous_id:
        raise ValueError("Controller reset, lost readiness, or another job ran. Schedule stopped.")
    require_idle(link)
    steps, rate, cycles = job
    ack = f"ARMED {arm} steps={steps} pps={rate} cycles={cycles} previous={previous_id}"
    try:
        if link.command(f"ARM {arm} {steps} {rate} {cycles} {previous_id}") != ack:
            raise ValueError("ARM arguments were not acknowledged.")
        if link.command("MOVE CL") != "MOVE CL START":
            raise ValueError("Unconfirmed start. Motion command will not be retried.")
        # Per-leg firmware deadlines plus time for arming, alignment and the final report.
        deadline = 5 + 2 * cycles * (5 + 2 * abs(steps) / rate) * 1.6
        rows = collect(link, deadline, True, challenge)
    except (KeyboardInterrupt, OSError, ValueError, TimeoutError):
        link.write(b"!")
        raise
    idle = require_idle(link)
    next_id = (previous_id + 1) & 0xffffffff
    if arm in ("ZC", "Z2"):
        if not rows or int(fields(rows[0])["id"]) != next_id:
            raise ValueError("Motion and capture job IDs differ.")
        index_stop = None
        reason = fields(rows[0])["reason"]
        if reason == "INDEX":
            index_line = next((line for line in rows if line.startswith("CLINDEX ")), None)
            if not index_line:
                raise ValueError("Missing INDEX stop evidence.")
            index_stop = fields(index_line)
        if reason in ("DONE", "INDEX"):
            read_return_capture(link, next_id, index_stop)
    if trace:
        if not rows or int(fields(rows[0])["id"]) != next_id:
            raise ValueError("Startup job identity does not match the motion report.")
        head = fields(rows[0])
        try:
            index = None
            if head["reason"] == "INDEX":
                record = next((line for line in rows if line.startswith("CLINDEX ")), None)
                if not record:
                    raise ValueError("Missing retained index evidence.")
                index = fields(record)
            compares = read_startup_trace(link, next_id, index)
            if int(head["ms"]) < 500:
                confirmed = int(head["pulses"])
                if not confirmed <= compares <= confirmed + int(head["pending"]):
                    raise ValueError("STEP compares fall outside the reported pulse bounds.")
        except (ValueError, KeyError, OSError) as exc:
            raise ValueError(f"{rows[0]}. Startup trace needs review: {exc}") from exc
    if challenge:
        verify_stop(rows, challenge, next_id)
        if state(link)[0] != "LATCHED":
            raise ValueError("Expected a latched stop.")
        link.log("Expected stop, disabled outputs and latched controller confirmed. Review before clearing.")
    else:
        link.log(verify(rows, job, next_id, "U5" if arm in ("Z2", "S2") else "U4",
                        mark_bench=arm in ("MK", "WP"), waypoints=arm == "WP"))
    return idle


def run_series(link, job, jobs, period, challenge=None, *, trace=False, arm="CL"):
    status, hardware, identity = state(link)
    if status == "LATCHED":
        raise ValueError(f"Job {identity} is LATCHED. No new move was armed. Read its saved report with "
                         "'report'. After reviewing it, 'clear' acknowledges the stop while the drivers are idle.")
    if status != "READY" or hardware != ("1", "1"):
        raise ValueError(f"Controller is {status}, timer/encoder={hardware}. Inspect the report first.")
    if arm == "WP":
        if job != WAYPOINT_JOB or jobs != 1:
            raise ValueError("Select one fixed U4 waypoint sequence.")
        if link.command("WAYPOINT?") != "WAYPOINT v=1 drive=U4 encoder=X1":
            raise ValueError("Install the waypoint firmware before arming.")
    if arm == "MK":
        if job not in (MARK_START, LONG_BENCH_JOB, ENDURANCE_JOB) or jobs != 1:
            raise ValueError("Select one fixed U4 index-mark bench job.")
        if link.command("MARK?") != "INDEXMARK v=1 drive=U4 encoder=X1":
            raise ValueError("Install the index-mark bench firmware before arming.")
    if trace and link.command("CLTRACE?") != "X1TRACE v=1":
        raise ValueError("Install the startup trace build before arming this profile.")
    if arm in ("ZC", "Z2") and (job != RETURN_CAPTURE_JOB or jobs != 1):
        raise ValueError("Return capture requires one fixed round trip.")
    if arm == "S2" and (job != ENDURANCE_JOB or jobs != 1):
        raise ValueError("U5 endurance requires one job of 18 round trips at 200 STEP/s.")
    if arm == "ZC" and link.command("ZCAP?") != "X1ZCAP v=1":
        raise ValueError("Install the return capture build before arming this profile.")
    u5 = arm in ("Z2", "S2")
    if u5:
        capability = "SOAK2" if arm == "S2" else "ZCAP2"
        if link.command(capability + "?") != f"{capability} v=1 drive=U5 encoder=X1":
            name = "endurance" if arm == "S2" else "comparison"
            raise ValueError(f"Install the U5 {name} build before arming the J4 motor.")
        link.log("Motor on J4/U5, J3 empty, eight-pin encoder on X1. Only U5 supplies coil current.")
        observe_idle_encoder(link)
    origin = require_idle(link)
    steps, rate, cycles = job
    if arm == "WP":
        link.log("One unloaded U4/J3 move with X1 encoder feedback, up to 1000 STEP/s. "
                 "Encoder targets from the same origin: 0 -> +1000 -> +3000 -> +1000 -> 0.")
    else:
        link.log(f"{jobs} job(s), {cycles} round trip(s) per job at up to {rate} STEP/s. "
                 f"Encoder targets are {int(-steps * 5 / 4):+d} counts outward and 0 on return.")
    link.log("D5 lights during motion. Ctrl+C requests a stop.")
    confirmation = "RUN X2" if u5 else "RUN X1"
    if input(f"Type {confirmation} to arm this bounded session: ").strip() != confirmation:
        link.log("Cancelled before arming.")
        return
    first = time.monotonic()
    first_return = None
    for n in range(jobs):
        if n:
            remaining = first + n * period - time.monotonic()
            if remaining < 0:
                raise ValueError("Previous job exceeded the schedule interval. No catch-up move.")
            time.sleep(remaining)
        idle = run_one(link, job, identity, challenge, trace=trace, arm=arm)
        identity = (identity + 1) & 0xffffffff
        if challenge:
            return
        drift = ((idle - origin + 2**31) % 2**32) - 2**31
        if first_return is None:
            first_return = idle
        drift_since_return = ((idle - first_return + 2**31) % 2**32) - 2**31
        if abs(drift_since_return) > 8:
            raise ValueError(f"Idle return drift reached {drift_since_return:+d} counts. Schedule stopped.")
        verdict = "Position verified for" if arm in ("MK", "WP") else "PASS"
        link.log(f"{verdict} job {identity}. Driver and UART checks passed. All three enables are LOW. "
                 f"Idle displacement since before alignment: {drift:+d} counts.")


def read_one_turn(link, first):
    if not first or not first.startswith("RESULT X "):
        raise ValueError(f"Expected the paired-X one-turn result, received {first!r}.")
    result = fields(first, 2)
    for chip in ("X1", "X2"):
        row = link.line(1.5)
        if not row or not row.startswith(f"DRV {chip} "):
            raise ValueError(f"Missing {chip} driver report. The move will not be repeated.")
    require_idle(link)
    if result["run"] != "DONE" or result["steps"] != "3200":
        raise ValueError(f"Move ended with {result['run']} after {result['steps']} STEP pulses.")
    ab, z = int(result["enc_delta"]), int(result["z_delta"])
    link.log(f"Commanded 3200 STEP. A/B {ab:+d} counts (expected about -4000). "
             f"Z {z} rising edge{'s' if z != 1 else ''} during travel (expected 1). X/Y/Z enables LOW.")


def observe_one_turn(link):
    initial = state(link)
    require_idle(link)
    paired = link.command("PAIR?")
    if initial[0] == "LEGACY_USED" and paired == "PAIR X v=1 state=USED":
        link.log("Reading the stored one-turn attempt from this boot.")
        read_one_turn(link, link.command("RESULT"))
        return
    if initial[1] != ("1", "1") or paired != "PAIR X v=1 state=READY":
        raise ValueError("Expected a ready paired-X profile and initialized timer and encoder.")
    if initial[0] == "LATCHED":
        link.write(b"CLLOG\n")
        rows = collect(link, 4, False)
        head = fields(rows[0]) if rows else {}
        if head.get("reason") != "INDEX" or head.get("id") != str(initial[2]):
            raise ValueError("A different stop is latched. Review its report before another move.")
        link.log("RUN X acknowledges the recorded INDEX stop with the drivers idle.")
    elif initial[0] != "READY":
        raise ValueError("The controller cannot start a fresh one-turn observation on this boot.")

    link.log("X1 shaft free, X2 socket empty. Both X drivers participate. "
             "One forward revolution, about 20 s. D5 lights during motion. Ctrl+C requests Stop.")
    if input("Type RUN X to start: ").strip() != "RUN X":
        link.log("Cancelled before arming.")
        return
    if state(link) != initial:
        raise ValueError("Controller state changed while awaiting confirmation.")
    require_idle(link)
    if initial[0] == "LATCHED" and link.command("CL CLEAR") != "CL CLEARED":
        raise ValueError("The controller refused to acknowledge the INDEX latch.")
    try:
        if link.command("ARM X") != "ARMED X window_ms=30000":
            raise ValueError("One-turn arm refused.")
        if link.command("MOVE X") != "MOVE X START":
            raise ValueError("Unconfirmed one-turn start. The move will not be retried.")
        deadline = time.monotonic() + 40
        next_beat = 0
        while time.monotonic() < deadline:
            now = time.monotonic()
            if now >= next_beat:
                link.write(b"~")
                next_beat = now + 0.2
            line = link.line(0.05)
            if line is not None:
                read_one_turn(link, line)
                return
        raise TimeoutError("No one-turn result within 40 seconds.")
    except (KeyboardInterrupt, OSError, ValueError, KeyError):
        link.write(b"!")
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    subs.add_parser("package").add_argument("elf", type=Path)
    for action in ("install", "status", "encoder-idle", "report", "startup-log", "return-log", "clear", "observe-turn"):
        subs.add_parser(action)
    run = subs.add_parser("run")
    run.add_argument("profile", choices=(*PROFILES, "custom"))
    run.add_argument("--steps", type=int, help="signed outward STEP travel for a custom job")
    run.add_argument("--pps", type=int, help="peak STEP pulses/s for a custom job")
    run.add_argument("--cycles", type=int, help="outward/return pairs for a custom job")
    run.add_argument("--jobs", type=int, default=1)
    run.add_argument("--period", type=int, default=600, help="seconds between job starts")
    run.add_argument("--brief", action="store_true", help="print leg progress and results, keep raw UART lines in the log")
    args = parser.parse_args()
    if args.action == "package":
        package(args.elf)
        return
    if args.action == "run" and not (1 <= args.jobs <= 144 and args.period >= 1 and
                                     (args.jobs - 1) * args.period <= 86400):
        parser.error("Choose 1..144 jobs and a positive interval spanning at most a day.")
    if args.action == "run" and args.profile.endswith("-test") and args.jobs != 1:
        parser.error("A stop challenge is one attended job.")
    if args.action == "run" and args.profile == "startup" and args.jobs != 1:
        parser.error("The startup trace captures one attended job.")
    if args.action == "run" and args.profile in PROFILE_ARMS and args.jobs != 1:
        parser.error(f"{args.profile} accepts one attended job.")
    if args.action == "run":
        values = (args.steps, args.pps, args.cycles)
        if args.profile == "custom":
            if (None in values or not 64 <= abs(args.steps) <= 10000 or
                    not 100 <= args.pps <= 3000 or not 1 <= args.cycles <= 20):
                parser.error("Custom requires --steps ±64..10000, --pps 100..3000 and --cycles 1..20.")
            job = values
        else:
            if any(v is not None for v in values):
                parser.error("Select custom to specify steps, speed and cycle count.")
            job = PROFILES[args.profile]
    import serial
    if shutil.which("fuser") and subprocess.run(["fuser", DEVICE], capture_output=True).returncode == 0:
        raise OSError(f"{DEVICE} is busy. Close the dashboard or serial session using COMM.")
    folder = Path.home() / "agrigantry-runs"
    folder.mkdir(exist_ok=True)
    output = folder / datetime.now(timezone.utc).strftime("test17-%Y%m%dT%H%M%S%fZ.txt")
    print(f"Log: {output}")
    show_driver_results = args.action == "run" and args.profile in ("soak-x2", "mark-10m", "mark-30m", "waypoints")
    with output.open("x", encoding="utf-8", buffering=1) as record:
        def log(message):
            record.write(message + "\n")
            brief = args.action in ("observe-turn", "encoder-idle") or (args.action == "run" and args.brief)
            if brief:
                if message.startswith(("CLLIVE ", "CLLEG ", "TR ", "ZPAD ", "ZIRQ ", "ENC X1 tick=")):
                    return
                if message.startswith(("CLDRV ", "CLCFG ", "CLEND ")) and not show_driver_results:
                    return
            print(message, flush=True)
        port = serial.Serial(port=None, baudrate=115200, timeout=0.04, write_timeout=0.25, exclusive=True)
        port.dtr = port.rts = False
        port.port = DEVICE
        with port:
            port.reset_input_buffer()
            link = Link(port, log)
            if args.action == "install":
                install(link)
            elif args.action == "status":
                state(link)
                require_idle(link)
            elif args.action == "encoder-idle":
                observe_idle_encoder(link)
            elif args.action == "report":
                link.write(b"CLLOG\n")
                collect(link, 5, False)
            elif args.action == "startup-log":
                require_idle(link)
                read_startup_trace(link, state(link)[2])
            elif args.action == "return-log":
                require_idle(link)
                read_return_capture(link, state(link)[2])
            elif args.action == "observe-turn":
                observe_one_turn(link)
            elif args.action == "clear":
                require_idle(link)
                if link.command("CL CLEAR") != "CL CLEARED":
                    raise ValueError("Controller refused to clear its software motion latch.")
            else:
                challenge = args.profile if args.profile.endswith("-test") else None
                try:
                    run_series(link, job, args.jobs, args.period, challenge, trace=args.profile in ("startup", "mark-start"),
                               arm=PROFILE_ARMS.get(args.profile, "CL"))
                except (OSError, ValueError, KeyError) as exc:
                    record.write(f"REVIEW - {exc}\n")
                    raise


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("Bench session interrupted. Use report to read the retained result.")
    except (ImportError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
