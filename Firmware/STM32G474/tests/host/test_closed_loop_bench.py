"""Exercise the physical UART command handler with a native plant and verify Pi decisions."""
import os
import hashlib
import io
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import closed_loop_bench as bench
import encoder_bench
import start_x1_repeatability as launcher


class ClosedLoopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.exe = Path(cls.temp.name) / ("closed.exe" if os.name == "nt" else "closed")
        sources = ["tests/host/paired_x_test.c", *("Core/Src/" + f + ".c" for f in
                   ("pi_uart_diag", "motor_test", "encoder_diag", "x1_closed_loop", "x1_position",
                    "x1_startup_trace", "x1_index_capture"))]
        subprocess.run(["gcc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-Itests/host", "-ICore/Inc",
                        *sources, "-o", str(cls.exe)], cwd=ROOT, check=True)

    def output(self, case):
        return subprocess.check_output([str(self.exe), case, "--uart"], text=True, timeout=15)

    def rows(self, case):
        lines = [line for line in self.output(case).splitlines() if line]
        start = next(i for i, line in enumerate(lines) if line.startswith("CLRESULT "))
        return lines[start:lines.index("ENDCL", start)]

    def test_controller_paths(self):
        cases = ("ok max repeat lag trim trim_limit missing reverse half jump index chatter timer_stuck "
                 "stop link uart spi header otw ots pin_thermal ocp uv pump protocol open stall "
                 "x2_on timer expired no_encoder config_drift soak wake_ocp wake_spi enable_spi").split()
        for case in cases:
            with self.subTest(case=case):
                self.output("cl_" + case)

    def test_fixed_waypoint_route_and_driver_evidence(self):
        for case in ("cl_wp_ok", "cl_wp_trim"):
            rows = self.rows(case)
            result = bench.verify(rows, bench.WAYPOINT_JOB, 1, mark_bench=True, waypoints=True)
            self.assertIn("from above minus from below", result)
            self.assertEqual([int(bench.fields(row, 2)["goal"]) for row in rows[1:5]], list(bench.WAYPOINT_COUNTS))
            self.assertEqual(rows[0].count("route=WP1"), 1)
        for old, new in (("route=WP1", "route=WP0"), ("goal=3000", "goal=1000"),
                         ("policy=C038", "policy=C03C"), ("vmrange=10/11", "vmrange=12/12"),
                         ("checks=5", "checks=4")):
            rows = self.rows("cl_wp_ok")
            damaged = [s.replace(old, new) for s in rows]
            with self.subTest(old=old), self.assertRaises(ValueError):
                bench.verify(damaged, bench.WAYPOINT_JOB, 1, mark_bench=True, waypoints=True)

    def test_waypoint_preflight_and_motion_trip(self):
        for name, reason in (("retry", "CONFIG"), ("doubleedge", "CONFIG"), ("stallmode", "CONFIG"),
                             ("atq", "CONFIG"), ("holdmode", "CONFIG"), ("live_retry", "CONFIG"), ("supply_timeout", "SPI"),
                             ("supply_frame", "SPI"), ("hot", "THERMAL_WARNING")):
            with self.subTest(name=name):
                rows = self.rows("cl_wp_" + name)
                self.assertEqual(bench.fields(rows[0])["reason"], reason)
                with self.assertRaisesRegex(ValueError, reason):
                    bench.verify(rows, bench.WAYPOINT_JOB, 1, mark_bench=True, waypoints=True)
        link = Mock()
        link.command.side_effect = ["CL X1 v=1 state=READY timer=1 enc=1 id=7", "UNKNOWN"]
        with self.assertRaisesRegex(ValueError, "Install the waypoint"):
            bench.run_series(link, bench.WAYPOINT_JOB, 1, 600, arm="WP")
        self.assertEqual([call.args[0] for call in link.command.call_args_list], ["CL?", "WAYPOINT?"])

    def test_step_timer_registers(self):
        exe = Path(self.temp.name) / ("timer.exe" if os.name == "nt" else "timer")
        subprocess.run(["gcc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-Wno-int-to-pointer-cast",
                        "-Wno-pointer-to-int-cast", "-Itests/host/timer", "-ICore/Inc",
                        "-IDrivers/CMSIS/Device/ST/STM32G4xx/Include", "-IDrivers/CMSIS/Include",
                        "tests/host/timer/step_timer_test.c", "Core/Src/x1_step_timer.c", "-o", str(exe)],
                       cwd=ROOT, check=True)
        subprocess.run([str(exe)], check=True)

    def test_mark_bench_replays_the_two_measured_startup_clusters(self):
        for name, prior, emitted, extras, span in (("job6", 68, 5, 4, 7), ("job7", 74, 2, 1, 2)):
            with self.subTest(name=name):
                case = "cl_mark_start_" + name
                rows = self.rows(case)
                result = bench.verify(rows, bench.MARK_START, 1, mark_bench=True)
                self.assertIn(f"Raw Z WARNING: {extras} extra", result)
                self.assertIn("intervals verified: 0", result)
                self.assertEqual(bench.fields(rows[1], 2)["z"], str(emitted))
                self.assertIn(f"CLMARK max_edges={emitted} max_ms={span} max_offset=0", rows)
                trace = self.output(case).splitlines()
                header = next(s for s in trace if s.startswith("TRHEAD "))
                self.assertEqual(bench.fields(header)["leg1z"], str(prior + 1))
                edge_rows = [bench.fields(s) for s in trace if s.startswith("TR ")]
                times = [int(row["ms"]) for row in edge_rows if row["leg"] == "1" and
                         int(row["ev"]) & 1 and row["raw"] == "-8"]
                self.assertEqual([t-times[0] for t in times], [0, 6, 6, 7, 7] if name == "job6" else [0, 2])
                with self.assertRaisesRegex(ValueError, "policy"):
                    bench.verify(rows, bench.MARK_START, 1)

    def test_mark_bench_groups_are_bounded_in_time_position_and_event_count(self):
        for case, event in (("overflow", "BURST"), ("split9", "REPEAT"), ("middle", "SPACING"),
                            ("late", "REPEAT"), ("leave", "REPEAT")):
            with self.subTest(case=case):
                rows = self.rows("cl_mark_start_" + case)
                self.assertEqual(bench.fields(rows[0])["reason"], "INDEX")
                self.assertEqual(bench.fields(rows[-3])["kind"], event)
                if case == "middle":
                    self.assertEqual(int(bench.fields(rows[-3])["last"]), 6)
        for case, wanted in (("eight", "max_edges=8 max_ms=0 max_offset=0"),
                             ("wrap", "max_edges=5 max_ms=7 max_offset=0"),
                             ("boundary", "max_edges=2 max_ms=50 max_offset=4")):
            rows = self.rows("cl_mark_start_" + case)
            bench.verify(rows, bench.MARK_START, 1, mark_bench=True)
            self.assertIn("CLMARK " + wanted, rows)

    def test_mark_bench_endurance_and_faults(self):
        for case, job, pulses in (("long_clean", bench.LONG_BENCH_JOB, 1728000),
                                  ("long_extra", bench.LONG_BENCH_JOB, 1728000),
                                  ("soak", bench.ENDURANCE_JOB, 360000)):
            with self.subTest(case=case):
                rows = self.rows("cl_mark_" + case)
                result = bench.verify(rows, job, 1, mark_bench=True)
                self.assertEqual(int(bench.fields(rows[0])["pulses"]), pulses)
                self.assertEqual("Raw Z WARNING" in result, case == "long_extra")
                if job == bench.LONG_BENCH_JOB:
                    self.assertIn("intervals verified: 504", result)
                    self.assertGreaterEqual(int(bench.fields(rows[0])["ms"]), 600000)
                if case == "long_extra":
                    damaged = [s.replace("max_edges=5", "max_edges=9") for s in rows]
                    with self.assertRaisesRegex(ValueError, "Raw Z groups"):
                        bench.verify(damaged, job, 1, mark_bench=True)
        for case, reason in (("missing", "INDEX"), ("hot", "THERMAL_WARNING"), ("link", "LINK_LOST")):
            rows = self.rows("cl_mark_long_" + case)
            self.assertEqual(bench.fields(rows[0])["reason"], reason)
            if case == "missing":
                self.assertEqual(bench.fields(rows[-3])["kind"], "MISSING")

    def test_mark_bench_requires_new_firmware_before_arm(self):
        link = Mock()
        link.command.side_effect = ["CL X1 v=1 state=READY timer=1 enc=1 id=7", "UNKNOWN"]
        with self.assertRaisesRegex(ValueError, "Install the index-mark"):
            bench.run_series(link, bench.LONG_BENCH_JOB, 1, 600, arm="MK")
        self.assertEqual([call.args[0] for call in link.command.call_args_list], ["CL?", "MARK?"])

    def test_fast_ten_turns_and_shutdown_paths(self):
        cases = "ok extra timeout timeout_after still spi fault thermal stop link timer".split()
        for case in cases:
            with self.subTest(case=case):
                lines = [line for line in self.output("fast_" + case).splitlines() if line]
                if case == "timer":
                    continue  # The C fixture asserted that the arm was refused.
                start = lines.index("MOVE X10F START") + 1
                rows = lines[start:lines.index("END10", start)]
                ok, detail = encoder_bench.evidence(rows, True, encoder_bench.FAST)
                self.assertEqual(ok, case == "ok", detail)
                if case == "ok":
                    self.assertIn("Index spacing -4000 to -4000 counts.", " ".join(detail))
                    self.assertRegex(" ".join(detail), r"motion: 17[.]6\d\d s")
                if case == "extra":
                    self.assertIn("captured 11", " ".join(detail))
                    self.assertIn("Index spacing -4000 to 0", " ".join(detail))

    def test_startup_trace_matches_job_and_keeps_index_stop(self):
        for case in ("cl_trace_ok", "cl_trace_quiet", "cl_trace_recross"):
            with self.subTest(case=case):
                lines = [line for line in self.output(case).splitlines() if line]
                head = next(s for s in lines if s.startswith("TRHEAD "))
                records = lines[lines.index(head)+1:lines.index("ENDTRACE")+1]
                link = Mock()
                link.command.return_value = head
                link.line.side_effect = records
                index = bench.fields(next(s for s in lines if s.startswith("CLINDEX ")))
                steps = bench.read_startup_trace(link, 1, index)
                self.assertGreater(steps, 0)
                report = bench.fields(next(s for s in lines if s.startswith("CLRESULT ")))
                self.assertEqual(report["reason"], "DONE" if case == "cl_trace_ok" else "INDEX")
                if case == "cl_trace_ok":
                    self.assertEqual(bench.fields(head)["span"], "500")
                else:
                    self.assertEqual(steps, int(report["pulses"]))
                    self.assertIn("kind=REPEAT", next(s for s in lines if s.startswith("CLINDEX ")))
                    link.log.assert_any_call("This pair matches the STM32 INDEX stop positions and timing.")
                    link.log.assert_any_call("Z counter 4 -> 7. Leg-1 baseline 5")
                    maximum = 1 if case == "cl_trace_recross" else 0
                    link.log.assert_any_call(f"Between leg-1 Z rises: 28 ms, sampled A/B excursion +0..+{maximum} counts.")
                with self.assertRaisesRegex(ValueError, "identity|job"):
                    bench.read_startup_trace(link, 2)
                link.command.return_value = head.replace("dropped=0", "dropped=1")
                link.line.side_effect = records
                with self.assertRaisesRegex(ValueError, "coverage incomplete"):
                    bench.read_startup_trace(link, 1)

    def test_old_firmware_refused_before_startup_arm(self):
        link = Mock()
        link.command.side_effect = ["CL X1 v=1 state=READY timer=1 enc=1 id=1", None]
        with self.assertRaisesRegex(ValueError, "Install the startup trace"), patch("builtins.input") as prompt:
            bench.run_series(link, (64, 200, 1), 1, 600, trace=True)
        prompt.assert_not_called()
        self.assertFalse(any(c.args[0].startswith("ARM") for c in link.command.call_args_list))

    def test_return_capture_replays_submillisecond_pair(self):
        for case in ("ok", "pair", "flat", "outward", "late", "clock"):
            with self.subTest(case=case):
                lines = [line for line in self.output("cl_cap_" + case).splitlines() if line]
                head = next(s for s in lines if s.startswith("ZHEAD "))
                link = Mock()
                link.command.return_value = head
                link.line.side_effect = lines[lines.index(head)+1:lines.index("ENDZCAP")+1]
                reason = bench.fields(next(s for s in lines if s.startswith("CLRESULT ")))["reason"]
                if case == "clock":
                    self.assertEqual(reason, "CONFIG")
                    with self.assertRaisesRegex(ValueError, "clock"):
                        bench.read_return_capture(link, 1)
                    continue
                evidence = bench.fields(next(s for s in lines if s.startswith("CLINDEX ")))
                bench.read_return_capture(link, 1, evidence if reason == "INDEX" else None)
                if case in ("ok", "late"):
                    self.assertEqual(reason, "DONE")
                    link.log.assert_any_call("No second return IRQ within 12 ms of the first.")
                    if case == "late":
                        self.assertEqual((evidence["kind"], evidence["dup"]), ("SAME_MARK", "1"))
                else:
                    self.assertEqual(reason, "INDEX")
                    self.assertEqual((evidence["kind"], evidence["leg"], evidence["batch"], evidence["dt"]),
                                     ("REPEAT", "1" if case == "outward" else "2", "2", "0"))
                    text = "\n".join(call.args[0] for call in link.log.call_args_list)
                    self.assertIn("300.00 us apart", text)
                    self.assertIn("match the STM32 INDEX stop", text)
                    self.assertIn("No intervening LOW sample" if case == "flat" else "was sampled LOW", text)

    def test_two_driver_comparison_uses_same_feedback_and_trip(self):
        job = bench.PROFILES["return-x2"]
        self.assertEqual(job, bench.PROFILES["return-capture"])
        for chip, clean_case, trip_case in (("U4", "cl_cap_ok", "cl_cap_burst"),
                                          ("U5", "cl_cap_u5_ok", "cl_cap_u5_burst")):
            with self.subTest(chip=chip):
                rows = self.rows(clean_case)
                self.assertIn(f"drive={chip} encoder=X1", rows[0])
                bench.verify(rows, job, 1, chip)
                with self.assertRaisesRegex(ValueError, "driver or encoder"):
                    bench.verify(rows, job, 1, "U4" if chip == "U5" else "U5")
                tripped = self.rows(trip_case)
                with self.assertRaisesRegex(ValueError, "kind=BURST leg=2 batch=3"):
                    bench.verify(tripped, job, 1, chip)
        for failure in ("cl_cap_u5_current", "cl_cap_u5_mask", "cl_cap_u5_hot"):
            self.output(failure)

    def test_idle_encoder_reports_new_edges_from_standing_total_without_arming(self):
        for first, last, added in ((4, 4, 0), (4, 6, 2), (2**32-1, 0, 1)):
            link = Mock()
            link.command.side_effect = [
                f"ENC X1 tick={i*200} ab={-2 + (i==5)} z={first if i<10 else last} level=1"
                for i in range(11)]
            with patch.object(bench.time, "sleep"):
                bench.observe_idle_encoder(link)
            self.assertTrue(all(call.args == ("ENC?",) for call in link.command.call_args_list))
            link.log.assert_called_once_with(
                f"Idle X1 for 2000 ms, drivers asleep: A/B change +0, sampled span 1 counts. "
                f"Z total {first} to {last}, new edges {added}, last pin level 1.")
        link.command.side_effect = ["ENC unavailable"]
        with self.assertRaisesRegex(ValueError, "commands LOW"):
            bench.observe_idle_encoder(link)

    def test_u5_requires_new_firmware_j4_confirmation_and_single_job(self):
        ready = "CL X1 v=1 state=READY timer=1 enc=1 id=0"
        idle = "STATUS uptime_ms=500 ENA_X=0 ENA_Y=0 ENA_Z=0 ENC_X1=7"
        version = "ZCAP2 v=1 drive=U5 encoder=X1"
        job = bench.PROFILES["return-x2"]
        link = Mock()
        link.command.side_effect = [ready, None]
        with self.assertRaisesRegex(ValueError, "U5 comparison"), patch("builtins.input") as prompt:
            bench.run_series(link, job, 1, 600, arm="Z2")
        prompt.assert_not_called()
        link.command.side_effect = [ready]
        with self.assertRaisesRegex(ValueError, "one fixed round trip"):
            bench.run_series(link, job, 2, 600, arm="Z2")
        link.command.side_effect = [ready, version, idle]
        with (patch("builtins.input", return_value="RUN X1"), patch.object(bench, "observe_idle_encoder") as at_rest,
              patch.object(bench, "run_one") as start):
            bench.run_series(link, job, 1, 600, arm="Z2")
        at_rest.assert_called_once_with(link)
        start.assert_not_called()
        link.command.side_effect = [ready, version, idle, ready, idle,
                                    "ARMED Z2 steps=-10000 pps=200 cycles=1 previous=0",
                                    "MOVE CL START", idle]
        with (patch("builtins.input", return_value="RUN X2"), patch.object(bench, "observe_idle_encoder"),
              patch.object(bench, "collect", return_value=self.rows("cl_cap_u5_ok")),
              patch.object(bench, "read_return_capture") as capture):
            bench.run_series(link, job, 1, 600, arm="Z2")
        capture.assert_called_once_with(link, 1, None)
        arms = [call.args[0] for call in link.command.call_args_list if call.args[0].startswith("ARM ")]
        self.assertEqual(arms, ["ARM Z2 -10000 200 1 0"])

    def test_return_capture_checks_version_before_arming(self):
        link = Mock()
        link.command.side_effect = ["CL X1 v=1 state=READY timer=1 enc=1 id=0", None]
        with self.assertRaisesRegex(ValueError, "Install the return capture"), patch("builtins.input") as prompt:
            bench.run_series(link, bench.PROFILES["return-capture"], 1, 600, arm="ZC")
        prompt.assert_not_called()
        self.assertFalse(any(call.args[0].startswith("ARM") for call in link.command.call_args_list))

    def test_return_capture_reads_fault_before_exiting_without_rearm(self):
        rows = self.rows("cl_cap_pair")
        link = Mock()
        ready = "CL X1 v=1 state=READY timer=1 enc=1 id=0"
        idle = "STATUS uptime_ms=500 ENA_X=0 ENA_Y=0 ENA_Z=0 ENC_X1=7"
        link.command.side_effect = [ready, idle, "ARMED ZC steps=-10000 pps=200 cycles=1 previous=0",
                                    "MOVE CL START", idle]
        with (patch.object(bench, "collect", return_value=rows), patch.object(bench, "read_return_capture") as read,
              self.assertRaisesRegex(ValueError, "kind=REPEAT")):
            bench.run_one(link, bench.PROFILES["return-capture"], 0, arm="ZC")
        read.assert_called_once_with(link, 1, bench.fields(rows[-3]))
        self.assertEqual([c.args[0] for c in link.command.call_args_list],
                         ["CL?", "STATUS", "ARM ZC -10000 200 1 0", "MOVE CL", "STATUS"])

    def test_u5_soak_uses_original_36_legs_and_reports_distinct_stops(self):
        job = bench.PROFILES["soak-x2"]
        self.assertEqual(job, bench.PROFILES["soak"])
        self.assertEqual(job, (10000, 200, 18))
        rows = self.rows("cl_soak_u5_ok")
        head = bench.fields(rows[0])
        self.assertEqual((head["drive"], head["legs"], head["pulses"]), ("U5", "36", "360000"))
        self.assertGreaterEqual(int(head["ms"]), 1800000)
        link = Mock()
        link.line.side_effect = [*rows, "ENDCL"]
        self.assertEqual(bench.collect(link, 5, False), rows)
        bench.verify(rows, job, 1, "U5")
        with self.assertRaisesRegex(ValueError, "driver or encoder"):
            bench.verify(rows, job, 1, "U4")
        for case, expected in (("index", "kind=BURST leg=7"), ("hot", "THERMAL_WARNING on chip 2"),
                               ("link", "LINK_LOST")):
            with self.subTest(case=case), self.assertRaisesRegex(ValueError, expected):
                bench.verify(self.rows("cl_soak_u5_" + case), job, 1, "U5")

    def test_u5_soak_requires_capability_and_arms_one_endurance_job(self):
        ready = "CL X1 v=1 state=READY timer=1 enc=1 id=0"
        idle = "STATUS uptime_ms=500 ENA_X=0 ENA_Y=0 ENA_Z=0 ENC_X1=7"
        version = "SOAK2 v=1 drive=U5 encoder=X1"
        job = bench.PROFILES["soak-x2"]
        arm = bench.PROFILE_ARMS["soak-x2"]
        link = Mock()
        for params, jobs in ((job, 2), (bench.RETURN_CAPTURE_JOB, 1)):
            link.command.side_effect = [ready]
            with self.assertRaisesRegex(ValueError, "one job"):
                bench.run_series(link, params, jobs, 600, arm=arm)
        link.command.side_effect = [ready, "ZCAP2 v=1 drive=U5 encoder=X1"]
        with self.assertRaisesRegex(ValueError, "U5 endurance"), patch("builtins.input") as prompt:
            bench.run_series(link, job, 1, 600, arm=arm)
        prompt.assert_not_called()
        link.command.side_effect = [ready, version, idle]
        with (patch("builtins.input", return_value="RUN X1"), patch.object(bench, "observe_idle_encoder"),
              patch.object(bench, "run_one") as start):
            bench.run_series(link, job, 1, 600, arm=arm)
        start.assert_not_called()
        link.command.reset_mock()
        link.command.side_effect = [ready, version, idle, ready, idle,
                                    "ARMED S2 steps=10000 pps=200 cycles=18 previous=0", "MOVE CL START", idle]
        with (patch("builtins.input", return_value="RUN X2"), patch.object(bench, "observe_idle_encoder"),
              patch.object(bench, "collect", return_value=self.rows("cl_soak_u5_ok")),
              patch.object(bench, "read_return_capture") as short_trace):
            bench.run_series(link, job, 1, 600, arm=arm)
        short_trace.assert_not_called()
        self.assertEqual([call.args[0] for call in link.command.call_args_list],
                         ["CL?", "SOAK2?", "STATUS", "CL?", "STATUS", "ARM S2 10000 200 18 0", "MOVE CL", "STATUS"])

    def test_runner_reads_trace_after_index_shutdown(self):
        motion = self.rows("cl_trace_quiet")
        link = Mock()
        link.command.side_effect = ["CL X1 v=1 state=READY timer=1 enc=1 id=0",
                                    "STATUS uptime_ms=1 ENA_X=0 ENA_Y=0 ENA_Z=0 ENC_X1=0",
                                    "ARMED CL steps=64 pps=200 cycles=1 previous=0", "MOVE CL START",
                                    "STATUS uptime_ms=400 ENA_X=0 ENA_Y=0 ENA_Z=0 ENC_X1=-1"]
        with (patch.object(bench, "collect", return_value=motion),
              patch.object(bench, "read_startup_trace", return_value=int(bench.fields(motion[0])["pulses"])) as read,
              self.assertRaisesRegex(ValueError, "kind=REPEAT")):
            bench.run_one(link, (64, 200, 1), 0, trace=True)
        read.assert_called_once_with(link, 1, bench.fields(next(line for line in motion if line.startswith("CLINDEX "))))
        self.assertEqual(link.command.call_args.args, ("STATUS",))

    def test_soak_index_duplicate_replay(self):
        job = bench.PROFILES["index-recheck"]
        self.assertEqual(job, (10000, 200, 4))
        for case, batch, dt, offset in (("cl_z_pair", 2, 0, 0), ("cl_z_split", 1, 8, 0),
                                        ("cl_z_boundary", 1, 10, 2)):
            with self.subTest(case=case):
                rows = self.rows(case)
                bench.verify(rows, job, 1)
                evidence = bench.fields(rows[-3])
                self.assertEqual((evidence["kind"], evidence["dup"], evidence["leg"]), ("SAME_MARK", "1", "7"))
                self.assertEqual([int(evidence[key]) for key in ("intervals", "min", "max")], [16, 4000, 4000])
                self.assertEqual((int(evidence["batch"]), int(evidence["dt"])), (batch, dt))
                self.assertEqual(int(evidence["last"]) - int(evidence["anchor"]), offset)
                self.assertEqual(int(evidence["anchor"]), -11603)
                seventh = bench.fields(rows[7], 2)
                self.assertEqual((seventh["z"], seventh["zd"]), ("4", "1"))
                with self.assertRaises(ValueError):
                    bench.verify([s.replace("dup=1", "dup=0") for s in rows], job, 1)

    def test_index_still_stops_on_unqualified_edges(self):
        for case, cause in (("cl_z_first", "REPEAT"), ("cl_z_triple", "BURST"),
                            ("cl_z_third_split", "REPEAT"), ("cl_z_bad_pair", "BURST"),
                            ("cl_z_late", "REPEAT"), ("cl_z_missing_after", "MISSING"),
                            ("cl_chatter", "SPACING"), ("cl_index", "MISSING")):
            with self.subTest(case=case):
                rows = self.rows(case)
                self.assertEqual(bench.fields(rows[0])["reason"], "INDEX")
                evidence = bench.fields(rows[-3])
                self.assertEqual(evidence["kind"], cause)
                with self.assertRaisesRegex(ValueError, f"kind={cause}"):
                    bench.verify(rows, bench.PROFILES["index-recheck"], 1)
                if case == "cl_z_missing_after":
                    self.assertEqual(evidence["dup"], "1")
                    self.assertGreater(int(evidence["anchor"]) - int(evidence["pos"]), 4016)

    def test_original_index_report_still_reads(self):
        old = self.rows("cl_max")
        old = [line.split(" zd=")[0] if line.startswith("CLLEG ") else line for line in old]
        old[-3] = old[-3].split(" dup=")[0]
        summary = bench.verify(old, (-3200, 3000, 3), 1)
        self.assertNotIn("Extra raw Z", summary)

    def test_legacy_profiles(self):
        cases = ("ok readback_x2 enable_x2 thermal_x2 spi_x2 header_x2 open_x2 nfault_x2 stop "
                 "link_loss expired no_encoder legacy").split()
        cases += ["ten_" + x for x in "ok still reverse slip drift index extra chatter stop link spi thermal uart".split()]
        for case in cases:
            with self.subTest(case=case):
                self.output(case)

    def test_recovery_and_both_ends(self):
        for case in ("cl_lag", "cl_trim"):
            rows = self.rows(case)
            bench.verify(rows, (400, 200, 1), 1)
            outward, inward = (bench.fields(row, 2) for row in rows[1:3])
            if case == "cl_lag":
                self.assertGreater(int(outward["pulses"]), 400)
                self.assertGreater(int(outward["adj"]), 0)
            else:
                self.assertGreater(int(outward["trim"]), 0)
            self.assertLessEqual(abs(int(outward["err"])), 4)
            self.assertLessEqual(abs(int(inward["enc"])), 4)
        bench.verify(self.rows("cl_max"), (-3200, 3000, 3), 1)

    def test_evidence_rejects_unsafe_or_stale_result(self):
        rows = self.rows("cl_lag")
        for old, new in (("id=1 ", "id=2 "), ("reason=DONE", "reason=OVERCURRENT"),
                         ("goal=-500", "goal=-499"), ("C019/C012", "C0FF/C012"),
                         ("valid=F", "valid=7"), ("nfault_mask=0", "nfault_mask=2"),
                         ("held=1 ", "held=2 "), ("released=1", "released=99")):
            with self.subTest(old=old), self.assertRaises(ValueError):
                bench.verify([row.replace(old, new) for row in rows], (400, 200, 1), 1)
        with self.assertRaises(ValueError):
            bench.verify(rows[:-1], (400, 200, 1), 1)
        with self.assertRaises(ValueError):
            bench.verify(self.rows("cl_pin_thermal"), (400, 200, 1), 1)

    def test_reverse_repeat_brief_console_and_full_log(self):
        rows = self.rows("cl_reverse_repeat")
        self.assertEqual(bench.PROFILES["reverse-repeat"], (-3200, 500, 3))
        legs = [bench.fields(row, 2) for row in rows[1:7]]
        self.assertEqual([int(leg["goal"]) for leg in legs], [4000, 0] * 3)
        returns = ", ".join(f"{int(leg['err']):+d}" for leg in legs[1::2])
        ready = "CL X1 v=1 state=READY timer=1 enc=1 id=0"
        idle = "STATUS uptime_ms=375 ENA_X=0 ENA_Y=0 ENA_Z=0 ENC_X1=0"
        replies = iter([ready, idle, ready, idle, "ARMED CL steps=-3200 pps=500 cycles=3 previous=0",
                        "MOVE CL START", idle])
        stream = iter(["CLPROG leg=1", "CLLIVE leg=1 enc=123", *rows, "ENDCL"])
        link = Mock()

        def connect(port, log):
            def read(lines):
                line = next(lines)
                log(line)
                return line
            link.log = log
            link.command.side_effect = lambda command: read(replies)
            link.line.side_effect = lambda timeout: read(stream)
            return link

        with tempfile.TemporaryDirectory() as home, redirect_stdout(io.StringIO()) as console:
            with (patch.object(sys, "argv", ["bench", "run", "reverse-repeat", "--brief"]),
                  patch.dict(sys.modules, {"serial": MagicMock()}), patch.object(bench.shutil, "which", return_value=None),
                  patch.object(Path, "home", return_value=Path(home)), patch.object(bench, "Link", side_effect=connect),
                  patch("builtins.input", return_value="RUN X1")):
                bench.main()
            saved, = (Path(home) / "agrigantry-runs").glob("test17-*.txt")
            log = saved.read_text(encoding="utf-8")
        screen = console.getvalue()
        self.assertIn("CLLIVE leg=1 enc=123", log)
        self.assertTrue(all(row in log for row in rows))
        self.assertNotIn("CLLIVE", screen)
        self.assertIn("CLPROG leg=1", screen)
        self.assertIn("reason=DONE", screen)
        self.assertIn(returns, next(line for line in screen.splitlines() if "Back at the same zero" in line))
        self.assertIn("PASS job 1", screen)
        self.assertEqual([call.args[0] for call in link.command.call_args_list].count("MOVE CL"), 1)

    def test_every_return_uses_the_settled_band(self):
        rows = self.rows("cl_reverse_repeat")
        leg = bench.fields(rows[2], 2)
        leg.update(enc="4", err="4", peak="9")
        rows[2] = "CLLEG 2 " + " ".join(f"{key}={value}" for key, value in leg.items())
        summary = bench.verify(rows, bench.PROFILES["reverse-repeat"], 1)
        self.assertIn("+4,", summary)
        rows[2] = rows[2].replace("enc=4 err=4", "enc=5 err=5")
        with self.assertRaisesRegex(ValueError, r"Leg 2 ended at 5"):
            bench.verify(rows, bench.PROFILES["reverse-repeat"], 1)

    def test_one_turn_console_reports_raw_z_and_arms_once(self):
        prior = self.rows("cl_trace_recross") + ["ENDCL"]
        replies = {"CL?": "CL X1 v=1 state=LATCHED timer=1 enc=1 id=1",
                   "STATUS": "STATUS uptime_ms=13010 ENA_X=0 ENA_Y=0 ENA_Z=0 ENC_X1=0",
                   "PAIR?": "PAIR X v=1 state=READY", "CL CLEAR": "CL CLEARED",
                   "ARM X": "ARMED X window_ms=30000", "MOVE X": "MOVE X START"}
        for case, z in (("turn_no_index", 0), ("ok", 1), ("turn_extra_index", 3)):
            with self.subTest(case=case):
                rows = [line for line in self.output(case).splitlines() if line]
                first = next(i for i, row in enumerate(rows) if row.startswith("RESULT X "))
                link = Mock()
                link.command.side_effect = replies.__getitem__
                link.line.side_effect = [*prior, *rows[first:first+3]]
                with patch("builtins.input", return_value="RUN X"):
                    bench.observe_one_turn(link)
                self.assertEqual([call.args[0] for call in link.command.call_args_list],
                                 ["CL?", "STATUS", "PAIR?", "CL?", "STATUS", "CL CLEAR", "ARM X", "MOVE X", "STATUS"])
                self.assertEqual([call.args[0] for call in link.write.call_args_list], [b"CLLOG\n", b"~"])
                self.assertIn(f"Z {z} rising edge", link.log.call_args.args[0])
                self.assertIn("A/B -4000 counts", link.log.call_args.args[0])

    def test_one_turn_latch_and_cancel(self):
        for reason, consent in (("OT_WARNING", "RUN X"), ("INDEX", "")):
            with self.subTest(reason=reason):
                link = Mock()
                link.command.side_effect = ["CL X1 v=1 state=LATCHED timer=1 enc=1 id=7",
                                            "STATUS uptime_ms=1 ENA_X=0 ENA_Y=0 ENA_Z=0 ENC_X1=0",
                                            "PAIR X v=1 state=READY"]
                link.line.side_effect = [f"CLRESULT id=7 reason={reason}", "ENDCL"]
                with patch("builtins.input", return_value=consent) as prompt:
                    if reason == "INDEX":
                        bench.observe_one_turn(link)
                        prompt.assert_called_once()
                    else:
                        with self.assertRaisesRegex(ValueError, "different stop"):
                            bench.observe_one_turn(link)
                        prompt.assert_not_called()
                self.assertEqual([call.args[0] for call in link.command.call_args_list], ["CL?", "STATUS", "PAIR?"])
                link.write.assert_called_once_with(b"CLLOG\n")

    def test_one_turn_uncertain_start_stops_without_replay(self):
        link = Mock()
        ready = "CL X1 v=1 state=READY timer=1 enc=1 id=0"
        idle = "STATUS uptime_ms=10 ENA_X=0 ENA_Y=0 ENA_Z=0 ENC_X1=0"
        link.command.side_effect = [ready, idle, "PAIR X v=1 state=READY", ready, idle,
                                    "ARMED X window_ms=30000", None]
        with patch("builtins.input", return_value="RUN X"), self.assertRaisesRegex(ValueError, "Unconfirmed"):
            bench.observe_one_turn(link)
        link.write.assert_called_once_with(b"!")
        self.assertEqual([call.args[0] for call in link.command.call_args_list].count("MOVE X"), 1)
        rows = [line for line in self.output("turn_extra_index").splitlines() if line]
        first = next(i for i, row in enumerate(rows) if row.startswith("RESULT X "))
        link.reset_mock()
        link.command.side_effect = [ready.replace("READY", "LEGACY_USED"), idle, "PAIR X v=1 state=USED",
                                    rows[first], idle]
        link.line.side_effect = rows[first+1:first+3]
        with patch("builtins.input") as prompt:
            bench.observe_one_turn(link)
            prompt.assert_not_called()
        link.write.assert_not_called()
        self.assertEqual([call.args[0] for call in link.command.call_args_list], ["CL?", "STATUS", "PAIR?", "RESULT", "STATUS"])

    def test_laptop_launcher_only_transfers_console_before_interactive_run(self):
        commands = []
        def simulate_process(argv, check, cwd=None):
            self.assertTrue(check)
            commands.append(argv)
            if argv[0] == "scp":
                console = Path(cwd) / argv[-2]
                with zipfile.ZipFile(console) as bundle:
                    self.assertEqual(set(bundle.namelist()), {"__main__.py", "encoder_bench.py"})
                    self.assertIsNone(bundle.testzip())
                    link = Mock()
                    with patch.object(sys, "argv", [str(console)]), self.assertRaisesRegex(ValueError, "console package"):
                        bench.install(link)
                    link.command.assert_not_called()
            return subprocess.CompletedProcess(argv, 0)

        with (patch.object(sys, "argv", ["start_x1_repeatability.py", "pi@fixture"]),
              patch.object(subprocess, "run", side_effect=simulate_process), redirect_stdout(io.StringIO())):
            launcher.main()
        self.assertEqual([cmd[0] for cmd in commands], ["scp", "ssh"])
        upload = commands[0][-1].split(":", 1)[1]
        self.assertIn(f"mv -- {upload} ", commands[1][-1])
        self.assertEqual(commands[1][1:4], ["-t", "--", "pi@fixture"])
        self.assertTrue(commands[1][-1].endswith("run reverse-repeat --brief"))
        with (patch.object(sys, "argv", ["start_x1_repeatability.py", "--observe-turn", "pi@fixture"]),
              patch.object(subprocess, "run", side_effect=simulate_process), redirect_stdout(io.StringIO())):
            launcher.main()
        self.assertTrue(commands[-1][-1].endswith("observe-turn"))
        with (patch.object(sys, "argv", ["start_x1_repeatability.py", "pi@fixture"]), redirect_stdout(io.StringIO()),
              patch.object(subprocess, "run", side_effect=subprocess.CalledProcessError(1, "scp")) as failed,
              self.assertRaises(subprocess.CalledProcessError)):
            launcher.main()
        self.assertEqual(failed.call_count, 1)

    def test_no_duplicate_motion_on_uncertain_ack(self):
        link = Mock()
        ack = "ARMED CL steps=400 pps=200 cycles=1 previous=0"
        link.command.side_effect = ["CL X1 v=1 state=READY timer=1 enc=1 id=0",
                                    "STATUS uptime_ms=123 ENA_X=0 ENA_Y=0 ENA_Z=0 ENC_X1=0", ack, None]
        with self.assertRaises(ValueError):
            bench.run_one(link, (400, 200, 1), 0)
        link.write.assert_called_once_with(b"!")
        self.assertEqual([a.args[0] for a in link.command.call_args_list].count("MOVE CL"), 1)

    def test_generated_timer_and_explicit_arming(self):
        link = Mock()
        link.command.return_value = "CL X1 v=1 state=READY timer=0 enc=1 id=0"
        with self.assertRaises(ValueError):
            bench.run_series(link, (400, 200, 1), 1, 600)
        link.command.side_effect = ["CL X1 v=1 state=READY timer=1 enc=1 id=3",
                                    "STATUS uptime_ms=123 ENA_X=0 ENA_Y=0 ENA_Z=0 ENC_X1=0"]
        with patch("builtins.input", return_value=""):
            bench.run_series(link, (400, 200, 1), 1, 600)
        self.assertFalse(any(c.args[0].startswith("ARM ") for c in link.command.call_args_list))

    def test_package_requires_matching_timer_source_and_elf(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            tool = root / "tools/closed_loop_bench.py"
            tool.parent.mkdir()
            tool.write_text("# package test fixture\n")
            (tool.parent / "encoder_bench.py").write_text("# test fixture\n")
            src = root / "Core/Src"
            src.mkdir(parents=True)
            (root / "AgriGantry_Rev1_Bringup.ioc").write_text("PE3.Signal=S_TIM20_CH2\nPE3.GPIO_Label=STEP_X\n")
            (src / "main.c").write_text("MX_TIM20_Init();\nPiUart_Init();\n")
            tim = ("void MX_TIM20_Init(void) {\nhtim20.Init.Prescaler = 15;\nhtim20.Init.Period = 999;\n"
                   "htim20.Init.CounterMode = TIM_COUNTERMODE_UP;\nhtim20.Init.RepetitionCounter = 0;\n"
                   "sConfigOC.OCMode = TIM_OCMODE_PWM2;\nsConfigOC.Pulse = 996;\n"
                   "sConfigOC.OCPolarity = TIM_OCPOLARITY_HIGH;\nsConfigOC.OCIdleState = TIM_OCIDLESTATE_RESET;\n"
                   "HAL_TIM_PWM_ConfigChannel(&htim20, &sConfigOC, TIM_CHANNEL_2);\n}\nGPIO_AF6_TIM20\n")
            image = root / "fixture.elf"
            image.write_bytes(b"Test ELF fixture only")
            package = root / "agrigantry-test17.pyz"
            with (patch.object(bench, "__file__", str(tool)), patch.object(bench.subprocess, "check_output") as nm):
                (src / "tim.c").write_text(tim.replace("PWM2", "PWM1"))
                with self.assertRaisesRegex(ValueError, "Generate TIM20_CH2"):
                    bench.package(image)
                nm.assert_not_called()
                (src / "tim.c").write_text(tim)
                nm.return_value = "00000000 T X1_RunPositionJob\n"
                with self.assertRaisesRegex(ValueError, "ELF"):
                    bench.package(image)
                self.assertFalse(package.exists())
                nm.return_value += "00000100 T MX_TIM20_Init\n"
                bench.package(image)
                with zipfile.ZipFile(package) as packed:
                    self.assertEqual(packed.read("test17.elf"), image.read_bytes())
                    self.assertEqual(packed.read("SHA256").decode(), hashlib.sha256(image.read_bytes()).hexdigest())

    def test_scheduler_aborts_on_reset_and_idle_drift(self):
        link = Mock()
        link.command.return_value = "CL X1 v=1 state=READY timer=1 enc=1 id=0"
        with self.assertRaises(ValueError):
            bench.run_one(link, (400, 200, 1), 1)
        with (patch.object(bench, "state", return_value=("READY", ("1", "1"), 0)),
              patch.object(bench, "require_idle", return_value=0), patch("builtins.input", return_value="RUN X1"),
              patch.object(bench.time, "sleep"), patch.object(bench, "run_one", side_effect=[1, 20]) as run,
              self.assertRaisesRegex(ValueError, "drift")):
            bench.run_series(link, (400, 200, 1), 3, 60)
        self.assertEqual(run.call_count, 2)

    def test_live_reader_stops_heartbeats_at_result(self):
        link = Mock()
        rows = self.rows("cl_lag")
        link.line.side_effect = ["CLPROG leg=1", "CLLIVE leg=1 enc=-17", *rows, "ENDCL"]
        self.assertEqual(bench.collect(link, 10, True), rows)
        link.write.assert_called_once_with(b"~")

    def test_stop_and_loss_challenges(self):
        for challenge, case in (("stop-test", "cl_stop"), ("link-test", "cl_link")):
            with self.subTest(challenge=challenge):
                rows = self.rows(case)
                bench.verify_stop(rows, challenge, 1)
                link = Mock()
                link.line.side_effect = ["CLPROG leg=1", "CLLIVE leg=1 enc=-56", *rows, "ENDCL"]
                self.assertEqual(bench.collect(link, 20, True, challenge), rows)
                self.assertEqual([c.args[0] for c in link.write.call_args_list],
                                 [b"~", b"!"] if challenge == "stop-test" else [b"~"])

    def test_install_checks_identity_and_never_arms(self):
        idle = "STATUS uptime_ms=375 ENA_X=0 ENA_Y=0 ENA_Z=0 ENC_X1=-3"
        link = Mock()
        link.command.side_effect = [idle, "TEN X v=1 state=USED", "CL X1 v=1 state=READY timer=1 enc=1 id=0", idle]
        package = Path(self.temp.name) / "install-fixture.pyz"
        data = b"native-test fixture only"
        with zipfile.ZipFile(package, "w") as z:
            z.writestr("test17.elf", data)
            z.writestr("SHA256", hashlib.sha256(data).hexdigest())

        def openocd(argv, cwd, **kwargs):
            self.assertEqual(argv[-1], "program test17.elf verify reset exit")
            self.assertEqual((Path(cwd) / "test17.elf").read_bytes(), data)
            return subprocess.CompletedProcess(argv, 0, stdout="Verified OK")

        with (patch.object(sys, "argv", [str(package)]), patch.object(bench.time, "sleep"),
              patch.object(bench.subprocess, "run", side_effect=openocd)):
            bench.install(link)
        self.assertEqual([a.args[0] for a in link.command.call_args_list], ["STATUS", "TEN?", "CL?", "STATUS"])
        link.write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
