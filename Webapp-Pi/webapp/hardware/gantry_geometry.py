"""Actual automation of our system: physical dimensions for the Mega / Pi 5 gantry."""

import json
import hashlib
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


AXES = "xyz"
PULLEY_TEETH, BELT_PITCH_MM = 20, 2
SCREW_STARTS, SCREW_PITCH_MM = 4, 2
MM_PER_REV = (PULLEY_TEETH * BELT_PITCH_MM,) * 2 + (SCREW_STARTS * SCREW_PITCH_MM,)
SPOTS = tuple(f"{col}{row}" for row in (1, 2, 3) for col in "AB")
SOIL_Y_END_MARGIN_MM = 50.8  # Two inches from each taught Y endpoint on the physical bed.


def number(value, name):
    if type(value) not in (float, int) or abs(value) > 10_000_000 or not math.isfinite(value):
        raise ValueError(f"Enter a finite measured value for {name}.")
    return value


def coordinates(value, name, size=3):
    if not isinstance(value, (list, tuple)) or len(value) != size:
        raise ValueError(f"Set {name} ({size} coordinates in mm).")
    return [number(v, name) for v in value]


def nearest_pulse(value):
    magnitude = math.floor(abs(value) + 0.5)
    return -magnitude if value < 0 else magnitude


def seeder_guide_for(settings):
    """Use the recorded stations only on the matching physical setup."""
    guide = settings.get("seeder_guide")
    if "seeder_guide" in settings and not isinstance(guide, dict):
        return guide
    if guide and "pickup_well" in guide:
        return guide  # An explicitly selected well supersedes the older recorded C3 preset.
    app = Path(__file__).resolve().parents[1]
    filename = "garden-reference-20261211.json"
    reference = app / filename  # Packaged Pi release
    if not reference.is_file():
        reference = app.parents[1] / "data" / "manual_calibration" / filename
    if reference.is_file():
        recorded = json.loads(reference.read_text(encoding="utf-8"))
        keys = ("drive_pulses_per_rev", "signed_travel_mm", "seeder_dock_mount_mm")
        if all(settings.get(k) == recorded[k] for k in keys):
            defaults = recorded["seeder_guide"]
            if guide and any(k in guide and guide[k] != defaults[k] for k in
                             ("c3_pickup_mount_mm", "travel_z_mm", "withdraw_x_mm", "dock_hover_mm", "c3_hover_mm")):
                return guide
            return {**defaults, **(guide or {})}
    return guide


