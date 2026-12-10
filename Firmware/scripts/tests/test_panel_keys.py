"""Replay keyboard and Mega events without touching a USB port."""

import contextlib
import csv
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from panel_jog import Trace
from panel_keys import InputMode, KeySession, MOTION_KEYS, TRIAL_STAGES, read_panel_keys, run_keyboard


class KeyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.logs = Path(directory.name) / "trials"
        self.writes = []
        port = Mock()
        port.write.side_effect = lambda data: self.writes.append(data.decode().strip())
        self.keys = KeySession(port, Trace(self.logs))
        capture = contextlib.redirect_stdout(io.StringIO())
        capture.__enter__()
        self.addCleanup(capture.__exit__, None, None, None)
        self.keys.status(0)
        self.keys.receive("POSE,STATUS,,0,0,0,0", 0)
        self.keys.resume_controls()
        self.keys.update(set(), True, 0)

    def test_all_keys_start_once_and_release_without_queued_motion(self):
        for key, (axis, direction) in MOTION_KEYS.items():
            with self.subTest(key=key):
                self.writes.clear()
                self.keys.update({key}, True, 1)
                self.keys.update({key}, True, 1.01)
                self.keys.update({key}, True, 1.11)
                self.keys.receive(f"POSE,LIVE,{axis},,1,2,3", 1.12)
                self.keys.update(set(), True, 1.14)
                self.keys.update(set(), True, 1.20)
                self.assertEqual(self.writes, [f"HOLD {axis} {direction}", "HB", "RELEASE"])
                self.keys.receive(f"POSE,DONE,{axis},,1,2,3", 1.3)
                self.keys.update(set(), True, 1.35)
        self.assertFalse(self.logs.exists())

    def test_focus_chord_and_brake_each_require_fresh_press(self):
        for conflicting, focused in [(set(), False), ({"W", "D"}, True), ({"W", "Space"}, True)]:
            self.writes.clear()
            self.keys.update({"W"}, True, 1)
            self.keys.update(conflicting, focused, 1.1)
            self.keys.receive("POSE,DONE,Z,,0,0,9", 1.2)
            self.keys.update({"W"}, True, 1.21)
            self.keys.update({"W"}, True, 1.31)
            self.keys.resume_controls()
            self.keys.update(set(), True, 1.4)
            self.assertEqual(self.writes, ["HOLD Z 1", "RELEASE"])

    def test_focus_gained_with_a_key_down_does_not_start_motion(self):
        self.keys.update(set(), False, 0.1)
        self.keys.update({"A"}, True, 0.2)
        self.keys.update({"A"}, True, 0.4)
        self.assertEqual(self.writes, ["STATUS"])
        self.keys.update(set(), True, 0.5)
        self.keys.update({"A"}, True, 0.6)
        self.assertEqual(self.writes, ["STATUS"])
        self.keys.resume_controls()
        self.keys.update({"A"}, True, 0.7)
        self.keys.update(set(), True, 0.8)
        self.assertEqual(self.writes, ["STATUS"])
        self.keys.update({"A"}, True, 0.9)
        self.assertEqual(self.writes[-1], "HOLD X -1")

    def test_background_and_pause_skip_windows_key_sampling(self):
        foreground = Mock(return_value=False)
        key_state = Mock(side_effect=lambda vk: 0x8000 if vk == ord("D") else 0)
        self.assertEqual(read_panel_keys(foreground, key_state, False), (set(), False))
        foreground.return_value = True
        self.assertEqual(read_panel_keys(foreground, key_state, True), (set(), True))
        key_state.assert_not_called()
        self.assertEqual(read_panel_keys(foreground, key_state, False), ({"D"}, True))
        foreground.side_effect = [True, False]
        self.assertEqual(read_panel_keys(foreground, key_state, False), (set(), False))

    def test_pause_cancels_sequence_and_preserves_live_references_and_recording(self):
        s = self.keys
        for name in ("KEYS_XYZ", "SEEDER_PICKUP", "HOME_ALL"):
            s.receive("CAP " + name, 0)
        for axis in "XYZ":
            s.receive(f"RANGE,{axis},READY,-10000,10000", 0)
        s.receive("SEEDER_DOCK,READY,6430,-1700,-6300", 0)
        s.receive("SEED_POINT,READY,4900,160,-5900", 0)
        s.trace.start()
        self.addCleanup(s.trace.finish, "TEST_END")
        s.start_seeder(0.03)
        s.receive("POSE,START,SEEDER,,0,0,0", 0.04)
        s.pause_controls(0.05)
        self.assertEqual(self.writes[-1], "RELEASE")
        s.receive("POSE,CANCELLED,SEEDER,,100,-50,0", 0.08)
        sent = self.writes.copy()
        for focused in (True, False, True):
            s.update({"D", "F", "V", "O", "L", "R", "T", "P"}, focused, 0.10)
            s.position("X", 0, True, 0.11)
            s.home_all(0.12)
            s.start_seeder(0.13)
            s.mark_stage("Seed dropped", 0.14)
        self.assertEqual(self.writes, sent)
        self.assertEqual(s.input_mode, InputMode.PAUSED)
        self.assertTrue(s.trace.recording)
        self.assertEqual(s.trace.stage, "")
        self.assertTrue(s.ranges_ready())
        self.assertEqual(s.seeder_dock, (6430, -1700, -6300))
        self.assertEqual(s.seed_pickup, (4900, 160, -5900))
        s.resume_controls()
        s.update({"O", "F", "V", "R"}, True, 0.2)
        s.update({"F"}, True, 0.24)
        s.update(set(), True, 0.3)
        self.assertEqual(self.writes, sent)
        s.update({"D"}, True, 0.4)
        self.assertEqual(self.writes[-1], "KEYS +00")

    @unittest.skipUnless(sys.platform == "win32", "The keyboard panel runs on Windows.")
    def test_titlebar_close_keeps_same_session_until_end_session_button(self):
        import tkinter as tk
        from tkinter import ttk

        window = tk.Tk()
        window.withdraw()
        s = self.keys

        def exercise_window():
            s.receive("POSE,STATUS,,0,10,20,30", 0)
            s.receive("CAP KEYS_XYZ", 0)
            for axis in "XYZ":
                s.receive(f"RANGE,{axis},READY,0,100", 0)
            s.receive("SEEDER_DOCK,READY,10,20,30", 0)
            s.receive("SEED_POINT,READY,40,50,60", 0)
            s.trace.start()
            s.update({"D", "V"}, True, 0.01)
            s.receive("TOOL,ARMED,VACUUM,0,10,20,30,SELECT", 0.02)
            s.update({"D"}, True, 0.03)
            s.update({"D", "F"}, True, 0.04)
            s.receive("TOOL,ON,VACUUM,0,10,20,30,PRESS", 0.05)
            self.assertEqual(s.pump.phase, "on")
            self.writes.clear()

            close = window.protocol("WM_DELETE_WINDOW")
            window.tk.call(close)
            minimize.assert_called_once()
            self.assertEqual(self.writes, ["PUMP OFF", "KEYS 000"])
            s.receive("KEYS,000,0,12,20,30", 0.06)
            s.receive("TOOL,OFF,VACUUM,20,12,20,30,RELEASE", 0.07)
            window.tk.call(close)
            s.update({"D", "F"}, True, 0.08)
            self.assertEqual(s.input_mode, InputMode.PAUSED)
            self.assertEqual(self.writes, ["PUMP OFF", "KEYS 000"])
            self.assertEqual(s.pose, (12, 20, 30))
            self.assertTrue(s.ranges_ready() and s.trace.recording)
            self.assertEqual(s.seeder_dock, (10, 20, 30))
            self.assertEqual(s.seed_pickup, (40, 50, 60))

            frame, = window.winfo_children()
            header, = frame.grid_slaves(row=0, column=0)
            end_session, = (w for w in header.winfo_children()
                            if isinstance(w, ttk.Button) and w["text"] == "End session")
            end_session.invoke()
            self.assertFalse(window.tk.call("info", "commands", "."))

        try:
            with (patch.object(tk, "Tk", return_value=window), patch("panel_keys.KeySession", return_value=s),
                  patch.object(window, "iconify") as minimize, patch.object(window, "mainloop", exercise_window)):
                run_keyboard(s.port, s.trace)
        finally:
            if window.tk.call("info", "commands", "."):
                window.destroy()
        self.assertFalse(s.trace.recording)

    def test_chords_aliases_and_opposites_release_only_their_own_axis(self):
        self.keys.receive("CAP KEYS_XYZ", 0)
        self.writes.clear()
        for i, chord in enumerate(({"D", "Right"}, {"D", "Right", "W", "Up"},
                                   {"A", "D", "Right", "Up"}, {"A", "Right", "Up"},
                                   {"A", "Right"}, {"Right"}, set())):
            self.keys.update(chord, True, i * 0.02 + 0.01)
        self.assertEqual(self.writes, ["KEYS ++0", "KEYS +++", "KEYS 0++", "KEYS -++",
                                       "KEYS -+0", "KEYS 0+0", "KEYS 000"])
        self.keys.receive("KEYS,0+0,3,10,20,30", 0.15)  # Queued before the release.
        self.keys.receive("KEYS,000,2,12,24,30", 0.16)
        self.assertTrue(self.keys.moving)
        self.keys.update(set(), True, 0.26)
        self.assertEqual(self.writes[-1], "KEYS 000")
        self.keys.receive("KEYS,000,0,12,25,30", 0.27)
        self.assertFalse(self.keys.moving)
        self.assertEqual(self.keys.pose, (12, 25, 30))
        self.assertFalse(self.logs.exists())

    def test_pump_selection_start_and_release_while_chord_is_held(self):
        self.keys.receive("CAP KEYS_XYZ", 0)
        self.writes.clear()
        self.keys.update({"D", "Right"}, True, 0.01)
        self.keys.update({"D", "Right", "V"}, True, 0.02)
        self.keys.receive("TOOL,ARMED,VACUUM,0,0,0,0,SELECT", 0.03)
        self.keys.update({"D", "Right"}, True, 0.04)
        self.keys.update({"D", "Right", "F"}, True, 0.05)
        self.keys.receive("TOOL,ON,VACUUM,0,0,0,0,PRESS", 0.06)
        self.keys.update({"Right", "W", "F"}, True, 0.07)
        self.keys.update({"Right", "W"}, True, 0.08)
        self.keys.receive("TOOL,OFF,VACUUM,30,0,0,0,RELEASE", 0.09)
        self.assertEqual(self.writes, ["KEYS ++0", "PUMP ARM VACUUM", "PUMP ON VACUUM",
                                       "KEYS 0++", "PUMP OFF"])
        self.assertEqual(self.keys.key_vector, "0++")

    def test_focus_loss_brakes_every_axis_and_requires_fresh_keys(self):
        self.keys.receive("CAP KEYS_XYZ", 0)
        self.select_vacuum()
        self.keys.update({"F", "D", "Right", "W"}, True, 1.04)
        self.keys.receive("TOOL,ON,VACUUM,0,0,0,0,PRESS", 1.05)
        self.keys.update(set(), False, 1.07)
        self.assertEqual(self.writes[-2:], ["PUMP OFF", "KEYS 000"])
        self.keys.receive("TOOL,OFF,VACUUM,30,0,0,0,RELEASE", 1.08)
        self.keys.receive("KEYS,000,0,1,1,1", 1.09)
        self.keys.update({"F", "D", "Right", "W"}, True, 1.1)
        self.assertEqual(self.writes[-1], "KEYS 000")
        self.keys.resume_controls()
        self.keys.update(set(), True, 1.12)
        self.keys.update({"W", "D"}, True, 1.13)
        self.assertEqual(self.writes[-1], "KEYS +0+")
        self.assertIsNone(self.keys.pump.tool)

    def test_stale_reply_does_not_extend_new_chord_timeout(self):
        self.keys.receive("CAP KEYS_XYZ", 0)
        self.keys.update({"D", "W"}, True, 0.01)
        self.keys.receive("KEYS,+0+,5,0,0,0", 0.03)
        self.keys.update({"W"}, True, 0.04)
        self.keys.receive("KEYS,+0+,5,10,0,10", 0.60)
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            self.keys.update({"W"}, True, 0.70)

    def test_recorded_chord_keeps_xyz_and_final_braking_counts(self):
        self.keys.receive("CAP KEYS_XYZ", 0)
        self.keys.update({"R"}, True, 0.01)
        self.keys.receive("POSE,STATUS,,0,0,0,0", 0.02)
        self.keys.update({"D", "Right"}, True, 0.03)
        self.keys.receive("KEYS,++0,3,5,4,0", 0.04)
        self.keys.update(set(), True, 0.05)
        self.keys.receive("KEYS,000,3,7,6,0", 0.06)
        self.keys.receive("KEYS,000,0,8,7,0", 0.08)
        self.keys.update({"R"}, True, 0.09)
        self.keys.receive("POSE,STATUS,,0,8,7,0", 0.10)
        path, = self.logs.glob("*.csv")
        with path.open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual([(r["event"], r["x_steps"], r["y_steps"], r["z_steps"]) for r in rows
                          if r["event"] in ("LIVE", "DONE")],
                         [("LIVE", "5", "4", "0"), ("LIVE", "7", "6", "0"),
                          ("LIVE", "8", "7", "0"), ("DONE", "8", "7", "0")])

    def test_release_packets_cover_full_speed_braking_even_if_focus_or_keys_change(self):
        self.keys.update({"D"}, True, 1)
        self.keys.update(set(), False, 1.1)
        for i in range(1, 11):
            self.keys.update({"D"} if i % 2 else {"Space"}, bool(i % 2), 1.1 + i * 0.11)
        self.assertEqual(self.writes, ["STATUS", "HOLD X 1"] + ["RELEASE"] * 11)
        self.keys.receive("POSE,DONE,X,,1250,0,0", 2.21)
        self.keys.update({"D"}, True, 2.4)
        self.assertEqual(self.writes.count("HOLD X 1"), 1)
        self.assertFalse(self.logs.exists())

    def test_braking_has_an_absolute_timeout_and_emergency_suppresses_release_retries(self):
        self.keys.update({"D"}, True, 1)
        self.keys.update(set(), True, 1.2)
        for instant in (1.4, 1.8, 2.0, 2.6, 3.1):
            self.keys.receive("POSE,LIVE,X,,5,0,0", instant)
            self.keys.update(set(), True, instant)
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            self.keys.update(set(), True, 3.21)
        self.keys.emergency(3.22)
        self.keys.update(set(), False, 3.5)
        self.assertEqual(self.writes[-1], "!")

    def test_estop_and_drive_alarm_require_deliberate_clear(self):
        self.keys.update({"Right"}, True, 1)
        self.keys.update({"Esc", "Right"}, True, 1.1)
        self.assertEqual(self.writes[-1], "!")
        self.keys.receive("POSE,ABORT,Y,,0,7,0", 1.11)
        self.keys.receive("POSE,STOP,,0,0,7,0", 1.12)
        self.keys.update(set(), True, 1.2)
        self.keys.update({"Right"}, True, 1.21)
        self.assertEqual(self.writes.count("HOLD Y 1"), 1)
        self.keys.update(set(), True, 1.3)
        self.keys.update({"L"}, True, 1.4)
        self.keys.receive("CLEAR_REJECTED: ALM input is still HIGH", 1.41)
        self.keys.receive("POSE,STATUS,,0,0,7,0", 1.42)
        self.assertTrue(self.keys.latched)
        self.keys.update(set(), True, 1.5)
        self.keys.update({"L"}, True, 1.6)
        self.keys.receive("EMERGENCY_CLEARED: drivers remain disabled", 1.61)
        self.keys.receive("POSE,STATUS,,0,0,7,0", 1.62)
        self.keys.update(set(), True, 1.7)
        self.keys.update({"A"}, True, 1.8)
        self.keys.receive("ALARM_LATCHED Z", 1.81)
        self.assertTrue(self.keys.latched)
        self.assertEqual(self.writes[-1], "RELEASE")

    def test_silence_or_board_reset_ends_session_without_resending_hold(self):
        self.keys.update({"D"}, True, 1)
        self.keys.update({"D"}, True, 1.15)
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            self.keys.update({"D"}, True, 1.62)
        with self.assertRaisesRegex(RuntimeError, "reset"):
            self.keys.receive("PANEL_BOOT", 2)
        self.assertEqual(self.writes.count("HOLD X 1"), 1)

    def test_recording_captures_only_selected_trial_and_final_position(self):
        self.keys.update({"R"}, True, 1)
        self.keys.receive("POSE,STATUS,,0,0,12,0", 1.01)
        self.keys.update(set(), True, 1.02)
        self.keys.update({"Right"}, True, 1.1)
        self.keys.receive("POSE,START,Y,,0,12,0", 1.11)
        self.keys.receive("POSE,LIVE,Y,,0,32,0", 1.4)
        self.keys.update(set(), True, 1.41)
        self.keys.receive("POSE,DONE,Y,,0,38,0", 1.5)
        self.keys.update(set(), True, 1.51)
        self.keys.update({"R"}, True, 1.6)
        self.keys.receive("POSE,STATUS,,0,0,38,0", 1.61)
        path, = self.logs.glob("*.csv")
        with path.open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual((rows[0]["event"], rows[-1]["event"]), ("TRIAL_START", "TRIAL_END"))
        self.assertEqual([(r["event"], r["y_steps"]) for r in rows if r["event"] in ("START","LIVE","DONE")],
                         [("START", "12"), ("LIVE", "32"), ("DONE", "38")])
        self.assertFalse(self.keys.trace.recording)

    def test_operator_stages_stamp_motion_and_tools_without_sending_commands(self):
        seeder = TRIAL_STAGES["Seeder"]
        self.keys.mark_stage(seeder[0], 0.01)
        self.assertFalse(self.logs.exists())
        self.keys.receive("CAP KEYS_XYZ", 0.02)
        self.keys.update({"R"}, True, 0.03)
        self.keys.receive("POSE,STATUS,,0,15,16,17", 0.04)
        self.keys.update({"D", "Right"}, True, 0.05)
        self.keys.receive("KEYS,++0,3,50,51,17", 0.06)
        before = list(self.writes)
        self.keys.mark_stage(seeder[0], 0.08)
        self.keys.receive("KEYS,++0,3,52,53,17", 0.10)
        self.keys.mark_stage(seeder[1], 0.12)
        # Revisit a previous stage, then switch tool without closing the CSV.
        self.keys.mark_stage(seeder[0], 0.13)
        self.keys.receive("TOOL,ON,VACUUM,0,56,57,17,PRESS", 0.14)
        self.keys.mark_stage(seeder[4], 0.16)
        self.keys.receive("TOOL,OFF,VACUUM,50,58,61,16,RELEASE", 0.18)
        self.keys.mark_stage(TRIAL_STAGES["Water"][0], 0.19)
        self.assertEqual(self.writes, before)
        self.assertEqual(self.keys.key_vector, "++0")
        self.keys.update(set(), True, 0.20)
        self.keys.receive("KEYS,000,0,58,61,16", 0.21)
        self.keys.update({"R"}, True, 0.22)
        self.keys.mark_stage(seeder[-1], 0.23)
        self.keys.receive("POSE,STATUS,,0,58,61,16", 0.24)
        self.assertEqual(self.keys.trace.stage, "")
        with next(self.logs.glob("*.csv")).open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        marks = [row for row in rows if row["event"] == "STAGE"]
        self.assertEqual([row["stage"] for row in marks], [seeder[0], seeder[1], seeder[0], seeder[4],
                                                          TRIAL_STAGES["Water"][0]])
        self.assertEqual((marks[0]["x_steps"], marks[0]["y_steps"], marks[0]["pose_age_ms"]), ("50", "51", "20"))
        self.assertEqual((marks[3]["x_steps"], marks[3]["pose_age_ms"]), ("56", "20"))
        self.assertEqual([row["stage"] for row in rows if row["event"] == "PUMP_OFF"], [seeder[4]])
        self.assertEqual(rows[-1]["event"], "TRIAL_END")
        self.keys.trace.start()
        self.keys.pose = self.keys.pose_received_at = None
        self.keys.mark_stage(seeder[0], 1.0)
        self.keys.trace.finish("TRIAL_END")
        with sorted(self.logs.glob("*.csv"))[-1].open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(rows[0]["stage"], "")
        self.assertTrue(all(rows[1][field] == "" for field in ("x_steps", "y_steps", "z_steps", "pose_age_ms")))

    def select_vacuum(self):
        self.keys.update({"V"}, True, 1)
        self.keys.receive("TOOL,ARMED,VACUUM,0,0,0,0,SELECT", 1.01)
        self.keys.update(set(), True, 1.02)

    def enable_filtered_travel(self):
        self.keys.receive("CAP KEYS_XYZ", 0.01)
        self.keys.receive("CAP VACUUM_TRAVEL", 0.01)
        self.keys.receive("VACUUM_TEST,OFF,STATUS", 0.02)
        self.assertIsNone(self.keys.vacuum_test)
        self.keys.receive("VACUUM_FILTER,OFF,STATUS", 0.02)
        self.keys.update(set(), True, 0.03)
        self.keys.update({"T"}, True, 0.04)
        self.assertEqual(self.writes[-1], "VACUUM_FILTER ON")
        self.keys.receive("VACUUM_FILTER,ON,SET", 0.05)
        self.keys.update(set(), True, 0.06)

    def test_tap_vacuum_carry_and_drop_during_three_axis_jog(self):
        self.enable_filtered_travel()
        self.select_vacuum()
        self.keys.update({"F"}, True, 1.04)
        self.keys.receive("TOOL,ON,VACUUM,0,0,0,0,PRESS", 1.05)
        self.keys.update({"F"}, True, 1.06)
        self.keys.update(set(), True, 1.08)
        self.keys.update(set(), True, 1.16)
        self.keys.receive("TOOL,ACK", 1.17)
        self.assertEqual(self.writes[-1], "PUMP KEEP")
        self.keys.update({"D", "Right", "W"}, True, 1.18)
        self.keys.receive("KEYS,+++,7,10,11,12", 1.19)
        self.keys.update({"D", "Right", "W", "F"}, True, 1.20)
        self.keys.update({"D", "Right", "W", "F"}, True, 1.22)
        self.assertEqual(self.writes[-2:], ["KEYS +++", "PUMP OFF"])
        self.keys.receive("TOOL,OFF,VACUUM,160,10,11,12,RELEASE", 1.23)
        self.keys.update({"D", "Right"}, True, 1.24)
        self.keys.update({"D", "Right", "F"}, True, 1.25)
        self.assertEqual(self.writes[-1], "KEYS ++0")
        self.assertEqual(self.writes.count("PUMP ON VACUUM"), 1)
        self.assertFalse(self.logs.exists())

    def test_second_tap_before_on_ack_cancels_without_rearming(self):
        self.keys.receive("CAP VACUUM_TRAVEL", 0.2)
        self.select_vacuum()
        self.keys.update({"F"}, True, 1.04)
        self.keys.update(set(), True, 1.05)
        self.keys.update({"F"}, True, 1.06)
        self.keys.receive("TOOL,ON,VACUUM,0,0,0,0,PRESS", 1.07)
        self.assertEqual(self.keys.pump.phase, "stopping")
        self.keys.receive("TOOL,OFF,VACUUM,20,0,0,0,RELEASE", 1.08)
        self.keys.update(set(), True, 1.09)
        self.keys.update({"F"}, True, 1.10)
        self.assertEqual(self.writes, ["STATUS", "PUMP ARM VACUUM", "PUMP ON VACUUM", "PUMP OFF"])

    def test_filtered_water_releases_immediately(self):
        self.enable_filtered_travel()
        self.keys.update({"H"}, True, 1.00)
        self.keys.receive("TOOL,ARMED,WATER,0,0,0,0,SELECT", 1.01)
        self.keys.update(set(), True, 1.02)
        self.keys.update({"F", "W"}, True, 1.03)
        self.keys.receive("TOOL,ON,WATER,0,0,0,0,PRESS", 1.04)
        self.keys.update({"W"}, True, 1.05)
        self.assertEqual(self.writes[-3:], ["PUMP ON WATER", "KEYS 00+", "PUMP OFF"])

    def test_deferred_axis_ack_tracks_current_intent_and_never_queues_released_axis(self):
        self.enable_filtered_travel()
        self.keys.update({"D", "W"}, True, 1.01)
        self.keys.receive("KEYS_WAIT,+0+,+00,1,20,0,0", 1.55)
        self.assertEqual(self.keys.deferred_axes, "Z")
        self.keys.update({"D", "W"}, True, 1.72)
        self.assertEqual(self.writes[-1], "KEYS +0+")
        self.keys.update({"D"}, True, 1.73)
        self.keys.receive("KEYS_WAIT,+0+,+00,1,30,0,0", 1.74)
        self.assertEqual(self.keys.deferred_axes, "")
        self.keys.receive("KEYS,+00,1,35,0,0", 1.75)
        self.keys.update({"D"}, True, 1.86)
        self.assertEqual(self.writes[-1], "KEYS +00")

    def test_filtered_vacuum_stops_on_focus_loss_or_brake_without_f_held(self):
        self.enable_filtered_travel()
        for down, focused in [(set(), False), ({"Space"}, True)]:
            self.select_vacuum()
            self.keys.update({"F"}, True, 1.04)
            self.keys.receive("TOOL,ON,VACUUM,0,0,0,0,PRESS", 1.05)
            self.keys.update({"W"}, True, 1.06)
            self.keys.update(down, focused, 1.07)
            self.assertEqual(self.writes[-2:], ["PUMP OFF", "KEYS 000"])
            self.keys.receive("TOOL,OFF,VACUUM,30,0,0,0,RELEASE", 1.08)
            self.keys.receive("KEYS,000,0,0,0,0", 1.09)
            self.keys.resume_controls()
            self.keys.update(set(), True, 1.10)

    def test_filtered_alarm_stops_active_carry_and_requires_fresh_selection(self):
        self.enable_filtered_travel()
        self.select_vacuum()
        self.keys.update({"F"}, True, 1.04)
        self.keys.receive("TOOL,ON,VACUUM,0,0,0,0,PRESS", 1.05)
        self.keys.update({"W"}, True, 1.06)
        self.keys.receive("X-right: ALARM | latched=no", 1.07)
        self.assertFalse(self.keys.latched)
        self.keys.receive("ALARM_LATCHED X-right", 1.08)
        self.assertTrue(self.keys.latched)
        self.assertEqual(self.writes[-1], "PUMP OFF")
        self.keys.receive("TOOL,OFF,VACUUM,40,0,0,0,FAULT", 1.09)
        self.keys.receive("POSE,ABORT,KEYS,0,0,0,0", 1.09)
        self.keys.update(set(), True, 1.10)
        self.keys.update({"F", "W"}, True, 1.12)
        self.assertEqual(self.writes.count("KEYS 00+"), 1)
        self.keys.update(set(), True, 1.14)
        self.keys.update({"L"}, True, 1.16)
        self.keys.receive("EMERGENCY_CLEARED: drivers remain disabled", 1.17)
        self.keys.receive("POSE,STATUS,,0,0,0,0", 1.18)
        self.keys.update({"F"}, True, 1.19)
        self.assertEqual(self.writes.count("PUMP ON VACUUM"), 1)

    def test_pump_needs_two_separate_key_presses_and_board_ack(self):
        self.keys.update({"F"}, True, 0.1)
        self.keys.update({"V", "F"}, True, 0.2)
        self.keys.update({"F"}, True, 0.3)
        self.keys.update(set(), True, 0.4)
        self.assertEqual(self.writes, ["STATUS"])
        self.keys.update({"H"}, True, 0.5)
        self.keys.update(set(), True, 0.51)
        self.keys.update({"F"}, True, 0.52)  # Before ARM was confirmed.
        self.keys.receive("TOOL,ARMED,WATER,0,0,0,0,SELECT", 0.53)
        self.keys.update({"F"}, True, 0.54)
        self.assertNotIn("PUMP ON WATER", self.writes)
        self.keys.update(set(), True, 0.55)
        self.keys.update({"F"}, True, 0.56)
        self.assertEqual(self.writes[-1], "PUMP ON WATER")
        self.keys.update(set(), True, 0.57)  # Released even before ON reply.
        self.keys.receive("TOOL,ON,WATER,0,0,0,0,PRESS", 0.58)
        self.keys.update({"F"}, True, 0.70)
        self.assertEqual(self.writes[-2:], ["PUMP OFF", "PUMP OFF"])
        self.keys.receive("TOOL,OFF,WATER,11,0,0,0,RELEASE", 0.71)
        self.keys.update(set(), True, 0.72)
        self.keys.update({"F"}, True, 0.73)
        self.assertEqual(self.writes.count("PUMP ON WATER"), 1)
        self.assertFalse(self.logs.exists())

    def test_test_toggle_needs_firmware_support_ack_and_a_new_key_press(self):
        self.keys.update({"T"}, True, 0.10)
        self.assertEqual(self.writes, ["STATUS"])
        self.keys.update(set(), True, 0.11)
        self.keys.receive("VACUUM_TEST,OFF,STATUS", 0.20)
        self.keys.update(set(), True, 0.21)
        self.keys.update({"T"}, True, 0.30)
        self.keys.update({"T"}, True, 0.31)
        self.keys.toggle_vacuum_test(0.32)
        self.assertFalse(self.keys.vacuum_test)
        self.keys.receive("VACUUM_TEST,OFF,STATUS", 0.33)  # Earlier poll is not a command ack.
        self.assertIsNotNone(self.keys.test_reply_deadline)
        self.keys.receive("VACUUM_TEST,ON,SET", 0.35)
        self.keys.update({"T"}, True, 0.36)
        self.keys.update(set(), True, 0.40)
        self.assertEqual(self.writes, ["STATUS", "VACUUM_TEST ON"])
        self.keys.update({"T"}, True, 0.50)
        self.keys.receive("VACUUM_TEST,OFF,SET", 0.51)
        self.assertFalse(self.keys.vacuum_test)
        self.assertEqual(self.writes[-1], "VACUUM_TEST OFF")

    def test_stationary_test_keeps_vacuum_lease_on_drive_alarm_and_stops_on_release(self):
        self.keys.receive("VACUUM_TEST,ON,SET", 0.10)
        self.keys.update(set(), True, 0.11)
        self.keys.update({"H"}, True, 0.2)
        self.keys.update(set(), True, 0.21)
        self.keys.update({"W"}, True, 0.3)
        self.keys.position("Z", 0, True, 0.32)
        self.keys.update(set(), True, 0.4)
        self.select_vacuum()
        self.keys.update({"F"}, True, 1.04)
        self.keys.receive("TOOL,ON,VACUUM,0,0,0,0,PRESS", 1.05)
        self.keys.receive("ALARM_LATCHED X-right", 1.06)
        self.assertTrue(self.keys.latched)
        self.keys.update({"F", "D"}, True, 1.15)
        self.keys.receive("TOOL,ACK", 1.16)
        self.keys.update({"F"}, True, 1.28)
        self.assertEqual(self.writes, ["STATUS", "PUMP ARM VACUUM", "PUMP ON VACUUM",
                                       "PUMP KEEP", "PUMP KEEP"])
        self.keys.update(set(), True, 1.32)
        self.assertEqual(self.writes[-1], "PUMP OFF")
        self.keys.receive("TOOL,OFF,VACUUM,280,0,0,0,RELEASE", 1.33)
        result = "VACUUM TEST gate_ms=280 | ALM HIGH seen X2 (D4) | ALM latched at end X2 (D4)"
        self.keys.receive(result, 1.34)
        self.assertTrue(self.keys.vacuum_test)
        self.assertEqual(self.keys.pump.last_test_result, result)
        self.keys.update({"V"}, True, 1.40)
        self.assertEqual(self.writes[-1], "PUMP ARM VACUUM")

    def test_vacuum_test_never_suppresses_operator_stop_or_focus_loss(self):
        self.keys.receive("VACUUM_TEST,ON,SET", 0.1)
        self.keys.update(set(), True, 0.11)
        self.select_vacuum()
        self.keys.update({"F"}, True, 1.04)
        self.keys.receive("TOOL,ON,VACUUM,0,0,0,0,PRESS", 1.05)
        self.keys.receive("ALARM_LATCHED Y", 1.06)
        self.keys.update({"F"}, False, 1.07)
        self.assertEqual(self.writes[-1], "PUMP OFF")
        self.keys.update({"Esc", "F"}, True, 1.08)
        self.assertEqual(self.writes[-1], "PUMP OFF")
        self.keys.emergency(1.085)  # The red Stop button works even when keys are paused.
        self.assertEqual(self.writes[-1], "!")
        self.keys.receive("VACUUM_TEST,OFF,STOP", 1.09)
        self.assertFalse(self.keys.vacuum_test)

    def test_mode_rejection_timeout_and_toggle_off_during_hold(self):
        self.keys.receive("VACUUM_TEST,OFF,STATUS", 0.1)
        self.keys.update(set(), True, 0.11)
        self.keys.toggle_vacuum_test(0.2)
        self.keys.receive("VACUUM_TEST,OFF,REJECTED", 0.22)
        self.assertFalse(self.keys.vacuum_test)
        self.assertIn("declined", self.keys.notice)
        self.keys.toggle_vacuum_test(0.30)
        with self.assertRaisesRegex(RuntimeError, "did not confirm"):
            self.keys.update(set(), True, 1.31)
        self.keys.receive("VACUUM_TEST,ON,SET", 2)
        self.keys.update(set(), True, 2.01)
        self.keys.pump.tool = "VACUUM"
        self.keys.pump.phase = "on"
        self.keys.pump.deadline = self.keys.pump.next_packet = 3
        self.keys.update({"F", "T"}, True, 2.1)
        self.assertEqual(self.writes[-1], "VACUUM_TEST OFF")
        self.keys.receive("TOOL,OFF,VACUUM,100,0,0,0,TEST_EXIT", 2.11)
        self.keys.receive("VACUUM_TEST,OFF,SET", 2.12)
        self.keys.update({"F"}, True, 2.14)
        self.assertNotIn("PUMP ON VACUUM", self.writes)

    def test_vacuum_can_span_two_manual_axes_and_turn_off_while_moving(self):
        self.select_vacuum()
        self.keys.update({"F"}, True, 1.04)
        self.keys.receive("TOOL,ON,VACUUM,0,0,0,0,PRESS", 1.05)
        self.keys.update({"F", "W"}, True, 1.07)
        self.keys.update({"F"}, True, 1.18)
        self.keys.receive("POSE,DONE,Z,,0,0,5", 1.19)
        self.keys.update({"F"}, True, 1.20)
        self.keys.update({"F", "D"}, True, 1.22)
        self.keys.update({"D"}, True, 1.23)
        self.assertIn("HOLD Z 1", self.writes)
        self.assertIn("HOLD X 1", self.writes)
        self.assertEqual(self.writes.count("PUMP ON VACUUM"), 1)
        self.assertEqual(self.writes[-1], "PUMP OFF")
        self.assertEqual(self.keys.active_key, "D")

    def test_transient_alarms_are_visible_in_terminal_and_window_after_idle_status(self):
        self.select_vacuum()
        self.keys.update({"F"}, True, 1.04)
        self.keys.receive("TOOL,ON,VACUUM,0,0,0,0,PRESS", 1.05)
        fault = "PUMP FAULT VACUUM | ALM HIGH X1 (D8) + Y (D31) | ALM LATCHED none"
        with contextlib.redirect_stdout(io.StringIO()) as terminal:
            self.keys.receive("TOOL,OFF,VACUUM,206,0,0,0,FAULT", 1.26)
            self.keys.receive(fault, 1.26)
            self.keys.receive("TOOL,IDLE", 1.27)
            self.keys.receive("POSE,STATUS,,0,0,0,0", 1.28)
            self.keys.update({"F"}, True, 1.38)
        self.assertIn(fault, terminal.getvalue().splitlines())
        self.assertEqual(self.keys.pump.last_fault, fault)
        self.assertFalse(self.keys.latched)
        self.assertIsNone(self.keys.pump.tool)
        self.assertEqual(self.writes.count("PUMP ON VACUUM"), 1)
        self.assertFalse(self.logs.exists())

    def test_blocked_selection_keeps_latched_pin_report_and_records_it_if_requested(self):
        self.keys.trace.start()
        fault = "PUMP FAULT WATER | ALM HIGH none | ALM LATCHED X2 (D4)"
        for line in ("ALARM_LATCHED X-right", fault, "TOOL,REJECTED", "TOOL,IDLE"):
            self.keys.receive(line, 1)
        self.assertTrue(self.keys.latched)
        self.assertEqual(self.keys.pump.last_fault, fault)
        self.keys.trace.finish("TRIAL_END")
        path, = self.logs.glob("*.csv")
        with path.open(newline="", encoding="utf-8") as stream:
            events = [row for row in csv.DictReader(stream) if row["event"] == "PUMP_FAULT"]
        self.assertEqual([row["message"] for row in events], [fault])

    def test_loss_of_focus_disarms_and_ordinary_motion_heartbeat_cannot_mask_pump_reply_loss(self):
        self.select_vacuum()
        self.keys.update({"F"}, True, 1.05)
        self.keys.receive("TOOL,ON,VACUUM,0,0,0,0,PRESS", 1.06)
        self.keys.update({"F", "D"}, True, 1.07)
        self.keys.update({"F", "D"}, True, 1.21)
        self.keys.receive("POSE,LIVE,X,,10,0,0", 1.5)
        with self.assertRaisesRegex(RuntimeError, "Pump reply timed out"):
            self.keys.update({"F", "D"}, True, 1.72)
        self.keys.interrupt(1.73)
        self.assertEqual(self.writes[-2:], ["PUMP OFF", "RELEASE"])
        self.keys.receive("TOOL,OFF,VACUUM,680,20,0,0,RELEASE", 1.74)
        self.keys.receive("POSE,DONE,X,,20,0,0", 1.75)
        self.keys.update({"F"}, True, 1.76)
        self.assertIsNone(self.keys.pump.tool)

    def test_focus_loss_while_only_pumping_requires_a_fresh_selection(self):
        self.select_vacuum()
        self.keys.update({"F"}, True, 1.04)
        self.keys.receive("TOOL,ON,VACUUM,0,0,0,0,PRESS", 1.05)
        self.keys.update(set(), False, 1.06)
        self.assertEqual(self.writes[-1], "PUMP OFF")
        self.keys.receive("TOOL,OFF,VACUUM,10,0,0,0,RELEASE", 1.07)
        self.keys.update({"F"}, True, 1.08)
        self.keys.update(set(), True, 1.09)
        self.keys.update({"F"}, True, 1.10)
        self.assertEqual(self.writes.count("PUMP ON VACUUM"), 1)
        self.assertIsNone(self.keys.pump.tool)

    def test_taught_axes_absolute_move_and_focus_cancel(self):
        self.keys.position("Z", 95, False, 0.1)
        self.assertEqual(self.writes, ["STATUS"])
        self.keys.position("Z", 0, True, 0.2)
        self.keys.position("X", 0, True, 0.21)
        self.assertEqual(self.writes[-1], "TEACH Z 0")
        self.keys.receive("RANGE,Z,ZERO,500,500", 0.22)
        self.keys.position("Z", 100, True, 0.3)
        self.keys.receive("POSITION_REJECT set 0% then jog at least 100 pulses to the other endpoint", 0.31)
        self.assertIsNone(self.keys.target_axis)
        self.keys.update(set(), True, 0.32)
        self.keys.position("Z", 100, True, 0.35)
        self.keys.receive("RANGE,Z,READY,500,-500", 0.36)
        self.keys.receive("POSE,DONE,Z,,0,0,0", 0.50)
        self.keys.update(set(), True, 0.51)
        self.keys.position("Z", 95, False, 0.52)
        self.keys.update(set(), True, 0.64)
        self.keys.update(set(), False, 0.65)
        self.assertEqual(self.writes[-3:], ["GOTO Z 95", "HB", "RELEASE"])
        self.keys.receive("POSE,CANCELLED,Z,,0,0,-70", 0.8)
        self.assertFalse(self.keys.latched)
        self.assertFalse(self.keys.moving)

    def test_home_all_requires_capability_and_all_ranges_then_uses_one_command(self):
        self.keys.ranges.update(X=("READY", 50, -150), Y=("READY", -190, 100))
        self.keys.home_all(0.1)
        self.keys.receive("CAP HOME_ALL", 0.2)
        self.keys.receive("RANGE,Z,ZERO,-150,-150", 0.3)
        self.keys.home_all(0.4)
        self.assertEqual(self.writes, ["STATUS"])
        self.keys.receive("RANGE,Z,READY,-150,50", 0.5)
        self.keys.home_all(0.6)
        self.keys.home_all(0.61)
        self.keys.position("X", 75, False, 0.62)
        self.assertEqual(self.writes, ["STATUS", "HOME ALL"])
        self.keys.receive("POSE,START,XYZ,,23,45,67", 0.63)
        self.keys.update(set(), True, 0.72)
        self.assertEqual(self.writes[-1], "HB")
        self.keys.receive("POSE,LIVE,XYZ,,12,29,40", 0.75)
        self.keys.receive("POSE,DONE,XYZ,,-50,-45,-50", 0.8)
        self.assertFalse(self.keys.moving)
        self.keys.update(set(), True, 0.81)
        self.assertTrue(self.keys.home_all_ready())
        self.keys.latched = True
        self.keys.home_all(0.9)
        self.assertEqual(self.writes.count("HOME ALL"), 1)

    def test_home_all_stops_on_focus_loss_and_never_restarts_from_a_reply(self):
        self.keys.receive("CAP HOME_ALL", 0.01)
        for axis in "XYZ":
            self.keys.receive(f"RANGE,{axis},READY,0,250", 0.02)
        self.keys.home_all(0.10)
        self.keys.receive("POSE,START,XYZ,,10,25,40", 0.11)
        self.keys.update(set(), False, 0.12)
        self.assertEqual(self.writes[-1], "RELEASE")
        self.keys.receive("POSE,CANCELLED,XYZ,,10,25,40", 0.13)
        self.keys.update(set(), True, 0.14)
        self.assertEqual(self.writes.count("HOME ALL"), 1)
        self.assertFalse(self.keys.moving)

    def test_pickup_requires_a_saved_dock_fresh_clearance_and_disarmed_tools(self):
        s = self.keys
        for axis, ends in zip("XYZ", ("1088,-26807", "-13058,7013", "-14320,79215")):
            s.receive(f"RANGE,{axis},READY,{ends}", 0.1)
        s.save_seeder_dock(0.2)
        self.assertNotIn("SEEDER SET", self.writes)
        s.receive("CAP SEEDER_PICKUP", 0.3)
        s.save_seeder_dock(0.4)
        self.assertEqual(self.writes[-2:], ["SEEDER SET", "STATUS"])
        s.receive("SEEDER_DOCK,READY,1137,-7413,-12419", 0.5)
        s.receive("POSE,STATUS,,0,1137,-7413,-12419", 0.5)
        self.assertFalse(s.pickup_ready())
        s.receive("POSE,STATUS,,0,-12860,-3022,32448", 0.6)
        self.assertTrue(s.pickup_ready())
        s.pump.tool = "WATER"
        s.start_seeder(0.7)
        s.pump.tool = None
        s.receive("SEEDER_DOCK,EMPTY", 0.8)
        s.start_seeder(0.9)
        self.assertNotIn("SEEDER START", self.writes)
        s.receive("RANGE,Z,READY,10,-11", 1.0)
        s.receive("POSE,STATUS,,0,0,0,-1", 1.0)
        self.assertTrue(s.at_pickup_height())

    def test_arming_vacuum_during_a_jog_enables_filter_without_braking_or_pumping(self):
        s = self.keys
        for cap in ("KEYS_XYZ", "VACUUM_TRAVEL", "AUTO_VACUUM_FILTER"):
            s.receive("CAP " + cap, 0.01)
        s.receive("VACUUM_FILTER,OFF,STATUS", 0.02)
        s.update({"D"}, True, 0.1)
        s.update({"D", "V"}, True, 0.15)
        self.assertIn("PUMP ARM VACUUM", self.writes)
        s.receive("VACUUM_FILTER,ON,AUTO", 0.16)
        s.receive("TOOL,ARMED,VACUUM,0,0,0,0,SELECT", 0.16)
        s.update({"D"}, True, 0.21)
        self.assertEqual(s.key_vector, "+00")
        self.assertTrue(s.vacuum_test)
        self.assertFalse(s.can_toggle_vacuum_test())
        self.assertNotIn("KEYS 000", self.writes)
        self.assertNotIn("PUMP ON VACUUM", self.writes)

    def test_operator_seed_save_archives_one_confirmed_point_with_recording_off(self):
        s = self.keys
        s.receive("CAP SEED_WORKFLOW", 0.1)
        s.receive("CAP SEEDER_PICKUP", 0.1)
        s.receive("CAP VACUUM_TRAVEL", 0.1)
        s.receive("SEEDER_DOCK,READY,7590,-673,-45021", 0.1)
        s.receive("RANGE,X,READY,-10000,15900", 0.1)
        s.receive("RANGE,Y,READY,0,12000", 0.1)
        s.receive("RANGE,Z,READY,9000,-9000", 0.1)
        s.update({"V"}, True, 0.2)
        s.receive("TOOL,ARMED,VACUUM,0,0,0,0,SELECT", 0.21)
        s.save_seed(0.22)
        self.assertNotIn("SEED SET", self.writes)
        s.update(set(), True, 0.23)
        s.update({"F"}, True, 0.24)
        s.receive("TOOL,ON,VACUUM,0,50,51,52,PRESS", 0.25)
        s.update(set(), True, 0.26)
        s.save_seed(0.265)
        self.assertNotIn("SEED SET", self.writes)
        s.update({"F"}, True, 0.27)
        self.assertEqual(self.writes[-1], "PUMP OFF")
        s.save_seed(0.271)
        self.assertNotIn("SEED SET", self.writes)
        s.receive("TOOL,OFF,VACUUM,40,51,53,54,RELEASE", 0.275)
        s.update(set(), True, 0.276)
        s.save_seed(0.28)
        s.save_seed(0.29)
        self.assertEqual(self.writes.count("SEED SET"), 1)
        s.receive("SEED_POINT,SAVED,51,53,54", 0.3)
        s.receive("SEED_POINT,READY,51,53,54", 0.31)
        s.receive("POSE,STATUS,,0,51,53,54", 0.31)
        path, = self.logs.iterdir()
        records = [json.loads(row) for row in path.read_text(encoding="utf8").splitlines()]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["xyz_pulses"], [51, 53, 54])
        self.assertEqual(records[0]["seated_dock_xyz"], [7590, -673, -45021])
        self.assertEqual(records[0]["taught_endpoints"]["X"], [-10000, 15900])
        self.assertEqual(s.pump.phase, "off")
        self.assertEqual(records[0]["source"], "operator save with axes stopped and pumps off")
        self.assertEqual(s.seed_pickup, (51, 53, 54))
        s.receive("SEED_POINT,EMPTY", 0.4)
        self.assertIsNone(s.seed_pickup)
        self.assertTrue(path.is_file())
        self.assertFalse(s.trace.recording)

    def receive_plant_frame(self):
        for report in ("CAP SEEDER_PICKUP", "RANGE,X,READY,-27346,259", "RANGE,Y,READY,-4978,14862",
                       "RANGE,Z,READY,64902,-2365", "SEEDER_DOCK,READY,259,29,-1190",
                       "SEED_POINT,READY,-340,8028,9391", "POSE,STATUS,,0,-6000,3000,15500"):
            self.keys.receive(report, 0.01)

    def test_planting_uses_this_session_from_any_clear_start_without_restoring_coordinates(self):
        s = self.keys
        self.receive_plant_frame()
        s.receive("CAP PLANT_CYCLE", 0.02)  # Legacy panel must not send new commands.
        s.start_plant("PLANT PARKED", 0.03)
        self.assertEqual(self.writes, ["STATUS"])
        s.receive("CAP SEED_WORKFLOW", 0.04)
        self.assertTrue(s.pickup_ready())
        for command in ("PLANT PARKED", "PLANT ATTACHED"):
            s.start_plant(command, 0.1)
            self.assertEqual(self.writes[-1], command)
            self.assertFalse(s.planting_ready())
            s.receive("POSE,DONE,PLANT,,259,29,24542", 0.2)
            s.update(set(), True, 0.21)
        s.receive("RANGE,Z,READY,-2365,64902", 0.3)
        self.assertFalse(s.planting_ready())
        s.receive("RANGE,Z,READY,64902,-2365", 0.31)
        s.receive("SEED_POINT,EMPTY", 0.32)
        self.assertFalse(s.planting_ready())
        self.assertFalse(self.logs.exists())

    def test_staged_seed_holds_until_explicit_delivery_or_focus_loss(self):
        s = self.keys
        s.receive("CAP SEED_WORKFLOW", 0)
        self.receive_plant_frame()
        s.start_plant("PLANT PICK", 0.1)
        self.assertEqual(self.writes[-1], "PLANT PICK")
        s.receive("TOOL,ON,VACUUM,0,-340,8028,9391,PRESS", 0.12)
        s.deliver()
        self.assertNotIn("PLANT DELIVER", self.writes)
        s.receive("POSE,PHASE,SEED_HELD,,-340,8028,24542", 0.15)
        s.update(set(), True, 0.22)
        self.assertEqual(self.writes[-2:], ["HB", "PUMP KEEP"])
        self.assertTrue(s.can_deliver())
        s.deliver()
        s.deliver()
        self.assertEqual(self.writes.count("PLANT DELIVER"), 1)
        s.receive("POSE,PHASE,MOVE_TO_DROP_X,,-340,8028,24542", 0.3)
        s.update(set(), False, 0.31)
        self.assertEqual(self.writes[-1], "RELEASE")
        s.receive("POSE,CANCELLED,PLANT,,-340,8028,24542", 0.34)
        self.assertFalse(s.plant_vacuum)
        self.assertFalse(s.can_deliver())
        end = list(self.writes)
        s.update({"D", "F"}, True, 0.40)
        self.assertEqual(self.writes, end)

    def test_clear_button_from_paused_never_restarts_motion_or_arms_a_pump(self):
        s = self.keys
        s.pause_controls(0.1)
        s.emergency(0.2)
        s.receive("POSE,STOP,,0,0,0,0", 0.25)
        s.clear_stop(0.3)
        self.assertEqual(self.writes[-2:], ["CLEAR", "STATUS"])
        s.receive("CLEAR_REJECTED: ALM input is still HIGH", 0.35)
        self.assertTrue(s.latched)
        s.receive("POSE,STATUS,,0,0,0,0", 0.36)
        s.clear_stop(0.4)
        s.receive("EMERGENCY_CLEARED: drivers remain disabled", 0.45)
        s.receive("POSE,STATUS,,0,0,0,0", 0.46)
        self.assertFalse(s.latched)
        self.assertEqual(s.input_mode, InputMode.PAUSED)
        s.update({"W", "V", "F"}, True, 0.6)
        self.assertEqual(self.writes, ["STATUS", "!", "CLEAR", "STATUS", "CLEAR", "STATUS"])

    def test_pickup_uses_one_start_heartbeat_records_phases_and_stops_on_focus_loss(self):
        s = self.keys
        s.receive("CAP SEEDER_PICKUP", 0.01)
        for axis in "XYZ":
            s.receive(f"RANGE,{axis},READY,-50000,50000", 0.02)
        s.receive("SEEDER_DOCK,READY,1137,-7413,-12419", 0.03)
        s.trace.start()
        s.start_seeder(0.1)
        s.start_seeder(0.11)
        s.receive("POSE,PHASE,ALIGN_XY,,0,0,0", 0.12)
        s.receive("POSE,START,SEEDER,,0,0,0", 0.13)
        s.update({"V"}, True, 0.22)
        self.assertEqual(self.writes[-1], "HB")
        self.assertFalse(any(cmd.startswith("PUMP") for cmd in self.writes))
        s.receive("POSE,PHASE,SEAT_Z,,1137,-7413,-9419", 0.23)
        self.assertIn("Seating", s.pickup_phase)
        s.update(set(), False, 0.24)
        self.assertEqual(self.writes[-1], "RELEASE")
        s.receive("POSE,CANCELLED,SEEDER,,1137,-7413,-9420", 0.25)
        s.update(set(), True, 0.26)
        self.assertIn("cancelled", s.notice)
        self.assertEqual(self.writes.count("SEEDER START"), 1)
        s.trace.finish("TRIAL_END")
        with next(self.logs.glob("*.csv")).open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual([r["label_or_axis"] for r in rows if r["event"] == "PHASE"], ["ALIGN_XY", "SEAT_Z"])
        self.assertEqual(rows[-2]["event"], "CANCELLED")

    def test_pump_csv_contains_reported_duration_and_position_only_during_trial(self):
        self.keys.trace.start()
        self.keys.receive("TOOL,ON,WATER,0,280,12,-90,PRESS", 1)
        self.keys.receive("TOOL,ON,WATER,150,280,12,-90,STATUS", 1.18)
        self.keys.receive("TOOL,OFF,WATER,421,280,12,-90,RELEASE", 1.5)
        self.keys.trace.finish("TRIAL_END")
        path, = self.logs.glob("*.csv")
        with path.open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        off, = [row for row in rows if row["event"] == "PUMP_OFF"]
        self.assertEqual(sum(row["event"] == "PUMP_ON" for row in rows), 1)
        self.assertTrue(any(row["event"] == "PUMP_STATUS" for row in rows))
        self.assertEqual((off["label_or_axis"], off["z_steps"], off["message"]), ("WATER", "-90", "gate_ms=421 RELEASE"))
