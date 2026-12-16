"""Check the Pi operator workflow against UART transcripts from the compiled C fixture."""

import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import encoder_bench as bench

EXE = ROOT / "build/Test16-Debug" / ("paired_x_host_test.exe" if os.name == "nt" else "paired_x_host_test")


def run_lines(scenario):
    output = subprocess.check_output([str(EXE), scenario, "--uart"], text=True)
    lines = [line for line in output.splitlines() if line]
    return lines[lines.index(bench.ACK) + 1:lines.index("END10")]


class TerminalTests(unittest.TestCase):
    def setUp(self):
        self.lines = run_lines("ten_ok")
        self.idle = "STATUS uptime_ms=120 ENA_X=0 ENA_Y=0 ENA_Z=0 ENC_X1=-3"
        self.link = Mock()
        self.link.buffer = bytearray()

    def configure(self, state=bench.READY, ack=bench.ACK):
        replies = {"STATUS": self.idle, "TEN?": state, "ARM X10": "ARMED X10 window_ms=30000", "MOVE X10": ack}
        self.link.command.side_effect = replies.get

    def test_firmware_reports(self):
        for scenario in ("ok", "index", "extra", "chatter", "drift", "thermal", "spi", "uart",
                         "link", "stop", "still", "slip", "reverse"):
            with self.subTest(scenario=scenario):
                ok, _ = bench.evidence(run_lines("ten_" + scenario), True)
                self.assertEqual(ok, scenario == "ok")

    def test_timing_and_incomplete_reports(self):
        ok, _ = bench.evidence([s for s in self.lines if s != "REV 3"], True)
        self.assertFalse(ok)
        with self.assertRaises(ValueError):
            bench.evidence([s for s in self.lines if not s.startswith("DRV X2")], True)
        bad_edge = [s.replace("INDEX 2 ab=-4500", "INDEX 2 ab=-4600") for s in self.lines]
        self.assertFalse(bench.evidence(bad_edge, True)[0])

    def test_replay_has_no_motion_writes(self):
        self.configure(bench.USED)
        with patch.object(bench, "read_run", return_value=self.lines), patch("builtins.input", side_effect=AssertionError):
            self.assertEqual(bench.session(self.link, True), 0)
        self.assertEqual([a.args[0] for a in self.link.command.call_args_list], ["STATUS", "TEN?", "STATUS"])
        self.link.write.assert_called_once_with(b"TENLOG\n")

    def test_cancelling_prompt_never_arms(self):
        self.configure()
        with patch("builtins.input", return_value=""):
            self.assertEqual(bench.session(self.link, False), 0)
        self.link.write.assert_not_called()
        self.assertNotIn("ARM X10", [a.args[0] for a in self.link.command.call_args_list])

    def test_fast_runner_requires_its_own_prompt_and_identity(self):
        fast_ready = bench.FAST.identity + " state=READY"
        self.link.command.side_effect = {"STATUS": self.idle, "TENFAST?": fast_ready}.get
        with patch("builtins.input", return_value="RUN 10"):
            self.assertEqual(bench.session(self.link, False, bench.FAST), 0)
        self.assertEqual([c.args[0] for c in self.link.command.call_args_list], ["STATUS", "TENFAST?", "STATUS"])
        self.link.write.assert_not_called()
        self.configure()
        with patch("builtins.input", side_effect=AssertionError), self.assertRaises(ValueError):
            bench.session(self.link, False, bench.FAST)

    def test_fast_replay_only_reads_the_fast_attempt(self):
        self.link.command.side_effect = {"STATUS": self.idle, "TENFAST?": bench.FAST.identity + " state=USED"}.get
        with (patch.object(bench, "read_run", return_value=[]),
              patch.object(bench, "evidence", return_value=(True, [])) as evaluate,
              patch("builtins.input", side_effect=AssertionError)):
            self.assertEqual(bench.session(self.link, True, bench.FAST), 0)
        self.link.write.assert_called_once_with(b"TENFLOG\n")
        evaluate.assert_called_once_with([], False, bench.FAST)

    def test_uncertain_ack_stops_without_retry(self):
        self.configure(ack=None)
        with patch("builtins.input", return_value="RUN 10"), patch.object(bench.time, "sleep"), self.assertRaises(ValueError):
            bench.session(self.link, False)
        self.link.write.assert_called_once_with(b"!")
        self.assertEqual([a.args[0] for a in self.link.command.call_args_list].count("MOVE X10"), 1)

    def test_ctrl_c_retrieves_stop_evidence(self):
        states = iter((bench.READY, bench.USED))
        self.link.command.side_effect = lambda cmd: (next(states) if cmd == "TEN?" else
            {"STATUS": self.idle, "ARM X10": "ARMED X10 window_ms=30000", "MOVE X10": bench.ACK}[cmd])
        with (patch("builtins.input", return_value="RUN 10"), patch.object(bench.time, "sleep"),
              patch.object(bench, "read_run", side_effect=[KeyboardInterrupt, run_lines("ten_stop")])):
            self.assertEqual(bench.session(self.link, False), 1)
        self.assertEqual([a.args[0] for a in self.link.write.call_args_list], [b"!", b"TENLOG\n"])

    def test_nonidle_refused_before_install_or_arm(self):
        self.link.command.return_value = self.idle.replace("ENA_X=0", "ENA_X=1")
        with patch.object(bench, "install", side_effect=AssertionError), self.assertRaises(ValueError):
            bench.session(self.link, True)
        self.link.command.assert_called_once_with("STATUS")

    def test_fragmented_and_coalesced_uart_lines(self):
        port = Mock(in_waiting=1)
        port.read.side_effect = [b"RE", b"V 1\r", b"\nREV 2\r\n"]
        link = bench.Link(port, lambda _: None)
        self.assertEqual(link.line(1), "REV 1")
        self.assertEqual(link.line(1), "REV 2")

    def test_live_reader_stops_renewing_after_result(self):
        self.link.line.side_effect = ["REV 1", "RESULT X10 run=STOPPED", "END10"]
        self.assertEqual(bench.read_run(self.link, True), ["REV 1", "RESULT X10 run=STOPPED"])
        self.link.write.assert_called_once_with(b"~")
        self.link.line.side_effect = ["REV 3"]
        with self.assertRaises(ValueError):
            bench.read_run(self.link, True)

    def test_install_verifies_image_and_only_probes_after_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.pyz"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("test16.elf", b"modeled target image")
            self.link.command.side_effect = ["PAIR X v=1 state=USED", bench.READY]
            def openocd(argv, cwd, **_):
                self.assertEqual(argv[-1], "program test16.elf verify reset exit")
                self.assertEqual((Path(cwd) / "test16.elf").read_bytes(), b"modeled target image")
                return subprocess.CompletedProcess(argv, 0, stdout="Verified OK")
            with (patch.object(sys, "argv", [str(path)]), patch.object(bench.time, "sleep"),
                  patch.object(bench.subprocess, "run", side_effect=openocd)):
                self.assertEqual(bench.install(self.link), bench.READY)
        self.assertEqual([c.args[0] for c in self.link.command.call_args_list], ["PAIR?", "TEN?"])

    def test_install_fast_from_used_original_checks_fast_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fast.pyz"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("test16.elf", b"fast fixture")
            ready = bench.FAST.identity + " state=READY"
            self.link.command.side_effect = ["PAIR X v=1 state=TEN_USED", bench.READY, ready]
            with (patch.object(sys, "argv", [str(path)]), patch.object(bench.time, "sleep"),
                  patch.object(bench.subprocess, "run") as flash):
                self.assertEqual(bench.install(self.link, bench.FAST), ready)
            flash.assert_called_once()
        self.assertEqual([c.args[0] for c in self.link.command.call_args_list], ["PAIR?", "TENFAST?", "TENFAST?"])
        self.link.write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
