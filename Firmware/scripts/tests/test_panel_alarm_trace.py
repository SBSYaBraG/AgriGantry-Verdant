"""Reproduce vacuum input traces and the STATUS reader without a board or SSH."""

from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock
import io
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from panel_jog import AlarmTrace, Trace
from panel_keys import KeySession


class SampledTraceTests(unittest.TestCase):
    def read(self, lines):
        trace = AlarmTrace()
        messages = []
        for line in lines.splitlines():
            message = trace.receive(("ALMTRACE," + line).split(","))
            if message:
                messages.append(message)
        return trace.display, "\n".join(messages)

    def test_known_durations_simultaneous_edges_and_repeating_pulses(self):
        summary, text = self.read(
            "WAIT,12000\nBEGIN,200,8,0,0,204\nPOINT,-5000,0\nPOINT,-4800,16\n"
            "POINT,-200,18\nPOINT,0,2\nPOINT,200,4\nPOINT,200200,0\n"
            "POINT,5000200,4\nPOINT,5200200,0\nTRIP,-4,2\nEND,12000000,0,0")
        self.assertIn("X2/D4  1 sampled HIGH interval, ~400 us wide", summary)
        self.assertIn("Y/D31  2 sampled HIGH intervals, ~200000 us wide", summary)
        self.assertIn("+200 us  X2/D4 LOW, Y/D31 HIGH", text)
        self.assertIn("-4 us  pump cutoff check saw ALM HIGH X2/D4", text)
        self.assertIn("Largest sample gap 204 us", summary)

    def test_left_and_right_censored_or_foreground_only_samples(self):
        summary, _ = self.read("BEGIN,200,4,1,0,200\nPOINT,-100,17\nPOINT,0,1\n"
                               "POINT,200,8\nPOINT,500,8\nTRIP,-4,4\nEND,12000000,8,0")
        self.assertIn("X1/D8  1 sampled HIGH interval, began HIGH", summary)
        self.assertIn("Y/D31  0 sampled HIGH intervals, HIGH at cutoff only", summary)
        self.assertIn("Z/D25  1 sampled HIGH interval, ended HIGH", summary)
        self.assertIn("rolled out", summary)
        self.assertNotIn("us wide", summary)

    def test_truncation_additional_starts_and_missing_points_are_explicit(self):
        summary, _ = self.read("BEGIN,200,1,0,17,220\nPOINT,-1,0\nEND,12000200,8,1")
        self.assertIn("17 late changes omitted", summary)
        self.assertIn("ended HIGH", summary)
        self.assertIn("1 more vacuum starts", summary)
        summary, _ = self.read("BEGIN,200,2,0,0,204\nPOINT,-200,0\nEND,12000000,0,0")
        self.assertIn("Incomplete sample data", summary)
        self.assertNotIn("sampled HIGH intervals", summary)
        summary, _ = self.read("POINT,0,1\nEND,12000000,0,0")
        self.assertIn("start of the capture is missing", summary)

    def test_timed_normal_release_has_no_false_alarm_for_the_gate(self):
        summary, text = self.read("BEGIN,200,3,0,0,200\nPOINT,-3000,0\nPOINT,-2800,16\n"
                                  "POINT,0,0\nEND,12000000,0,0")
        self.assertEqual(summary.count("0 sampled HIGH intervals"), 4)
        self.assertIn("+0 us  vacuum/D33 LOW", text)
        self.assertNotIn("cutoff check saw", text)


class InstalledFirmwareWatchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name, "opt-in")
        self.port = Mock()
        self.keys = KeySession(self.port, Trace(self.path), watch_alarms=True)
        self.keys.waiting_status = False
        self.watch = self.keys.alarm_watch
        self.out = io.StringIO()
        capture = redirect_stdout(self.out)
        capture.__enter__()
        self.addCleanup(capture.__exit__, None, None, None)

    def off(self, now=10.0):
        self.keys.receive("TOOL,OFF,VACUUM,811,0,0,0,FAULT", now)
        self.keys.receive("PUMP FAULT VACUUM | ALM HIGH X2 (D4) | ALM LATCHED none", now)

    def status(self, at, mask, latched=0):
        self.keys.receive("ALM_STATUS HIGH=fault LOW=normal", at)
        for bit, name in enumerate(self.watch.labels):
            level = "ALARM" if mask & (1 << bit) else "OK"
            latch = "YES" if latched & (1 << bit) else "no"
            self.keys.receive(f"{name}: {level} | latched={latch}", at)
        self.keys.receive("TOOL,IDLE", at)
        self.keys.receive("POSE,STATUS,,0,0,0,0", at)

    def test_samples_after_cutoff_and_counts_per_pin_without_latching_short_high(self):
        self.off()
        for idx, mask in enumerate((0, 6, 2, 0, 2)):
            t = 10 + 0.11 * idx
            self.watch.poll(self.port, t, True)
            self.watch.poll(self.port, t + 0.005, True)  # Only one outstanding query.
            self.status(t + 0.02, mask)
        self.watch.poll(self.port, 22.0, True)
        self.assertEqual(self.port.write.call_count, 5)
        self.assertTrue(all(call.args == (b"STATUS\n",) for call in self.port.write.call_args_list))
        self.assertIn("X2/D4  3/5 samples HIGH, 2 observed LOW-to-HIGH", self.watch.display)
        self.assertIn("Y/D31  1/5 samples HIGH, 1 observed LOW-to-HIGH", self.watch.display)
        self.assertIn("+0.130 s  HIGH X2/D4, Y/D31", self.out.getvalue())
        self.assertFalse(self.keys.latched)
        self.assertFalse(self.path.exists())

    def test_native_trace_supersedes_poll_and_other_shutoffs_do_not_start_poll(self):
        for line in ("TOOL,ON,VACUUM,0,0,0,0,PRESS", "TOOL,OFF,WATER,200,0,0,0,FAULT",
                     "TOOL,OFF,VACUUM,200,0,0,0,RELEASE", "VACUUM ALM trace sample_us=200 tail_ms=12000"):
            self.keys.receive(line, 10)
        self.off()
        self.watch.poll(self.port, 10.2, True)
        self.port.write.assert_not_called()

    def test_pending_reply_does_not_hide_real_latch_or_consume_operator_status(self):
        self.off()
        self.watch.poll(self.port, 10, True)
        self.keys.receive("ALARM_LATCHED X-right", 10.01)
        self.assertTrue(self.keys.latched)
        self.keys.status(10.02)
        self.status(10.04, 0, latched=2)
        self.assertTrue(self.keys.waiting_status)
        self.keys.receive("POSE,STATUS,,0,0,0,0", 10.05)
        self.assertFalse(self.keys.waiting_status)
        self.watch.poll(self.port, 10.12, idle=False)
        self.assertIn("Activity resumed", self.watch.display)

    def test_timeout_missing_axis_and_opt_in_recording(self):
        self.off()
        self.watch.poll(self.port, 10, True)
        self.watch.poll(self.port, 11.1, True)
        self.assertIn("timed out", self.watch.display)
        self.keys.trace.start()
        self.off(12)
        self.watch.poll(self.port, 12, True)
        self.keys.receive("ALM_STATUS HIGH=fault LOW=normal", 12.01)
        self.keys.receive("X-right: OK | latched=no", 12.01)
        self.keys.receive("POSE,STATUS,,0,0,0,0", 12.02)
        self.assertIn("Incomplete four-pin status", self.watch.display)
        self.keys.trace.finish("TRIAL_END")
        entry, = self.path.glob("*.csv")
        self.assertIn("ALM_WATCH_RESULT", entry.read_text())