class GantryGeometry:
    def __init__(self, settings):
        self.settings = settings
        self.digest = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
        drives = settings.get("drive_pulses_per_rev")
        if not isinstance(drives, dict) or any(type(drives.get(a)) is not int or
                not 0 < drives[a] <= 100_000 for a in ("x1", "x2", "y", "z")):
            raise ValueError("Enter the four verified drive settings in drive_pulses_per_rev.")
        if drives["x1"] != drives["x2"]:
            raise ValueError("X1 and X2 share STEP. Their pulses per revolution must match.")
        self.pulses_per_mm = {axis: drives[drive] / mm for axis, drive, mm in
                              zip(AXES, ("x1", "y", "z"), MM_PER_REV)}
        self.seeder_guide = seeder_guide_for(settings)
        guide = self.seeder_guide if isinstance(self.seeder_guide, dict) else {}
        self.pickup_well = guide.get("pickup_well", "C3")
        if not isinstance(self.pickup_well, str) or not self.pickup_well.strip():
            raise ValueError("Set the lettuce tray well in seeder_guide.pickup_well.")
        self.well_key = self.pickup_well.lower()
        self.dry_modes = (self.well_key + "_pickup", self.well_key)

    def seed_pickup(self, crop):
        """Return the mount XYZ the routes use for this crop, in millimeters from zero."""
        pickups = self.settings.get("seed_pickup_mount_mm") or {}
        if not isinstance(pickups, dict):
            raise ValueError("Store seed pickup positions by crop.")
        taught = pickups.get(crop)
        if taught is not None:
            return coordinates(taught, f"{crop} mounted pickup")
        trays = self.settings.get("seed_tray_tip_mm") or {}
        if not isinstance(trays, dict):
            raise ValueError("Store seed tray positions by crop.")
        tip = trays.get(crop)
        if tip is None:
            return None
        mount = coordinates(tip, f"{crop} seed tray")
        mount[2] -= self.reach()
        return mount

    def guide_tray(self):
        guide = self.seeder_guide or {}
        point = self.seed_pickup("lettuce")
        if "pickup_well" in guide:
            hover = guide.get("pickup_hover_mm")
        else:
            # Older profiles have a surveyed hover point before the first pickup is taught.
            if point is None:
                point = guide.get("c3_pickup_mount_mm")
            hover = guide.get("c3_hover_mm")
        return coordinates(point, self.pickup_well + " pickup"), number(hover, self.pickup_well + " hover")

    def delta(self, axis, mm):
        return nearest_pulse(number(mm, axis) * self.pulses_per_mm[axis])

    def signed_spans(self):
        mm = coordinates(self.settings.get("signed_travel_mm"), "signed_travel_mm")
        spans = [self.delta(a, v) for a, v in zip(AXES, mm)]
        if spans[2] >= 0 or any(not 100 <= abs(s) <= 10_000_000 for s in spans):
            raise ValueError("Check signed travel. Positive raw Z pulses lift the mount.")
        return spans

    def bed_rectangle(self):
        bed = self.settings.get("bed_xy_mm")
        if bed is None and self.seeder_guide and self.seeder_guide.get("grid_uses_full_xy_travel"):
            # The saved surveys use this flag to derive the soil rectangle from axis travel.
            spans = coordinates(self.settings.get("signed_travel_mm"), "saved travel")
            y_travel = abs(spans[1])
            if y_travel <= 2 * SOIL_Y_END_MARGIN_MM:
                raise ValueError("The two 50.8 mm soil margins leave no planting space within the saved Y travel.")
            bed = [0, SOIL_Y_END_MARGIN_MM, abs(spans[0]), y_travel - SOIL_Y_END_MARGIN_MM]
        left, front, right, back = coordinates(bed, "bed_xy_mm", 4)
        if not (0 <= left < right and 0 <= front < back):
            raise ValueError("Measure the plantable rectangle from the same machine datum.")
        return left, front, right, back

    def spot(self, name):
        if name not in SPOTS:
            raise ValueError("Select A1 through B3.")
        min_x, min_y, max_x, max_y = self.bed_rectangle()
        row, column = int(name[1]) - 1, "AB".index(name[0])
        row_span_x = (max_x - min_x) / 3
        column_span_y = (max_y - min_y) / 2
        x0 = min_x + row * row_span_x
        y0 = min_y + column * column_span_y
        overrides = self.settings.get("spot_xy_mm", {})
        if not isinstance(overrides, dict) or any(key not in SPOTS for key in overrides):
            raise ValueError("Use A1 through B3 as spot_xy_mm keys.")
        if name in overrides:
            x, y = coordinates(overrides[name], name, 2)
            if not (x0 <= x <= x0 + row_span_x and y0 <= y <= y0 + column_span_y):
                raise ValueError(f"The measured {name} target falls outside its planting cell. "
                                 f"Check row {name[1]} on X and column {name[0]} on Y.")
            return [x, y]
        return [x0 + row_span_x / 2, y0 + column_span_y / 2]

    def reach(self):
        value = number(self.settings.get("seeder_tip_below_mount_mm"), "seeder_tip_below_mount_mm")
        if value <= 0:
            raise ValueError("Measure the installed mount-face to needle-tip distance.")
        return value

    def raw(self, axis, mm, ranges):
        if axis not in ranges:
            raise ValueError(f"Reference the {axis.upper()} axis first.")
        zero, full = ranges[axis]
        travel_mm = abs(full - zero) / self.pulses_per_mm[axis]
        if not 0 <= number(mm, axis) <= travel_mm + 1e-9:
            raise ValueError(f"{axis.upper()} {mm:g} mm is outside the taught 0–{travel_mm:g} mm.")
        return zero + (1 if full > zero else -1) * self.delta(axis, mm)

    def mm(self, axis, raw, ranges):
        zero, full = ranges[axis]
        return (raw - zero) * (1 if full > zero else -1) / self.pulses_per_mm[axis]

    def _raw_pose(self, xyz, ranges):
        return [self.raw(a, v, ranges) for a, v in zip(AXES, xyz)]

    def dock_parameters(self, tool):
        prefix = "water_" if tool == "water" else ""
        guide = (self.seeder_guide or {}) if tool == "seeder" else {}
        values = []
        for field, fallback in (("clearance_mount_z_mm", "travel_z_mm"),
                                ("seeder_extract_x_mm", "withdraw_x_mm"), ("approach_z_mm", "dock_hover_mm")):
            key = "water_extract_x_mm" if tool == "water" and field == "seeder_extract_x_mm" else prefix + field
            value = self.settings.get(key)
            values.append(number(guide.get(fallback) if value is None else value, key))
        return values

    def drop_mount_z(self):
        value = self.settings.get("taught_drop_mount_z_mm")
        if value is not None:
            return number(value, "saved release height")
        return number(self.settings.get("release_tip_z_mm"), "seed release height") - self.reach()

    def check_panel_reference(self, ranges, axes=AXES):
        if self.settings.get("applied_panel_calibration"):
            spans = dict(zip(AXES, self.signed_spans()))
            for axis in axes:
                ends = ranges.get(axis)
                if ends is None or ends[1] - ends[0] != spans[axis]:
                    raise ValueError("Align the three physical zero marks and apply the saved spans before planting.")

    def trial_drop(self, spot, ranges, at_travel):
        self.check_panel_reference(ranges)
        clearance, _, _ = self.dock_parameters("seeder")
        depth = clearance if at_travel else self.drop_mount_z()
        target = self._raw_pose([*self.spot(spot), depth], ranges)
        if not at_travel and target[2] >= self.raw("z", clearance, ranges):
            raise ValueError("Set a bed release height below travel height.")
        return target

    def seeder_moves(self, ranges, pose, attached):
        """Actual automation of our system. Each button authorizes one supervised axis move."""
        guide = self.seeder_guide
        if not isinstance(guide, dict):
            raise ValueError("This machine has no matching seeder guide.")
        if len(ranges) != 3:
            raise ValueError("Jog to the three zero marks, then confirm them below.")
        for a, current, span in zip(AXES, pose, self.signed_spans()):
            zero, full = ranges[a]
            if full - zero != span or not min(zero, full) <= current <= max(zero, full):
                raise ValueError("Return to the three zero marks and use the saved spans.")
        if attached == "unknown":
            raise ValueError("Confirm the mount is empty or confirm the attached seeder.")
        if attached not in (None, "seeder"):
            raise ValueError("Park the watering tool before using the seeder controls.")

        dock = coordinates(self.settings.get("seeder_dock_mount_mm"), "seeder dock")
        seed, hover_mm = self.guide_tray()
        dock_x, dock_y, dock_z = self._raw_pose(dock, ranges)
        seed_x, seed_y, seed_z = self._raw_pose(seed, ranges)
        travel = self.raw("z", guide.get("travel_z_mm"), ranges)
        clear_x = self.raw("x", dock[0] + number(guide.get("withdraw_x_mm"), "pull-out"), ranges)
        dock_hover = self.raw("z", dock[2] - number(guide.get("dock_hover_mm"), "dock approach"), ranges)
        seed_hover = self.raw("z", seed[2] - hover_mm, ranges)
        if clear_x == dock_x or not (travel > dock_hover > dock_z and travel > seed_hover > seed_z):
            raise ValueError("Check the saved pull-out and approach heights.")

        x, y, z = pose
        pulled = (x - dock_x) * (1 if clear_x > dock_x else -1)
        pull_length = abs(clear_x - dock_x)
        in_open_lane = pulled >= pull_length
        over_seed = (x, y) == (seed_x, seed_y)
        moves = {}
        if z != travel and (in_open_lane or over_seed):
            moves["travel"] = ("z", travel)
        if z == travel:
            if not in_open_lane:
                moves["lane"] = ("x", clear_x)
            if not attached and in_open_lane and y != dock_y:
                moves["dock_y"] = ("y", dock_y)
            if not attached and y == dock_y and x != dock_x:
                moves["dock_x"] = ("x", dock_x)
            if in_open_lane and y != seed_y:
                moves[self.well_key + "_y"] = ("y", seed_y)
            if y == seed_y and x != seed_x:
                moves[self.well_key + "_x"] = ("x", seed_x)
        if not attached and (x, y) == (dock_x, dock_y):
            if travel >= z > dock_hover:
                moves["dock_hover"] = ("z", dock_hover)
            elif dock_hover >= z > dock_z:
                moves["seat"] = ("z", max(dock_z, z - self.delta("z", 1)))
        if y == dock_y and 0 <= pulled < pull_length and dock_z <= z <= dock_z + self.delta("z", 1):
            moves["withdraw"] = ("x", clear_x)
        if over_seed and travel >= z > seed_hover:
            moves[self.well_key + "_hover"] = ("z", seed_hover)
        return moves

    def dock_route(self, tool, ranges):
        """Dock XYZ, safe travel height, signed extraction offset and final approach."""
        if tool not in ("seeder", "water"):
            raise ValueError("Select the seeder or watering tool.")
        self.check_panel_reference(ranges)
        s = self.settings
        if s.get("signed_travel_mm") is not None:
            for a, span in zip(AXES, self.signed_spans()):
                if a in ranges and (ranges[a][1] > ranges[a][0]) != (span > 0):
                    raise ValueError(f"The taught {a.upper()} direction conflicts with the stored datum.")
        dock = coordinates(s.get(tool + "_dock_mount_mm"), tool + "_dock_mount_mm")
        clear, extract, approach = self.dock_parameters(tool)
        if not (0 < approach < dock[2] - clear and extract != 0):
            raise ValueError(f"Check the {tool} socket approach, extraction and travel clearance.")
        dock_raw = self._raw_pose(dock, ranges)
        extract_raw = self.raw("x", dock[0] + extract, ranges) - dock_raw[0]
        approach_raw = self.raw("z", dock[2] - approach, ranges) - dock_raw[2]
        clear_raw = self.raw("z", clear, ranges)
        if not extract_raw or approach_raw <= 0 or dock_raw[2] + approach_raw >= clear_raw:
            raise ValueError("Check the extraction and upper Z clearance at pulse resolution.")
        return [*dock_raw, clear_raw, extract_raw, approach_raw]

    def route(self, spot, crop, ranges, dry=False):
        """Resolve the selected bed cell with Z expressed at the mount face."""
        dest = self.spot(spot)
        dock = self.dock_route("seeder", ranges)
        travel_z = self.mm("z", dock[3], ranges)
        contact_mode, hover_mode = self.dry_modes
        if crop in self.dry_modes and not dry:
            raise ValueError("Choose a crop with a verified pickup for real planting.")
        if crop == hover_mode:
            seed, hover = self.guide_tray()
            if hover <= 0 or seed[2] - hover <= travel_z:
                raise ValueError(f"Check the {self.pickup_well} hover against the travel height.")
            # The Mega requires a pickup Z below travel even in DRY mode. Stay in
            # the approach airspace without using the previous needle's contact Z.
            seed[2] = min(travel_z + 1.0, seed[2] - hover)
        else:
            # A dry pickup follows the installed needle's real contact point.
            # WORLD DRY handles the pump-free dwell and lift on the Mega.
            source = "lettuce" if crop == contact_mode else crop
            seed = self.seed_pickup(source)
            if seed is None:
                raise ValueError(f"Save the {source} seed pickup at the seed surface first.")
        # Both tray rehearsals visit the bed at travel height.
        dest.append(travel_z if crop in self.dry_modes else self.drop_mount_z())
        # Require the whole configured bed inside taught X/Y travel.
        left, front, right, back = self.bed_rectangle()
        for axis, distance in (("x", left), ("x", right), ("y", front), ("y", back)):
            self.raw(axis, distance, ranges)
        seed_raw = self._raw_pose(seed, ranges)
        drop_raw = self._raw_pose(dest, ranges)
        if seed_raw[2] >= dock[3] or drop_raw[2] > dock[3] or (not dry and drop_raw[2] == dock[3]):
            raise ValueError("Check travel clearance above both seed heights.")
        return [*dock[:3], *seed_raw, *drop_raw, *dock[3:]]


def save_settings(path, settings):
    """A restart can see either the old calibration or the complete new calibration."""
    path = Path(path)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            json.dump(settings, out, indent=2, allow_nan=False)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            out.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
