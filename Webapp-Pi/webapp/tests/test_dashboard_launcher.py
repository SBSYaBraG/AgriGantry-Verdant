"""A page can look current while its Python simulator still runs an older build."""
import io
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import start_dashboard as launcher
from tools import host_on_pi
from tools.host_on_pi import require_idle_for_flash
from hardware.gantry_geometry import AXES, GantryGeometry, SPOTS


class DashboardLauncherTest(unittest.TestCase):
    def test_dec12_grid_uses_three_x_rows_and_two_y_columns_inside_the_soil_margins(self):
        records = Path(__file__).resolve().parents[3] / "data/manual_calibration"
        reference = json.loads((records / host_on_pi.PANEL_REFERENCE).read_text())
        pickup = json.loads((records / host_on_pi.PANEL_PICKUP).read_text())
        settings = host_on_pi.with_panel_calibration(reference, reference, pickup)
        geometry = GantryGeometry(dict(settings, taught_drop_mount_z_mm=505))
        ranges = dict(x=(-28024, -69), y=(14999, -8201), z=(106316, -3725))
        self.assertEqual(geometry.bed_rectangle(), (0, 50.8, 698.875, 529.2))
        for row, raw_x in zip("123", (-23365, -14046, -4728)):
            for column, raw_y in zip("AB", (8183, -1385)):
                spot = column + row
                with self.subTest(spot=spot):
                    real = geometry.route(spot, "lettuce", ranges)
                    dry = geometry.route(spot, "c2_pickup", ranges, dry=True)
                    self.assertEqual(real[6:8], [raw_x, raw_y])
                    self.assertEqual(dry[6:8], [raw_x, raw_y])
                    self.assertEqual(geometry.trial_drop(spot, ranges, False)[:2], [raw_x, raw_y])
                    self.assertEqual(real[3:6], [-630, 4543, 8290])  # Taught C2 source for all six.

    def test_dec12_panel_import_maps_the_recorded_positions_and_keeps_other_teachings(self):
        records = Path(__file__).resolve().parents[3] / "data/manual_calibration"
        old = json.loads((records / "garden-reference-20261211.json").read_text())
        reference = json.loads((records / host_on_pi.PANEL_REFERENCE).read_text())
        old.update(seed_pickup_mount_mm={"radish": [60, 70, 450], "lettuce": [685, 274, 489]},
                   bed_xy_mm=[50, 60, 650, 500], taught_drop_mount_z_mm=509.36)
        updated = host_on_pi.with_panel_calibration(old, reference)
        self.assertEqual(old["seed_pickup_mount_mm"]["lettuce"], [685, 274, 489])
        self.assertEqual(updated["seed_pickup_mount_mm"]["radish"], [60, 70, 450])
        self.assertEqual(updated["bed_xy_mm"], old["bed_xy_mm"])
        self.assertEqual(updated["taught_drop_mount_z_mm"], 509.36)
        self.assertNotIn("recorded_lettuce_contact_mm", updated["seeder_guide"])

        g = GantryGeometry(updated)
        ranges = dict(x=(-28024, -69), y=(14999, -8201), z=(106316, -3725))
        self.assertEqual(g.bed_rectangle(), (50, 60, 650, 500))  # Measured soil already includes its margins.
        self.assertEqual(g.signed_spans(), [27955, -23200, -110041])
        c2 = [-630, 4543, 8290]
        expected = [c2[0], c2[1] - 500, c2[2]]  # One 12.5 mm well pitch at 40 STEP/mm.
        self.assertEqual(g.dock_route("seeder", ranges)[:3], [-307, 219, -1103])
        for spot in SPOTS:
            for dry in (True, False):
                self.assertEqual(g.route(spot, "lettuce", ranges, dry=dry)[3:6], expected)
        self.assertEqual(g.seeder_moves(ranges, (*expected[:2], ranges["z"][0] - 64340), "seeder")["c3_hover"],
                         ("z", c2[2] + 3000))  # 15 mm above the selected pickup depth.
        after_reset = dict(zip(AXES, [(0, n) for n in g.signed_spans()]))
        self.assertEqual(g.route("A1", "lettuce", after_reset)[3:6], [27394, -10956, -98026])

        stale = dict(ranges, x=(0, 27935))
        with self.assertRaisesRegex(ValueError, "physical zero marks"):
            g.route("A1", "lettuce", stale)
        with self.assertRaisesRegex(ValueError, "physical zero marks"):
            g.trial_drop("A1", stale, True)
        updated["seed_pickup_mount_mm"]["lettuce"] = [684, 274, 488]  # Later supervised reteach.
        self.assertIs(host_on_pi.with_panel_calibration(updated, reference), updated)
        with self.assertRaisesRegex(ValueError, "drive settings"):
            host_on_pi.with_panel_calibration(dict(old, drive_pulses_per_rev=dict(x1=3200,x2=3200,y=1600,z=1600)), reference)

    def test_c2_uses_the_two_panel_saves_for_guidance_and_every_lettuce_route(self):
        records = Path(__file__).resolve().parents[3] / "data/manual_calibration"
        reference = json.loads((records / host_on_pi.PANEL_REFERENCE).read_text())
        pickup = json.loads((records / host_on_pi.PANEL_PICKUP).read_text())
        previous = host_on_pi.with_panel_calibration(reference, reference)
        previous["taught_drop_mount_z_mm"] = 505
        previous["bed_xy_mm"] = [20, 30, 660, 480]
        previous["seed_pickup_mount_mm"]["radish"] = [60, 70, 450]
        # A dock retaught after the base survey must survive an update to the tray.
        previous["seeder_dock_mount_mm"] = [691, 368, 535]
        updated = host_on_pi.with_panel_calibration(previous, reference, pickup)
        for key in ("signed_travel_mm", "seeder_dock_mount_mm", "bed_xy_mm", "taught_drop_mount_z_mm"):
            self.assertEqual(updated[key], previous[key])
        self.assertEqual(updated["seed_pickup_mount_mm"]["radish"], [60, 70, 450])
        self.assertEqual(previous["seed_pickup_mount_mm"]["lettuce"], [684.85, 273.9, 490.13])
        self.assertNotIn("recorded_lettuce_contact_mm", updated["seeder_guide"])

        raw = [-630, 4543, 8290]
        ranges = dict(x=(-28024, -69), y=(14999, -8201), z=(106316, -3725))
        g = GantryGeometry(updated)
        self.assertEqual(g.pickup_well, "C2")
        self.assertEqual(g.dry_modes, ("c2_pickup", "c2"))
        self.assertEqual(g.guide_tray(), ([684.85, 261.4, 490.13], 15))
        zeroed = dict(zip(AXES, [(0, span) for span in g.signed_spans()]))
        for spot in SPOTS:
            for crop, dry in (("lettuce", False), ("lettuce", True), ("c2_pickup", True)):
                self.assertEqual(g.route(spot, crop, ranges, dry=dry)[3:6], raw)
                self.assertEqual(g.route(spot, crop, zeroed, dry=dry)[3:6], [27394, -10456, -98026])
        travel = g.raw("z", 321.7, ranges)
        self.assertEqual(g.route("A1", "c2", ranges, dry=True)[3:6], [*raw[:2], travel - 200])
        self.assertEqual(g.seeder_moves(ranges, (-5000, 0, travel), "seeder")["c2_y"], ("y", raw[1]))
        self.assertEqual(g.seeder_moves(ranges, (-5000, raw[1], travel), "seeder")["c2_x"], ("x", raw[0]))
        moves = g.seeder_moves(ranges, (*raw[:2], travel), "seeder")
        self.assertEqual(moves["c2_hover"], ("z", raw[2] + 3000))
        self.assertNotIn("c3_hover", moves)
        # A later explicit reteach also updates guided moves, and survives relaunch.
        updated["seed_pickup_mount_mm"]["lettuce"] = [684.85, 261.4, 480]
        self.assertIs(host_on_pi.with_panel_calibration(updated, reference, pickup), updated)
        self.assertEqual(GantryGeometry(updated).guide_tray()[0][2], 480)

    def test_stop_only_closes_the_expected_idle_garden_host(self):
        old = {"profile":"arduino-garden", "pid":12345, "port":5001, "digest":"abc"}
        idle = dict(mode="arduino-garden", axes={"x":{"moving":False}}, panel={"active":None, "demo":None})
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), \
             patch.dict("sys.modules", {"fcntl":Mock()}), patch.object(host_on_pi, "owns_server", return_value=True), \
             patch.object(host_on_pi, "stop_owned") as terminate, patch.object(host_on_pi, "read_api") as read, \
             patch("builtins.print"):
            base = Path(tmp) / ".local/share/agrigantry-gabriel"
            base.mkdir(parents=True)
            state = base / "server.json"
            state.write_text(json.dumps(old))
            host_on_pi.stop_managed_garden({**old, "pid":12000})
            read.assert_not_called()
            for changed in (dict(panel={"active":"jog"}), dict(panel={"demo":{"phase":"running"}}),
                            dict(axes={"x":{"moving":True}})):
                read.return_value = {**idle, **changed}
                with self.assertRaises(RuntimeError):
                    host_on_pi.stop_managed_garden(old)
            terminate.assert_not_called()
            read.return_value = idle
            host_on_pi.stop_managed_garden(old)
            terminate.assert_called_once_with(old, base)
            self.assertFalse(state.exists())

    def test_explicit_mega_update_requires_idle_physical_session(self):
        idle = dict(mode="arduino-garden", hardware_connected=True, panel={"active":None},
                    axes={"x":{"moving":False}})
        require_idle_for_flash(idle)
        for change in (dict(mode="simulated"), dict(hardware_connected=False), dict(panel={"active":"trial"}),
                       dict(panel={"demo":{"phase":"Homing"}}), dict(panel={"vacuum_on":True}),
                       dict(axes={"z":{"moving":True}})):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                require_idle_for_flash({**idle, **change})

    @patch.object(launcher, "HTTPConnection")
    def test_running_build_must_match_even_when_old_server_supports_plant_tasks(self, connection):
        cfg = {"axes": {}, "motors": [], "bed_map": {}, "garden": {"plant_tasks": True}}
        for build, expected in [(None, "older"), ("previous", "older"), (launcher.SERVER_BUILD, "current")]:
            with self.subTest(build=build):
                response = io.BytesIO(json.dumps({**cfg, "server_build": build}).encode())
                response.status = 200
                connection.return_value.getresponse.return_value = response
                self.assertEqual(launcher.dashboard_on_port(5000), expected)

    @patch.object(launcher, "HTTPConnection")
    def test_simulator_play_uses_another_port_for_the_physical_garden(self, connection):
        cfg = {"axes": {}, "motors": [], "bed_map": {}, "garden": {}, "panel_garden": True,
               "server_build": launcher.SERVER_BUILD}
        response = io.BytesIO(json.dumps(cfg).encode())
        response.status = 200
        connection.return_value.getresponse.return_value = response
        self.assertEqual(launcher.dashboard_on_port(5000), "older")

    @patch.object(launcher, "show_dashboard")
    @patch.object(launcher, "dashboard_on_port", side_effect=["older", "current"])
    def test_play_opens_only_the_verified_address(self, probe, show):
        with patch.object(launcher, "SERVER_PORT", 5000), patch.object(launcher.subprocess, "Popen") as spawn:
            self.assertEqual(launcher.main(), 0)
        self.assertEqual([call.args[0] for call in probe.call_args_list], [5000, 5001])
        show.assert_called_once_with(5001, True)
        spawn.assert_not_called()

    @patch.object(launcher, "show_dashboard")
    def test_new_server_is_ready_before_its_tab_opens(self, show):
        events = []
        states = iter(["free", "free", "current"])
        def probe(_port):
            state = next(states)
            events.append(state)
            return state

        show.side_effect = lambda *_: events.append("open")
        with patch.object(launcher, "dashboard_on_port", side_effect=probe), \
                patch.object(launcher.time, "sleep"), patch.object(launcher.subprocess, "Popen") as spawn:
            child = spawn.return_value
            child.poll.side_effect = [None, 0]
            child.wait.return_value = 0
            self.assertEqual(launcher.main(), 0)
        self.assertEqual(events, ["free", "free", "current", "open"])
