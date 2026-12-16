"""Execute the Pi command loop against the compiled Mega pin simulator over stdin/stdout."""

from pathlib import Path
import json
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hardware.panel_garden import PanelGarden, wire_command
from hardware.gantry_geometry import SPOTS


def replay(binary):
    settings = dict(drive_pulses_per_rev=dict(x1=1600, x2=1600, y=3200, z=800),
                    signed_travel_mm=[-150,120,-80], bed_xy_mm=[10,10,90,100],
                    seeder_dock_mount_mm=[60,40,55], clearance_mount_z_mm=10,
                    seeder_extract_x_mm=10, approach_z_mm=5, seeder_tip_below_mount_mm=20,
                    seeder_guide=dict(travel_z_mm=10, withdraw_x_mm=10, dock_hover_mm=2,
                                      c3_pickup_mount_mm=[65,50,55], c3_hover_mm=5),
                    seed_tray_tip_mm={"radish": [70,50,75]}, release_tip_z_mm=85)
    with tempfile.TemporaryDirectory() as tmp, subprocess.Popen(
        [binary, "serial-replay"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as mega:
        try:
            profile = Path(tmp) / "machine.json"
            profile.write_text(json.dumps(settings))
            pi = PanelGarden(profile, "test")
            events = []
            routes = []
            tool_moves = []

            class Wire:
                def write(self, data):
                    for command in data.decode().splitlines():
                        if command.startswith(("WORLD DRY ", "WORLD PLANT ", "WORLD SOW ")):
                            routes.append(command.split("*")[0].split())
                        if command.startswith(("WORLD PICK ", "WORLD PARK ")):
                            tool_moves.append(command.split()[1])
                        mega.stdin.write(command + "\n")
                        mega.stdin.flush()
                        for line in mega.stdout:
                            line = line.rstrip()
                            if line == "#end":
                                break
                            pi._line(line)
                            events.append(line)
                        else:
                            raise AssertionError("Mega replay exited without a reply.")

            wire = Wire()

            def request(action, **fields):
                result = pi.request(dict(action=action, **fields), "test")
                assert result["ok"], (action, result)

            def until(condition, limit=12000):
                for _ in range(limit):
                    request("watch")
                    pi._service(wire, time.monotonic())
                    wire.write(b"#tick\nWORLD STATE\n")
                    assert not pi.blocked, (pi.message, events[-12:])
                    if condition():
                        return
                raise AssertionError((pi.message, pi.pose, pi.demo, events[-12:]))

            wire.write(b"WORLD?\nWORLD OPEN\nWORLD STATE\n")
            wire.write(wire_command("WORLD CAPS"))
            assert pi.seed_support
            assert "AGRIGANTRY-PANEL-WORLD-v1" in events
            assert pi.request({"action": "reference"}, "test")["ok"]
            pi._service(wire, time.monotonic())
            assert pi.request({"action":"plant", "spot":"B2", "crop":"radish"}, "test")["ok"]
            for _ in range(2000):
                pi.request({"action":"watch"}, "test")
                pi._service(wire, time.monotonic())
                wire.write(b"#tick\nWORLD STATE\n")
                if pi.active is None:
                    break
            assert pi.spots["B2"]["stage"] == "completed", pi.message
            final = PanelGarden(profile, "test").spots["B2"]
            assert final == {"crop":"radish", "stage":"completed"}
            # B2 is row 2 at X 50 mm and column B at Y 77.5 mm.
            assert any(s.startswith("TOOL,OFF,VACUUM") and s.endswith(",-1000,8200,-3500,DROP") for s in events)
            assert any(s.startswith("POSE,DONE,PLANT,,-1400,5200,2000") for s in events)
            # C3 preview can run before the installed needle's lettuce pickup is taught.
            events.clear()
            routes.clear()
            request("demo_start", crop="c3")
            assert not pi.request(dict(action="queue_real", spot="A1", crop="lettuce"), "test")["ok"]
            until(lambda: pi.demo.phase == "Dry visit B3" and pi.started)
            request("demo_end")
            until(lambda: pi.demo is None)
            assert [r[1] for r in routes] == ["DRY"] * 6
            assert [tuple(map(int, r[8:11])) for r in routes] == [
                (67, 4600, 2000), (67, 8200, 2000),       # A1, B1
                (-1000, 4600, 2000), (-1000, 8200, 2000), # A2, B2
                (-2067, 4600, 2000), (-2067, 8200, 2000), # A3, B3
            ]
            assert sum(line.startswith("POSE,PHASE,DRY_PICK,") for line in events) == 6
            assert not any(line.startswith("TOOL,ON,") for line in events)
            # Supervised buttons use the existing single-axis sketch and never start a pump.
            events.clear()
            for move in ("dock_hover", "seat", "seat", "withdraw", "travel", "c3_y", "c3_x", "c3_hover"):
                assert pi.request({"action":"guide", "move":move}, "test")["ok"], (move, pi.get_status())
                for _ in range(2000):
                    pi.request({"action":"watch"}, "test")
                    pi._service(wire, time.monotonic())
                    wire.write(b"#tick\nWORLD STATE\n")
                    if not pi.active:
                        break
                assert pi.message == "Move complete.", (move, pi.message)
            assert tuple(pi.pose) == (-1600,6000,-2000), pi.pose
            assert not any(s.startswith("TOOL,ON,") for s in events)

            assert pi.request({"action":"guide", "move":"travel"}, "test")["ok"]
            pi._service(wire, time.monotonic())
            wire.write(b"#tick\nWORLD STATE\n")
            assert pi.request({"action":"brake"}, "test")["ok"]
            for _ in range(40):
                pi._service(wire, time.monotonic())
                wire.write(b"#tick\nWORLD STATE\n")
                if not pi.active:
                    break
            assert any(s.startswith("POSE,CANCELLED,Z,") for s in events)
            assert not pi.blocked and len(pi.ranges) == 3 and not pi.active, pi.message

            events.clear()
            pickup_depth = pi.geometry.mm("z", pi.pose[2], pi.ranges)
            request("take_here", crop="lettuce")
            until(lambda: pi.trial and pi.trial.holding)
            request("trial_cancel")
            until(lambda: not pi.active)
            assert len(pi.ranges) == 3 and pi.attached == "seeder" and not pi.blocked
            assert pi.spots["A1"]["stage"] == "empty" and "seed_pickup_mount_mm" not in pi.geometry.settings
            request("goto", axis="z", mm=pickup_depth)
            until(lambda: not pi.active)
            events.clear()
            request("take_here", crop="lettuce")
            until(lambda: pi.trial and pi.trial.holding)
            assert len([e for e in events if e.startswith("TOOL,ON,VACUUM")]) == 1
            assert not any(e.startswith("TOOL,OFF,VACUUM") for e in events)
            for _ in range(160):  # Hold over the tray for 12.8 s, longer than the bench cutoff.
                request("watch")
                pi._service(wire, time.monotonic())
                wire.write(b"#held-noise\n#tick\nWORLD STATE\n")
                assert pi.trial.holding and pi.vacuum_on and not pi.blocked
            assert not pi.request(dict(action="trial_deliver", spot="A1", at_travel=True), "elsewhere")["ok"]
            request("trial_deliver", spot="A1", at_travel=True)
            until(lambda: not pi.active)
            assert pi.spots["A1"]["stage"] == "completed" and pi.attached == "seeder"
            target = tuple(pi.geometry.trial_drop("A1", pi.ranges, True))
            assert pi.pose == target and any(e.startswith("TOOL,OFF,VACUUM") and
                e.endswith("," + ",".join(map(str, target)) + ",DROP") for e in events)
            # A catch-container trial must preserve this fixture's previously taught bed release height.
            assert PanelGarden(profile, "test").geometry.drop_mount_z() == 65
            assert "lettuce" in pi.get_status()["panel"]["dry_trays"]
            request("park", tool="seeder")
            until(lambda: not pi.active)
            assert pi.attached is None

            # A full pass with no dragged seed must reach the saved contact six
            # times with no vacuum gate transitions, including during the lifts.
            contact = pi.geometry.route("B1", "lettuce", pi.ranges)[3:6]
            contact_xyz = ",".join(map(str, contact))
            events.clear()
            request("demo_start", crop="c3_pickup")
            until(lambda: pi.demo.phase == "Dry visit B3" and pi.started)
            request("demo_end")
            until(lambda: pi.demo is None)
            assert events.count("POSE,PHASE,DRY_PICK,," + contact_xyz) == 6
            assert not any(e.startswith(("#GATE,", "TOOL,ON,")) for e in events)
            assert pi.active is None and not pi.vacuum_on

            events.clear()
            routes.clear()
            request("demo_start", crop="c3_pickup")
            until(lambda: pi.active == "dry" and pi.started)
            assert any(e.startswith("POSE,DONE,Y,,1000,2000,2000") for e in events)  # X/Y home; Z stays at travel.
            assert not any(e.startswith("TOOL,ON,") for e in events)
            request("queue_real", crop="lettuce", spot="B1")
            assert not pi.request(dict(action="queue_real", crop="lettuce", spot="B1"), "test")["ok"]
            assert pi.spots["B1"]["stage"] == "empty" and len(routes) == 1
            until(lambda: pi.demo and pi.demo.passes == 1)
            assert [r[1] for r in routes] == ["DRY","PLANT","DRY","DRY","DRY","DRY","DRY"], routes
            dry_destinations = [tuple(map(int, r[8:10])) for r in routes if r[1] == "DRY"]
            assert dry_destinations == [tuple(pi.geometry.trial_drop(s, pi.ranges, True)[:2]) for s in SPOTS]
            # The Mega reports DRY_PICK only after the vertical approach has completed.
            # Compare the executed XYZ and subsequent lift to the one real, queued pickup.
            assert events.count("POSE,PHASE,DRY_PICK,," + contact_xyz) == 6
            at_travel = [*contact[:2], pi.geometry.raw("z", pi.geometry.dock_parameters("seeder")[0], pi.ranges)]
            assert at_travel[2] > contact[2]
            assert events.count("POSE,PHASE,MOVE_TO_DROP_X,," + ",".join(map(str, at_travel))) == 7
            assert sum(e.startswith("POSE,PHASE,DRY_DROP,") for e in events) == 6
            assert sum(e.startswith("TOOL,ON,VACUUM") for e in events) == 1
            edges = [e.split(",") for e in events if e.startswith("#GATE,")]
            assert [edge[1] for edge in edges] == ["1", "0"]
            assert list(map(int, edges[0][3:])) == contact
            assert list(map(int, edges[1][3:])) == pi.geometry.trial_drop("B1", pi.ranges, False)
            assert pi.spots["B1"]["stage"] == "completed" and pi.spots["A2"]["stage"] == "empty"
            until(lambda: pi.active == "dry" and pi.started)
            assert routes[-1][8:10] == routes[0][8:10]
            request("demo_end")
            until(lambda: pi.demo is None)
            assert pi.active is None and sum(e.startswith("TOOL,ON,VACUUM") for e in events) == 1

            # Two physical-model passes. The second client promotes B3 mid-carry;
            # a request for the already-started A1 is deferred until the next pass.
            events.clear()
            routes.clear()
            tool_moves.clear()
            request("plant_loop", crop="radish")
            until(lambda: pi.active == "sow" and pi.demo.vacuum_seen)
            for spot in ("B3", "A1"):
                reply = pi.request(dict(action="queue_real", spot=spot, crop="lettuce"), "observer")
                assert reply["ok"], reply
            assert not pi.request(dict(action="demo_end"), "observer")["ok"]
            until(lambda: pi.demo.passes == 1 and pi.active == "pick")
            assert pi.pose == (1000,2000,2000) and not pi.vacuum_on
            assert tool_moves == ["PICK", "PARK", "PICK"]
            until(lambda: len(routes) == 12 and pi.active == "sow")
            request("demo_end")
            until(lambda: not pi.demo)
            assert pi.attached is None and pi.pose == (1000,2000,2000)
            assert tool_moves == ["PICK", "PARK"] * 2
            assert [r[1] for r in routes] == ["SOW"] * 12
            order = ("A1", "B3", "B1", "A2", "B2", "A3", *SPOTS)
            # Lettuce was taught live. Its station differs from the radish station.
            assert routes[1][5:8] == routes[6][5:8] and routes[0][5:8] != routes[1][5:8]
            gates = [[int(v) for v in e.split(",")[1:]] for e in events if e.startswith("#GATE,")]
            assert len(gates) == 24
            for i, (route, spot) in enumerate(zip(routes, order)):
                on, off = gates[2*i:2*i+2]
                destination = pi.geometry.trial_drop(spot, pi.ranges, False)
                assert on[0] == 1 and on[2:] == list(map(int, route[5:8]))
                assert off[0] == 0 and off[2:] == destination == list(map(int, route[8:11]))
                assert off[1] - on[1] >= 1500 and destination[2] < pi.pose[2]
            assert "Completed passes: 2" in pi.message
            assert all(s["stage"] == "completed" for s in PanelGarden(profile, "test").spots.values())

            # A graceful finish mid-carry delivers just that seed, parks and goes to XY zero.
            events.clear()
            tool_moves.clear()
            request("plant_loop", crop="lettuce")
            until(lambda: pi.active == "sow" and pi.vacuum_on)
            request("demo_end")
            until(lambda: not pi.demo)
            assert tool_moves == ["PICK", "PARK"] and pi.pose == (1000,2000,2000)
            assert sum(e.startswith("#GATE,1,") for e in events) == 1
            assert sum(e.startswith("#GATE,0,") for e in events) == 1
            assert "Completed passes: 0" in pi.message

            # The dashboard can park at 50% on the installed sketch without opening a new USB session.
            spans_before = dict(pi.ranges)
            events.clear()
            request("home_all")
            until(lambda: pi.active is None)
            assert "at 50%" in pi.message and pi.pose == (-2000, 6800, -1000), (pi.message, pi.pose)
            assert any(e.startswith("POSE,DONE,XYZ,") for e in events) and pi.ranges == spans_before
            assert not any(e.startswith("#GATE,1,") for e in events)

            # Retouch both stations and run the next loop through this same Pi / Mega connection.
            for axis, mm in (("z", 10), ("y", 42), ("x", 62), ("z", 54)):
                request("goto", axis=axis, mm=mm)
                until(lambda: pi.active is None)
            new_dock = pi.pose
            request("save", station="seeder")
            for move in ("withdraw", "travel"):
                request("guide", move=move)
                until(lambda: pi.active is None)
            for axis, mm in (("y", 52), ("x", 67), ("z", 50)):
                request("goto", axis=axis, mm=mm)
                until(lambda: pi.active is None)
            new_seed = pi.pose
            request("save", station="pickup", crop="lettuce")
            request("park", tool="seeder")
            until(lambda: pi.active is None)
            events.clear()
            routes.clear()
            request("plant_loop", crop="lettuce")
            until(lambda: pi.demo and pi.demo.vacuum_seen)
            request("demo_end")
            until(lambda: pi.demo is None)
            assert tuple(map(int, routes[0][2:8])) == new_dock + new_seed
            gate_on = next(e.split(",") for e in events if e.startswith("#GATE,1,"))
            assert tuple(map(int, gate_on[3:])) == new_seed
            assert pi.attached is None and pi.ranges == spans_before and not pi.vacuum_on

            # The same HUD arrow uses a bounded target while referenced and a held
            # jog while finding the datum. Both releases must actually stop the sketch.
            for referenced in (True, False):
                if not referenced:
                    wire.write(b"WORLD OPEN\nWORLD STATE\n")
                    assert not pi.ranges
                start_x = pi.pose[0]
                old_ranges = dict(pi.ranges)
                events.clear()
                press = pi.request(dict(action="jog_start", axis="x", sign=1), "test")["press"]
                pi._service(wire, time.monotonic())
                assert not pi.started
                for _ in range(30):
                    request("jog_keep", press=press)
                    pi._service(wire, time.monotonic())
                    wire.write(b"#tick\nWORLD STATE\n")
                    if start_x - pi.pose[0] > 12 * pi.geometry.pulses_per_mm["x"]:
                        break
                assert pi.started and start_x - pi.pose[0] > 12 * pi.geometry.pulses_per_mm["x"], pi.message
                request("jog_release", press=press)
                until(lambda: pi.active is None)
                stopped = pi.pose
                wire.write(b"#tick\n#tick\nWORLD STATE\n")
                assert not pi.blocked and pi.moving == 0 and pi.pose == stopped and pi.ranges == old_ranges
                assert not any(e.startswith("TOOL,ON,") for e in events)
        finally:
            mega.stdin.close()


if __name__ == "__main__":
    replay(sys.argv[1])
