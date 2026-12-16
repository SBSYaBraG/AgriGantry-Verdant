"""Exercise trial boundaries without opening a serial port or commanding hardware."""

import contextlib
import csv
import io
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import panel_jog as panel


class Mega:
    def __init__(self):
        self.position = [0, 0, 0]
        self.commands = []
        self.replies = ["PANEL_BOOT"]
        self.reset_next_move = False
        self.abort_after = None

    def pose(self, event, axis="", delta=0):
        return ",".join(map(str, ["POSE", event, axis, delta, *self.position]))

    def write(self, data):
        cmd = data.decode().strip()
        self.commands.append(cmd)
        if cmd == "?":
            self.replies.append(panel.FIRMWARE_ID)
        elif cmd == "STATUS":
            self.replies.append(self.pose("STATUS"))
        elif cmd.startswith("JOG "):
            if self.reset_next_move:
                self.replies.append("PANEL_BOOT")
            else:
                _, axis, count = cmd.split()
                self.replies.append(self.pose("START", axis, count))
                if self.abort_after is None:
                    self.position["XYZ".index(axis)] += int(count)
                    self.replies.append(self.pose("DONE", axis, count))
                else:
                    self.position["XYZ".index(axis)] += self.abort_after
                    self.replies.append("ALARM_LATCHED Z")
                    self.replies.append(self.pose("ABORT", axis, count))
        elif cmd == "!":
            self.replies.append(self.pose("STOP"))

    def readline(self):
        return ((self.replies.pop(0) + "\n").encode() if self.replies else b"")


class StartupPort:
    """A serial timeout advances the test clock without waiting on real USB."""

    def __init__(self, startup=(), replies=()):
        self.elapsed = 0
        self.incoming = list(startup)
        self.replies = iter(replies)
        self.writes = []

    def readline(self):
        self.elapsed += 0.05
        return self.incoming.pop(0) if self.incoming else b""

    def write(self, data):
        self.writes.append((self.elapsed, data))
        self.incoming.extend(next(self.replies, ()))

    def identify(self):
        with patch.object(panel.time, "monotonic", side_effect=lambda: self.elapsed):
            panel.identify(self)


class PanelIdentifyTest(unittest.TestCase):
    def test_keys_accept_both_keyboard_images_and_only_probe_the_distance_image(self):
        for identity in (panel.DISTANCE_ONLY_ID, panel.KEYBOARD_V2_ID, panel.KEYBOARD_V3_ID, panel.FIRMWARE_ID):
            port = StartupPort([b"PANEL_BOOT\n"], [[(identity + "\r\n").encode()]])
            with patch.object(panel.time, "monotonic", side_effect=lambda: port.elapsed):
                if identity == panel.DISTANCE_ONLY_ID:
                    with self.assertRaisesRegex(RuntimeError, "Upload the panel v4"):
                        panel.identify(port, require_keys=True)
                else:
                    self.assertEqual(panel.identify(port, require_keys=True), identity)
            self.assertEqual([data for _, data in port.writes], [b"?\n"])

    def test_first_write_follows_complete_boot_line_then_accepts_fragmented_id(self):
        boot = [b""] * 30 + [b"PANEL_BO", b"", b"OT\r", b"\n"]
        port = StartupPort(boot, [[b"AGRIGANTRY-", b"", b"PANEL-JOG-v1\r", b"\n"]])
        port.identify()
        self.assertEqual([data for _, data in port.writes], [b"?\n"])
        self.assertAlmostEqual(port.writes[0][0], len(boot) * 0.05)

    def test_running_sketch_without_boot_banner_gets_quiet_window_and_retry(self):
        port = StartupPort(replies=[[], [b"AGRIGANTRY-PANEL-JOG-v1\r\n"]])
        port.identify()
        self.assertEqual([data for _, data in port.writes], [b"?\n", b"?\n"])
        self.assertGreaterEqual(port.writes[0][0], 8.0)

    def test_wrong_image_partial_reply_and_silence_are_distinguishable(self):
        for port, evidence in [
            (StartupPort(replies=[[b"AGRIGANTRY-MANUAL-CAL-v1\r\n"]]), "AGRIGANTRY-MANUAL-CAL-v1"),
            (StartupPort([b"PANEL_BOOT\r\n"], [[b"AGRIGANTRY-PANEL-JOG-v1"]]), "trailing bytes b'AGRIGANTRY-"),
            (StartupPort(), "No reply reached"),
        ]:
            with self.subTest(evidence=evidence):
                with self.assertRaisesRegex(RuntimeError, evidence):
                    port.identify()
                self.assertEqual([data for _, data in port.writes], [b"?\n", b"?\n"])


class PanelTrialTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.logs = Path(directory.name) / "trials"
        self.mega = Mega()

    def console(self, *commands):
        with patch("builtins.input", side_effect=commands), contextlib.redirect_stdout(io.StringIO()):
            panel.jog_console(self.mega, self.logs)

    def traces(self):
        results = []
        for path in sorted(self.logs.glob("*.csv")):
            with path.open(newline="", encoding="utf-8") as stream:
                results.append(list(csv.DictReader(stream)))
        return results

    def test_ordinary_jog_writes_nothing(self):
        self.console("x 10", "end", "status", "quit")
        self.assertFalse(self.logs.exists())
        self.assertEqual(self.mega.position, [10, 0, 0])

    def test_two_trials_with_the_same_clock_reading_keep_both_files(self):
        trace = panel.Trace(self.logs)
        timestamp = panel.datetime.now(panel.timezone.utc)
        with patch.object(panel, "datetime") as clock, contextlib.redirect_stdout(io.StringIO()):
            clock.now.return_value = timestamp
            for label in ("first", "second"):
                trace.start()
                trace.finish("TRIAL_END", label)
        saved = sorted(self.logs.glob("*.csv"))
        self.assertEqual(len(saved), 2)
        self.assertIn("first", saved[0].read_text())
        self.assertIn("second", saved[1].read_text())

    def test_two_trials_in_one_boot_exclude_unrecorded_moves(self):
        self.console("x 10", "record", "record", "z -4", "end", "x -3",
                     "record", "y 5", "end", "z 6", "quit")
        traces = self.traces()
        self.assertEqual(len(traces), 2)
        for trace, move, baseline, final in zip(
            traces, ["JOG Z -4", "JOG Y 5"], [("10", "0", "0"), ("7", "0", "-4")],
            [("10", "0", "-4"), ("7", "5", "-4")]
        ):
            self.assertEqual(trace[0]["event"], "TRIAL_START")
            self.assertEqual(trace[-1]["event"], "TRIAL_END")
            self.assertEqual([r["message"] for r in trace if r["event"] == "COMMAND"],
                             ["STATUS", move, "STATUS"])
            poses = [tuple(r[f"{axis}_steps"] for axis in "xyz") for r in trace if r["event"] == "STATUS"]
            self.assertEqual(poses, [baseline, final])
            self.assertEqual([r["event"] for r in trace if r["event"] in ("START", "DONE")],
                             ["START", "DONE"])
            elapsed = [int(r["elapsed_ms"]) for r in trace]
            self.assertEqual(elapsed, sorted(elapsed))

    def test_reset_ends_trial_as_interrupted(self):
        self.mega.reset_next_move = True
        with self.assertRaisesRegex(RuntimeError, "reset"):
            self.console("record", "y 10")
        trace, = self.traces()
        self.assertEqual(trace[-1]["event"], "TRIAL_INTERRUPTED")
        self.assertTrue(any(r["message"] == "PANEL_BOOT" for r in trace))
        self.assertNotIn("TRIAL_END", [r["event"] for r in trace])

    def test_alarm_keeps_partial_displacement_for_review(self):
        self.mega.abort_after = -3
        self.console("record", "z -20", "end", "quit")
        trace, = self.traces()
        aborted, = [row for row in trace if row["event"] == "ABORT"]
        self.assertEqual((aborted["requested_steps"], aborted["z_steps"]), ("-20", "-3"))
        self.assertTrue(any(row["message"] == "ALARM_LATCHED Z" for row in trace))
        self.assertNotIn("DONE", [row["event"] for row in trace])

    def test_ssh_transport_preserves_lines_heartbeats_and_disconnect(self):
        echo = ("import sys\nprint('PANEL_USB_READY', flush=True)\n"
                "for line in sys.stdin.buffer:\n"
                " sys.stdout.buffer.write(line); sys.stdout.buffer.flush()")
        with subprocess.Popen([sys.executable, "-u", "-c", echo],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            port = panel.SshSerial(child)
            self.assertEqual(port.readline(3).strip(), b"PANEL_USB_READY")
            self.assertEqual(port.readline(), b"")
            for command in (b"?\n", b"HB\n", b"!\n"):
                port.write(command)
                self.assertEqual(port.readline(3), command)
            child.stdin.close()
            with self.assertRaisesRegex(RuntimeError, "closed"):
                port.readline(3)

    def test_pi_only_forwards_bytes_sent_by_each_end(self):
        laptop, pi = socket.socketpair()
        drive, usb = socket.socketpair()
        for sock in (laptop, pi, drive, usb):
            self.addCleanup(sock.close)
            sock.settimeout(2)

        class SerialEndpoint:
            in_waiting = 1
            fileno = usb.fileno
            read = usb.recv
            write = usb.sendall

        with pi.makefile("rb") as source, pi.makefile("wb") as output, laptop.makefile("rb") as replies:
            worker = threading.Thread(target=panel.relay_usb, args=(SerialEndpoint(), source, output), daemon=True)
            worker.start()
            self.assertEqual(replies.readline(), b"PANEL_USB_READY\n")
            laptop.sendall(b"?\nHB\n")
            with drive.makefile("rb") as commands:
                self.assertEqual(commands.readline(), b"?\n")
                self.assertEqual(commands.readline(), b"HB\n")
            drive.sendall(b"POSE,DONE,Y,10,0,10,0\n")
            self.assertEqual(replies.readline(), b"POSE,DONE,Y,10,0,10,0\n")
            laptop.shutdown(socket.SHUT_WR)
            worker.join(2)
            self.assertFalse(worker.is_alive())


if __name__ == "__main__":
    unittest.main()
