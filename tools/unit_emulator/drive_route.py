#!/usr/bin/env python3
"""Boot the emulated RoadRunner unit on a disc, enter a destination, start guidance and drive the car along a track.

    uv run --with-requirements tools/unit_emulator/requirements.txt \\
        python tools/unit_emulator/drive_route.py dataset/GBR_IR_13_14.img --country "UNITED KINGDOM" \\
        --town DARTFORD --street "SPITAL STREET" --track examples/08_unit_emulator/track_orpington.txt
    uv run --with-requirements tools/unit_emulator/requirements.txt \\
        python tools/unit_emulator/drive_route.py dataset/GBR_IR_13_14.img --pos 51.3905,0.1050 --country "UNITED KINGDOM" \\
        --town DARTFORD --expect result=route

With --number the destination is a house in --street. For a number that the disc does not have the unit takes
another one of the same (odd or even) side, a lower one in all runs so far, and shows it without a message; the
fact "number" is what it shows then, "HAUSNUMMER 5", or with --speech "HOUSE NUMBER 5". A street without house numbers is an
error (exit code 7).

The track is a text file with one "lat,lon" per line, or a GPX file; the car starts at its first point and drives at --speed, or
with --replay at the times recorded in the GPX file. Without --track the car stays at
--pos and the run ends when there is a route. Names in capitals, as the unit writes them. Writes destination.png, route.png,
drive_<ms>.png, reads.csv, trip.json and log/ into --out.

No voice is installed unless --speech is given, so the menus are in German and nothing is announced; the measured runs in the
README are of that kind. With --speech the menus are English and the announcements go to the emulated speech output; trip.json
lists them as word numbers of the voice file ("words"; which word a number stands for is not said). The end of
every run checks that the software still reacts.

Exit codes: 0 a route was found, and the track, if any, driven to its end; 1 error, also when --expect is given and READ
commands failed; 2 usage; 3 the unit says that there is no disc; 4 the unit refuses the disc; 6 neither refused nor accepted; 7 the name (country, town or street)
was not found, the street has no house numbers, or a menu did not react as expected; 8 no route; 9 the car did not reach the end of the track in time; 10 the
software stopped on the way (trip.json: stopped_ms); 12 the software reset the unit, which ends the run (reset_ms). With --expect: 0 every expectation holds, 11 one does not; when "result" is
not among them, a result other than "driven" or "route" keeps its own exit code. Processor exceptions of the software are counted
in trip.json (traps); they do not change the exit code, but after one a name that is not found (7) need not be the reason.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from carin.parser.iso import IsoImage  # noqa: E402
from disc import FileMap, is_database, label_lines, write_reads  # noqa: E402
from mk4emu.nav import (MENU_LIST, Driver, Entry, NavError, Navigator, NotArrived, Sample, Track, distance, list_text,  # noqa: E402
                        read_speller, selected_row, stopped_since)
from run_disc import ACCEPTED, NO_DISC, REFUSED, RESET, RESET_CODE, UNCLEAR, controls, count_traps, verdict  # noqa: E402
from mk4emu.csf import Word  # noqa: E402
from mk4emu.unit import Clip, EmulatorError, Frame, parse_disc_patch  # noqa: E402
from unit_firmware import ISO, Firmware, extract, work_dir  # noqa: E402
from unit_flash import join_position, make_flash, parse_position, silent_flash  # noqa: E402

NO_NAME, NO_ROUTE, ROUTE, DRIVEN = "name-not-found", "no-route", "route", "driven"
CHOSEN = "chosen"                # of poi_route.py: the menus were used as asked, and no guidance was wanted
LATE, STOPPED = "not-arrived", "stopped"
EXIT = {DRIVEN: 0, ROUTE: 0, CHOSEN: 0, NO_DISC: 3, REFUSED: 4, UNCLEAR: 6, NO_NAME: 7, NO_ROUTE: 8, LATE: 9, STOPPED: 10, RESET: RESET_CODE}
UNEXPECTED = 11
HOUSE_NUMBER = 3                 # entry "House No. / junction" of the list "Destination input"
BYTES_PER_MS = 8                 # of the speech output
PAUSE = 100.0                    # ms without a clip after which the next one begins another announcement


def clear(out: Path) -> None:
    """Remove what an earlier run wrote: nothing of it may look like a result of this one."""
    out.mkdir(parents=True, exist_ok=True)
    names = ["destination.png", "route.png", "stopped.png", "scale.png", "reads.csv", "trip.json",
             "log/console.txt", "log/stderr.txt", "log/atapi.log"]
    for path in [out / n for n in names] + sorted([*out.glob("drive_*.png"), *out.glob("menu_*.png")]):
        if path.exists():
            path.unlink()


def announcements(words: Sequence[dict]) -> str:
    """The word numbers in the order of speaking, "163 133 149 21; 51": "; " where the voice paused, "?" for a clip that is no word
    of an installed voice."""
    out, end = "", None
    for w in words:
        out += ("" if end is None else "; " if w["ms"] - end > PAUSE else " ") + ("?" if w["word"] is None else str(w["word"]))
        end = w["ms"] + w["length_ms"]
    return out


def word_numbers(clips: Sequence[Clip], words: Sequence[Word]) -> List[dict]:
    """One entry per clip. Some recordings are in several voices under different numbers: the voice that knows most of the clips
    is the one that speaks."""
    known = Counter(v for w in words for v in w.voices)
    voice = min(known, key=lambda v: (-known[v], v)) if known else None
    return [{"ms": round(c.ms, 3), "length_ms": round(c.size / BYTES_PER_MS, 3), "voice": voice if voice in w.voices else None,
             "word": w.voices.get(voice)} for c, w in zip(clips, words)]


def way_of_player(samples: Sequence[Sample]) -> Tuple[float, float]:
    """(metres driven, largest distance from the track once the car was on it) with --turns player, where no Driver counts them.
    From one sample to the next in a straight line, so in bends a little less than the car drove. The first sample is taken before
    anything has looked at the track, its off_track_m is always 0."""
    metres = sum(distance((a.lat, a.lon), (b.lat, b.lon)) for a, b in zip(samples, samples[1:]))
    off = [s.off_track_m for s in samples[1:]]
    joined = next((i for i, m in enumerate(off) if m <= Driver.NEAR), len(off))
    return metres, max(off[joined:], default=0.0)


def enter_number(unit: Navigator, number: str) -> Entry:
    """A house number for the street that was entered last, from the list "Destination input", which is open again afterwards.

    The entry leads to two buttons, "House number" with the cursor and "Junction"; for a street without house numbers it opens the
    speller for junctions at once. The page behind the first button takes digits only, and has one entry below them, "Enter"."""
    if read_speller(unit._open(HOUSE_NUMBER), unit.glyphs).cursor is not None:
        raise NavError(f"number {number}: the street has no house numbers, the unit offers its junctions only")
    unit.push()
    unit.run(1500)
    for digit in number:
        unit._turn_to(digit)
        unit.push()
        unit.run(700)
    page = read_speller(unit.settle(500), unit.glyphs)
    if not page.typed.endswith(number):
        raise NavError(f"number {number}: the page shows {page.typed!r}")
    unit._to_list(page)
    unit.push()
    unit.run(1500)
    frame = unit.settle()
    if selected_row(frame, MENU_LIST) is None:
        raise NavError(f"number {number}: the unit did not take it")
    return Entry(number, list_text(frame, MENU_LIST, unit.glyphs, HOUSE_NUMBER))


def drive_route(fw: Firmware, flash: Path, work: Path, disc: Path, position: Tuple[float, float],
                track: Optional[Track], out: Path,
                town: str, street: Optional[str] = None, country: Optional[str] = None, kmh: Optional[float] = 40.0, every: int = 1000,
                pictures: int = 10000, turns: str = "gyro", streets: bool = False, patches: Sequence[Path] = (),
                start_turn: Optional[str] = None, number: Optional[str] = None,
                choose: Optional[Callable[[Navigator, Callable[[str], None], dict], Optional[Dict[str, Entry]]]] = None) -> dict:
    """The whole trip; returns what is written to trip.json. `result` is one of the keys of EXIT. `kmh` = None: at the
    recorded times of the track.

    `choose(unit, picture, found)` is another way to the destination than `town`, `street` and `number`: from the list "Destination
    input" and back to it. `picture(name)` keeps a picture as menu_<nn>_<name>.png, `found` takes more facts, as text. Without a result
    nothing was chosen, and the run ends without guidance."""
    start_turn = start_turn or ("jump" if turns == "jump" else "gyro")
    changes = [p for path in patches for p in parse_disc_patch(path.read_text())]
    label, files = [], FileMap(())
    try:
        image = IsoImage(str(disc))
        label, files = label_lines(image, changes), FileMap.of(image)
        image.close()
    except ValueError as e:                      # not ISO 9660: let the unit say what it thinks of it
        print(f"note: {disc.name}: {e}", file=sys.stderr)
    control = controls(fw, flash, work)
    trip = {"disc": disc.name, "label": label, "patches": [p.name for p in patches], "position": list(position),
            "flash_sha256": hashlib.sha256(flash.read_bytes()).hexdigest(), "track_points": len(track.points) if track else 0,
            "track_m": round(track.length, 1) if track else 0.0, "speed_kmh": kmh, "turns": turns, "start_turn": start_turn, "result": "", "message": None,
            "responds": None, "stopped_ms": None, "reset_ms": None, "destination": None, "route": None, "driven_m": None, "max_off_track_m": None, "late_s": None,
            "phases": [], "samples": [], "found": {}}
    frames, host = {}, time.monotonic()
    clips: List[Clip] = []
    words: List[Word] = []

    def keep(name: str, frame: Frame) -> None:
        frame.save(out / f"{name}.png")
        frames[name] = frame.sha256

    def listen() -> None:
        """Take the new clips over; the emulator keeps only the last ones."""
        new = unit.speech(clips[-1].number + 1 if clips else 0)
        if new:
            clips.extend(new)
            words.extend(unit.spoken(new[0].number))

    def phase(name: str) -> None:
        nonlocal host
        listen()
        done = sum(p["reads"] for p in trip["phases"])
        since = trip["phases"][-1]["end_ms"] if trip["phases"] else 0
        reads = unit.reads(done)
        trip["phases"].append({"name": name, "start_ms": since, "end_ms": unit.ms, "reads": len(reads),
                               "sectors": sum(r.count for r in reads), "sectors_by_file": files.totals(reads)})
        now = time.monotonic()
        print(f"{name}: {(unit.ms - since) / 1000:.1f} s emulated, {now - host:.1f} s host, {len(reads)} reads", flush=True)
        host = now

    def on_sample(sample: Sample, frame: Frame) -> None:
        nonlocal next_picture
        listen()
        trip["samples"].append(sample)
        if sample.ms >= next_picture:
            keep(f"drive_{sample.ms:07d}", frame)
            next_picture = sample.ms + pictures

    def picture(name: str) -> None:
        pictures_taken = sum(key.startswith("menu_") for key in frames)
        keep(f"menu_{pictures_taken + 1:02d}_{re.sub('[^a-z0-9]+', '_', name.lower())}", unit.frame())

    def travel() -> str:
        nonlocal next_picture
        unit.boot_to_menu()
        page = unit.open_navigation()
        phase("start")
        database = sum(n for p, n in files.totals(unit.reads()).items() if is_database(p))
        state = verdict(unit.status()["drive"], database, page.sha256, control)
        if state != ACCEPTED:
            keep("stopped", page)
            return state
        if track is None:
            pass
        elif start_turn == "gyro":
            unit.face(track.heading(0.0))
        else:
            unit.command("H %.3f" % track.heading(0.0))
        entries = choose(unit, picture, trip["found"]) if choose else unit.enter_destination(town, street, country)
        if entries is None:
            phase("menus")
            return CHOSEN
        trip["destination"] = {k: v._asdict() for k, v in entries.items()}
        if number:
            trip["destination"]["number"] = enter_number(unit, number)._asdict()
        keep("destination", unit.frame())
        phase("destination")
        route = unit.start_guidance()
        trip["route"] = {"found": route.found, "pushed_ms": route.pushed_ms, "shown_ms": route.shown_ms,
                         "settled_ms": route.settled_ms, "remaining_m": route.remaining_m, "distances": route.distances}
        keep("route", route.frame)
        phase("route")
        if not route.found:
            return NO_ROUTE
        if streets and (track or choose):
            unit.finest_scale()
            phase("scale")
        if track is None:
            if streets and choose:
                keep("scale", unit.frame())
            return ROUTE
        next_picture = unit.ms
        try:
            unit.drive(track, kmh, every, turns=turns, on_sample=on_sample)
            return DRIVEN
        except NotArrived as e:
            trip["message"] = str(e)
            return LATE
        finally:
            driver = unit.driver
            driven, worst = way_of_player(trip["samples"]) if turns == "player" else (driver.driven, driver.worst)
            trip.update(driven_m=round(driven, 1), max_off_track_m=round(worst, 1), late_s=None if kmh else round(driver.latest, 1))
            phase("drive")

    next_picture = 0
    gps = (*position, track.altitudes[0]) if track and track.altitudes else position
    with Navigator(fw, flash, disc=disc, gps=gps, patches=patches, log_dir=out / "log") as unit:
        try:
            try:
                trip["result"] = travel()
            except NavError as e:
                trip["result"], trip["message"] = NO_NAME, str(e)
                keep("stopped", unit.frame())
                phase("stopped")
            if trip["route"] or (choose and trip["result"] in (CHOSEN, NO_NAME)):      # guidance was started, or the menus used: does the software live?
                trip["responds"] = unit.responds()
                phase("check")
                if not trip["responds"]:
                    trip["stopped_ms"] = stopped_since(trip["samples"]) if trip["samples"] else None
                    trip["message"] = f"the software does not react any more; until then: {trip['result']}"
                    trip["result"] = STOPPED
        except EmulatorError:
            if not unit.resets:
                raise
            trip["reset_ms"] = unit.ms
            trip["message"] = f"the software reset the unit at {unit.ms} ms; until then: {trip['result'] or 'no result'}"
            trip["result"] = RESET
            keep("stopped", unit.frame())
            phase("reset")
        reads, status = unit.reads(), unit.status()
    trip["words"] = word_numbers(clips, words)
    trip["traps"] = count_traps(out / "log" / "console.txt")
    if trip["traps"] and trip["result"] == NO_NAME:
        trip["message"] += "; the software had processor exceptions before that, so the name need not be the reason"
    trip["samples"] = [s._asdict() for s in trip["samples"]]
    write_reads(out / "reads.csv", reads, files)
    trip.update(reads=len(reads), sectors_read=status["sectors"], read_errors=status["read_errors"], frames=frames)
    trip["facts"] = facts(trip)
    (out / "trip.json").write_text(json.dumps(trip, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return trip


def facts(trip: dict) -> dict:
    """What --expect can ask for, as text."""
    out = {"result": trip["result"], "traps": str(trip["traps"]), "words": announcements(trip["words"]), **trip["found"]}
    for what, entry in (trip["destination"] or {}).items():
        out[what] = entry["chosen"]
    if trip["route"] and trip["route"]["remaining_m"] is not None:
        out["route_km"] = "%g" % (trip["route"]["remaining_m"] / 1000)
    for p in trip["phases"]:
        out[p["name"] + "_reads"], out[p["name"] + "_sectors"] = str(p["reads"]), str(p["sectors"])
    roads: List[str] = []
    for s in trip["samples"]:
        name = s["road"].split(",")[0]
        if name and (not roads or roads[-1] != name):
            roads.append(name)
    if trip["samples"]:
        out["roads"] = "; ".join(roads)
    return out


def expectation(text: str) -> Tuple[str, str]:
    key, sign, value = text.partition("=")
    if not sign or not key:
        raise ValueError
    return key.strip(), value.strip()


def exit_code(trip: dict, expected: Sequence[Tuple[str, str]] = ()) -> int:
    code = EXIT[trip["result"]]
    if code and "result" not in dict(expected):
        return code
    if any(trip["facts"].get(key) != value for key, value in expected):
        return UNEXPECTED
    return 0 if expected else code


def summary(trip: dict) -> str:
    """What was chosen, and one line per change on the screen during the drive."""
    lines, last = [], None
    for what, entry in (trip["destination"] or {}).items():
        lines.append(f"{what}: {entry['chosen']}")
        if entry["also"]:
            lines.append(f"WARNING: {len(entry['also'])} more with the name of this {what}: {'; '.join(entry['also'])}")
    if trip["route"]:
        rest = trip["route"]["remaining_m"]
        lines.append(f"route: {'found' if trip['route']['found'] else 'none'}, {'no distance' if rest is None else '%g km' % (rest / 1000)}")
        if trip["route"]["found"] and trip["route"]["settled_ms"] is None:
            lines.append("WARNING: the distance was still changing when the wait for the route ended")
    for s in trip["samples"]:
        shown = (s["road"], s["next_road"], s["remaining_m"])
        if shown != last:
            rest = "-" if s["remaining_m"] is None else "%g km" % (s["remaining_m"] / 1000)
            lines.append(f"{s['ms'] / 1000:8.1f} s {s['track_m']:7.0f} m  on: {s['road'] or '-':18} next: {s['next_road'] or '-':18} left: {rest}")
        last = shown
    return "\n".join(lines)


def default_name(a: argparse.Namespace, position: Tuple[float, float]) -> str:
    """Directory name that differs for trips with other options, those that do not change the trip left out."""
    options = {k: str(v) for k, v in vars(a).items() if k not in ("disc", "expect", "out", "iso", "work")}
    if options["number"] == "None":              # as before there was this option
        del options["number"]
    options.update(pos=str(tuple(position)), start_turn=a.start_turn or ("jump" if a.turns == "jump" else "gyro"))
    digest = hashlib.sha256(json.dumps(options, sort_keys=True).encode()).hexdigest()[:8]
    return f"{a.disc.stem}+{a.track.stem if a.track else 'route'}+{digest}"


def house_number(text: str) -> str:
    if not (text.isascii() and text.isdigit() and int(text)):
        raise ValueError
    return str(int(text))


def positive(text: str) -> float:
    value = float(text)
    if not 0 < value <= 250:
        raise ValueError
    return value


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("disc", type=Path, help="image: flat (2048-byte sectors) or raw CD (2352)")
    ap.add_argument("--track", type=Path, metavar="FILE", help='one "lat,lon" per line, # starts a comment, or GPX; without it: only the route')
    ap.add_argument("--town", required=True)
    ap.add_argument("--street")
    ap.add_argument("--number", type=house_number, metavar="N", help="house number in --street, digits only; one that is not on the disc becomes another one, see the fact number")
    ap.add_argument("--country", help="default: the first of the unit's list, not the one the car is in")
    ap.add_argument("--pos", type=parse_position, metavar="LAT,LON", help="where the car stands (default: start of the track, at most 1 km from it)")
    pace = ap.add_mutually_exclusive_group()
    pace.add_argument("--speed", type=positive, default=40.0, metavar="KMH")
    pace.add_argument("--replay", action="store_true", help="drive at the recorded times of a GPX track, with its stops")
    ap.add_argument("--turns", choices=("gyro", "jump", "player"), default="gyro",
                    help="jump: the gyro does not show the turns; player: the track player of the emulator steers, which the gyro shows too")
    ap.add_argument("--start-turn", choices=("gyro", "jump"), help="the same for the turn to the first leg (default: jump with --turns jump, else gyro)")
    ap.add_argument("--speech", action="store_true", help="install voices: English menus, announcements")
    ap.add_argument("--expect", type=expectation, action="append", default=[], metavar="KEY=VALUE",
                    help='repeatable; keys are those of "facts" in trip.json, e.g. route_km=21, "roads=A RD.; B ST."')
    ap.add_argument("--streets", action="store_true", help="drive on the 100 m scale, which shows street names")
    ap.add_argument("--pictures", type=int, default=10000, metavar="MS", help="a picture every MS of emulated time (10000)")
    ap.add_argument("--patch", type=Path, action="append", default=[], metavar="FILE", help="disc patch, repeatable")
    ap.add_argument("--out", type=Path, help="output directory (default: <work>/trips/<image name>+<track name, or route>+<digest of the options>)")
    ap.add_argument("--iso", type=Path, default=ISO, help="the BMW V32 update CD, needed once")
    ap.add_argument("--work", help="work directory (default: $OCUE_WORK, then build/unit_emulator)")
    a = ap.parse_args(join_position(argv))
    if not a.disc.is_file():
        ap.error(f"no such image: {a.disc}")
    if a.number and not a.street:
        ap.error("--number needs --street")
    if a.pictures <= 0:
        ap.error("--pictures must be positive")
    try:
        track = Track.load(a.track) if a.track else None
    except (OSError, ValueError) as e:
        ap.error(str(e))
    if a.replay and not (track and track.stays):
        ap.error("--replay needs a GPX track with a time at every point")
    if a.replay and a.turns == "player":
        ap.error("the track player knows no recorded times: --replay goes with --turns gyro or jump")
    if not track and not a.pos:
        ap.error("--track or --pos is needed")
    position = a.pos or track.points[0]
    away = distance(position, track.points[0]) if track else 0.0
    if away > 1000:
        ap.error(f"--pos is {away / 1000:.0f} km from the start of the track")
    if away > 50:
        print(f"note: the car stands {away:.0f} m from the start of the track and drives there straight", file=sys.stderr)
    work = work_dir(a.work)
    out = a.out or work / "trips" / default_name(a, position)
    try:
        clear(out)
        fw = extract(work, a.iso)
        flash = make_flash(fw, work, position=position) if a.speech else silent_flash(fw, work, position)
        trip = drive_route(fw, flash, work, a.disc, position, track, out, a.town, a.street,
                           a.country, None if a.replay else a.speed, 1000, a.pictures, a.turns, a.streets, a.patch, a.start_turn, a.number)
    except (OSError, ValueError, EmulatorError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if trip["destination"]:
        print(summary(trip))
    print(f"result: {trip['result']}{': ' + trip['message'] if trip['message'] else ''}; {trip['reads']} reads, "
          f"{trip['sectors_read']} sectors{', %d READ ERRORS' % trip['read_errors'] if trip['read_errors'] else ''}"
          f"{', %d PROCESSOR EXCEPTIONS (log/console.txt)' % trip['traps'] if trip['traps'] else ''}; {out}")
    for key, value in a.expect:
        seen = trip["facts"].get(key)
        print(f"expected {key} = {value}: {'yes' if seen == value else f'NO, {seen}'}")
    if a.expect and trip["read_errors"]:
        print("error: READ commands failed: the image is damaged, which says nothing about --expect", file=sys.stderr)
        return 1
    return exit_code(trip, a.expect)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
