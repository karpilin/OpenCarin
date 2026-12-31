#!/usr/bin/env python3
"""The emulated RoadRunner unit in the browser, at the speed of the clock on the wall.

    uv run --with-requirements tools/unit_emulator/requirements.txt \\
        python tools/unit_emulator/live.py GBR_IR_13_14.img [--pos 51.3905,0.1050] [--fresh] [--car LIST] [--monitor 16:9]

Then open http://127.0.0.1:8377/. The first argument is a file in --discs, or "none". Settings made in the unit are
kept in <work>/live/ when it is switched off on the page ("Switch off and save"); --fresh starts from a new flash.
Ctrl-C ends it. Without Linux use live.sh, which runs this script in a container.

The car on the bus is the one built into mk4emu, without telephone and TV: each of the two adds an entry to the main menu, and the
other tools here run without them. --car LIST takes other modules, "full" the ten named under --help. --external-sim starts
vehicle_sim.py of mk4emu in place of the built-in car, --no-sim leaves only the stand-in that answers for cluster and board
monitor; the page then hides its panel "Car". The page plays the announcements of the unit in the voices of the flash image.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path
from typing import List

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import mk4emu_dep  # noqa: E402  (before mk4emu: says what to install when it is missing)
from mk4emu import SOURCES  # noqa: E402
from mk4emu.unit import EmulatorError, boot_args, emulator_path  # noqa: E402
from unit_firmware import ISO, REPO, extract, work_dir  # noqa: E402
from unit_flash import LANGUAGES, POSITION, join_position, make_flash, parse_position  # noqa: E402

MODULES = ("ike", "bmbt", "rad", "cdc", "gm", "lcm", "pdc", "rls", "tv", "tel")     # those of mk4emu that are used here
CAR = tuple(m for m in MODULES if m not in ("tv", "tel"))


def car_modules(text: str) -> str:
    """The value of --car; for argparse."""
    wanted = MODULES if text == "full" else tuple(text.split(","))
    if set(wanted) - set(MODULES):
        raise argparse.ArgumentTypeError(f"a comma list of {', '.join(MODULES)}, or full")
    if "ike" not in wanted:
        raise argparse.ArgumentTypeError("ike must be in the list: without a cluster nobody tells the unit that the ignition is on")
    return ",".join(wanted)


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("disc", nargs="?", default="none")
    ap.add_argument("--discs", type=Path, default=REPO / "dataset", help="directory the page lists images from")
    ap.add_argument("--pos", type=parse_position, default=POSITION, metavar="LAT,LON")
    ap.add_argument("--lang", choices=LANGUAGES, default="en", help="takes effect with a new flash (--fresh)")
    ap.add_argument("--fresh", action="store_true", help="forget the saved settings")
    car = ap.add_mutually_exclusive_group()
    car.add_argument("--car", type=car_modules, default=",".join(CAR), metavar="LIST",
                     help=f"modules on the I-Bus: {','.join(MODULES)} (default: %(default)s)")
    car.add_argument("--external-sim", action="store_true", help="vehicle_sim.py in place of the built-in car")
    car.add_argument("--no-sim", action="store_true", help="only the stand-in for cluster and board monitor")
    ap.add_argument("--monitor", choices=("4:3", "16:9"), default="4:3", help="what the board monitor calls itself")
    ap.add_argument("--port", type=int, default=8377)
    ap.add_argument("--bind", default="127.0.0.1", help="address of the page; 0.0.0.0 inside a container")
    ap.add_argument("--iso", type=Path, default=ISO)
    ap.add_argument("--work", help="work directory (default: $OCUE_WORK, then build/unit_emulator)")
    a = ap.parse_args(join_position(argv))
    if a.disc != "none" and not (a.discs / a.disc).is_file():
        ap.error(f"no image {a.disc} in {a.discs}")
    work = work_dir(a.work)
    state = work / "live"
    try:
        mk4emu_dep.build(work)
        fw = extract(work, a.iso)
        if a.fresh or not (state / "nand.img").exists():
            flash = make_flash(fw, work, a.lang, a.pos)
            state.mkdir(parents=True, exist_ok=True)
            if (state / "nvram.bin").exists():
                (state / "nvram.bin").unlink()
            shutil.copyfile(flash, state / "nand.img")
        args = [str(emulator_path()), *boot_args(fw.unit, state / "nand.img"), "--realtime", "--quiet"]
    except (OSError, ValueError, EmulatorError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    args += ["--gps", "%.7f,%.7f" % a.pos, "--web", str(a.port), "--web-bind", a.bind, "--web-page", str(SOURCES / "live.html"),
             "--bus-sock", str(a.port + 1), "--state", str(state), "--discs", str(a.discs)]
    if a.disc != "none":
        args += ["--disc", str(a.discs / a.disc)]
    args += ["--monitor", a.monitor]
    if a.external_sim:
        args += ["--vehicle-sim", str(SOURCES / "vehicle_sim.py")]
    elif not a.no_sim:
        args += ["--car", a.car]
    print(f"page on port {a.port}; the menu can be opened about 12 seconds from now", flush=True)
    os.execv(args[0], args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
