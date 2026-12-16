"""Capture a supervised X1 departure on the Pi with the installed Test 17 index build."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import runpy
import subprocess
import sys
import time
import zipfile


INDEX_ELF_SHA256 = "63a05ffe804df5025b669fb5a0efb61e6789cabe98aceefd538391c6ebb23034"

# Every target access below is a read. The retained ISR timestamps and positions
# survive even when two rising edges fall between consecutive SWD samples.
SWD_CAPTURE = """
init
proc signed32 {word} { return [expr {($word & 0x7fffffff) - ($word & 0x80000000)}] }
# The first two bytes of this block are encoder_initialized=1 and HAL_OK=0.
# Read them in the same transaction as the changing data to detect a fill
# value returned across unrelated words, as seen on the live probe.
proc encoder_words {} {
    set block [read_memory 0x20000550 32 34]
    if {[llength $block] != 34 || ([lindex $block 0] & 0xffff) != 1} { return {} }
    return [lrange $block 1 end]
}
if {[mrw 0x08008f14] != 0x20000554 || [mrw 0x08008f1c] != 0x2000059c ||
    [mrw 0x08008f20] != 0x2000055c || [mrw 0x08008f24] != 0x20000558 ||
    [mrw 0x0800a6b8] != 0x200005a8} { error "Target encoder/run addresses differ from the index build" }
set before [mrw 0x20000078]
sleep 30
set old_start [expr {[mrw 0x20000078] + 0}]
set elapsed [expr {($old_start - $before) & 0xffffffff}]
if {$elapsed == 0 || $elapsed >= 0x80000000 || ([mrw 0x48001414] & 0x200) != 0} {
    error "Capture needs an advancing STM32 tick and a LOW X enable command"
}
set baseline [encoder_words]
if {![llength $baseline] || [lindex $baseline 25] != [mrw 0x200005b8] ||
    [lindex $baseline 0] != [mrw 0x20000554]} { error "Inconsistent SWD baseline before arming" }
