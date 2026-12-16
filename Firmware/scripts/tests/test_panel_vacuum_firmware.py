"""Replay the Mega panel's pump and movement commands against its real sketch."""

from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest
import sys


@unittest.skipUnless(shutil.which("g++"), "native firmware replay requires g++")
class VacuumFirmwareTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = Path(__file__).parent / "native"
        firmware = Path(__file__).resolve().parents[2]
        source = firmware / "src"
        motors = firmware / "lib" / "Motors_Manual"
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.binary = Path(temporary.name) / ("vacuum-test.exe" if os.name == "nt" else "vacuum-test")
        subprocess.run([
            "g++", "-std=c++17", "-O2", "-Wall", "-Wextra", "-DAGRIGANTRY_PANEL_JOG",
            "-I", fixture, "-I", source, "-I", motors, fixture / "panel_vacuum_test.cpp",
            source / "panel_jog_main.cpp", source / "panel_pump.cpp", source / "panel_alarm_trace.cpp",
            motors / "ManualMotion.cpp", motors / "ManualSafety.cpp", "-o", cls.binary,
        ], check=True)

    def test_hold_release_and_restore(self):
        subprocess.run([self.binary, "hold"], check=True)

    def test_metric_planting_at_selected_xyz_and_safe_reference_guards(self):
        subprocess.run([self.binary, "world-garden"], check=True)

    def test_metric_planting_loses_heartbeat_with_seed_held(self):
        subprocess.run([self.binary, "world-link"], check=True)

    def test_attached_sowing_stops_on_sustained_alarm_and_requires_a_lower_bed_release(self):
        subprocess.run([self.binary, "sow-alarm"], check=True)

    def test_fetch_and_park_a_separate_watering_dock_with_pumps_off(self):
        subprocess.run([self.binary, "world-water"], check=True)

    def test_pi_request_through_actual_sketch_back_to_persisted_spot(self):
        web = Path(__file__).resolve().parents[3] / "Webapp-Pi" / "webapp"
        subprocess.run([sys.executable, "-B", str(web / "tests" / "replay_panel_route.py"), str(self.binary)],
                       check=True, timeout=30)

    def test_direct_motion_and_water_command_guards(self):
        subprocess.run([self.binary, "guards"], check=True)

    def test_drive_alarm_and_emergency_stop_in_both_orders(self):
        subprocess.run([self.binary, "stops"], check=True)

    def test_pump_heartbeat_is_independent(self):
        subprocess.run([self.binary, "link"], check=True)

    def test_three_axes_and_vacuum(self):
        subprocess.run([self.binary, "multi-vacuum"], check=True)

    def test_three_axes_and_water(self):
        subprocess.run([self.binary, "multi-water"], check=True)

    def test_concurrent_alarm_emergency_and_malformed_command(self):
        subprocess.run([self.binary, "multi-stops"], check=True)

    def test_concurrent_motion_and_pump_link_timeouts(self):
        subprocess.run([self.binary, "multi-link"], check=True)

    def test_filtered_travel_releases_spikes_and_latched_faults(self):
        subprocess.run([self.binary, "filtered-travel"], check=True)

    def test_filtered_motion_and_pump_keepalives_stop_independently(self):
        subprocess.run([self.binary, "filtered-link"], check=True)

    def test_z_braking_and_percentage_cruise_during_vacuum_carry(self):
        subprocess.run([self.binary, "z-profile"], check=True)

    def test_xy_targets_ramp_early_and_reach_the_exact_signed_pulse_endpoint(self):
        subprocess.run([self.binary, "xy-profile"], check=True)

    def test_save_seed_pickup_requires_pumps_off_and_stopped_motion(self):
        subprocess.run([self.binary, "seed-teach"], check=True)

    def test_planting_path_vacuum_and_reverse_dock(self):
        for origin in ("parked", "attached", "at-seed", "staged", "above"):
            with self.subTest(origin=origin):
                subprocess.run([self.binary, "plant-run-" + origin], check=True)

    def test_vacuum_settles_at_both_ends_and_drop_uses_normal_z_braking(self):
        subprocess.run([self.binary, "plant-drop-timing"], check=True)

    def test_release_uses_new_session_limits_including_reversed_x(self):
        subprocess.run([self.binary, "plant-new-limits"], check=True)

    def test_operator_session_uses_same_clearance_drop_and_return_from_either_z_teach_order(self):
        for order in ("bed-first", "top-first"):
            with self.subTest(order=order):
                subprocess.run([self.binary, "plant-z-" + order], check=True)

    def test_planting_stop_and_loss_of_either_heartbeat(self):
        for cause in ("stop", "brake", "fault", "pump-link", "motion-link", "held-release", "held-link"):
            with self.subTest(cause=cause):
                subprocess.run([self.binary, "plant-interrupt-" + cause], check=True)

    def test_plant_teach_orientation_and_start_guards(self):
        subprocess.run([self.binary, "plant-guards"], check=True)

    def test_simultaneous_home_uses_every_taught_midpoint_and_exact_pulse_counts(self):
        subprocess.run([self.binary, "home-all"], check=True)

    def test_home_all_release_and_link_timeout_with_one_axis_already_home(self):
        subprocess.run([self.binary, "home-stop"], check=True)

    def test_drive_alarm_during_home_all_stops_axes_and_pump(self):
        subprocess.run([self.binary, "home-fault"], check=True)

    def test_pickup_matches_three_dock_teaches_without_reversals_or_pumping(self):
        subprocess.run([self.binary, "seeder"], check=True)

    def test_pickup_requires_the_live_dock_clearance_and_healthy_idle_drives(self):
        subprocess.run([self.binary, "seeder-guards"], check=True)

    def test_stop_brake_lost_link_and_drive_fault_cancel_the_remaining_pickup_legs(self):
        for case in ("seeder-stop", "seeder-brake", "seeder-link", "seeder-alarm"):
            with self.subTest(case=case):
                subprocess.run([self.binary, case], check=True)
