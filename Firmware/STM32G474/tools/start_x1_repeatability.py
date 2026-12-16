"""Run this file on the laptop for the attended X1 repeatability test."""

import argparse
import subprocess
import tempfile
import uuid
import zipfile
from pathlib import Path

from closed_loop_bench import add_console_files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pi", nargs="?", default="pi@192.168.1.141",
                        help="SSH destination for the bench Pi")
    parser.add_argument("--observe-turn", action="store_true",
                        help="Run the installed single-turn routine and report A/B travel and raw Z total")
    args = parser.parse_args()
    target = args.pi
    upload = f".agrigantry-console-{uuid.uuid4().hex}.part"
    remote = "agrigantry-test17-console.pyz"
    with tempfile.TemporaryDirectory() as directory:
        local = Path(directory) / remote
        with zipfile.ZipFile(local, "w", zipfile.ZIP_DEFLATED) as bundle:
            add_console_files(bundle)
        print(f"Copying the bench console to {target} ...", flush=True)
        subprocess.run(["scp", "--", local.name, f"{target}:{upload}"], cwd=directory, check=True)

    # Publish only a complete upload. The Pi runner owns COMM and the arm prompt.
    action = "observe-turn" if args.observe_turn else "run reverse-repeat --brief"
    command = (f"mv -- {upload} {remote} && "
               f"exec ~/.local/share/agrigantry-gabriel/venv/bin/python ~/{remote} {action}")
    subprocess.run(["ssh", "-t", "--", target, command], check=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