set baseline_job [expr {[lindex $baseline 25] + 0}]
set next_job [expr {($baseline_job + 1) & 0xffffffff}]
set seen [expr {[lindex $baseline 0] + 0}]
set old_phase IDLE
set old_ms [expr {[mrw 0x20000078] + 0}]
set max_gap 0
set lost 0
set rejected 0
set first_step 0
set enabled 0
set saw_align 0
set saw_leg1 0
set recent {}
set release_ms -1
echo "CAP READY next_job=$next_job z=$seen ab=[signed32 [mrw 0x40000c24]]"
while {1} {
    # Words 0..2 are the count, latest edge tick and latest raw position.
    # Words 18..19 hold the previous raw position and tick. Words 25, 27,
    # 29 and 32 are job ID, active leg, completed pulses and job origin.
    set start [expr {[mrw 0x20000078] + 0}]
    set words [encoder_words]
    if {![llength $words]} {
        incr rejected
        if {$rejected == 1} { echo "CAP REJECT inconsistent encoder memory block" }
        sleep 3
        continue
    }
    set z [expr {[lindex $words 0] + 0}]
    set job [expr {[lindex $words 25] + 0}]
    set leg [expr {[lindex $words 27] + 0}]
    set pulses [expr {[lindex $words 29] + 0}]
    set en [expr {([mrw 0x48001414] >> 9) & 1}]
    set ab [signed32 [mrw 0x40000c24]]
    set pin [expr {([mrw 0x48000010] >> 2) & 1}]
    set now [expr {[mrw 0x20000078] + 0}]
    if {$z != [mrw 0x20000554]} { sleep 2; continue }
    set gap [expr {($now - $old_ms) & 0xffffffff}]
    set added [expr {($z - $seen) & 0xffffffff}]
    set since_start [expr {($now - $old_start) & 0xffffffff}]
    set latest_age [expr {($now - [lindex $words 1]) & 0xffffffff}]
    # A genuine new event occurred between successive observations. Preserve
    # real count wraps and edge bursts, and keep bad reads out of the history.
    if {[mrw 0x08008f14] != 0x20000554 || $gap >= 0x80000000 ||
        (($start - $old_ms) & 0xffffffff) > $gap ||
        $added >= 0x80000000 || ($added > 0 && $latest_age > $since_start) ||
        ($job != $baseline_job && $job != $next_job) ||
        ($job == $next_job && ([lindex $words 21] != 64 || [lindex $words 22] != 200 ||
                               [lindex $words 23] != 1 || $leg > 2))} {
        incr rejected
        if {$rejected == 1} { echo "CAP REJECT inconsistent snapshot ms=$now z=$z job=$job leg=$leg" }
        sleep 3
        continue
    }
    set old_start $start
    set old_ms $now
    lappend recent "$now/$ab/$pin"
    set recent [lrange $recent end-7 end]
    set phase IDLE
    if {$job == $next_job} {
        if {$gap > $max_gap} { set max_gap $gap }
        if {$en} {
            set enabled 1
            if {$leg == 0} { set phase ALIGN } else { set phase LEG$leg }
            if {$leg == 0} { set saw_align 1 }
            if {$leg == 1} { set saw_leg1 1 }
        } elseif {$enabled} {
            set phase RELEASE
            if {$release_ms < 0} { set release_ms $now }
        } else { set phase PREPARE }
        echo "SAMPLE ms=$now ena=$en leg=$leg pulses=$pulses ab=$ab z_pin=$pin z=$z"
    }
    if {$phase ne $old_phase} {
        echo "CAP PHASE sampled_ms=$now phase=$phase pulses=$pulses ab=$ab origin=[signed32 [lindex $words 32]]"
        set old_phase $phase
    }
    if {$job == $next_job && $pulses > 0 && !$first_step} {
        echo "CAP STEP sampled_ms=$now confirmed=$pulses ab=$ab"
        set first_step 1
    }
    if {$added > 2} {
        incr lost [expr {$added - 2}]
        echo "CAP GAP sampled_ms=$now missed=[expr {$added - 2}]"
    }
    if {$added >= 2} {
        echo "CAP EDGE n=[expr {($z - 1) & 0xffffffff}] edge_ms=[expr {[lindex $words 19] + 0}] ab=[signed32 [lindex $words 18]]"
    }
    if {$added > 0} {
        echo "CAP EDGE n=$z edge_ms=[expr {[lindex $words 1] + 0}] ab=[signed32 [lindex $words 2]]"
        echo "CAP PATH sampled_ms/ab/z_pin=[join $recent ,]"
        set seen $z
    }
    if {$release_ms >= 0 && (($now - $release_ms) & 0xffffffff) >= 150} {
        echo "CAP END max_sample_gap_ms=$max_gap align=$saw_align leg1=$saw_leg1 lost_edges=$lost rejected=$rejected z=$z ab=$ab"
        break
    }
    sleep 3
}
shutdown
"""


def capture_messages(log_path):
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    messages = (line.removeprefix("Info : ").strip() for line in lines)
    return [line for line in messages if line.startswith("CAP ")]


@contextmanager
def capture(log_path):
    command = ["openocd", "-f", "interface/stlink.cfg", "-c", "transport select hla_swd",
               "-f", "target/stm32g4x.cfg", "-c", SWD_CAPTURE]
    with log_path.open("x", encoding="utf-8") as output:
        probe = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            deadline = time.monotonic() + 8
            while not any(line.startswith("CAP READY ") for line in capture_messages(log_path)):
                if probe.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError(f"SWD capture could not start. See {log_path}")
                time.sleep(0.05)
            if probe.poll() is not None:
                raise RuntimeError(f"SWD capture exited before the move. See {log_path}")
            print("SWD capture ready. The UART runner will ask before moving X1.", flush=True)
            yield
        finally:
            # The UART runner reports after release. Let the independent reader
            # collect the last 150 ms even when the controller stopped on INDEX.
            try:
                probe.wait(timeout=0.6)
            except subprocess.TimeoutExpired:
                probe.terminate()
                try:
                    probe.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    probe.kill()
                    probe.wait()
            summary = capture_messages(log_path)
            for line in summary:
                print(line)
            complete = any(line.startswith("CAP END ") and " align=1 leg1=1 lost_edges=0 rejected=0 " in line
                           for line in summary)
            if not complete:
                print("SWD startup trace incomplete. The STM32 reports the motion result separately over UART.")
            print(f"SWD log: {log_path}", flush=True)
        if not complete:
            raise RuntimeError("Startup evidence is incomplete. Review the SWD and UART logs.")


def main():
    package = Path.home() / "agrigantry-test17-index.pyz"
    with zipfile.ZipFile(package) as bundle:
        if hashlib.sha256(bundle.read("test17.elf")).hexdigest() != INDEX_ELF_SHA256:
            raise ValueError("This capture uses the Test 17 index-recheck ELF.")
    folder = Path.home() / "agrigantry-runs"
    folder.mkdir(exist_ok=True)
    log_path = folder / datetime.now(timezone.utc).strftime("x1-startup-%Y%m%dT%H%M%S%fZ.log")
    with capture(log_path):
        # Execute the existing foreground runner so Ctrl+C, its explicit arm
        # prompt, live heartbeats, motion limits and retained report all apply.
        original_argv = sys.argv
        try:
            sys.argv = [str(package), "run", "custom", "--steps", "64", "--pps", "200",
                        "--cycles", "1", "--brief"]
            runpy.run_path(str(package), run_name="__main__")
        finally:
            sys.argv = original_argv


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit("Startup capture interrupted.")
    except (OSError, RuntimeError, ValueError, KeyError, zipfile.BadZipFile) as error:
        raise SystemExit(str(error))
