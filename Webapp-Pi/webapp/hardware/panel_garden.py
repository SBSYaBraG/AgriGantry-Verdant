"""Pi 5 USB owner for the physical Mega garden. A browser selects intentions, never raw serial."""

from __future__ import annotations

from collections import deque
from copy import deepcopy
from binascii import crc_hqx
from dataclasses import dataclass, field
import errno
import json
import os
from pathlib import Path
import secrets
import threading
import time

import serial

from config import GARDEN_CROPS
from hardware.gantry_geometry import AXES, SPOTS, GantryGeometry, nearest_pulse, number, save_settings
from hardware.telemetry import LineLink, utc_now


def wire_command(command):
    data = command.encode("ascii")
    if command.startswith("WORLD "):
        data += f"*{crc_hqx(data, 0xFFFF):04X}".encode("ascii")
    return data + b"\n"


@dataclass
class SeedTrial:
    crop: str
    pickup_mm: list
    clearance: int
    lifted_pose: tuple
    holding: bool = False
    delivery_sent: float = 0
    endpoint: tuple = ()


@dataclass
class SeedDemo:
    owner: str
    crop: str
    index: int = 0
    passes: int = 0
    home: deque = field(default_factory=deque)
    queue: deque = field(default_factory=deque)
    phase: str = "Returning to the referenced home"
    endpoint: tuple = ()
    label: str = ""
    after_sample: int = -1
    ending: bool = False
    planting: bool = False
    remaining: list = field(default_factory=lambda: list(SPOTS))
    returning: bool = False
    pickup: tuple = ()
    drop: tuple = ()
    vacuum_seen: bool = False
    released: bool = False


@dataclass
class HeldJog:
    token: str
    axis: str
    command: str
    span: tuple | None
    confirmed: bool = False


JOG_LEASE_S = 0.35
OPERATOR_LEASE_S = 2
TIP_JOGS = {-1: "down_1", -10: "down_10", 1: "up_1"}


