"""Metric and serial evidence with synthetic dimensions. Tests never open a real port."""

import json
from pathlib import Path
from binascii import crc_hqx
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from app import create_app
from hardware.gantry_geometry import AXES, SPOTS, GantryGeometry
from hardware.panel_garden import PanelGarden
from tools.host_on_pi import PANEL_PICKUP, PANEL_REFERENCE, with_panel_calibration


# Same fixture as worldGarden() in the native Mega replay. X runs toward negative pulses.
MACHINE = dict(drive_pulses_per_rev=dict(x1=1600, x2=1600, y=1600, z=1600),
               signed_travel_mm=[-200, 250, -70], bed_xy_mm=[45,12.5,95,200],
               clearance_mount_z_mm=10, release_tip_z_mm=40, seeder_tip_below_mount_mm=5,
               seeder_extract_x_mm=-6.25, approach_z_mm=2, seeder_dock_mount_mm=[12.5,75,25],
               water_dock_mount_mm=None, seed_tray_tip_mm={"radish": [100,112.5,33]})
RANGES = dict(x=(1000,-7000), y=(2000,12000), z=(3000,-11000))
EXPECTED = [500,5000,-2000, -3000,6500,-2600, -2467,8125,-4000, 1000,250,400]


class GeometryTests(unittest.TestCase):
    def test_mechanics_round_trip_and_opposite_axis_directions(self):
        g = GantryGeometry(MACHINE)
        self.assertEqual(g.pulses_per_mm, dict(x=40, y=40, z=200))
        self.assertEqual(g.signed_spans(), [-8000,10000,-14000])
        for axis in AXES:
            for mm in (0, 1.01, 8, 40):
                self.assertAlmostEqual(g.mm(axis, g.raw(axis, mm, RANGES), RANGES), mm,
                                       delta=0.5 / g.pulses_per_mm[axis])
        self.assertEqual(g.delta("x", -0.0125), -1)
        self.assertEqual(g.delta("x", 0.0125), 1)
        self.assertEqual(GantryGeometry(dict(MACHINE, drive_pulses_per_rev=dict(x1=3200,x2=3200,y=1600,z=800)))
                         .pulses_per_mm, dict(x=80, y=40, z=100))

    def test_all_six_centers_and_mount_to_tip(self):
        g = GantryGeometry(MACHINE)
        for row, x in zip("123", (53 + 1/3, 70, 86 + 2/3)):
            for column, y in zip("AB", (59.375, 153.125)):
                actual_x, actual_y = g.spot(column + row)
                self.assertAlmostEqual(actual_x, x)
                self.assertEqual(actual_y, y)
        self.assertEqual(g.route("B3", "radish", RANGES), EXPECTED)
        self.assertEqual(g.route("B3", "radish", RANGES, dry=True), EXPECTED)
        override = GantryGeometry(dict(MACHINE, spot_xy_mm={"B3": [85,170]}))
        self.assertEqual(override.route("B3", "radish", RANGES)[6:8], [-2400,8800])
        with self.assertRaisesRegex(ValueError, "outside its planting cell"):
            GantryGeometry(dict(MACHINE, spot_xy_mm={"B3": [50,20]})).spot("B3")

    def test_survey_without_room_between_soil_margins_has_no_planting_targets(self):
        settings = dict(MACHINE, bed_xy_mm=None, seeder_guide={"grid_uses_full_xy_travel": True})
        for y_travel in (100, -101.6):
            g = GantryGeometry(dict(settings, signed_travel_mm=[200, y_travel, -70]))
            with self.subTest(y_travel=y_travel), self.assertRaisesRegex(ValueError, "no planting space"):
                g.spot("A1")

    def test_unconfirmed_scale_ranges_crops_reach_and_intermediate_targets(self):
        for drive in ({"x1":1600}, dict(x1=3200,x2=1600,y=3200,z=1600), dict(x1=0,x2=0,y=1600,z=800)):
            with self.assertRaises(ValueError):
                GantryGeometry(dict(MACHINE, drive_pulses_per_rev=drive))
        for changes in (dict(bed_xy_mm=None), dict(bed_xy_mm=[45,12,240,200]),
                        dict(seeder_tip_below_mount_mm=80), dict(approach_z_mm=18),
                        dict(seeder_extract_x_mm=-20), dict(seeder_extract_x_mm=0.001),
                        dict(release_tip_z_mm=float("nan")), dict(seed_tray_tip_mm={})):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                GantryGeometry(dict(MACHINE, **changes)).route("B3", "radish", RANGES)
        with self.assertRaises(ValueError):
            GantryGeometry(MACHINE).route("B3", "radish", {})
        with self.assertRaisesRegex(ValueError, "direction"):
            GantryGeometry(MACHINE).route("B3", "radish", {**RANGES, "x": (-7000,1000)})

    def test_water_dock_uses_independent_signed_extraction_and_clearance(self):
        with self.assertRaises(ValueError):
            GantryGeometry(MACHINE).dock_route("water", RANGES)
        g = GantryGeometry(dict(MACHINE, water_dock_mount_mm=[18.75,105,32], water_clearance_mount_z_mm=5,
                                water_approach_z_mm=1.4, water_extract_x_mm=7.5))
        self.assertEqual(g.dock_route("water", RANGES), [250,6200,-3400,2000,-300,280])


class PanelGardenTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "machine.json"
        self.path.write_text(json.dumps(MACHINE))
        self.hw = PanelGarden(self.path, "fake")
        self.port = Mock()
        for a, (lo, hi) in RANGES.items():
            self.hw._line(f"RANGE,{a.upper()},READY,{lo},{hi}")
        self.hw._line("WORLD_STATE,0,0,0,0,-3000,6500,-2600")

    def req(self, action, **fields):
        return self.hw.request(dict(action=action, **fields), "operator")

    def test_old_spot_override_is_reported_without_moving_or_hiding_other_cells(self):
        # The old A1 location fits inside the bed but lies in row 2 on the corrected grid.
        overrides = {"A1": [67, 43.75]}
        self.hw._write_calibration({"spot_xy_mm": overrides})
        self.hw._line("WORLD_CAPS,SEED_TRIAL,DRY_PLANT,ATTACHED_SOW")
        panel = self.hw.get_status()["panel"]
        self.assertEqual(set(panel["targets"]), set(SPOTS) - {"A1"})
        self.assertEqual(set(panel["target_errors"]), {"A1"})
        self.assertIn("row 1 on X and column A on Y", panel["target_errors"]["A1"])
        self.assertIn("radish", panel["plantable_crops"])
        for action in ("demo_start", "plant_loop"):
            result = self.req(action, crop="radish")
            self.assertFalse(result["ok"])
            self.assertIn("A1", result["error"])
        self.assertIsNone(self.hw.pending)
        self.assertIsNone(self.hw.demo)
        self.assertEqual(json.loads(self.path.read_text())["spot_xy_mm"], overrides)

    def test_dashboard_home_all_moves_to_the_signed_midpoints_without_referencing_again(self):
        for axis, (lo, hi) in dict(x=(1000, -7001), y=(2000, 12001), z=(3000, -11001)).items():
            self.hw._line(f"RANGE,{axis.upper()},READY,{lo},{hi}")
        self.hw._line("WORLD_VACUUM,0")
        before = self.hw.ranges.copy()
        with patch("flask_socketio.SocketIO.start_background_task"):
            app, socketio = create_app(self.hw)
        html = app.test_client().get("/").data
        self.assertRegex(html, rb'<button id="btn-home-all"[^>]*>Home all to 50%</button>')
        self.assertNotRegex(html, rb'<button id="btn-home-all"[^>]*\bhidden\b')
        self.assertEqual(self.hw.get_status()["panel"]["home_all_unavailable"], "")
        ws = socketio.test_client(app)
        self.addCleanup(ws.disconnect)
        self.assertTrue(ws.emit("panel_garden", {"action":"home_all"}, callback=True)["ok"])
        self.assertFalse(self.req("home_all")["ok"])
        self.hw._service(self.port, time.monotonic())
        self.assertEqual([c.args[0] for c in self.port.write.call_args_list], [b"HOME ALL\n", b"HB\n"])
        self.hw._line("POSE,START,XYZ,,-3000,6500,-2600")
        self.hw._line("POSE,DONE,XYZ,,-3001,7001,-4001")
        self.assertIsNone(self.hw.active)
        self.assertFalse(self.hw.blocked)
        self.assertIn("at 50%", self.hw.message)
        self.assertEqual(self.hw.ranges, before)

    def test_home_all_requires_current_references_and_vacuum_off(self):
        for gate in (None, True):
            self.hw.vacuum_on = gate
            self.assertFalse(self.req("home_all")["ok"])
        self.hw._line("WORLD_VACUUM,0")
        self.hw._line("RANGE,Y,EMPTY,0,0")
        self.assertFalse(self.req("home_all")["ok"])
        self.assertIn("Reference", self.hw.get_status()["panel"]["home_all_unavailable"])
        self.hw._line("RANGE,Y,READY,2000,12000")
        self.assertTrue(self.req("home_all")["ok"])
        self.hw._line("RANGE,Y,READY,2001,12001")
        self.hw._service(self.port, time.monotonic())
        self.port.write.assert_called_once_with(b"!\n")
        self.assertIsNone(self.hw.active)

    def test_home_all_rejects_incorrect_completion_and_can_brake(self):
        self.hw._line("WORLD_VACUUM,0")
        self.assertTrue(self.req("home_all")["ok"])
        self.hw._service(self.port, time.monotonic())
        self.hw._line("POSE,START,XYZ,,-3000,6500,-2600")
        self.assertTrue(self.req("brake")["ok"])
        self.assertEqual(self.hw.pending, "RELEASE")
        self.hw._service(self.port, time.monotonic())
        self.hw._line("POSE,CANCELLED,XYZ,,-3000,6600,-2700")
        self.assertFalse(self.hw.blocked)
        self.assertIsNone(self.hw.active)
        self.assertTrue(self.req("home_all")["ok"])
        self.hw._service(self.port, time.monotonic())
        self.hw._line("POSE,START,XYZ,,-3000,6600,-2700")
        self.hw._line("POSE,DONE,XYZ,,-3000,7000,-3999")
        self.assertTrue(self.hw.must_stop)
        self.assertIn("outside the expected midpoints", self.hw.message)

    def test_home_all_stops_on_a_drive_alarm_even_if_done_arrives_in_the_same_batch(self):
        self.hw._line("WORLD_VACUUM,0")
        self.assertTrue(self.req("home_all")["ok"])
        self.hw._service(self.port, time.monotonic())
        self.hw._line("POSE,START,XYZ,,-3000,6500,-2600")
        self.hw._line("WORLD_STATE,0,0,1,0,-3000,7000,-4000")
        self.hw._line("POSE,DONE,XYZ,,-3000,7000,-4000")
        self.assertTrue(self.hw.blocked)
        self.assertIn("drive alarms", self.hw.message)
        self.hw._service(self.port, time.monotonic())
        self.assertEqual(self.port.write.call_args.args, (b"!\n",))

    def test_usb_reset_needs_silence_before_probe_and_accepts_split_replies(self):
        hw = PanelGarden(self.path, "fake")
        writes = []

        def write(data):
            quiet.assert_called_once_with(8)
            writes.append(data)
            return len(data)

        def read_status(size):
            hw.quit.set()
            return b"WORLD_STATE,0,0,0,0,0,0,0\r\n"

        self.port.write.side_effect = write
        self.port.read_until.side_effect = [b"AGRIGANTRY-PANEL-", b"WORLD-v1\r\n",
                                            b"ERR open a new world session\n", b"WORLD_", b"OPEN\r\n"]
        self.port.in_waiting = 32
        self.port.read.side_effect = read_status
        with patch.object(hw.usb_pause, "wait", return_value=False) as quiet:
            hw._session(self.port)

        self.assertEqual(writes, [b"WORLD?\n", b"WORLD STATE\n", b"WORLD OPEN\n", b"WORLD CAPS*C876\n", b"WORLD STATE\n"])
        self.assertTrue(hw.get_status()["hardware_connected"])
        self.assertEqual(hw.get_status()["sample_number"], 1)

    def test_startup_reports_the_command_and_mega_rejection(self):
        for replies, command, error in (
            ([b"ERR identify this boot with ?\r\n"], "WORLD?", "ERR identify this boot with ?"),
            ([b"AGRIGANTRY-PANEL-WORLD-v1\r\n", b"ERR open a new world session\n", b"ERR panel is busy\r\n"],
             "WORLD OPEN", "ERR panel is busy"),
        ):
            with self.subTest(command=command):
                hw = PanelGarden(self.path, "fake")
                self.port.write.side_effect = len
                self.port.read_until.side_effect = replies
                with patch.object(hw.usb_pause, "wait", return_value=False), self.assertRaises(OSError) as failure:
                    hw._session(self.port)
                self.assertIn(command, str(failure.exception))
                self.assertIn(error, str(failure.exception))
                self.assertFalse(hw.get_status()["hardware_connected"])

    def test_idle_reconnect_recovers_only_a_complete_live_snapshot(self):
        ranges = [f"RANGE,{a.upper()},READY,{lo},{hi}" for a, (lo, hi) in RANGES.items()]
        state = "WORLD_STATE,0,0,0,0,111,222,333"
        for lines, success in (([*ranges, state], True), ([*ranges, "WORLD_VACUUM,0", state], True),
                               ([*ranges, "WORLD_VACUUM,1", state], False), ([*ranges[:2], state], False),
                               ([*ranges, state.replace("STATE,0,0", "STATE,0,1")], False)):
            with self.subTest(lines=lines):
                hw, link = PanelGarden(self.path, "fake"), Mock()
                link.replies.return_value = iter(lines)
                if success:
                    self.assertTrue(hw._open_or_recover_world(link))
                    self.assertEqual(hw.ranges, RANGES)
                    self.assertEqual(hw.pose, (111, 222, 333))
                    self.assertEqual(hw.attached, "unknown")
                else:
                    with self.assertRaises((OSError, ValueError)):
                        hw._open_or_recover_world(link)
                    if "WORLD_VACUUM,1" in lines:
                        link.write.assert_called_once_with(b"!\n")
                    self.assertFalse(hw.get_status()["hardware_connected"])
                link.replies.assert_called_once_with("WORLD STATE", timeout=2)

    def test_usb_handoff_is_exclusive_and_survives_dashboard_restart(self):
        self.hw.port_open = True
        self.req("goto", axis="x", mm=40)
        self.assertFalse(self.req("release_usb")["ok"])
        self.req("brake")
        self.hw._line("WORLD_VACUUM,1")
        self.assertFalse(self.req("release_usb")["ok"])
        self.hw._line("WORLD_VACUUM,0")
        self.assertTrue(self.req("release_usb")["ok"])
        self.assertEqual(self.hw.get_status()["panel"]["usb"], "releasing")
        self.assertFalse(self.req("connect_usb")["ok"])
        self.assertFalse(self.req("reference")["ok"])
        reopened = PanelGarden(self.path, "fake")
        self.assertEqual(reopened.get_status()["panel"]["usb"], "released")
        with patch("hardware.panel_garden.serial.Serial") as open_serial:
            with patch.object(reopened.quit, "wait", side_effect=lambda _: reopened.quit.set()):
                reopened._run()
            open_serial.assert_not_called()
        self.assertTrue(reopened.request({"action": "connect_usb"}, "operator")["ok"])
        self.assertFalse(PanelGarden(self.path, "fake").usb_pause.is_set())
        self.assertFalse(reopened.ranges)

    def test_usb_is_reported_released_only_after_the_serial_handle_closes(self):
        hw = PanelGarden(self.path, "fake")
        opened, closing, allow_close, reopened = (threading.Event() for _ in range(4))
        def session(_port):
            (reopened if opened.is_set() else opened).set()
            hw.usb_pause.wait(3)
        def close(*_):
            closing.set()
            allow_close.wait(3)
        with patch("hardware.panel_garden.serial.Serial") as factory, patch.object(hw, "_session", side_effect=session):
            factory.return_value.__exit__.side_effect = close
            hw.start()
            try:
                self.assertTrue(opened.wait(2))
                self.assertTrue(hw.request({"action":"release_usb"}, "tab")["ok"])
                self.assertTrue(closing.wait(2))
                self.assertEqual(hw.get_status()["panel"]["usb"], "releasing")
                self.assertFalse(hw.request({"action":"connect_usb"}, "tab")["ok"])
                allow_close.set()
                deadline = time.monotonic() + 2
                while hw.get_status()["panel"]["usb"] != "released" and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertEqual(hw.get_status()["panel"]["usb"], "released")
                self.assertEqual(factory.call_count, 1)
                self.assertTrue(hw.request({"action":"connect_usb"}, "tab")["ok"])
                self.assertTrue(reopened.wait(2))
            finally:
                allow_close.set()
                hw.stop()
            self.assertFalse(hw.thread.is_alive())

    def test_jog_needs_matching_hold_and_brakes_on_expiry(self):
        token = self.req("jog_start", axis="x", sign=1)["press"]
        self.hw._service(self.port, time.monotonic())
        self.port.write.assert_not_called()
        self.hw.request({"action":"jog_keep", "press":token}, "another phone")
        self.req("jog_keep", press="previous-press")
        self.assertIsNone(self.hw.pending)
        self.req("jog_keep", press=token)
        self.assertEqual(self.hw.pending, "WORLD GOTO X -7000")
        self.hw._service(self.port, time.monotonic())
        self.hw._line("POSE,START,X,,-3200,6500,-2600")
        self.hw.lease -= 1
        self.req("watch")  # Background status polling cannot keep an arrow down.
        self.hw._service(self.port, time.monotonic())
        self.port.write.assert_any_call(b"RELEASE\n")
        self.assertTrue(self.hw.braking)
        self.hw._line("POSE,CANCELLED,X,,-3500,6500,-2600")
        self.assertFalse(self.hw.active)
        self.assertEqual(self.hw.ranges, RANGES)
        self.req("jog_keep", press=token)
        self.assertIsNone(self.hw.pending)

    def test_unreferenced_jog_release_and_dispatch_races(self):
        self.hw.ranges.clear()
        for axis, sign, expected in (("x", 1, -1), ("y", 1, 1), ("z", -1, 1)):
            token = self.req("jog_start", axis=axis, sign=sign)["press"]
            self.req("jog_keep", press=token)
            self.assertEqual(self.hw.pending, f"HOLD {axis.upper()} {expected}")
            self.req("jog_release", press=token)
            self.assertFalse(self.hw.active)
            self.hw._service(self.port, time.monotonic())
        self.port.write.assert_not_called()
        token = self.req("jog_start", axis="z", sign=-1)["press"]
        self.req("jog_keep", press=token)
        self.hw._line("RANGE,Z,READY,0,-500")
        self.hw._service(self.port, time.monotonic())
        self.port.write.assert_not_called()
        self.assertFalse(self.hw.active)

    def start_plant(self):
        self.assertTrue(self.req("plant", spot="B3", crop="radish", target=[999,999,999])["ok"])
        self.hw._service(self.port, time.monotonic())
        payload = ("WORLD PLANT " + " ".join(map(str, EXPECTED))).encode()
        self.port.write.assert_any_call(payload + f"*{crc_hqx(payload, 0xFFFF):04X}\n".encode())
        self.port.write.assert_any_call(b"HB\nPUMP KEEP\n")

    def test_job_only_completes_on_current_mega_done_and_survives_restart(self):
        self.start_plant()
        self.assertFalse(self.req("plant", spot="A1", crop="radish")["ok"])
        self.hw._line("POSE,DONE,PLANT,,1,2,3")
        self.assertEqual(self.hw.spots["B3"]["stage"], "running")
        self.hw._line("POSE,START,PLANT,,1,2,3")
        self.hw._line("POSE,PHASE,RELEASE_SEED,,1,2,3")
        self.assertEqual(self.hw.get_status()["panel"]["detail"], "Release seed")
        self.hw._line("POSE,DONE,PLANT,,500,5000,1000")
        again = PanelGarden(self.path, "fake")
        self.assertEqual(again.spots["B3"], {"crop":"radish","stage":"completed"})
        self.assertIsNone(again.pending)
        self.assertFalse(again.get_status()["hardware_connected"])
        self.assertFalse(self.req("plant", spot="B3", crop="radish")["ok"])

    def test_standalone_tool_cannot_be_double_fetched(self):
        self.assertTrue(self.req("pick", tool="seeder")["ok"])
        self.assertTrue(self.hw.pending.startswith("WORLD PICK "))
        self.hw._line("POSE,START,TOOL,,1,2,3")
        self.hw._line("POSE,DONE,TOOL,,1,2,3")
        self.assertFalse(self.req("plant", spot="B3", crop="radish")["ok"])
        self.assertFalse(self.req("pick", tool="seeder")["ok"])
        self.assertFalse(self.req("park", tool="water")["ok"])
        self.assertTrue(self.req("park", tool="seeder")["ok"])
        self.hw._line("POSE,START,TOOL,,1,2,3")
        self.hw._line("POSE,DONE,TOOL,,1,2,3")
        self.assertTrue(self.req("plant", spot="B3", crop="radish")["ok"])
    def test_stop_disconnect_and_no_replay(self):
        self.start_plant()
        self.hw.disconnect("observer")
        self.assertEqual(self.hw.active, "plant")
        self.hw.disconnect("operator")
        self.hw._line("POSE,DONE,PLANT,,1,2,3")
        self.port.reset_mock()
        self.hw._service(self.port, time.monotonic())
        self.port.write.assert_called_once_with(b"!\n")
        self.assertEqual(PanelGarden(self.path, "fake").spots["B3"]["stage"], "interrupted")
        self.assertFalse(self.req("plant", spot="B3", crop="radish")["ok"])
        self.assertTrue(self.req("clear")["ok"])
        self.hw._line("EMERGENCY_CLEARED: drivers remain disabled")
        self.assertTrue(self.req("free", spot="B3")["ok"])
        self.assertEqual(self.hw.spots["B3"]["stage"], "empty")

    def test_station_capture_in_mm_and_per_crop_tip_offset_only_once(self):
        self.hw._line("WORLD_VACUUM,0")
        self.hw._write_calibration({"seed_pickup_mount_mm": {"radish": [70, 90, 30], "basil": [64, 75, 20]}})
        self.assertTrue(self.req("save", station="tray", crop="radish")["ok"])
        self.assertTrue(self.req("save", station="water")["ok"])
        self.assertTrue(self.req("save", station="spans")["ok"])
        config = json.loads(self.path.read_text())
        self.assertEqual(config["seed_tray_tip_mm"]["radish"], [100,112.5,33])
        self.assertEqual(config["seed_pickup_mount_mm"], {"basil": [64, 75, 20]})
        self.assertEqual(self.hw.get_status()["panel"]["seed_pickups_mm"]["radish"], [100, 112.5, 28])
        self.assertEqual(config["water_dock_mount_mm"], [100,112.5,28])
        self.assertEqual(config["signed_travel_mm"], [-200,250,-70])
        self.assertEqual(self.hw.geometry.route("B3", "radish", RANGES), EXPECTED)
        self.assertFalse(self.req("shift", axis="z", mm=1000)["ok"])

    def test_dock_and_c2_can_be_retaught_and_used_between_loops_on_one_dashboard(self):
        folder = Path(__file__).resolve().parents[3] / "data" / "manual_calibration"
        survey = json.loads((folder / PANEL_REFERENCE).read_text())
        pickup = json.loads((folder / PANEL_PICKUP).read_text())
        initial = with_panel_calibration({**survey, "taught_drop_mount_z_mm": 512}, survey, pickup)
        self.path.write_text(json.dumps(initial), encoding="utf-8")
        hw = PanelGarden(self.path, "fake")
        ranges = dict(x=(-28024, -69), y=(14999, -8201), z=(106316, -3725))
        for axis, (zero, full) in ranges.items():
            hw._line(f"RANGE,{axis.upper()},READY,{zero},{full}")
        hw._line("WORLD_STATE,0,0,0,0,-28024,14999,106316")
        hw._line("WORLD_VACUUM,0")
        hw._line("WORLD_CAPS,SEED_TRIAL,DRY_PLANT,ATTACHED_SOW")
        with patch("flask_socketio.SocketIO.start_background_task"):
            app, socketio = create_app(hw)
        html = app.test_client().get("/").get_data(as_text=True)
        stations = html.split('aria-labelledby="station-title">', 1)[1].split("</section>", 1)[0]
        self.assertIn("Save seeder dock here", stations)
        self.assertIn("Save seed pickup here", stations)
        self.assertIn("Lettuce · C2", stations)
        ws = socketio.test_client(app)
        self.addCleanup(ws.disconnect)

        def send(action, **data):
            return ws.emit("panel_garden", dict(action=action, **data), callback=True)

        self.assertTrue(send("demo_start", crop="c2_pickup")["ok"])
        self.assertFalse(send("save", station="seeder")["ok"])
        self.assertTrue(send("demo_end")["ok"])

        prior_targets = hw.get_status()["panel"]["targets"]
        dock = [-387, 199, -984]
        hw._line("WORLD_STATE,0,0,0,0,-387,199,-984")
        reply = send("save", station="seeder")
        self.assertIn("X 690.925", reply["message"])
        self.assertEqual(hw.geometry.seed_pickup("lettuce"), pickup["mount_mm"])
        self.assertTrue(send("confirm_seeder")["ok"])
        seed = [-710, 4542, 8296]
        hw._line("WORLD_STATE,0,0,0,0,-710,4542,8296")
        reply = send("save", station="pickup", crop="lettuce")
        self.assertIn("C2 lettuce pickup", reply["message"])
        panel = hw.get_status()["panel"]
        self.assertEqual(panel["seeder_dock_mm"], [690.925, 370, 536.5])
        self.assertEqual(panel["seed_pickups_mm"]["lettuce"], [682.85, 261.425, 490.1])
        self.assertEqual(panel["targets"], prior_targets)
        self.assertEqual(hw.ranges, ranges)
        self.assertIsNone(hw.pending)
        self.assertIsNone(hw.active)

        for geometry in (hw.geometry, PanelGarden(self.path, "fake").geometry):
            self.assertEqual(geometry.drop_mount_z(), 512)
            for cell in SPOTS:
                for source, dry in (("lettuce", False), ("lettuce", True), ("c2_pickup", True)):
                    self.assertEqual(geometry.route(cell, source, ranges, dry)[:6], dock + seed)
            travel_z = geometry.raw("z", 321.7, ranges)
            moves = geometry.seeder_moves(ranges, (*seed[:2], travel_z), "seeder")
            self.assertEqual(moves["c2_hover"], ("z", seed[2] + 3000))
            self.assertEqual(geometry.dock_route("seeder", ranges)[:3], dock)
            self.assertIs(with_panel_calibration(geometry.settings, survey, pickup), geometry.settings)

        # The operator parks the seeder and moves the empty mount clear before restarting.
        hw._line("WORLD_STATE,0,0,0,0,-28024,14999,41976")
        self.assertTrue(send("confirm_empty")["ok"])
        self.assertTrue(send("plant_loop", crop="lettuce")["ok"])

    def test_rejected_station_save_preserves_the_previous_file_and_sends_no_motion(self):
        before = self.path.read_bytes()
        self.assertFalse(self.req("save", station="seeder")["ok"])  # No vacuum readback yet.
        self.hw._line("WORLD_VACUUM,1")
        self.assertFalse(self.req("save", station="seeder")["ok"])
        self.hw._line("WORLD_VACUUM,0")
        self.hw._line("WORLD_STATE,0,0,0,0,960,6500,-2600")  # X 1 mm cannot accommodate a -6.25 mm pull.
        self.assertFalse(self.req("save", station="seeder")["ok"])
        self.assertFalse(self.req("save", station="pickup", crop="lettuce")["ok"])  # Empty mount.
        self.assertTrue(self.req("confirm_seeder")["ok"])
        self.hw._line("WORLD_STATE,0,1,0,0,-3000,6500,-2600")
        self.assertFalse(self.req("save", station="pickup", crop="lettuce")["ok"])
        self.hw._line("WORLD_STATE,0,0,0,0,-3000,6500,-2600")
        self.hw._line("RANGE,Z,EMPTY,0,0")
        self.assertFalse(self.req("save", station="pickup", crop="lettuce")["ok"])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertIsNone(self.hw.pending)

    def test_lost_or_foreign_lease_prevents_dispatch_and_latches_stop(self):
        self.assertTrue(self.req("plant", spot="B3", crop="radish")["ok"])
        self.hw.lease -= 5
        self.hw.request({"action":"watch"}, "other browser")
        self.hw._service(self.port, time.monotonic())
        self.port.write.assert_called_once_with(b"!\n")
        self.assertEqual(self.hw.spots["B3"]["stage"], "interrupted")

    def test_restart_pending_job_stale_samples_and_alarm_capture(self):
        self.start_plant()
        reboot = PanelGarden(self.path, "fake")
        self.assertEqual(reboot.spots["B3"]["stage"], "interrupted")
        self.assertFalse(reboot.request({"action":"reference"}, "operator")["ok"])
        self.hw._line("ALMTRACE,POINT,125000,2")
        self.hw._line("WORLD_STATE,0,0,2,0,-3000,6500,-2600")
        self.assertEqual(self.hw.get_status()["panel"]["raw_alarm_mask"], 2)
        self.assertFalse(self.hw.get_status()["alm_critical"])
        self.assertIn("ALMTRACE,POINT,125000,2", self.hw.drain_log())
        self.hw._line("WORLD_STATE,1,0,2,2,-3000,6500,-2600")
        self.assertTrue(self.hw.get_status()["alm"]["XR"])

    def test_invalid_serial_range_and_oversized_teaching_jog(self):
        for reply in ("RANGE,X,READY,312,312", "RANGE,Z,READY,-1000,1000", "RANGE,Y,UNKNOWN,0,500"):
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                self.hw._line(reply)
        settings = dict(MACHINE, drive_pulses_per_rev=dict(x1=1600, x2=1600, y=1600, z=12_800))
        self.hw.geometry = GantryGeometry(settings)
        self.assertFalse(self.req("shift", axis="z", mm=10)["ok"])
        self.assertIsNone(self.hw.pending)
        self.assertTrue(self.req("shift", axis="z", mm=1)["ok"])
        self.assertEqual(self.hw.pending, "WORLD SHIFT Z 1600")

    def test_setup_acknowledgements_and_browser_entry_points(self):
        with patch("flask_socketio.SocketIO.start_background_task"):
            app, socketio = create_app(self.hw)
        client = app.test_client()
        page = client.get("/").data
        for label in (b"Save measured spans", b"Hold an arrow", b"Release USB to jog panel", b"Reconnect dashboard"):
            self.assertIn(label, page)
        self.assertNotIn(b'id="jog-distance"', page)
        self.assertEqual(page.count(b' data-axis="'), 6)
        cfg = client.get("/api/config").json
        self.assertEqual(cfg["axes"]["x"]["travel_mm"], 200)
        ws = socketio.test_client(app)
        self.addCleanup(ws.disconnect)
        def event(action, **fields):
            return ws.emit("panel_garden", dict(action=action, **fields), callback=True)
        self.assertTrue(event("reference")["ok"])
        self.assertEqual(self.hw.pending, "WORLD REF -8000 10000 -14000")
        self.hw._line("POSE,REFERENCE,XYZ,,1000,2000,3000")
        self.assertTrue(event("teach", axis="x", end="0")["ok"])
        self.hw._line("RANGE,X,ZERO,1000,1000")
        self.hw._line("POSE,TAUGHT_ZERO,X 0,,1000,2000,3000")
        self.assertIsNone(self.hw.active)
        self.assertFalse(event("goto", axis="x", mm=2)["ok"])
        self.assertFalse(event("plant", crop="radish", spot="B3")["ok"])
        self.assertTrue(event("shift", axis="x", mm=-1)["ok"])
        self.assertEqual(self.hw.pending, "WORLD SHIFT X -40")


