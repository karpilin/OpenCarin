#!/usr/bin/env python3
"""The shortest whole trip in the emulated unit: boot on a disc, enter a destination, let it calculate the route, drive 1 km.

    python examples/08_unit_emulator/trip.py dataset/GBR_IR_13_14.img [update CD]

Needs the package mk4emu: pip install -r tools/unit_emulator/requirements.txt

Prints what the unit shows; pictures go to <work>/example_08/. The full command with all options is
tools/unit_emulator/drive_route.py.
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE.parents[1] / "tools" / "unit_emulator")]

import mk4emu_dep  # noqa: E402, F401  (before mk4emu: says what to install when it is missing)
from mk4emu.nav import Navigator, Track  # noqa: E402
from unit_firmware import ISO, extract, work_dir  # noqa: E402
from unit_flash import silent_flash  # noqa: E402

COUNTRY, TOWN, STREET = "UNITED KINGDOM", "DARTFORD", "SPITAL STREET"


def main(disc, update_cd=ISO):
    work = work_dir()
    out = work / "example_08"
    out.mkdir(parents=True, exist_ok=True)
    track = Track.load(HERE / "track_orpington.txt")
    start = track.points[0]
    firmware = extract(work, Path(update_cd))
    with Navigator(firmware, silent_flash(firmware, work, start), disc=disc, gps=start) as unit:
        unit.boot_to_menu()
        unit.open_navigation()
        print(f"{unit.ms / 1000:6.1f} s  destination list, {len(unit.reads())} reads")
        unit.face(track.heading(0))
        for what, entry in unit.enter_destination(TOWN, STREET, COUNTRY).items():
            print(f"{unit.ms / 1000:6.1f} s  {what}: {entry.chosen!r}, letters turned to: {entry.typed or '-'}")
        route = unit.start_guidance()
        route.frame.save(out / "route.png")      # the map with the route, and the first manoeuvre
        if not route.found:
            print("no route")
            return 1
        print(f"{unit.ms / 1000:6.1f} s  route: {route.remaining_m / 1000:g} km, {len(unit.reads())} reads")

        shown = None
        for s in unit.drive(track, 40):
            if (s.road, s.next_road) != shown:
                print(f"{s.ms / 1000:6.1f} s  {s.track_m:5.0f} m  on: {s.road or '-'}, next: {s.next_road or '-'}")
            shown = s.road, s.next_road
        unit.frame().save(out / "end.png")
        print(f"{unit.ms / 1000:6.1f} s  end of the track, picture {unit.frame().sha256[:12]}, {len(unit.reads())} reads")
        alive = unit.responds()                  # a stopped unit shows its last picture for ever
        print(f"{unit.ms / 1000:6.1f} s  the software {'still reacts to the knob' if alive else 'HAS STOPPED'}")
    return 0 if alive else 1


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
