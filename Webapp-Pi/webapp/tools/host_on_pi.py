"""Upload this dashboard over SSH and start it on the Pi. Run on the laptop."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.request import urlopen


APP = Path(__file__).resolve().parents[1]
RUNNERS = {"stm32": "run_stm32.py", "paired-x": "run_stm32.py", "arduino": "run_arduino.py",
           "arduino-garden": "run_arduino.py", "simulated": "run.py"}
PANEL_REFERENCE = "garden-reference-20261212.json"
PANEL_PICKUP = "lettuce-c2-20261212.json"
FILES = ["app.py", "config.py", "requirements.txt", "garden-machine.example.json",
         *sorted(set(RUNNERS.values())), "tools/host_on_pi.py"]


def upload(host, mode, flash_mega=False, foreground=False, apply_panel_calibration=False):
    files = [APP / f for f in FILES] + list((APP / "hardware").glob("*.py"))
    for directory in ("static", "templates"):
        files += [p for p in (APP / directory).rglob("*") if p.is_file()]
    entries = {p.relative_to(APP).as_posix(): p for p in files}
    if mode == "arduino-garden":
        records = APP.parents[1] / "data" / "manual_calibration"
        for name in ("garden-reference-20261211.json", PANEL_REFERENCE, PANEL_PICKUP):
            entries[name] = records / name
    remote_options = ["--profile", mode]
    if apply_panel_calibration:
        remote_options.append("--apply-panel-calibration")
    if flash_mega:
        if mode != "arduino-garden":
            raise ValueError("Mega firmware installation requires the arduino-garden profile.")
        image = APP.parents[1] / "Firmware/.pio/build/megaatmega2560-panel-jog/firmware.hex"
        if not image.is_file():
            raise FileNotFoundError(f"Build the Mega panel firmware first. Missing {image}")
        entries["firmware.hex"] = image
        remote_options.append("--flash-mega")
    digest = hashlib.sha256()
    with tempfile.TemporaryFile() as payload:
        with tarfile.open(fileobj=payload, mode="w:gz") as archive:
            for name, path in sorted(entries.items()):
                digest.update(name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
                archive.add(path, arcname=name, recursive=False)
        byte_count = payload.tell()
        payload.seek(0)
        version = digest.hexdigest()
        if foreground:
            remote_options.append("--foreground")
        # Leave SSH stdin open after the archive in foreground mode. EOF after
        # deployment means the operator closed the host (including Ctrl+C).
        stage_input = (
            f'head -c {byte_count} >"$stage/.incoming"; '
            f'test "$(wc -c <"$stage/.incoming")" -eq {byte_count}; '
            'if ! test -f "$stage/.complete"; then tar -xzf "$stage/.incoming" -C "$stage" && touch "$stage/.complete"; fi; '
            'rm -f "$stage/.incoming"'
        ) if foreground else (
            'if test -f "$stage/.complete"; then cat >/dev/null; '
            'else tar -xzf - -C "$stage" && touch "$stage/.complete"; fi'
        )
        remote = (
            'set -eu; umask 077; base="$HOME/.local/share/agrigantry-gabriel"; '
            f'stage="$base/release.{version}"; mkdir -p "$stage"; '
            f'(flock -x 9; {stage_input}) 9>"$base/upload.lock"; '
            'cd "$stage"; exec python3 tools/host_on_pi.py '
            + shlex.join(["--start-upload", version, *remote_options])
        )
        print(f"Uploading the {mode} dashboard to {host} via SSH.", flush=True)
        ssh = ["ssh", "-T", "-o", "ConnectTimeout=8", "--", host, remote]
        if not foreground:
            return subprocess.run(ssh, stdin=payload).returncode
        # Windows must deliver Ctrl+C to this launcher, leaving ssh alive long
        # enough to see EOF, shut down the matching Pi host and print confirmation.
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        with subprocess.Popen(ssh, stdin=subprocess.PIPE, creationflags=flags) as child:
            try:
                shutil.copyfileobj(payload, child.stdin)
                child.stdin.flush()
                while child.poll() is None:
                    time.sleep(0.25)  # An infinite process wait cannot receive Ctrl+C on Windows.
                return child.returncode
            except KeyboardInterrupt:
                print("Stopping the dashboard on the Pi.", flush=True)
            except BrokenPipeError:
                pass
            finally:
                try:
                    child.stdin.close()
                except BrokenPipeError:
                    pass
            return child.wait()


def read_api(port, route):
    with urlopen(f"http://127.0.0.1:{port}/api/{route}", timeout=1) as response:
        return json.load(response)


def profile_matches(snapshot, mode):
    if mode == "paired-x":
        return snapshot["mode"] == "stm32" and snapshot.get("paired_x") is not None
    return snapshot["mode"] == mode and snapshot.get("paired_x") is None


def owns_server(state, base):
    if not state:
        return False
    process = Path("/proc") / str(state["pid"])
    try:
        directory = (process / "cwd").resolve(strict=True)
        argv = (process / "cmdline").read_bytes().split(b"\0")
        runner = directory / RUNNERS[state["profile"]]
        return directory.parent == base and directory.name.startswith("release.") and os.fsencode(runner) in argv
    except (OSError, KeyError):
        return False


def free_port():
    for port in range(5000, 5011):
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("", port))
                return port
            except OSError:
                continue
    raise RuntimeError("Pi ports 5000 through 5010 are occupied.")


def report(port):
    address = os.environ["SSH_CONNECTION"].split()[2]
    host = f"[{address}]" if ":" in address else address
    print(f"Phone dashboard: http://{host}:{port}/", flush=True)
    print(f"Controller status: http://{host}:{port}/api/status", flush=True)


def require_idle_for_flash(snapshot):
    panel = snapshot.get("panel") or {}
    if (not profile_matches(snapshot, "arduino-garden") or not snapshot.get("hardware_connected")
            or panel.get("active") or panel.get("demo") or panel.get("vacuum_on")
            or any(axis.get("moving") for axis in snapshot.get("axes", {}).values())):
        raise RuntimeError("Wait for a connected, idle Mega garden before installing its firmware.")


def stop_owned(state, base):
    if not owns_server(state, base):
        return
    os.kill(state["pid"], signal.SIGTERM)
    for _ in range(40):
        if not owns_server(state, base):
            return
        time.sleep(0.1)
    raise RuntimeError("The previous Gabriel dashboard is still shutting down.")


def check_garden_idle(snapshot):
    if (not profile_matches(snapshot, "arduino-garden") or snapshot["panel"].get("active") or
            snapshot["panel"].get("demo") or snapshot["panel"].get("vacuum_on") or
            any(axis["moving"] for axis in snapshot["axes"].values())):
        raise RuntimeError("Finish or stop motion in the dashboard, then stop the host.")


def stop_managed_garden(expected=None):
    import fcntl

    base = Path.home() / ".local/share/agrigantry-gabriel"
    state_file = base / "server.json"
    if state_file.exists():
        with (base / "deploy.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = json.loads(state_file.read_text()) if state_file.exists() else {}
            if expected and state != expected:
                print("This session has already ended.")
                return
            if state.get("profile") == "arduino-garden" and owns_server(state, base):
                check_garden_idle(read_api(state["port"], "status"))
                stop_owned(state, base)
                state_file.unlink()
                print("Garden dashboard stopped. Its Mega USB port is released.", flush=True)
                return
    print("No managed Arduino garden dashboard is running.", flush=True)


def stop_from_laptop(host):
    # Also works with releases installed before the stop command existed.
    with Path(__file__).open("rb") as script:
        return subprocess.run(["ssh", "-T", "-o", "ConnectTimeout=8", "--", host,
                               "python3 - --stop-managed-garden"], stdin=script).returncode


def with_panel_calibration(settings, reference, pickup=None):
    """Import each survey and pickup once so later operator teachings survive relaunches."""
    from hardware.gantry_geometry import AXES, GantryGeometry, coordinates

    recorded = GantryGeometry(reference)
    new_survey = settings.get("applied_panel_calibration") != recorded.digest
    if not new_survey and (pickup is None or settings.get("applied_panel_pickup") == pickup):
        return settings
    if settings["drive_pulses_per_rev"] != reference["drive_pulses_per_rev"]:
        raise ValueError("The recorded calibration requires the same four drive settings.")
    guide = dict(GantryGeometry(settings).seeder_guide or {})
    seeds = dict(settings.get("seed_pickup_mount_mm") or {})
    updated = dict(settings)
    if new_survey:
        updated.update(applied_panel_calibration=recorded.digest, signed_travel_mm=reference["signed_travel_mm"],
                       seeder_dock_mount_mm=reference["seeder_dock_mount_mm"])
        guide = {**reference["seeder_guide"], **guide}
        guide["c3_pickup_mount_mm"] = reference["seeder_guide"]["c3_pickup_mount_mm"]
        seeds.update(reference["seed_pickup_mount_mm"])
    if pickup is not None:
        seeds["lettuce"] = coordinates(pickup["mount_mm"], "recorded lettuce pickup")
        guide["pickup_well"] = pickup["well"]
        guide.pop("c3_pickup_mount_mm", None)
        if "c3_hover_mm" in guide:
            guide.setdefault("pickup_hover_mm", guide.pop("c3_hover_mm"))
        updated["applied_panel_pickup"] = pickup
    guide.pop("recorded_lettuce_contact_mm", None)  # This legacy preset also overwrites the bed release.
    updated.update(seeder_guide=guide, seed_pickup_mount_mm=seeds)
    geometry = GantryGeometry(updated)
    ranges = {axis: (0, span) for axis, span in zip(AXES, geometry.signed_spans())}
    geometry.dock_route("seeder", ranges)
    geometry.seeder_moves(ranges, (0, 0, 0), None)
    return updated


def start_upload(mode, digest, flash_mega=False, apply_panel_calibration=False):
    import fcntl

    base = Path.home() / ".local/share/agrigantry-gabriel"
    if APP.parent != base or not APP.name.startswith("release."):
        raise RuntimeError("Start the upload from the laptop launcher.")
    state_file = base / "server.json"
    with (base / "deploy.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = json.loads(state_file.read_text()) if state_file.exists() else {}
        running = owns_server(old, base)
        machine_digest = None
        calibration_pending = False
        if mode == "arduino-garden":
            # Pure geometry can be validated before replacing the running dashboard or opening USB.
            sys.path.insert(0, str(APP))
            from hardware.gantry_geometry import GantryGeometry, save_settings
            machine = Path.home() / ".config/agrigantry/garden-machine.json"
            stored = json.loads(machine.read_text(encoding="utf-8"))
            machine_digest = GantryGeometry(stored).digest
            if apply_panel_calibration:
                reference = json.loads((APP / PANEL_REFERENCE).read_text(encoding="utf-8"))
                pickup = json.loads((APP / PANEL_PICKUP).read_text(encoding="utf-8"))
                calibration_pending = with_panel_calibration(stored, reference, pickup) != stored
        if flash_mega:
            from hardware.arduino import Arduino
            image = APP / "firmware.hex"
            if mode != "arduino-garden" or not image.is_file() or not Path(Arduino.port).is_char_device() or not shutil.which("avrdude"):
                raise RuntimeError("The garden firmware image, Mega USB device and avrdude must be present.")
            if running:
                require_idle_for_flash(read_api(old["port"], "status"))
        if not flash_mega and not calibration_pending and running and old["profile"] == mode and old["digest"] == digest:
            try:
                snapshot = read_api(old["port"], "status")
                if profile_matches(snapshot, mode) and (machine_digest is None or
                        snapshot.get("panel", {}).get("config_digest") == machine_digest):
                    report(old["port"])
                    return old
            except (OSError, ValueError, KeyError):
                pass  # A failed readiness check is repaired by restarting this dashboard.

        python = base / "venv/bin/python"
        if not python.exists():
            subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", str(base / "venv")], check=True)
        subprocess.run([str(python), "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
                        "--prefer-binary", "-r", str(APP / "requirements.txt")], check=True)
        build = subprocess.check_output([str(python), "-c", "import config; print(config.SERVER_BUILD)"],
                                        cwd=APP, text=True).strip()
        if running:
            if old["profile"] == "arduino-garden":
                snapshot = read_api(old["port"], "status")
                if flash_mega:
                    require_idle_for_flash(snapshot)
                check_garden_idle(snapshot)
            stop_owned(old, base)
        if calibration_pending:
            # Re-read after the idle host has closed so recent teachings survive the merge.
            stored = json.loads(machine.read_text(encoding="utf-8"))
            updated = with_panel_calibration(stored, reference, pickup)
            if updated != stored:
                previous = GantryGeometry(stored).digest[:12]
                backup = machine.with_name(f"garden-machine.before-panel-{previous}.json")
                save_settings(backup, stored)
                save_settings(machine, updated)
                print(f"Applied panel calibration with lettuce at {pickup['well']}. Previous settings: {backup}", flush=True)
        if flash_mega:
            if shutil.which("fuser") and subprocess.run(["fuser", "-s", Arduino.port]).returncode == 0:
                raise RuntimeError("The Mega USB port is in use. End the program using it and rerun.")
            print("Installing and verifying the panel firmware. This resets the Mega references.", flush=True)
            subprocess.run(["avrdude", "-p", "m2560", "-c", "wiring", "-P", Arduino.port, "-b", "115200",
                            "-D", "-U", "flash:w:firmware.hex:i"], cwd=APP, check=True)
        port = free_port()
        log_path = APP / "server.log"
        with log_path.open("ab") as log:
            runner = [str(python), "-u", str(APP / RUNNERS[mode])]
            if mode == "paired-x":
                runner.append("--paired-x")
            if mode == "arduino-garden":
                runner.append("--garden")
            child = subprocess.Popen(runner, cwd=APP,
                                     env={**os.environ, "FARMBOT_PORT": str(port)},
                                     stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        try:
            for _ in range(175 if flash_mega else 75):
                if child.poll() is not None:
                    raise RuntimeError(f"Dashboard exited. {log_path.read_text(errors='replace')[-1000:]}")
                try:
                    if read_api(port, "config")["server_build"] == build:
                        snapshot = read_api(port, "status")
                        seed_ready = snapshot.get("hardware_connected") and (snapshot.get("panel") or {}).get("sow_support")
                        if profile_matches(snapshot, mode) and (not flash_mega or seed_ready):
                            break
                except OSError:
                    pass
                time.sleep(0.2)
            else:
                reason = "The dashboard and updated Mega did not complete their USB handshake" if flash_mega else "Dashboard did not become ready"
                raise RuntimeError(f"{reason}. See {log_path}.")
            temporary = state_file.with_suffix(".new")
            state = dict(pid=child.pid, port=port, profile=mode, digest=digest)
            temporary.write_text(json.dumps(state))
            temporary.replace(state_file)
        except BaseException:
            if child.poll() is None:
                child.terminate()
            raise
        report(port)
        return state


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", nargs="?", default="pi@farm.local")
    parser.add_argument("--profile", choices=RUNNERS, default="stm32")
    parser.add_argument("--flash-mega", action="store_true", help="Install and verify the built garden Mega firmware, then start the dashboard.")
    parser.add_argument("--stop", action="store_true", help="Stop the idle Arduino garden dashboard on the Pi and release USB.")
    parser.add_argument("--foreground", action="store_true", help="Host the Arduino garden until Ctrl+C in this terminal.")
    parser.add_argument("--apply-panel-calibration", action="store_true",
                        help="Apply the Dec 12 Mega jog-panel measurements and keep a backup on the Pi.")
    parser.add_argument("--stop-managed-garden", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--start-upload", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.stop and (args.flash_mega or args.foreground or args.apply_panel_calibration):
        parser.error("--stop cannot be combined with a start or calibration option")
    if (args.flash_mega or args.foreground or args.apply_panel_calibration) and args.profile != "arduino-garden":
        parser.error("The Mega, foreground and calibration options require --profile arduino-garden")
    if args.stop_managed_garden:
        stop_managed_garden()
        sys.exit(0)
    if args.stop:
        sys.exit(stop_from_laptop(args.host))
    if args.start_upload:
        hosted = start_upload(args.profile, args.start_upload, args.flash_mega, args.apply_panel_calibration)
        if args.foreground:
            import select
            print("Press Ctrl+C in this terminal when idle to stop the dashboard and release USB.", flush=True)
            try:
                while owns_server(hosted, APP.parent):
                    if select.select([sys.stdin.buffer], [], [], 1)[0]:
                        break
            finally:
                stop_managed_garden(hosted)
    else:
        sys.exit(upload(args.host, args.profile, args.flash_mega, args.foreground, args.apply_panel_calibration))
