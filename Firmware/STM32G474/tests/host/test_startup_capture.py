"""Replay live and corrupt SWD samples through the startup observer's Tcl loop."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from capture_x1_startup import SWD_CAPTURE


# Each row supplies a tick, edge count, the last two edge times, job ID,
# leg, X enable and an optional fill value for a corrupt block read.
PROBE = """
set i 0
proc init {} {}
proc shutdown {} {}
proc echo {line} { puts $line }
proc sleep {ms} {
    incr ::i
    if {$::i >= [llength $::frames]} { error "Observer exceeded replay" }
}
proc read_memory {addr width count} {
    if {$addr != 0x20000550 || $width != 32 || $count != 34} { error "Wrong block" }
    lassign [lindex $::frames $::i] tick z latest previous job leg ena fill
    if {$fill} { return [lrepeat 34 $fill] }
    set words [lrepeat 34 0]
    foreach {index value} [list 0 1 1 $z 2 $latest 3 0xffffffff 19 0xffffffff 20 $previous \
                                22 64 23 200 24 1 26 $job 28 $leg] {
        lset words $index $value
    }
    return $words
}
proc mrw {addr} {
    lassign [lindex $::frames $::i] tick z latest previous job leg ena fill
    switch -- $addr {
        0x08008f14 {return 0x20000554} 0x08008f1c {return 0x2000059c}
        0x08008f20 {return 0x2000055c} 0x08008f24 {return 0x20000558}
        0x0800a6b8 {return 0x200005a8} 0x200005b8 {return $job}
        0x20000078 {return $tick} 0x20000554 {return $z}
        0x48001414 {return [expr {$ena << 9}]}
        0x40000c24 {return 0xffffffff} 0x48000010 {return 0}
        default {error "Unexpected read at $addr"}
    }
}
"""


@unittest.skipUnless(shutil.which("tclsh"), "Tcl is required to replay OpenOCD samples")
class StartupCaptureTests(unittest.TestCase):
    def replay(self, samples):
        rows = " ".join("{" + " ".join(map(str, row)) + "}" for row in samples)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "capture.tcl"
            path.write_text("set frames {" + rows + "}\n" + PROBE + SWD_CAPTURE, encoding="utf-8")
            return subprocess.check_output(["tclsh", str(path)], text=True, timeout=5)

    def test_repeated_mark_survives_corrupt_snapshots(self):
        before = [(tick, 4, 500, 400, job, leg, ena, 0) for tick, job, leg, ena in
                  [(1314000, 1, 0, 0), (1314030, 1, 0, 0),
                   (1314060, 2, 0, 1), (1314160, 2, 1, 1)]]
        after = [(1314175, 5, 1314170, 500, 2, 1, 1, 0),
                 (1314200, 6, 1314198, 1314170, 2, 1, 1, 0),
                 (1314210, 6, 1314198, 1314170, 2, 1, 0, 0),
                 (1314370, 6, 1314198, 1314170, 2, 1, 0, 0)]
        corrupt = [(65536,) * 8, (10,) * 8, (10, 4, 500, 400, 2, 1, 1, 0),
                   (1314165, 2, 500, 400, 2, 1, 1, 0)]
        for bad in ([], corrupt):
            with self.subTest(invalid=len(bad)):
                result = self.replay(before + bad + after)
                self.assertEqual([line for line in result.splitlines() if line.startswith("CAP EDGE")],
                                 ["CAP EDGE n=5 edge_ms=1314170 ab=-1", "CAP EDGE n=6 edge_ms=1314198 ab=-1"])
                self.assertNotIn("CAP GAP", result)
                self.assertIn(f"align=1 leg1=1 lost_edges=0 rejected={len(bad)}", result)

    def test_genuine_burst_and_wrap_are_retained(self):
        samples = [(tick, 0xfffffffe, 0xfffff000, 0xffffe000, job, leg, ena, 0)
                   for tick, job, leg, ena in [(0xffffff00, 1, 0, 0), (0xffffff20, 1, 0, 0),
                                               (0xffffff40, 2, 0, 1), (0xfffffff0, 2, 1, 1)]]
        samples.extend((tick, 1, 3, 0xffffffff, 2, 1, ena, 0) for tick, ena in [(9, 1), (20, 0), (180, 0)])
        result = self.replay(samples)
        self.assertIn("CAP GAP sampled_ms=9 missed=1", result)
        self.assertIn("CAP EDGE n=0 edge_ms=4294967295 ab=-1", result)
        self.assertIn("align=1 leg1=1 lost_edges=1 rejected=0", result)