class SeederGuideTests(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).resolve().parents[3] / "data/manual_calibration/garden-reference-20261211.json"
        self.settings = json.loads(source.read_text(encoding="utf-8"))
        self.settings.pop("seeder_guide")  # This is the existing machine file on the Pi.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "machine.json"
        self.path.write_text(json.dumps(self.settings))
        self.hw = PanelGarden(self.path, "unused")
        self.port = Mock()
        self.hw._line("WORLD_STATE,0,0,0,0,23871,-14842,-96533")

    def req(self, action, **fields):
        return self.hw.request(dict(action=action, **fields), "operator")

    def at_marks(self):
        self.hw._line("WORLD_STATE,0,0,0,0,0,0,0")
        for axis, span in zip("XYZ", [27935, -23367, -107234]):
            self.hw._line(f"RANGE,{axis},READY,0,{span}")

    def move(self, name, axis, target):
        self.assertTrue(self.req("guide", move=name, mm=999, axis="x")["ok"], name)
        self.assertEqual(self.hw.pending, f"WORLD GOTO {axis} {target}")
        self.hw._service(self.port, time.monotonic())
        before = list(self.hw.pose)
        self.hw._line(f"POSE,START,{axis},," + ",".join(map(str, before)))
        before["XYZ".index(axis)] = target
        self.hw._line(f"POSE,DONE,{axis},," + ",".join(map(str, before)))
        self.assertIsNone(self.hw.active)
        self.assertIsNone(self.hw.pending)  # A fresh click is required at every endpoint.

    def test_matching_old_profile_jogs_to_marks_and_preserves_file(self):
        self.assertTrue(self.hw.geometry.seeder_guide)
        self.assertEqual(self.hw.get_status()["panel"]["seeder_moves"], [])
        self.assertFalse(self.req("guide", move="travel")["ok"])
        for axis, step in (("x", -400), ("y", 400), ("z", 2000)):
            self.assertTrue(self.req("toward_mark", axis=axis, mm=10)["ok"])
            self.assertEqual(self.hw.pending, f"WORLD SHIFT {axis.upper()} {step}")
            self.assertTrue(self.req("brake")["ok"])  # Before dispatch this cancels cleanly.
        self.assertFalse(self.req("toward_mark", axis="x", mm=-10)["ok"])
        self.assertFalse(self.req("toward_mark", axis="z", mm=500)["ok"])
        self.assertEqual(json.loads(self.path.read_text()), self.settings)
        for key, value in (("seeder_dock_mount_mm", [1,2,3]), ("signed_travel_mm", [10,10,-10]),
                           ("drive_pulses_per_rev", dict(x1=800,x2=800,y=1600,z=1600))):
            self.assertIsNone(GantryGeometry({**self.settings, key: value}).seeder_guide)

    def test_recorded_dock_pull_and_hover_go_to_exact_pulse_positions(self):
        self.at_marks()
        self.assertFalse(self.req("guide", move="dock_x")["ok"])
        self.move("travel", "Z", -64340)
        self.move("dock_y", "Y", -14842)
        self.move("dock_x", "X", 27935)
        self.move("dock_hover", "Z", -106103)
        for target in (-106303, -106503, -106703, -106903, -107103):
            self.move("seat", "Z", target)
        self.assertFalse(self.req("guide", move="seat")["ok"])
        self.assertFalse(self.req("guide", move="travel")["ok"])
        self.move("withdraw", "X", 23871)
        self.assertEqual(self.hw.attached, "seeder")
        self.move("travel", "Z", -64340)
        self.assertFalse(self.req("guide", move="c3_hover")["ok"])
        self.move("c3_y", "Y", -10969)
        self.move("c3_x", "X", 27399)
        self.move("c3_hover", "Z", -94564)
        self.assertFalse(self.req("guide", move="c3_hover")["ok"])
        self.assertFalse(any(b"PUMP" in call.args[0] for call in self.port.write.call_args_list))

    def test_changing_a_surveyed_dock_keeps_its_inherited_guide_and_the_seed_position(self):
        self.at_marks()
        self.hw._line("WORLD_VACUUM,0")
        self.hw._line("WORLD_STATE,0,0,0,0,27900,-14840,-107000")
        tray = self.hw.geometry.guide_tray()
        self.assertTrue(self.req("save", station="seeder")["ok"])
        geometry = PanelGarden(self.path, "fake").geometry
        self.assertEqual(geometry.dock_route("seeder", self.hw.ranges)[:3], [27900, -14840, -107000])
        self.assertEqual(geometry.guide_tray(), tray)
        self.assertIn("withdraw", geometry.seeder_moves(self.hw.ranges, self.hw.pose, None))

    def test_already_attached_can_go_to_c3_after_referencing(self):
        self.at_marks()
        self.assertTrue(self.req("confirm_seeder")["ok"])
        self.move("travel", "Z", -64340)
        self.move("c3_y", "Y", -10969)
        self.move("c3_x", "X", 27399)
        self.move("c3_hover", "Z", -94564)
        self.assertEqual(self.hw.attached, "seeder")

    def test_installed_grid_insets_both_y_ends_and_ignores_raw_axis_signs(self):
        self.at_marks()
        targets = self.hw.get_status()["panel"]["targets"]
        for row, x in zip("123", (116.3958333333, 349.1875, 581.9791666667)):
            for column, y in zip("AB", (171.44375, 412.73125)):
                actual_x, actual_y = targets[column + row]
                self.assertAlmostEqual(actual_x, x)
                self.assertAlmostEqual(actual_y, y)
        self.assertEqual(self.hw.geometry.trial_drop("A1", self.hw.ranges, True), [4656, -6858, -64340])
        self.assertEqual(self.hw.get_status()["panel"]["dry_trays"], ["c3"])

    def test_recorded_c3_preview_needs_no_seed_or_release_calibration(self):
        self.at_marks()
        self.hw._line("WORLD_CAPS,SEED_TRIAL,DRY_PLANT")
        panel = self.hw.get_status()["panel"]
        self.assertEqual(panel["plantable_crops"], [])
        self.assertFalse(self.req("demo_start", crop="c3_pickup")["ok"])
        for spot in SPOTS:
            route = self.hw.geometry.route(spot, "c3", self.hw.ranges, dry=True)
            self.assertEqual(route[3:6], [27399, -10969, -64540])
            self.assertEqual(route[6:9], self.hw.geometry.trial_drop(spot, self.hw.ranges, True))
        self.assertTrue(self.req("demo_start", crop="c3")["ok"])
        self.assertFalse(self.req("queue_real", crop="lettuce", spot="B2")["ok"])
        self.assertFalse(self.req("queue_real", crop="c3", spot="B2")["ok"])
        self.assertFalse(self.req("queue_real", crop="c3_pickup", spot="B2")["ok"])
        self.assertEqual(dict(self.hw.geometry.settings), self.settings)

    def test_dry_pickup_uses_the_same_contact_as_real_lettuce_after_reteaching(self):
        self.at_marks()
        self.hw._line("WORLD_VACUUM,0")
        self.hw._line("WORLD_CAPS,SEED_TRIAL,DRY_PLANT,ATTACHED_SOW")
        self.assertTrue(self.req("recorded_lettuce")["ok"])
        panel = self.hw.get_status()["panel"]
        self.assertAlmostEqual(panel["dry_pickup_z_mm"]["c3_pickup"], 488.820)
        self.assertAlmostEqual(panel["dry_pickup_z_mm"]["c3"], 322.700)
        self.assertFalse(self.req("plant_loop", crop="c3_pickup")["ok"])

        self.assertTrue(self.req("confirm_seeder")["ok"])
        self.hw._line("WORLD_STATE,0,0,0,0,27398,-10968,-96500")
        self.assertTrue(self.req("save", station="pickup", crop="lettuce")["ok"])
        geometry = PanelGarden(self.path, "fake").geometry
        for spot in SPOTS:
            real = geometry.route(spot, "lettuce", self.hw.ranges)
            dry = geometry.route(spot, "c3_pickup", self.hw.ranges, dry=True)
            self.assertEqual(dry[3:6], [27398, -10968, -96500])
            self.assertEqual(dry[:8], real[:8])
            self.assertEqual(dry[8], dry[9])   # Bed visit stays at travel Z.
            self.assertLess(real[8], dry[9])  # Dragged seed still goes down to release.
        self.assertAlmostEqual(self.hw.get_status()["panel"]["dry_pickup_z_mm"]["c3_pickup"], 482.5)

        self.hw._write_calibration(dict(taught_drop_mount_z_mm=None))
        self.assertIn("c3_pickup", self.hw.get_status()["panel"]["dry_trays"])
        self.assertNotIn("lettuce", self.hw.get_status()["panel"]["plantable_crops"])

    def test_recorded_lettuce_uses_the_observed_contact_and_explicit_95_percent_bed_depth(self):
        self.assertFalse(self.req("recorded_lettuce")["ok"])
        self.at_marks()
        self.assertTrue(self.req("recorded_lettuce")["ok"])
        self.assertIsNone(self.hw.pending)
        saved = PanelGarden(self.path, "test")
        self.assertAlmostEqual(saved.geometry.drop_mount_z(), 509.3615)
        route = saved.geometry.route("B3", "lettuce", self.hw.ranges)
        self.assertEqual(route[3:6], [27399,-10969,-97764])
        self.assertEqual(route[8:10], [-101872, -64340])
        self.hw._line("WORLD_CAPS,SEED_TRIAL,DRY_PLANT")
        self.assertFalse(self.req("plant_loop", crop="lettuce")["ok"])
        self.hw._line("WORLD_CAPS,SEED_TRIAL,DRY_PLANT,ATTACHED_SOW")
        self.assertTrue(self.req("plant_loop", crop="lettuce")["ok"])
        self.hw.disconnect("operator")
        self.assertIsNone(self.hw.demo)
        self.assertTrue(self.hw.must_stop)
        self.assertIsNone(PanelGarden(self.path, "test").demo)

    def test_early_gate_cutoff_interrupts_the_spot_and_cannot_complete_it(self):
        self.at_marks()
        self.req("recorded_lettuce")
        self.hw._line("WORLD_CAPS,SEED_TRIAL,DRY_PLANT,ATTACHED_SOW")
        self.assertTrue(self.req("plant_loop", crop="lettuce")["ok"])
        self.hw.demo.home.clear()
        self.hw.attached = "seeder"
        self.hw._service(self.port, time.monotonic())
        self.assertEqual(self.hw.active, "sow")
        self.hw._line("POSE,START,PLANT,,27399,-10969,-64340")
        self.hw._line("TOOL,ON,VACUUM,0,27399,-10969,-97764,PRESS")
        self.hw._line("TOOL,OFF,VACUUM,11716,27399,-10969,-64340,PLANT_END")
        self.hw._line("POSE,DONE,PLANT,,4656,-6858,-64340")
        self.assertTrue(self.hw.must_stop)
        self.assertIsNone(self.hw.demo)
        self.assertEqual(PanelGarden(self.path, "test").spots["A1"]["stage"], "interrupted")
        panel = self.hw.get_status()["panel"]
        self.assertFalse(panel["vacuum_on"])
        self.assertEqual(panel["last_vacuum_off"], dict(reason="PLANT_END", ms=11716, xyz=(27399,-10969,-64340)))

    def test_travel_height_cannot_be_reused_as_a_real_bed_target(self):
        self.at_marks()
        self.req("recorded_lettuce")
        self.hw._write_calibration({"taught_drop_mount_z_mm":321.7})
        self.assertFalse(self.hw.get_status()["panel"]["bed_release_ready"])
        self.assertNotIn("lettuce", self.hw.get_status()["panel"]["plantable_crops"])
        self.assertEqual(self.hw.geometry.trial_drop("A1", self.hw.ranges, True)[2], -64340)
        with self.assertRaises(ValueError):
            self.hw.geometry.trial_drop("A1", self.hw.ranges, False)

    def test_tip_count_only_moves_on_a_verified_mega_endpoint(self):
        self.at_marks()
        self.hw._line("WORLD_CAPS,SEED_TRIAL,DRY_PLANT")
        self.hw._line("WORLD_STATE,0,0,0,0,27399,-10969,-94564")
        self.req("confirm_seeder")
        counts = lambda: self.hw.get_status()["panel"]["tip_counts"]
        for mm in (-1, -10, 1):
            before = self.hw.pose[2]
            self.assertTrue(self.req("tip", mm=mm)["ok"])
            self.hw._service(self.port, time.monotonic())
            self.hw._line(f"POSE,START,Z,,27399,-10969,{before}")
            self.hw._line(f"POSE,DONE,Z,,27399,-10969,{before + 200 * mm}")
        self.assertEqual(counts(), {"up_1": 1, "down_10": 1, "down_1": 1})
        self.assertTrue(self.req("tip", mm=-1)["ok"])
        self.assertTrue(self.req("brake")["ok"])
        self.assertFalse(self.req("tip", mm=10)["ok"])
        self.assertTrue(self.req("tip", mm=-1)["ok"])
        self.hw._service(self.port, time.monotonic())
        before = self.hw.pose[2]
        self.hw._line(f"POSE,START,Z,,27399,-10969,{before}")
        self.hw._line(f"POSE,DONE,Z,,27399,-10969,{before - 20}")
        self.assertTrue(self.hw.must_stop)
        self.assertEqual(counts()["down_1"], 1)

    def test_only_live_owner_can_renew_a_route_in_the_background(self):
        self.at_marks()
        self.hw._line("WORLD_CAPS,SEED_TRIAL,DRY_PLANT")
        self.assertTrue(self.req("demo_start", crop="c3")["ok"])
        self.hw.lease -= 1
        before = self.hw.lease
        self.hw.request({"action": "watch"}, "observer")
        self.assertEqual(self.hw.lease, before)
        self.req("watch")
        self.assertGreater(self.hw.lease, before)
        self.hw.lease -= 3
        before = self.hw.lease
        self.req("watch")  # A suspended tab's delayed reply cannot revive the route.
        self.assertEqual(self.hw.lease, before)
        self.hw._service(self.port, time.monotonic())
        self.port.write.assert_called_once_with(b"!\n")
        self.assertIsNone(self.hw.demo)

    def test_trial_needs_updated_mega_and_an_acknowledged_vertical_lift(self):
        self.at_marks()
        self.hw._line("WORLD_STATE,0,0,0,0,27399,-10969,-97564")
        self.assertTrue(self.req("confirm_seeder")["ok"])
        self.assertFalse(self.req("take_here", crop="lettuce")["ok"])
        self.hw._line("WORLD_CAPS,SEED_TRIAL,DRY_PLANT")
        self.assertTrue(self.req("take_here", crop="lettuce")["ok"])
        self.assertFalse(self.req("trial_deliver", spot="A1", at_travel=True)["ok"])
        self.hw._line("POSE,START,PLANT,,27399,-10969,-97564")
        self.hw._line("POSE,PHASE,SEED_HELD,,27300,-10969,-64340")
        self.assertTrue(self.hw.must_stop)
        self.assertEqual(self.hw.spots["A1"]["stage"], "empty")

    def test_loop_loses_operator_before_first_route_and_never_replays_queued_seed(self):
        self.at_marks()
        self.hw._line("WORLD_CAPS,SEED_TRIAL,DRY_PLANT")
        self.hw._write_calibration(dict(seed_pickup_mount_mm={"lettuce":[684.975,274.225,487]},
                                        taught_drop_mount_z_mm=430))
        self.assertTrue(self.req("demo_start", crop="lettuce")["ok"])
        self.assertTrue(self.req("queue_real", crop="lettuce", spot="A1")["ok"])
        self.hw.disconnect("observer")
        self.assertIsNotNone(self.hw.demo)
        self.hw.lease -= 5
        self.hw._service(self.port, time.monotonic())
        self.port.write.assert_called_once_with(b"!\n")
        self.assertIsNone(self.hw.demo)
        self.assertEqual(self.hw.spots["A1"]["stage"], "empty")

    def test_brake_waits_for_mega_and_estop_still_discards_reference(self):
        self.at_marks()
        self.assertTrue(self.req("guide", move="travel")["ok"])
        self.hw._service(self.port, time.monotonic())
        self.hw._line("POSE,START,Z,,0,0,0")
        self.assertFalse(self.hw.request({"action":"brake"}, "observer")["ok"])
        self.assertTrue(self.req("brake")["ok"])
        self.assertFalse(self.req("guide", move="dock_y")["ok"])
        self.hw._service(self.port, time.monotonic())
        self.port.write.assert_any_call(b"RELEASE\n")
        self.hw._line("POSE,CANCELLED,Z,,0,0,-800")
        self.assertIsNone(self.hw.active)
        self.assertFalse(self.hw.blocked)
        self.assertIn("travel", self.hw.get_status()["panel"]["seeder_moves"])
        self.assertTrue(self.req("guide", move="travel")["ok"])
        self.assertTrue(self.req("stop")["ok"])
        self.port.reset_mock()
        self.hw._service(self.port, time.monotonic())
        self.port.write.assert_called_once_with(b"!\n")
        for axis in "XYZ":
            self.hw._line(f"RANGE,{axis},EMPTY,0,0")
        self.assertEqual(self.hw.get_status()["panel"]["seeder_moves"], [])

    def test_wrong_reply_or_lost_lease_prevents_another_move(self):
        self.at_marks()
        self.assertTrue(self.req("guide", move="travel")["ok"])
        self.hw._service(self.port, time.monotonic())
        self.hw._line("POSE,START,Z,,0,0,0")
        self.hw._line("POSE,DONE,Z,,0,1,-64340")
        self.assertTrue(self.hw.must_stop)
        self.assertFalse(self.req("guide", move="dock_y")["ok"])

    def test_fault_range_change_and_old_click_are_checked_at_dispatch(self):
        self.at_marks()
        self.assertTrue(self.req("guide", move="travel")["ok"])
        self.hw._line("RANGE,Z,EMPTY,0,0")
        self.hw._service(self.port, time.monotonic())
        self.port.write.assert_not_called()
        self.assertIsNone(self.hw.active)
        self.at_marks()
        self.hw._line("WORLD_STATE,0,0,4,0,0,0,0")
        self.assertFalse(self.req("guide", move="travel")["ok"])

    def test_physical_dashboard_exposes_labels_and_bounds_websocket_actions(self):
        self.at_marks()
        with patch("flask_socketio.SocketIO.start_background_task"):
            app, socketio = create_app(self.hw)
        html = app.test_client().get("/").data
        for label in (b"Find the zero marks", b"Lift Z toward tape", b"Brake move", b"Emergency stop",
                      b"Pull seeder clear", b"Hover over C3", b"Pick up here", b"No seed", b"Start dry loop",
                      b"Start six-spot planting", b"Use recorded C3 lettuce pickup", b"data-vacuum-status",
                      b'value="c3_pickup" selected', b"saved pickup", b"hover only", b'id="dry-pickup-depth"'):
            self.assertIn(label, html)
        ws = socketio.test_client(app)
        self.addCleanup(ws.disconnect)
        args = {"action":"guide", "move":"travel", "mm":999}
        self.assertTrue(ws.emit("panel_garden", args, callback=True)["ok"])
        self.assertEqual(self.hw.pending, "WORLD GOTO Z -64340")
        self.assertFalse(ws.emit("panel_garden", args, callback=True)["ok"])
