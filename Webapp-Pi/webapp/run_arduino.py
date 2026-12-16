"""Host the dashboard with an Arduino Mega on USB."""

import argparse
import json
from pathlib import Path
import signal
import sys

from hardware.arduino import Arduino
from hardware.telemetry import SerialTelemetry
from run import main


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=Arduino.port)
    parser.add_argument("--garden", action="store_true", help="Host physical planting with the Mega panel firmware.")
    parser.add_argument("--check-machine", action="store_true", help="Print the mechanical scale and bed targets offline.")
    parser.add_argument("--machine", type=Path, default=Path.home() / ".config/agrigantry/garden-machine.json")
    args = parser.parse_args()
    if args.check_machine:
        from hardware.gantry_geometry import GantryGeometry, SPOTS
        try:
            g = GantryGeometry(json.loads(args.machine.read_text(encoding="utf-8")))
            for axis, ratio in g.pulses_per_mm.items():
                print(f"{axis.upper()}: {ratio:g} STEP pulses/mm")
            for spot in SPOTS:
                x, y = g.spot(spot)
                print(f"{spot}: X {x:g} mm, Y {y:g} mm")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            parser.exit(2, f"Machine settings incomplete: {exc}\n")
        parser.exit()
    if args.garden:
        from hardware.panel_garden import PanelGarden
        try:
            hardware = PanelGarden(args.machine, args.port)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            parser.exit(2, f"Garden setup: {exc}\nUse garden-machine.example.json for {args.machine}.\n")
        # The deployment helper terminates the managed host with SIGTERM. Let
        # run.main's finally block stop the serial worker before releasing USB.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    else:
        hardware = SerialTelemetry(Arduino(), args.port)
    main(hardware)
