#!/usr/bin/env python3
"""Boot the emulated RoadRunner unit on a disc, go through its menus of points of interest (POIs), take one as the destination, and drive there.

    uv run --with-requirements tools/unit_emulator/requirements.txt \\
        python tools/unit_emulator/poi_route.py dataset/GBR_IR_13_14.img --pos 51.417,0.075
    uv run --with-requirements tools/unit_emulator/requirements.txt \\
        python tools/unit_emulator/poi_route.py dataset/GBR_IR_13_14.img --pos 51.417,0.075 --category "PETROL STATIONS" \\
        --list 5 --pick TEXACO --route
    uv run --with-requirements tools/unit_emulator/requirements.txt \\
        python tools/unit_emulator/poi_route.py dataset/GBR_IR_13_14.img --pos 51.417,0.075 --country "UNITED KINGDOM" \\
        --from destination --town SIDCUP --category HOSPITAL --pick "QUEEN MARY'S HOSPITAL" --route

The way is "Information", "General Destinations", one of three lists of groups, a category, an entry:

    --from car           "Info on location": the entries nearest to the car, with distance, town and arrow
    --from destination   "Info on destination": those of --town, by name, under a speller
    --from country       "Country information": the few that the disc lists for the whole country, under a speller. The unit offers it
                         only after a town was entered, so --town is needed

Without --category the run lists what the unit offers. With it, it reads the first --list entries. --pick takes one of them: NAME,
or for --from car "NAME;TOWN" when several have the name; with --spell the name goes through the speller, which reaches every entry.
--route starts guidance, and --track drives. All names in capitals, as the unit writes them. The menus are English and the
announcements go to the emulated speech output (as with drive_route.py --speech).

Writes what drive_route.py writes, and menu_<nn>_<page>.png for the pages on the way. Facts for --expect besides those of
drive_route.py: "groups" (number of groups that can be chosen) and "offered" ("BMW SERVICE; PARKING | AIRPORTS; ..."), or "list" ("BP,
CHISLEHURST 1.1 km; ..."), and "poi" (the entry taken). "destination_page" is what the unit shows afterwards as country, town, road and name.

Exit codes as for drive_route.py; 0 also when the menus were used as asked without --route (result "chosen"), 7 when the unit does not
offer the category or the entry. --expect result=name-not-found makes that the wanted end.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from drive_route import clear, drive_route, exit_code, expectation, positive, summary  # noqa: E402
from mk4emu import nav  # noqa: E402
from mk4emu.nav import (LIST_TEXT, MENU_LIST, SPELL_LIST, WHITE, WIDE_LIST, Entry, ListLayout, NavError, Navigator, Track, columns,  # noqa: E402
                        crop, distance, entry_matches, list_text, namesakes, selected_row)
from mk4emu.unit import EmulatorError, Frame  # noqa: E402
from unit_firmware import ISO, extract, work_dir  # noqa: E402
from unit_flash import join_position, make_flash, parse_position  # noqa: E402

NEAR_LIST = ListLayout(57, 62, 50, 3, 14, 306)       # two lines to an entry: name, town; distance and arrow at the right
SECOND_LINE = 20                                     # pixels below the first one
DISTANCE_X = 312
PAGE = (0, 25, 400, 195)                             # the picture without the title and the line at the bottom
GREY = bytes([115, 123, 173])                        # of the name of the POI on the page "Destination input"
SPELLER_X = 4                                        # this speller has no label before the letters typed so far
INFORMATION = 14                                     # detents that lead to the last entry of "Destination input" from anywhere in it
GENERAL = 1                                          # entry "General Destinations"
SOURCES = {"destination": 1, "car": 2, "country": 3}       # entries of "General Destinations"
MOST_GROUPS, MOST_ENTRIES = 10, 60
AFTER_SPELLING = 12                                  # entries that are looked at once the letters are entered
CUT = 25                                             # letters from which on a name of the list "nearest" may be cut at the edge


class Near(NamedTuple):
    """An entry of the list "nearest to the car"."""
    name: str
    town: str
    metres: Optional[float]

    def __str__(self) -> str:
        away = "" if self.metres is None else " %g km" % (self.metres / 1000)
        return f"{self.name}, {self.town}{away}"


# ---------------------------------------------------------------- the menus; `unit` is a Navigator that has learned the characters
def confirm(unit: Navigator, ms: int = 1500) -> Frame:
    unit.push()
    unit.run(ms)
    return unit.settle(700, 60000)


def to_top(unit: Navigator) -> None:
    """To the arrow "back" above the first entry."""
    unit.turn(-MOST_ENTRIES, 60)
    unit.settle(500)


def walk(unit: Navigator, most: int):
    """(detents from the arrow "back", picture) for each detent down the list, until the page does not change any more."""
    to_top(unit)
    last = None
    for n in range(1, most + 1):
        unit.turn(1, 300)
        frame = unit.settle(400)
        page = crop(frame, PAGE).rgb
        if page == last:
            return
        last = page
        yield n, frame


def open_entry(unit: Navigator, n: int, ms: int = 1500) -> Frame:
    to_top(unit)
    unit.turn(n)
    return confirm(unit, ms)


def leave(unit: Navigator) -> None:
    to_top(unit)
    confirm(unit)


def open_groups(unit: Navigator, source: str) -> None:
    """From the list "Destination input" to the groups of categories."""
    unit.turn(INFORMATION, 150)
    confirm(unit)
    for entry in (GENERAL, SOURCES[source]):
        unit._select(entry)
        confirm(unit)


def groups(unit: Navigator) -> List[int]:
    """The groups that can be chosen, each as its number of detents from the top. The knob passes over grey groups, but a detent may only
    scroll the list to show more of them: the cursor then stays on the arrow "back", or on the group where it was."""
    out: List[int] = []
    last = None
    for n, frame in walk(unit, MOST_GROUPS):
        row = selected_row(frame, WIDE_LIST)
        if not row:                                  # the arrow is entry 0 and does not scroll away
            continue
        name = columns(frame, WIDE_LIST.x0, WIDE_LIST.x1, WIDE_LIST.text_top + row * WIDE_LIST.pitch, (WHITE, LIST_TEXT))
        if name != last:
            out.append(n)
        last = name
    return out


def categories(unit: Navigator) -> Dict[str, int]:
    """The categories of the open group -> their number of detents from the top."""
    rows = ((n, frame, selected_row(frame, WIDE_LIST)) for n, frame in walk(unit, MOST_ENTRIES))
    out: Dict[str, int] = {}
    for n, frame, row in rows:
        if row:
            out.setdefault(list_text(frame, WIDE_LIST, unit.glyphs, row), n)
    return out


def offered(unit: Navigator) -> List[List[str]]:
    """The categories of all groups; the list of the groups is open afterwards."""
    out = []
    for group in groups(unit):
        open_entry(unit, group)
        out.append(list(categories(unit)))
        leave(unit)
    return out


def open_category(unit: Navigator, name: str) -> None:
    seen: List[str] = []
    for group in groups(unit):
        open_entry(unit, group)
        found = categories(unit)
        if name in found:
            open_entry(unit, found[name], 2500)
            return
        seen += found
        leave(unit)
    raise NavError(f"the category {name!r} is not offered, only {'; '.join(seen) or 'none'}")


# ---- the nearest ones
def near_entry(unit: Navigator, frame: Frame) -> Optional[Near]:
    row = selected_row(frame, NEAR_LIST)
    if row is None:
        return None
    y = NEAR_LIST.text_top + NEAR_LIST.pitch * row
    text = lambda x0, x1, top: unit.glyphs.text(columns(frame, x0, x1, top, (WHITE, LIST_TEXT)))
    away = re.fullmatch(r"(\d+(?:\.\d+)?) ?(I\?\?|\?)", text(DISTANCE_X, frame.width, y))              # "km" and "m", see nav.remaining
    return Near(list_text(frame, NEAR_LIST, unit.glyphs, row), text(NEAR_LIST.x0, NEAR_LIST.x1, y + SECOND_LINE),
                float(away[1]) * (1 if away[2] == "?" else 1000) if away else None)


def nearest(unit: Navigator, most: int) -> List[Near]:
    return [entry for _, frame in walk(unit, most) for entry in [near_entry(unit, frame)] if entry]


def pick_nearest(unit: Navigator, name: str, town: Optional[str] = None) -> Near:
    """Take the first entry of that name, and in that town."""
    seen = []
    for _, frame in walk(unit, MOST_ENTRIES):
        entry = near_entry(unit, frame)
        if entry and (entry.name == name or len(entry.name) >= CUT and name.startswith(entry.name.rstrip("?"))) and (town is None or entry_matches(entry.town, town)):
            confirm(unit, 2500)
            return entry
        seen += [entry.name] if entry else []
    raise NavError(f"{name!r}{' in ' + town if town else ''} is not among the {len(seen)} nearest: {'; '.join(seen[:12])}")


# ---- the entries of a town or of the country, under the speller
def whole(start: str, end: str) -> str:
    """The text of an entry that is too long for its line: the line shows the start of it, and the end while the cursor is on it."""
    if start == end:
        return start
    start, end = start.rstrip("?"), end.lstrip("?")                  # letters cut at the edge
    common = next((n for n in range(min(len(start), len(end)), 0, -1) if start.endswith(end[:n])), 0)
    return start + end[common:] if common else f"{start} ... {end}"


def listed(unit: Navigator, most: int) -> List[str]:
    """The first entries, "NAME, STREET, DISTRICT"; the cursor stays in the list, or beside its top."""
    speller = nav.read_speller(unit.settle(500), unit.glyphs)
    if speller.cursor is not None:
        unit._to_list(speller)
    out: List[str] = []
    text = lambda frame, row: list_text(frame, SPELL_LIST, unit.glyphs, row)
    now = unit._entry(SPELL_LIST)
    while now.row is not None:
        after = unit._next(SPELL_LIST, now) if len(out) + 1 < most else None
        if after is None:                                            # the last one: one back, to see it without the cursor
            unit.turn(-1)
            before = unit._entry(SPELL_LIST)
            return out + [whole(text(before.frame, 0 if before.row is None else before.row + 1), now.text)]
        out.append(whole(text(after.frame, after.row - 1), now.text))
        now = after
    return out


def pick_listed(unit: Navigator, entries: List[str], name: str, typed: str = "") -> Entry:
    """Take the entry with this name that `listed` has just read: the one that is the whole text, else the first with it before a comma."""
    fitting = [i for wanted in (nav.same_name, entry_matches) for i, text in enumerate(entries) if wanted(text, name)]
    if not fitting:
        raise NavError(f"{name!r} is not among the first {len(entries)} entries: {'; '.join(entries)}")
    number = fitting[0]
    for _ in range(SPELL_LIST.rows + 1):                             # see Navigator._to_entry: only the speller brings the top of the list back
        speller = nav.read_speller(unit.settle(500), unit.glyphs)
        if speller.cursor:
            break
        unit.left()
    unit._to_list(speller)
    unit.turn(number)
    if not entries[number].endswith(unit._entry(SPELL_LIST).text.lstrip("?")):
        raise NavError(f"the cursor does not come back to {entries[number]!r}")
    confirm(unit, 2500)
    return Entry(typed, entries[number], namesakes(entries[:number] + entries[number + 1:], name))


def spell(unit: Navigator, name: str) -> Entry:
    """Enter the name on the speller, whose page differs in two things from that of the towns: no label before the letters typed so far, and
    entries with a street, so that many are too long for their line."""
    was, nav.HEADER_X = nav.HEADER_X, SPELLER_X
    unit._pick_name = lambda name, prefix, typed: pick_listed(unit, listed(unit, AFTER_SPELLING), name, typed)
    try:
        return unit._spell(name)
    finally:
        nav.HEADER_X = was
        del unit._pick_name


def destination_page(unit: Navigator) -> List[str]:
    """The first four lines of "Destination input": country, town, road, and the name of the POI in grey."""
    frame, menu = unit.settle(), MENU_LIST
    return [unit.glyphs.text(columns(frame, menu.x0, menu.x1, menu.text_top + row * menu.pitch, (WHITE, LIST_TEXT, GREY))) for row in range(4)]


# ---------------------------------------------------------------- one run
class Wish(NamedTuple):
    """What to do in the menus."""
    source: str = "car"
    town: Optional[str] = None
    country: Optional[str] = None
    category: Optional[str] = None
    most: int = 8                    # entries to read
    pick: Optional[str] = None
    spelled: bool = False
    route: bool = False


def choose(unit: Navigator, picture: Callable[[str], None], found: Dict[str, str], wish: Wish) -> Optional[Dict[str, Entry]]:
    """The way through the menus, from the list "Destination input" (`drive_route.drive_route`, argument `choose`)."""
    entries: Dict[str, Entry] = {}
    if wish.town:
        entries = unit.enter_destination(wish.town, None, wish.country)
    else:
        unit.left(INFORMATION)
        unit._learn()
    open_groups(unit, wish.source)
    picture("groups")
    if wish.category is None:
        names = offered(unit)
        found["groups"], found["offered"] = str(len(names)), " | ".join(map("; ".join, names))
        return None
    open_category(unit, wish.category)
    picture(wish.category)
    near = wish.source == "car"
    texts: List[str] = []
    if not wish.spelled:
        texts = list(map(str, nearest(unit, wish.most))) if near else listed(unit, wish.most)
        found["list"] = "; ".join(texts)
        picture("list")
    if wish.pick is None:
        return None
    if near:
        name, _, town = wish.pick.partition(";")
        entries["poi"] = Entry("", str(pick_nearest(unit, name, town or None)))
    else:
        entries["poi"] = spell(unit, wish.pick) if wish.spelled else pick_listed(unit, texts, wish.pick)
    found["destination_page"] = "; ".join(destination_page(unit))
    found["poi"] = entries["poi"].chosen
    picture("destination input")
    return entries if wish.route else None


def default_name(a: argparse.Namespace, position: Tuple[float, float]) -> str:
    """Directory name that differs for runs with other options."""
    options = {k: str(v) for k, v in vars(a).items() if k not in ("disc", "expect", "out", "iso", "work")}
    options["pos"] = str(tuple(position))
    digest = hashlib.sha256(json.dumps(options, sort_keys=True).encode()).hexdigest()[:8]
    return f"{a.disc.stem}+poi+{digest}"


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("disc", type=Path, help="image: flat (2048-byte sectors) or raw CD (2352)")
    ap.add_argument("--from", dest="source", choices=SOURCES, default="car", help="which of the three lists (default: car)")
    ap.add_argument("--town", help="for --from destination and country")
    ap.add_argument("--country", help="of --town; default: the first of the unit's list")
    ap.add_argument("--category", help='as the unit writes it, "PETROL STATIONS"; without it: list everything that is offered')
    ap.add_argument("--list", type=int, default=8, metavar="N", help="read so many entries of the category (default: 8)")
    ap.add_argument("--pick", metavar="NAME[;TOWN]", help="take this entry as the destination")
    ap.add_argument("--spell", action="store_true", help="enter --pick on the speller (not with --from car)")
    ap.add_argument("--route", action="store_true", help="start guidance")
    ap.add_argument("--track", type=Path, metavar="FILE", help='drive along it: one "lat,lon" per line, or GPX; implies --route')
    ap.add_argument("--streets", action="store_true", help="after the route, the 100 m scale; a picture of it when there is no --track (scale.png)")
    ap.add_argument("--pos", type=parse_position, metavar="LAT,LON", help="where the car stands (default: start of the track)")
    ap.add_argument("--speed", type=positive, default=40.0, metavar="KMH")
    ap.add_argument("--pictures", type=int, default=10000, metavar="MS", help="a picture every MS of emulated time while driving (10000)")
    ap.add_argument("--expect", type=expectation, action="append", default=[], metavar="KEY=VALUE", help='repeatable; keys are those of "facts" in trip.json')
    ap.add_argument("--out", type=Path, help="output directory (default: <work>/trips/<image name>+poi+<digest of the options>)")
    ap.add_argument("--iso", type=Path, default=ISO, help="the BMW V32 update CD, needed once")
    ap.add_argument("--work", help="work directory (default: $OCUE_WORK, then build/unit_emulator)")
    a = ap.parse_args(join_position(argv))
    if not a.disc.is_file():
        ap.error(f"no such image: {a.disc}")
    if a.source != "car" and not a.town:
        ap.error(f"--from {a.source} needs --town")
    if a.pick and not a.category:
        ap.error("--pick needs --category")
    if a.spell and (not a.pick or a.source == "car"):
        ap.error("--spell needs --pick, and has no speller with --from car")
    if (a.route or a.track) and not a.pick:
        ap.error("--route and --track need --pick")
    if a.list <= 0 or a.pictures <= 0:
        ap.error("--list and --pictures must be positive")
    try:
        track = Track.load(a.track) if a.track else None
    except (OSError, ValueError) as e:
        ap.error(str(e))
    if not track and not a.pos:
        ap.error("--track or --pos is needed")
    position = a.pos or track.points[0]
    if track and distance(position, track.points[0]) > 1000:
        ap.error("--pos is more than 1 km from the start of the track")
    wish = Wish(a.source, a.town, a.country, a.category, a.list, a.pick, a.spell, a.route or bool(track))
    work = work_dir(a.work)
    out = a.out or work / "trips" / default_name(a, position)
    try:
        clear(out)
        fw = extract(work, a.iso)
        trip = drive_route(fw, make_flash(fw, work, position=position), work, a.disc, position, track, out, a.town, None, a.country, a.speed,
                           1000, a.pictures, streets=a.streets, choose=lambda unit, picture, found: choose(unit, picture, found, wish))
    except (OSError, ValueError, EmulatorError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if trip["destination"]:
        print(summary(trip))
    for key in ("groups", "offered", "list", "poi", "destination_page"):
        if key in trip["facts"]:
            print(f"{key}: {trip['facts'][key]}")
    print(f"result: {trip['result']}{': ' + trip['message'] if trip['message'] else ''}; {trip['reads']} reads, {trip['traps']} processor "
          f"exceptions, {'reacts' if trip['responds'] else 'does not react' if trip['responds'] is False else 'not asked'} at the end; {out}")
    for key, value in a.expect:
        seen = trip["facts"].get(key)
        print(f"expected {key} = {value}: {'yes' if seen == value else f'NO, {seen}'}")
    if a.expect and trip["read_errors"]:
        print("error: READ commands failed: the image is damaged, which says nothing about --expect", file=sys.stderr)
        return 1
    return exit_code(trip, a.expect)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