class PanelGarden:
    mode = "arduino-garden"
    commands_enabled = False  # Generic simulator commands use a different coordinate system.

    def __init__(self, config_path, port):
        self.config_path = Path(config_path)
        self.geometry = GantryGeometry(json.loads(self.config_path.read_text(encoding="utf-8")))
        self.store = self.config_path.with_suffix(".spots.json")
        self.spots = {s: {"crop": None, "stage": "empty"} for s in SPOTS}
        if self.store.exists():
            saved = json.loads(self.store.read_text(encoding="utf-8"))
            for name in SPOTS:
                plant = saved[name]
                if plant["stage"] not in ("empty", "running", "completed", "interrupted") or (
                    plant["stage"] != "empty" and plant["crop"] not in GARDEN_CROPS
                ):
                    raise ValueError(f"Invalid stored garden spot {name}.")
                self.spots[name] = dict(plant)
                if plant["stage"] == "running":
                    self.spots[name]["stage"] = "interrupted"
        self.device = port
        self.lock = threading.RLock()
        self.quit = threading.Event()
        self.usb_pause = threading.Event()
        self.usb_marker = self.config_path.with_suffix(".usb-released")
        if self.usb_marker.exists():
            self.usb_pause.set()
        self.port_open = False
        self.jog = None
        self.thread = None
        self.log = deque(maxlen=100)
        self.ranges, self.range_stage = {}, {}
        self.pose = (0, 0, 0)
        self.fault, self.moving, self.high, self.latched = False, 0, 0, 0
        self.received = self.checked = self.lease = 0.0
        self.sequence = 0
        self.stamp = None
        self.pending = self.active = self.owner = self.spot = None
        self.attached = self.selected_tool = None
        self.guide_move = None
        self.center_target = None
        self.tip_move = None
        self.tip_counts = dict.fromkeys(TIP_JOGS.values(), 0)
        self.braking = False
        self.seed_support = False
        self.sow_support = False
        self.vacuum_on = None
        self.last_vacuum_off = None
        self.trial = self.demo = None
        self.started = self.must_stop = self.blocked = False
        self.message = "Waiting for the Mega."

    def start(self):
        self.thread = threading.Thread(target=self._run, name="mega-garden", daemon=True)
        self.thread.start()

    def stop(self):
        self.quit.set()
        self.usb_pause.set()  # Wake the quiet boot wait without changing the stored handoff.
        if self.thread:
            self.thread.join(timeout=3)

    def drain_log(self):
        with self.lock:
            lines = list(self.log)
            self.log.clear()
            return lines

    def _fresh(self):
        return not self.usb_pause.is_set() and bool(self.received) and time.monotonic() - self.received < 1.2

    def _home_midpoints(self):
        if len(self.ranges) != len(AXES):
            raise ValueError("Reference all three axes at their physical zero marks first.")
        self.geometry.check_panel_reference(self.ranges)
        if self.vacuum_on is not False:
            raise ValueError("Home all needs confirmation from the Mega that vacuum is off.")
        result = []
        for axis, position in zip(AXES, self.pose):
            zero, full = self.ranges[axis]
            if not min(zero, full) <= position <= max(zero, full):
                raise ValueError(f"{axis.upper()} is outside its taught range. Check the reference.")
            # Match the Mega's positionAtPercent(range, 50), including signed odd spans.
            result.append(zero + nearest_pulse((full - zero) / 2))
        return tuple(result)

    def client_config(self, cfg):
        with self.lock:
            for a, axis in cfg["axes"].items():
                span = self.ranges.get(a)
                pulses = abs(span[1] - span[0]) if span else None
                scale = self.geometry.pulses_per_mm[a]
                axis.update(max_steps=pulses, steps_per_mm=scale, travel_mm=pulses / scale if span else None)
            cfg["garden"].update(spots={s: {} for s in SPOTS}, plant_tasks=False,
                                 pickup_well=self.geometry.pickup_well)
            cfg["panel_garden"] = True
            return cfg

    def get_status(self):
        with self.lock:
            axes = {}
            for i, a in enumerate(AXES):
                referenced = a in self.ranges
                mm = self.geometry.mm(a, self.pose[i], self.ranges) if referenced else None
                pct = None
                if referenced:
                    lo, hi = self.ranges[a]
                    pct = round(100 * (self.pose[i] - lo) / (hi - lo), 2)
                axes[a] = dict(steps=self.pose[i], mm=mm, homed=referenced, percent=pct,
                               moving=bool(self.moving & (1 << i)), homing=False)
            targets, target_errors = {}, {}
            for spot in SPOTS:
                try:
                    targets[spot] = self.geometry.spot(spot)
                except ValueError as exc:
                    target_errors[spot] = str(exc)
            sample_spot = next(iter(targets), None)
            pickups = {}
            for crop in GARDEN_CROPS:
                try:
                    pickups[crop] = self.geometry.seed_pickup(crop)
                except ValueError:
                    pickups[crop] = None
            try:
                guide_moves = list(self.geometry.seeder_moves(self.ranges, self.pose, self.attached))
                guide_help = ""
            except ValueError as exc:
                guide_moves, guide_help = [], str(exc)
            try:
                self._home_midpoints()
                center_reason = ""
            except ValueError as exc:
                center_reason = str(exc)
            release_mount = None
            try:
                release_mount = self.geometry.drop_mount_z()
                self.geometry.trial_drop(sample_spot, self.ranges, False)
                bed_ready = True
            except ValueError:
                bed_ready = False
            plantable, dry_trays = [], []
            dry_pickup_z_mm = {}
            if len(self.ranges) == 3 and targets:
                for dry, choices, available in ((False, GARDEN_CROPS, plantable),
                                                (True, (*self.geometry.dry_modes, *GARDEN_CROPS), dry_trays)):
                    for crop in choices:
                        try:
                            route = self.geometry.route(sample_spot, crop, self.ranges, dry=dry)
                        except ValueError:
                            continue
                        available.append(crop)
                        if dry:
                            dry_pickup_z_mm[crop] = self.geometry.mm("z", route[5], self.ranges)
            return dict(mode=self.mode, commands_enabled=False, hardware_connected=self._fresh(),
                        axes=axes, emergency_stop=self.fault or self.blocked, alm_critical=bool(self.latched),
                        alm={name: bool(self.latched & (1 << i)) for i, name in enumerate(("XL","XR","Y","Z"))},
                        sample_number=self.sequence, sample_time=self.stamp, error=self.message,
                        panel=dict(active=self.active, detail=self.message, last_fetched=self.attached,
                                   usb=("releasing" if self.port_open else "released") if self.usb_pause.is_set()
                                       else ("connected" if self._fresh() else "connecting"),
                                   seeder_moves=guide_moves, seeder_help=guide_help, braking=self.braking,
                                   home_all_unavailable=center_reason,
                                   seeder_dock_mm=self.geometry.settings.get("seeder_dock_mount_mm"),
                                   seed_pickups_mm=pickups,
                                   tip_counts=dict(self.tip_counts),
                                   has_saved_spans=self.geometry.settings.get("signed_travel_mm") is not None,
                                   config_digest=self.geometry.digest,
                                   ranges=dict(self.range_stage),
                                   seed_support=self.seed_support, sow_support=self.sow_support,
                                   recorded_lettuce=bool((self.geometry.seeder_guide or {}).get("recorded_lettuce_contact_mm")),
                                   vacuum_on=self.vacuum_on, last_vacuum_off=self.last_vacuum_off,
                                   release_mount_z_mm=release_mount, bed_release_ready=bed_ready,
                                   plantable_crops=plantable, dry_trays=dry_trays, dry_pickup_z_mm=dry_pickup_z_mm,
                                   holding_seed=bool(self.trial and self.trial.holding),
                                   demo=None if self.demo is None else dict(phase=self.demo.phase,
                                       passes=self.demo.passes, planting=self.demo.planting,
                                       remaining=list(self.demo.remaining) if self.demo.planting else [],
                                       next=(next((s for s, _ in self.demo.queue if s in self.demo.remaining),
                                                  next(iter(self.demo.remaining), None))
                                             if self.demo.planting else SPOTS[self.demo.index]),
                                       requests=[dict(spot=s, crop=c, next_pass=self.demo.planting and s not in self.demo.remaining)
                                                 for s, c in self.demo.queue],
                                       queued=[s for s, _ in self.demo.queue], ending=self.demo.ending),
                                   raw_alarm_mask=self.high, targets=targets, target_errors=target_errors,
                                   release_tip_z_mm=self.geometry.settings.get("release_tip_z_mm")),
                        garden=dict(spots=deepcopy(self.spots), active=self.spot, notices=[]))

    def _finish(self, message, completed=False):
        if completed and self.tip_move:
            self.tip_counts[TIP_JOGS[self.tip_move[0]]] += 1
        if completed and (self.active in ("reference", "teach") or
                          (self.guide_move and self.guide_move[0] == self.geometry.well_key + "_hover")):
            self.tip_counts = dict.fromkeys(TIP_JOGS.values(), 0)
        self.tip_move = None
        if completed and self.active in ("pick", "park"):
            self.attached = self.selected_tool if self.active == "pick" else None
        if not completed and self.started and self.active in ("pick", "park", "plant", "dry", "sow"):
            self.attached = "unknown"
        if self.spot:
            self.spots[self.spot]["stage"] = "completed" if completed else "interrupted"
            try:
                save_settings(self.store, self.spots)
            except OSError as exc:
                self.blocked = True
                message += f" Could not save the result: {exc}. Inspect this spot."
        if self.demo:
            if not completed or self.blocked:
                self.demo = None
            else:
                self.demo.after_sample = self.sequence
                if self.active == "dry":
                    self.demo.index = (self.demo.index + 1) % len(SPOTS)
                    if not self.demo.index:
                        self.demo.passes += 1
                        self._home_pass()
                if self.demo.planting and self.active == "park":
                    self.demo.returning = True
                    self._home_pass()
                if self.demo.ending and not self.demo.planting:
                    self.demo = None
                    message += " Demo ended."
        self.trial = None
        self.jog = None
        self.pending = self.active = self.spot = self.owner = self.selected_tool = None
        self.guide_move, self.braking = None, False
        self.center_target = None
        self.started = False
        self.message = message
        self.log.append(message)

    def _stop(self, reason):
        self.must_stop = self.blocked = True
        self._finish(reason)

    def disconnect(self, sid):
        with self.lock:
            if self.jog and sid == self.owner:
                self._brake_jog()
            elif sid == self.owner or (self.demo and sid == self.demo.owner):
                self._stop("Operator disconnected. Check the machine before clearing Stop.")

    def _brake_jog(self):
        if self.braking:
            return
        if not self.jog.confirmed or self.pending:
            self._finish("Jog released before motion started.")
        else:
            self.braking, self.pending = True, "RELEASE"
            self.checked = time.monotonic()
            self.message = "Braking. Wait for the axis to stop."

    def _forget_usb_state(self):
        self.received = 0
        self.ranges.clear()
        self.range_stage.clear()
        self.seed_support = False
        self.sow_support = False
        self.vacuum_on = None
        self.moving = 0

    def _usb_handoff(self, release):
        if release:
            if self.usb_pause.is_set():
                return
            if self.active or self.demo or (self.port_open and (self.moving or self.vacuum_on or self.must_stop)):
                raise ValueError("Finish or stop the current move and switch off vacuum before releasing the Mega.")
            self.usb_marker.touch()
            self.usb_pause.set()
            self._forget_usb_state()
            self.attached = "unknown"
            self.message = "Releasing the Mega to the jog panel." if self.port_open else "USB released to the jog panel."
        else:
            if not self.usb_pause.is_set():
                return
            if self.port_open:
                raise ValueError("Wait for USB released before reconnecting.")
            self.usb_marker.unlink(missing_ok=True)
            self.attached = "unknown"
            self.message = "Connecting to the Mega."
            self.usb_pause.clear()

    def _write_calibration(self, changes):
        if json.loads(self.config_path.read_text(encoding="utf-8")) != self.geometry.settings:
            raise ValueError("Machine settings changed on disk. Reload before saving.")
        settings = {**self.geometry.settings, **changes}
        geometry = GantryGeometry(settings)
        dock_setup = ("clearance_mount_z_mm", "seeder_extract_x_mm", "approach_z_mm")
        if "seeder_dock_mount_mm" in changes and (geometry.seeder_guide or
                                                  all(settings.get(key) is not None for key in dock_setup)):
            geometry.dock_route("seeder", self.ranges)
        save_settings(self.config_path, settings)
        self.geometry = geometry

    def _save_station(self, station, crop):
        if len(self.ranges) != 3:
            raise ValueError("Reference all three axes before saving.")
        if station != "spans":
            self.geometry.check_panel_reference(self.ranges)
        if station in ("seeder", "pickup", "tray") and self.vacuum_on is not False:
            raise ValueError("Wait for the Mega to report vacuum off before saving this position.")
        settings = {}
        label = station
        mm = [self.geometry.mm(a, p, self.ranges) for a, p in zip(AXES, self.pose)]
        for a, v in zip(AXES, mm):
            self.geometry.raw(a, v, self.ranges)
        if station == "spans":
            settings["signed_travel_mm"] = [(self.ranges[a][1] - self.ranges[a][0]) /
                                            self.geometry.pulses_per_mm[a] for a in AXES]
        elif station in ("seeder", "water"):
            settings[station + "_dock_mount_mm"] = mm
            label = station + " dock"
            if station == "seeder" and self.geometry.seeder_guide:
                # An older machine can inherit its approach and pull-out from the original dock survey.
                settings["seeder_guide"] = self.geometry.seeder_guide
        elif station == "tray" and crop in GARDEN_CROPS:
            tip = [mm[0], mm[1], mm[2] + self.geometry.reach()]
            settings["seed_tray_tip_mm"] = {**(self.geometry.settings.get("seed_tray_tip_mm") or {}), crop: tip}
            # A tray teach from an older dashboard must replace any previous override for this crop.
            pickups = self.geometry.settings.get("seed_pickup_mount_mm") or {}
            if crop in pickups:
                settings["seed_pickup_mount_mm"] = {name: point for name, point in pickups.items() if name != crop}
            label = crop + " pickup"
        elif station == "pickup" and crop in GARDEN_CROPS:
            if self.attached != "seeder" or mm[2] <= self.geometry.dock_parameters("seeder")[0]:
                raise ValueError("Place the attached nozzle at the seed surface below travel height.")
            settings["seed_pickup_mount_mm"] = {**(self.geometry.settings.get("seed_pickup_mount_mm") or {}), crop: mm}
            label = f"{self.geometry.pickup_well} {crop} pickup" if crop == "lettuce" else crop + " pickup"
        elif station == "release":
            if self.attached != "seeder" or mm[2] <= self.geometry.dock_parameters("seeder")[0]:
                raise ValueError("With the seeder attached, position the tip at the intended bed release height below travel.")
            settings["taught_drop_mount_z_mm"] = mm[2]
        else:
            raise ValueError("Select a dock, seed tray or travel spans.")
        self._write_calibration(settings)
        if station in ("pickup", "tray", "seeder", "water"):
            self.message = f"Saved {label} at X {mm[0]:.3f}, Y {mm[1]:.3f}, Z {mm[2]:.3f} mm."
        else:
            self.message = f"Saved {station} in millimeters."
        self.log.append(self.message)

    def _reserve_spot(self, spot, crop, repeat=False):
        if self.spots[spot]["stage"] != "empty" and not (repeat and self.spots[spot]["stage"] == "completed"):
            raise ValueError("That spot already has a planting result.")
        updated = deepcopy(self.spots)
        updated[spot] = {"crop": crop, "stage": "running"}
        save_settings(self.store, updated)
        self.spots, self.spot = updated, spot

    def _home_pass(self):
        zero = tuple(self.ranges[a][0] for a in AXES)
        clear = self.geometry.raw("z", self.geometry.dock_parameters("seeder")[0], self.ranges)
        self.demo.home.clear()
        self.demo.home.extend((("z", clear), ("x", zero[0]), ("y", zero[1])))

    def _advance_demo(self):
        demo = self.demo
        if not demo or self.active or self.sequence <= demo.after_sample:
            return
        if self.fault or self.latched or self.high or self.moving or len(self.ranges) != 3:
            self._stop("Loop stopped. Check drive alarms, motion and axis references.")
            return
        while demo.home:
            axis, target = demo.home.popleft()
            i = AXES.index(axis)
            if self.pose[i] == target:
                continue
            endpoint = list(self.pose)
            endpoint[i] = target
            demo.endpoint, demo.label = tuple(endpoint), axis.upper()
            demo.phase = f"Referenced home and clearance · {axis.upper()}"
            self._begin("demo_home", f"WORLD GOTO {axis.upper()} {target}", demo.owner)
            return
        if demo.planting:
            self._advance_planting(demo)
            return
        real = bool(demo.queue)
        spot, crop = demo.queue.popleft() if real else (SPOTS[demo.index], demo.crop)
        route = self.geometry.route(spot, crop, self.ranges, dry=not real)
        if real:
            self._reserve_spot(spot, crop)
        demo.endpoint, demo.label = (route[0], route[1], route[9]), "PLANT"
        demo.phase = f"{'Planting' if real else 'Dry visit'} {spot}"
        self._begin("plant" if real else "dry", ("WORLD PLANT " if real else "WORLD DRY ") +
                    " ".join(map(str, route)), demo.owner)

    def _advance_planting(self, demo):
        # Actual automation of our system. Each command is acknowledged at its
        # physical pulse endpoint before the Pi assigns the next seed or tool move.
        if demo.returning:
            if not demo.remaining:
                demo.passes += 1
            demo.returning = False
            demo.remaining = list(SPOTS)
        if demo.ending and self.attached is None:
            self.demo = None
            self.message = f"Planting ended at X/Y zero and travel Z. Completed passes: {demo.passes}."
            self.log.append(self.message)
            return
        if self.attached not in (None, "seeder"):
            raise ValueError("Check which tool is attached.")
        if self.attached is None or not demo.remaining or demo.ending:
            dock = self.geometry.dock_route("seeder", self.ranges)
            picking = self.attached is None
            action = "pick" if picking else "park"
            self.selected_tool = "seeder"
            demo.phase = "Fetching the seeder" if picking else "Parking the seeder"
            demo.label = "TOOL"
            demo.endpoint = (dock[0] + (dock[4] if picking else 0), dock[1], dock[3])
            self._begin(action, f"WORLD {action.upper()} " + " ".join(map(str, dock)), demo.owner)
            return
        override = next((item for item in demo.queue if item[0] in demo.remaining), None)
        spot, crop = override or (demo.remaining[0], demo.crop)
        route = self.geometry.route(spot, crop, self.ranges)
        self._reserve_spot(spot, crop, repeat=True)
        if override:
            demo.queue.remove(override)
        demo.remaining.remove(spot)
        demo.phase, demo.label = f"Planting {crop} at {spot}", "PLANT"
        demo.pickup, demo.drop = tuple(route[3:6]), tuple(route[6:9])
        demo.endpoint = (*demo.drop[:2], route[9])
        demo.vacuum_seen = demo.released = False
        self._begin("sow", "WORLD SOW " + " ".join(map(str, route)), demo.owner)

    def _begin(self, action, command, sid):
        self.active, self.pending, self.owner = action, command, sid
        self.checked = time.monotonic()
        self.started = False
        self.message = f"Waiting for Mega acknowledgement ({action})."

    def request(self, data, sid):
        with self.lock:
            try:
                result = self._request(data, sid)
                return {"ok": True, **(result or {})}
            except (ValueError, KeyError, TypeError, OSError) as exc:
                return {"ok": False, "error": str(exc)}

    def _request(self, data, sid):
        if not isinstance(data, dict):
            raise ValueError("Invalid panel request.")
        action = data.get("action")
        if action in ("release_usb", "connect_usb"):
            self._usb_handoff(action == "release_usb")
            return
        if self.usb_pause.is_set():
            if action == "watch":
                return
            raise ValueError("USB is released. End the jog panel session and reconnect the dashboard first.")
        if action in ("jog_keep", "jog_release"):
            if not self.jog or self.owner != sid or data.get("press") != self.jog.token or self.braking:
                return  # A delayed event cannot start or stop a different press.
            now = time.monotonic()
            if action == "jog_release" or now - self.lease > JOG_LEASE_S:
                self._brake_jog()
            else:
                if not self.jog.confirmed:
                    self.jog.confirmed, self.pending = True, self.jog.command
                self.lease = now
            return
        if action == "watch":
            if not self.jog and (self.owner == sid or (self.demo and self.demo.owner == sid)):
                now = time.monotonic()
                if now - self.lease <= OPERATOR_LEASE_S:
                    self.lease = now
            return
        if action == "stop":
            self._stop("Stop requested. Check the tool and axes.")
            return
        if not self._fresh():
            raise ValueError("Wait for fresh Mega feedback.")
        if action == "demo_end" and self.demo and self.demo.owner == sid:
            self.demo.queue.clear()
            if self.active or self.demo.planting:
                self.demo.ending = True
            else:
                self.demo = None
            return
        if action == "queue_real":
            spot, crop = data.get("spot"), data.get("crop")
            if not self.demo or self.demo.ending or (not self.demo.planting and self.demo.owner != sid):
                raise ValueError("A running loop must accept this request.")
            if spot not in SPOTS or crop not in GARDEN_CROPS or any(s == spot for s, _ in self.demo.queue):
                raise ValueError("Choose a calibrated seed and a spot that is not already queued.")
            if self.spots[spot]["stage"] == "interrupted" or (not self.demo.planting and self.spots[spot]["stage"] != "empty"):
                raise ValueError("Inspect the spot and clear its previous result first.")
            self.geometry.route(spot, crop, self.ranges)
            self.demo.queue.append((spot, crop))
            when = "next pass" if self.demo.planting and spot not in self.demo.remaining else "next available delivery"
            notice = f"{crop.capitalize()} queued for {spot} · {when}."
            self.log.append(notice)
            return {"message": notice}
        if action in ("trial_deliver", "trial_cancel"):
            spot, at_travel = data.get("spot"), data.get("at_travel")
            trial = self.trial
            if (not trial or not trial.holding or self.owner != sid or self.active != "trial" or
                    self.fault or self.latched or self.blocked):
                raise ValueError("Wait for the lift to finish, then use the dashboard that started this pickup.")
            if action == "trial_cancel":
                trial.holding, trial.delivery_sent = False, time.monotonic()
                self.braking, self.pending = True, "PUMP OFF"
                self.message = "Ending this pickup over the tray."
                return
            if spot not in SPOTS or type(at_travel) is not bool:
                raise ValueError("Choose a garden spot and its release height.")
            target = self.geometry.trial_drop(spot, self.ranges, at_travel)
            if self.spots[spot]["stage"] != "empty":
                raise ValueError("Choose an empty destination.")
            pickups = {**(self.geometry.settings.get("seed_pickup_mount_mm") or {}), trial.crop: trial.pickup_mm}
            self._write_calibration({"seed_pickup_mount_mm": pickups})
            self._reserve_spot(spot, trial.crop)
            trial.holding, trial.delivery_sent = False, time.monotonic()
            trial.endpoint = (*target[:2], trial.clearance)
            self.pending = "WORLD DROP " + " ".join(map(str, target))
            self.message = f"Seed seen. Delivering to {spot}."
            return
        if self.demo:
            raise ValueError("Finish the loop or press Stop before starting another action.")
        if action == "brake":
            if self.jog and sid == self.owner:
                self._brake_jog()
                return
            if (self.active not in ("shift", "tip", "goto", "guide", "home_all") or sid != self.owner or
                    self.blocked or self.fault or self.must_stop):
                raise ValueError("Brake is available in the window that started this move.")
            if not self.braking:
                if self.pending:
                    self._finish("Move cancelled before it started.")
                else:
                    self.braking = True
                    self.pending = "RELEASE"
                    self.message = "Braking. Wait for the Mega to stop."
            return
        if self.active or self.moving or self.must_stop:
            raise ValueError("Wait for the current action or press Stop.")
        if (self.fault or self.blocked or self.high or self.latched) and action != "clear":
            raise ValueError("Inspect the alarms and clear Stop first.")
        a, crop, spot = data.get("axis"), data.get("crop"), data.get("spot")
        if action in ("shift", "toward_mark", "goto", "teach") and a not in tuple(AXES):
            raise ValueError("Choose an axis.")
        if action == "clear":
            command = "CLEAR"
        elif action == "jog_start":
            sign = data.get("sign")
            if a not in tuple(AXES) or type(sign) is not int or sign not in (-1, 1):
                raise ValueError("Choose one X, Y or Z direction.")
            # Referenced axes use the Mega's bounded target planner. An unreferenced
            # axis uses its existing held-jog mode to reach the physical datum.
            span = self.ranges.get(a)
            if span:
                target = span[int(sign > 0)]
                if target == self.pose[AXES.index(a)]:
                    raise ValueError("Already at that end of the referenced travel.")
                command = f"WORLD GOTO {a.upper()} {target}"
            else:
                saved = self.geometry.settings.get("signed_travel_mm")
                raw_positive = self.geometry.signed_spans()[AXES.index(a)] > 0 if saved is not None else a != "z"
                command = f"HOLD {a.upper()} {sign if raw_positive else -sign}"
            self.jog = HeldJog(secrets.token_hex(8), a.upper(), command, span)
            self.lease = time.monotonic()
            self._begin("jog", None, sid)
            return {"press": self.jog.token}  # Only a still-held control confirms this token.
        elif action == "reference":
            command = "WORLD REF " + " ".join(map(str, self.geometry.signed_spans()))
        elif action == "confirm_seeder":
            if len(self.ranges) != 3:
                raise ValueError("Reference the axes first.")
            self.attached = "seeder"
            self.message = "Operator confirmed the seeder is attached and clear of its slot."
            return
        elif action == "take_here":
            if not self.seed_support or self.attached != "seeder" or crop not in GARDEN_CROPS or len(self.ranges) != 3:
                raise ValueError("Use the seed-test firmware, reference XYZ and confirm the seeder is attached.")
            self.geometry.check_panel_reference(self.ranges)
            mm = [self.geometry.mm(a, p, self.ranges) for a, p in zip(AXES, self.pose)]
            clearance = self.geometry.raw("z", self.geometry.dock_parameters("seeder")[0], self.ranges)
            if self.geometry._raw_pose(mm, self.ranges) != list(self.pose) or clearance <= self.pose[2]:
                raise ValueError("Place the nozzle at the seed surface below the travel height.")
            self.trial = SeedTrial(crop, mm, clearance, (*self.pose[:2], clearance))
            action, command = "trial", "WORLD TAKE " + " ".join(map(str, (*self.pose, clearance)))
        elif action == "recorded_lettuce":
            # The operator confirms the recorded C3 contact and requested 95% depth
            # for this installation. Saving calibration issues no motion command.
            g = self.geometry
            contact = (g.seeder_guide or {}).get("recorded_lettuce_contact_mm")
            if not contact or len(self.ranges) != 3 or [
                    self.ranges[a][1] - self.ranges[a][0] for a in AXES] != g.signed_spans():
                raise ValueError("Reference the three matching recorded spans first.")
            g._raw_pose(contact, self.ranges)
            release = abs(self.ranges["z"][1] - self.ranges["z"][0]) * 0.95 / g.pulses_per_mm["z"]
            settings = {"seed_pickup_mount_mm": {**(g.settings.get("seed_pickup_mount_mm") or {}), "lettuce": list(contact)},
                        "taught_drop_mount_z_mm": release}
            candidate = GantryGeometry({**g.settings, **settings})
            for cell in SPOTS:
                candidate.route(cell, "lettuce", self.ranges)
            self._write_calibration(settings)
            self.message = "Saved the recorded C3 lettuce contact and Z 95% bed release."
            return
        elif action in ("demo_start", "plant_loop"):
            planting = action == "plant_loop"
            if not self.seed_support or (planting and not self.sow_support) or self.attached or len(self.ranges) != 3:
                raise ValueError("Use the matching Mega firmware, reference XYZ and start with the seeder parked.")
            if crop not in GARDEN_CROPS and (planting or crop not in self.geometry.dry_modes):
                raise ValueError("Select a calibrated seed for the planting loop.")
            if planting and any(v["stage"] in ("running", "interrupted") for v in self.spots.values()):
                raise ValueError("Inspect the interrupted spot and clear its result before starting a pass.")
            for cell in SPOTS:
                route = self.geometry.route(cell, crop, self.ranges, dry=not planting)
            if self.pose[:2] == tuple(route[:2]) and self.pose[2] < route[2] + route[11]:
                raise ValueError("Move the empty mount clear of the socket before starting.")
            self.demo = SeedDemo(sid, crop, planting=planting)
            self._home_pass()
            self.lease = time.monotonic()
            self.message = "Six-spot planting started." if planting else "Dry loop started."
            return
        elif action == "teach" and data.get("end") in ("0", "100"):
            command = f"TEACH {a.upper()} {data['end']}"
        elif action in ("shift", "toward_mark", "tip"):
            # Before teaching, jog signs follow the raw STEP/DIR convention shown in the UI.
            mm = number(data.get("mm"), "jog distance")
            if action == "tip":
                if not self.seed_support or self.attached != "seeder" or len(self.ranges) != 3 or mm not in TIP_JOGS:
                    raise ValueError("Reference XYZ and attach the seeder before using the nozzle jogs.")
                a = "z"
            if action == "toward_mark":
                if mm not in (1, 10):
                    raise ValueError("Select a fine or travel jog.")
                if self.geometry.signed_spans()[AXES.index(a)] > 0:
                    mm = -mm
                action = "shift"
            if abs(mm) not in (1, 10):
                raise ValueError("Select a 1 or 10 mm jog.")
            pulses = self.geometry.delta(a, mm)
            if not 1 <= abs(pulses) <= 10_000:
                raise ValueError("This jog exceeds the Mega's 1–10,000 pulse range. Check the distance and drive setting.")
            if action == "tip":
                end_z = self.pose[2] + pulses
                if not min(self.ranges["z"]) <= end_z <= max(self.ranges["z"]):
                    raise ValueError("The nozzle jog would cross the taught Z limit.")
                self.tip_move = (mm, (*self.pose[:2], end_z))
            command = f"WORLD SHIFT {a.upper()} {pulses}"
        elif action == "goto":
            self.geometry.check_panel_reference(self.ranges, a)
            target = self.geometry.raw(a, data.get("mm"), self.ranges)
            command = f"WORLD GOTO {a.upper()} {target}"
        elif action == "home_all":
            # The installed Mega already accepts this fixed jog-panel command in a world session.
            # It calculates all three targets from its own live ranges without redefining zero.
            self.center_target = self._home_midpoints()
            command = "HOME ALL"
        elif action == "guide":
            name = data.get("move")
            moves = self.geometry.seeder_moves(self.ranges, self.pose, self.attached)
            if name not in moves:
                raise ValueError("That step is unavailable at this position. Use a highlighted move.")
            axis, target = moves[name]
            endpoint = list(self.pose)
            endpoint[AXES.index(axis)] = target
            self.guide_move = (name, axis.upper(), tuple(endpoint))
            command = f"WORLD GOTO {axis.upper()} {target}"
        elif action == "save":
            self._save_station(data.get("station"), crop)
            return {"message": self.message}
        elif action == "confirm_empty":
            self.attached = None
            self.message = "Operator confirmed the mount is empty."
            return
        elif action == "free" and spot in SPOTS and self.spots[spot]["stage"] in ("interrupted", "completed"):
            updated = deepcopy(self.spots)
            updated[spot] = {"crop": None, "stage": "empty"}
            save_settings(self.store, updated)
            self.spots = updated
            return
        elif action == "plant":
            if self.attached:
                raise ValueError(f"Park the attached {self.attached} before planting.")
            if spot not in SPOTS or crop not in GARDEN_CROPS or self.spots[spot]["stage"] != "empty":
                raise ValueError("Choose an empty spot and its seed.")
            route = self.geometry.route(spot, crop, self.ranges)
            command = "WORLD PLANT " + " ".join(map(str, route))
            self._reserve_spot(spot, crop)
        elif action in ("pick", "park"):
            tool = data.get("tool")
            if self.attached and (action == "pick" or tool != self.attached):
                raise ValueError(f"Park the attached {self.attached} first.")
            route = self.geometry.dock_route(tool, self.ranges)
            command = f"WORLD {action.upper()} " + " ".join(map(str, route))
            self.selected_tool = tool
        else:
            raise ValueError("Unknown or unavailable action.")
        self.lease = time.monotonic()
        self._begin(action, command, sid)

    def _line(self, line):
        fields = line.split(",")
        if fields[0] == "WORLD_CAPS":
            self.seed_support = {"SEED_TRIAL", "DRY_PLANT"}.issubset(fields[1:])
            self.sow_support = "ATTACHED_SOW" in fields[1:]
        elif fields[0] == "WORLD_VACUUM" and len(fields) == 2:
            if fields[1] not in ("0", "1"):
                raise ValueError("Invalid vacuum gate state from the Mega.")
            self.vacuum_on = fields[1] == "1"
        elif len(fields) == 8 and fields[0] == "TOOL" and fields[2] == "VACUUM" and fields[1] in ("ON", "OFF"):
            self.vacuum_on = fields[1] == "ON"
            pose, reason = tuple(map(int, fields[4:7])), fields[7]
            self.log.append(line)
            if not self.vacuum_on:
                self.last_vacuum_off = {"reason": reason, "ms": int(fields[3]), "xyz": pose}
            if self.active == "sow" and self.demo:
                if self.vacuum_on and pose == self.demo.pickup and not self.demo.released:
                    self.demo.vacuum_seen = True
                elif not self.vacuum_on and self.demo.vacuum_seen and pose == self.demo.drop and reason == "DROP":
                    self.demo.released = True
                else:
                    self._stop(f"Unexpected vacuum event during planting: {line}")
        elif fields[0] == "RANGE" and len(fields) == 5:
            a, state = fields[1].lower(), fields[2]
            if a not in tuple(AXES) or state not in ("EMPTY", "ZERO", "READY"):
                raise ValueError("Invalid axis reference from the Mega.")
            previous = self.ranges.get(a)
            if state == "READY":
                zero, full = int(fields[3]), int(fields[4])
                if abs(full - zero) < 100 or (a == "z" and full >= zero):
                    raise ValueError("Invalid travel span from the Mega.")
                self.ranges[a] = (zero, full)
            else:
                self.ranges.pop(a, None)
            self.range_stage[a] = state
            if self.center_target is not None and self.ranges.get(a) != previous:
                self._stop("Home all interrupted. An axis reference changed.")
        elif fields[0] == "WORLD_STATE" and len(fields) == 8:
            fault, self.moving, self.high, self.latched, *positions = map(int, fields[1:])
            self.pose = tuple(positions)
            self.fault = bool(fault)
            self.received = time.monotonic()
            self.stamp, self.sequence = utc_now(), self.sequence + 1
        elif fields[0] == "POSE" and len(fields) == 7:
            self.pose = tuple(map(int, fields[4:]))
            event, label = fields[1:3]
            if not self.active:
                return
            if self.center_target is not None and event in ("START", "LIVE", "DONE", "CANCELLED"):
                if label != "XYZ" or self.pending == "HOME ALL":
                    self._stop("Home all received an unexpected motion reply. Check the axis positions.")
                    return
            if self.tip_move and event in ("START", "DONE") and (
                    label != "Z" or (event == "DONE" and self.pose != self.tip_move[1])):
                self._stop("The Mega reported an unexpected nozzle jog. Check the position.")
                return
            if self.jog and event in ("START", "DONE", "CANCELLED") and label != self.jog.axis:
                self._stop("Unexpected axis in the Mega jog reply.")
                return
            if event in ("START", "DONE") and ((self.demo and label != self.demo.label) or
                                               (self.trial and label != "PLANT")):
                self._stop("Unexpected Mega reply during the seed sequence.")
                return
            if self.guide_move and event in ("START", "DONE") and label != self.guide_move[1]:
                self._stop("Unexpected axis reply. Check the machine before continuing.")
                return
            if event == "START":
                self.started = True
                self.message = f"Mega started {label}."
            elif event == "PHASE":
                if self.trial and label == "SEED_HELD":
                    if not self.started or self.pose != self.trial.lifted_pose or self.trial.endpoint:
                        self._stop("Seed hold reported at an unexpected position.")
                        return
                    self.trial.holding = True
                elif self.trial and label == "DELIVERY_ACCEPTED":
                    self.trial.delivery_sent = 0
                self.message = label.replace("_", " ").capitalize()
                self.log.append(self.message)
            elif event == "DONE" and self.started:
                if self.center_target is not None:
                    if self.pose != self.center_target:
                        self._stop("Home all ended outside the expected midpoints. Check the axis positions.")
                    else:
                        self._finish("Home all complete. X, Y and Z are at 50%.", True)
                    return
                if self.active == "sow" and not self.demo.released:
                    self._stop("No confirmed vacuum release at the commanded bed position. Inspect the spot.")
                    return
                if ((self.demo and self.pose != self.demo.endpoint) or
                        (self.trial and (self.trial.delivery_sent or self.pose != self.trial.endpoint))):
                    self._stop("Seed sequence ended at an unexpected position.")
                    return
                if self.guide_move:
                    name, _, target = self.guide_move
                    if self.pose != target:
                        self._stop("The reported endpoint differs from the saved move. Check the machine.")
                        return
                    if name == "withdraw":
                        self.attached = "seeder"
                expected = {"plant": "PLANT", "dry": "PLANT", "trial": "PLANT", "sow": "PLANT",
                            "pick": "TOOL", "park": "TOOL"}.get(self.active)
                if expected is None or expected == label:
                    self._finish("Mega completed the planting route." if self.spot else "Move complete.", True)
            elif event == "REFERENCE" and self.active == "reference":
                self._finish("Current position referenced at the three datum marks.")
            elif event == "TAUGHT_ZERO" and self.active == "teach":
                self._finish("Zero endpoint saved. Jog to the other endpoint.")
            elif event == "CANCELLED" and self.braking:
                self._finish("Vacuum off. Reposition over the tray to retry." if self.trial
                             else "Move braked. Inspect the position and choose the next move.")
            elif event in ("STOP", "CANCELLED", "ABORT"):
                self.blocked = True
                self._finish("Motion interrupted. Inspect the machine.")
        elif line.startswith("EMERGENCY_CLEARED") and self.active == "clear":
            self.blocked = self.fault = False
            self._finish("Stop cleared.")
        elif line.startswith(("POSITION_REJECT", "DELIVERY_REJECT", "ERR", "CLEAR_REJECTED", "SEEDER_BUSY")) and self.active:
            if self.trial or self.demo:
                self._stop(line)
            else:
                self._finish(line)
        elif line.startswith(("ALARM_LATCHED", "EMERGENCY_STOP", "PUMP FAULT")):
            self.blocked = True
            if self.demo or self.trial or self.center_target is not None:
                self._stop(line)
            self.log.append(line)
            self.message = line
        elif line.startswith(("VACUUM FILTER", "VACUUM_FILTER,", "ALMTRACE,", "TOOL,ON", "TOOL,OFF")):
            self.log.append(line)
        if self.center_target is not None and (self.fault or self.high or self.latched or
                                               self.blocked or self.vacuum_on is not False):
            self._stop("Home all interrupted. Check the drive alarms and vacuum.")

    def _service(self, port, now):
        if self.jog:
            if not self._fresh() or (self.braking and now - self.checked > 3):
                self._stop("Mega did not confirm the jog or its stop.")
            elif self.pending == self.jog.command and (self.fault or self.high or self.latched or self.blocked or
                    self.moving or self.ranges.get(self.jog.axis.lower()) != self.jog.span):
                self._finish("Jog cancelled because the axis reference, motion or alarm state changed.")
            elif not self.braking and now - self.lease > JOG_LEASE_S:
                self._brake_jog()
            elif self.jog.confirmed and not self.started and now - self.checked > 2:
                self._stop("Mega did not acknowledge the jog.")
        elif self.active or self.demo:
            if now - self.lease > OPERATOR_LEASE_S:
                self._stop("Motion stopped. The controlling dashboard heartbeat expired.")
            elif not self._fresh() or (self.active and not self.started and now - self.checked > 2):
                self._stop("Motion stopped. The Mega status or command acknowledgement timed out.")
            elif self.trial and self.trial.delivery_sent and now - self.trial.delivery_sent > 2:
                self._stop("The Mega did not acknowledge the seed command.")
        if self.pending == "HOME ALL":
            if self.moving:
                self._stop("Home all interrupted. Another move was already in progress.")
            else:
                try:
                    self._home_midpoints()
                except ValueError as exc:
                    self._stop(str(exc))
        if self.demo and not self.must_stop:
            try:
                self._advance_demo()
            except (ValueError, KeyError, OSError) as exc:
                self._stop(f"Demo stopped: {exc}")
        if self.guide_move and self.pending and not self.braking:
            name, axis, endpoint = self.guide_move
            try:
                moves = self.geometry.seeder_moves(self.ranges, self.pose, self.attached)
            except ValueError:
                moves = {}
            expected = list(self.pose)
            if name in moves:
                expected[AXES.index(axis.lower())] = moves[name][1]
            if (self.fault or self.high or self.latched or self.moving or name not in moves or
                    tuple(expected) != endpoint):
                self._finish("The machine state changed before dispatch. Choose the move again.")
        if self.must_stop:
            port.write(b"!\n")
            self.must_stop = False
        elif self.pending:
            message = self.pending
            self.pending = None
            port.write(wire_command(message))
        if self.active and (not self.jog or self.jog.confirmed):
            port.write(b"HB\nPUMP KEEP\n" if self.active in ("plant", "trial", "sow") else b"HB\n")

    def _expect_startup_reply(self, link, command, expected):
        last_reply = "no complete reply"
        for _ in range(2):
            if self.quit.is_set() or self.usb_pause.is_set():
                return False
            try:
                for reply in link.replies(command, timeout=2):
                    if reply == expected:
                        return True
                    if reply.startswith("ERR "):
                        raise OSError(f"Mega answered {command}: {reply}")
                    last_reply = reply
            except TimeoutError:
                continue
        raise TimeoutError(f"{self.device} did not return {expected} for {command} ({last_reply}).")

    def _open_or_recover_world(self, link):
        # WORLD OPEN clears the Mega's ranges. First ask the running sketch whether
        # it already owns a reference. Only a fresh boot / manual session needs OPEN.
        ranges = {}
        for reply in link.replies("WORLD STATE", timeout=2):
            if self.usb_pause.is_set() or self.quit.is_set():
                return False
            if reply == "ERR open a new world session":
                return self._expect_startup_reply(link, "WORLD OPEN", "WORLD_OPEN")
            if reply.startswith("ERR "):
                raise OSError(f"Mega answered WORLD STATE: {reply}")
            fields = reply.split(",")
            if fields[0] == "WORLD_VACUUM":
                if fields != ["WORLD_VACUUM", "0"]:
                    link.write(b"!\n")
                    raise OSError("Vacuum could not be confirmed off during reconnect. Stop requested.")
            elif fields[0] == "RANGE" and len(fields) == 5:
                axis = fields[1].lower()
                if axis not in tuple(AXES) or axis in ranges:
                    raise ValueError("Unexpected axis in the Mega reference snapshot.")
                ranges[axis] = reply
            elif fields[0] == "WORLD_STATE":
                if set(ranges) != set(AXES) or len(fields) != 8:
                    raise ValueError("Incomplete Mega reference snapshot.")
                if int(fields[2]) != 0:
                    link.write(b"!\n")
                    raise OSError("Mega reported motion during reconnect. Stop requested.")
                with self.lock:
                    if self.usb_pause.is_set() or self.quit.is_set():
                        return False
                    for line in ranges.values():
                        self._line(line)
                    self._line(reply)
                    self.attached = "unknown"
                    self.message = ("Reconnected to the Mega's live XYZ reference." if len(self.ranges) == 3
                                    else "Align the unreferenced axes with their physical marks.")
                return True

    def _session(self, port):
        # Opening USB can reset the Mega. Early serial traffic can keep the bootloader listening.
        if self.usb_pause.wait(8) or self.quit.is_set():
            return
        port.reset_input_buffer()
        link = LineLink(port)
        if not self._expect_startup_reply(link, "WORLD?", "AGRIGANTRY-PANEL-WORLD-v1"):
            return
        if not self._open_or_recover_world(link):
            return
        port.write(wire_command("WORLD CAPS"))
        next_beat = next_state = 0
        last_state = time.monotonic()
        buf = bytearray()
        while not self.quit.is_set() and not self.usb_pause.is_set():
            now = time.monotonic()
            with self.lock:
                if self.usb_pause.is_set():
                    break
                if now >= next_beat:
                    self._service(port, now)
                    next_beat = now + 0.08
                if now >= next_state:
                    port.write(b"WORLD STATE\n")
                    next_state = now + 0.25
            buf.extend(port.read(min(4096, port.in_waiting or 1)))
            while b"\n" in buf:
                line, _, tail = buf.partition(b"\n")
                buf = bytearray(tail)
                line = line.rstrip(b"\r").decode("ascii")
                if line == "PANEL_BOOT":
                    raise OSError("Mega reset. Establish a fresh reference.")
                with self.lock:
                    if self.usb_pause.is_set():
                        break
                    first = self.received == 0
                    self._line(line)
                    if line.startswith("WORLD_STATE,"):
                        last_state = self.received
                        if first and not self.blocked:
                            self.message = "Ready to reference the axes."
            if len(buf) > 2048 or time.monotonic() - last_state > 2:
                raise OSError("Mega status stream lost.")
        if self.active or self.vacuum_on or self.must_stop:
            port.write(b"!\n")

    def _run(self):
        while not self.quit.is_set():
            with self.lock:
                opening = not self.usb_pause.is_set()
                self.port_open = opening  # Includes open and handshake, until the descriptor really closes.
            if not opening:
                self.quit.wait(0.1)
                continue
            try:
                port = serial.Serial(port=None, baudrate=115200, timeout=0.02, write_timeout=0.15,
                                     exclusive=True if os.name == "posix" else None)
                port.dtr = port.rts = False
                port.port = self.device
                with port:
                    self._session(port)
            except (OSError, ValueError, serial.SerialException) as exc:
                with self.lock:
                    if self.active or self.demo:
                        self._stop(f"Link lost during {self.active}. Inspect the tool and bed.")
                    if not self.usb_pause.is_set():
                        self.message = str(exc)
                        if (getattr(exc, "errno", None) in (errno.EBUSY, errno.EAGAIN) or
                                "exclusively lock" in str(exc).lower()):
                            self.usb_pause.set()
                            self.attached = "unknown"
                            self.message = "USB is in use. End the jog panel session, then reconnect the dashboard."
            finally:
                with self.lock:
                    self._forget_usb_state()
                    self.port_open = False
                    if self.usb_pause.is_set() and self.message.startswith("Releasing the Mega"):
                        self.message = "USB released to the jog panel."
            if not self.usb_pause.is_set():
                self.quit.wait(1)
