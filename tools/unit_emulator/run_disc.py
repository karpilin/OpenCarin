#!/usr/bin/env python3
"""Boot the emulated RoadRunner unit on a disc image, open the map, and say whether the unit accepted the disc.

    uv run --with-requirements tools/unit_emulator/requirements.txt \\
        python tools/unit_emulator/run_disc.py dataset/GBR_IR_13_14.img --pos 51.3905,0.1050
    uv run --with-requirements tools/unit_emulator/requirements.txt \\
        python tools/unit_emulator/run_disc.py none

Writes menu.png, navigation.png, map.png (only for an accepted disc), reads.csv and result.json into --out.
Exit codes: 0 accepted and a map was drawn; 1 error; 2 usage; 3 the unit says that there is no disc; 4 the unit
refuses the disc; 5 accepted, but the map is empty at this position; 6 none of these (look at navigation.png); 12 the software
reset the unit, which ends the run ("reset_ms" in result.json).
Processor exceptions of the software are counted ("traps" in result.json) and do not change the exit code.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from carin.parser.iso import ISO_SECTOR, RAW_CD_SECTOR, IsoFile, IsoImage  # noqa: E402
from disc import FileMap, is_database, label_lines, write_reads  # noqa: E402
from mk4emu.unit import LOADED, EmulatorError, Frame, Unit, parse_disc_patch  # noqa: E402
from unit_firmware import ISO, Firmware, extract, locked, work_dir  # noqa: E402
from unit_flash import LANGUAGES, POSITION, join_position, make_flash, parse_position  # noqa: E402

ACCEPTED, NO_DISC, REFUSED, UNCLEAR, RESET = "accepted", "no-disc", "refused", "unclear", "reset"
RESET_CODE = 12                  # exit code, the same in drive_route.py
TRAP = re.compile(r"^Trap #", re.MULTILINE)      # how the software reports a processor exception on its console
MAP_PANE = (0, 0, 225, 210)      # left part of the split screen: x, y, width, height
OUTPUTS = ("menu.png", "navigation.png", "map.png", "reads.csv", "result.json",
           "log/console.txt", "log/stderr.txt", "log/atapi.log")
EMPTY_SHARE = 0.85               # one colour covers at least this share of the pane: nothing but the empty background


class UnitReset(EmulatorError):
    """The software reset the unit; the run ended there."""


def count_traps(console: Path) -> int:
    """Processor exceptions of the software in log/console.txt."""
    return len(TRAP.findall(console.read_text("latin-1")))


def pane_share(frame: Frame) -> float:
    """Share of the most frequent colour in the map pane."""
    x0, y0, w, h = MAP_PANE
    counts: Dict[bytes, int] = {}
    for y in range(y0, y0 + h):
        row = frame.rgb[3 * (y * frame.width + x0):3 * (y * frame.width + x0 + w)]
        for i in range(0, len(row), 3):
            counts[row[i:i + 3]] = counts.get(row[i:i + 3], 0) + 1
    return max(counts.values()) / (w * h)


def map_drawn(share: Optional[float]) -> bool:
    """Whether a pane with this share of its most frequent colour shows a map; None = the map was not opened."""
    return share is not None and share < EMPTY_SHARE


def controls(fw: Firmware, flash: Path, work: Path) -> Dict[str, str]:
    """Digests of the two message pages that replace the destination list, from runs of this very software and flash:
    with an empty drive, and with a blank image (300 sectors of zeros), which is no navigation disc."""
    cache = work / "control" / (flash.stem + ".json")
    if cache.exists():
        return json.loads(cache.read_text())
    with locked(work):
        if cache.exists():                       # another process made it while this one waited
            return json.loads(cache.read_text())
        cache.parent.mkdir(parents=True, exist_ok=True)
        blank = cache.with_suffix(".blank")
        blank.write_bytes(bytes(300 * 2048))
        pages = {}
        for name, image in ((NO_DISC, None), (REFUSED, blank)):
            with Unit(fw, flash, disc=image) as unit:
                unit.boot_to_menu()
                pages[name] = unit.open_navigation().sha256
        blank.unlink()
        if pages[NO_DISC] == pages[REFUSED]:
            raise EmulatorError("the two control runs show the same page")
        part = cache.with_suffix(".part")
        part.write_text(json.dumps(pages, indent=1) + "\n")
        part.replace(cache)
        return pages


def missing_sectors(path: Path, image: IsoImage) -> int:
    """How many sectors the file is shorter than its primary volume descriptor says; 0 when it is complete."""
    volume = int.from_bytes(image.read(IsoFile("volume descriptor", 16, ISO_SECTOR), 84, 4), "big")
    return max(0, volume - path.stat().st_size // (ISO_SECTOR if image.raw_mode is None else RAW_CD_SECTOR))


def default_name(disc: Optional[Path], position: Tuple[float, float], language: str, patches: Sequence[Path]) -> str:
    """Directory name that differs for runs with other options."""
    parts = [disc.stem if disc else "none"]
    if tuple(position) != POSITION:
        parts.append(",".join(("%.7f" % x).rstrip("0").rstrip(".") for x in position))    # the digits that --gps gets
    if language != "en":
        parts.append(language)
    return "+".join(parts + [p.stem for p in patches])


def verdict(drive: int, database_sectors: int, page: str, control: Dict[str, str]) -> str:
    """The definition of "accepted", see README.md."""
    for name in (NO_DISC, REFUSED):
        if page == control[name]:
            return name
    return ACCEPTED if drive == LOADED and database_sectors > 0 else UNCLEAR


def run(fw: Firmware, flash: Path, work: Path, disc: Optional[Path], position: Tuple[float, float], out: Path,
        patches: Sequence[Path] = ()) -> dict:
    """One run; the result is also written to result.json. When the software resets the unit, result.json says so and UnitReset
    is raised."""
    control = controls(fw, flash, work)
    changes = [p for path in patches for p in parse_disc_patch(path.read_text())]
    label: List[str] = []
    files = FileMap(())
    missing = 0
    if disc is not None:
        try:
            image = IsoImage(str(disc))
            label, files = label_lines(image, changes), FileMap.of(image)
            missing = missing_sectors(disc, image)
            if missing:
                print(f"note: {disc.name} is {missing} sectors shorter than its volume descriptor says", file=sys.stderr)
            image.close()
        except ValueError as e:                  # not ISO 9660: let the unit say what it thinks of it
            print(f"note: {disc.name}: {e}", file=sys.stderr)
    frames, times = {}, {}

    def keep(name: str, frame: Frame) -> Frame:
        frame.save(out / f"{name}.png")
        frames[name], times[name] = frame.sha256, unit.ms
        return frame

    with Unit(fw, flash, disc=disc, gps=position, patches=patches, log_dir=out / "log") as unit:
        share, reset = None, None
        try:
            keep("menu", unit.boot_to_menu())
            page = keep("navigation", unit.open_navigation())
            totals = files.totals(unit.reads())
            state = verdict(unit.status()["drive"], sum(n for p, n in totals.items() if is_database(p)), page.sha256, control)
            if state == ACCEPTED:
                share = round(pane_share(keep("map", unit.open_map())), 4)
        except EmulatorError:
            if not unit.resets:
                raise
            state, share, reset = RESET, None, unit.ms
        reads, status = unit.reads(), unit.status()
    write_reads(out / "reads.csv", reads, files)
    result = {
        "disc": disc.name if disc else None, "patches": [p.name for p in patches], "label": label,
        "position": list(position), "flash_sha256": hashlib.sha256(flash.read_bytes()).hexdigest(), "disc_state": state, "accepted": state == ACCEPTED,
        "map_drawn": map_drawn(share), "map_dominant_colour_share": share,
        "drive": status["drive"], "disc_sectors": status["disc_sectors"], "reads": len(reads),
        "sectors_read": status["sectors"], "sectors_read_by_file": files.totals(reads),
        "check_conditions": status["check_conditions"], "read_errors": status["read_errors"],
        "missing_sectors": missing, "traps": count_traps(out / "log" / "console.txt"), "reset_ms": reset,
        "frames": frames, "emulated_ms": times}
    (out / "result.json").write_text(json.dumps(result, indent=1) + "\n")
    if reset is not None:
        raise UnitReset(f"the software reset the unit at {reset} ms")
    return result


def exit_code(result: dict) -> int:
    if result["accepted"]:
        return 0 if result["map_drawn"] else 5
    return {NO_DISC: 3, REFUSED: 4}.get(result["disc_state"], 6)


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("disc", help='image: flat (2048-byte sectors) or raw CD (2352); "none" = empty drive')
    ap.add_argument("--pos", type=parse_position, default=POSITION, metavar="LAT,LON", help="where the car stands")
    ap.add_argument("--out", type=Path, help="output directory (default: <work>/runs/<image name, and options that are not the default>)")
    ap.add_argument("--patch", type=Path, action="append", default=[], metavar="FILE", help="disc patch, repeatable")
    ap.add_argument("--lang", choices=LANGUAGES, default="en")
    ap.add_argument("--iso", type=Path, default=ISO, help="the BMW V32 update CD, needed once")
    ap.add_argument("--work", help="work directory (default: $OCUE_WORK, then build/unit_emulator)")
    a = ap.parse_args(join_position(argv))
    disc = None if a.disc == "none" else Path(a.disc)
    if disc is not None and not disc.is_file():
        ap.error(f"no such image: {disc}")
    if disc is None and a.patch:
        ap.error("--patch needs a disc")
    work, start = work_dir(a.work), time.monotonic()
    out = a.out or work / "runs" / default_name(disc, a.pos, a.lang, a.patch)
    try:
        out.mkdir(parents=True, exist_ok=True)
        for name in OUTPUTS:                     # nothing of an earlier run may look like a result of this one
            if (out / name).exists():
                (out / name).unlink()
        fw = extract(work, a.iso)
        result = run(fw, make_flash(fw, work, a.lang, a.pos), work, disc, a.pos, out, a.patch)
    except UnitReset as e:
        print(f"disc: {RESET}; {e}; {out}")
        return RESET_CODE
    except (OSError, ValueError, EmulatorError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print("; ".join(result["label"]) or "no label lines")
    print(f"disc: {result['disc_state']}; map drawn: {'yes' if result['map_drawn'] else 'no'}; {result['reads']} reads, "
          f"{result['sectors_read']} sectors{', %d READ ERRORS' % result['read_errors'] if result['read_errors'] else ''}"
          f"{', %d PROCESSOR EXCEPTIONS (log/console.txt)' % result['traps'] if result['traps'] else ''}; {out}; {time.monotonic() - start:.1f} s")
    return exit_code(result)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
