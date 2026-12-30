"""Destination entry, route guidance and driving along a track, on top of unit.Unit.

    from nav import Navigator, Track
    with Navigator(firmware, flash, disc="map.iso", gps=track.points[0]) as u:
        u.boot_to_menu(); u.open_navigation()
        u.enter_destination("DARTFORD", street="SPITAL STREET", country="UNITED KINGDOM")
        route = u.start_guidance()
        samples = u.drive(track, 40)
        assert u.responds()

Voices: an emulator that models the speech output (FF903000; it has the option --speech-log) lets the software speak and go on. In one
without that model the software starts the transfer of its first announcement, waits for an interrupt that never comes, and
one to four minutes after "Dest. guide" the whole unit has stopped. There, use a flash image without voices: the
software does not speak then, and its menus are in German; names come from the disc. In both cases end a drive with responds(): a
stopped unit shows its last picture for ever.

The pages are read by their pixels. The speller always draws all its characters at the same places, also those it does not
offer (in black), so the shapes of the characters are learned from the running unit's own picture and compared exactly; no
font is stored here. Assumed: a picture of 400 x 234 pixels, the colours and the knob direction (right = down in lists) of
the 4:3 setting CO_BMBT_WIDESCREEN=0, the order of the entries of "Destination input", names in capitals.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple
from xml.etree import ElementTree

from unit import EmulatorError, Frame, Unit

Point = Tuple[float, float]


class NavError(EmulatorError):
    """The unit did not offer what was asked for (a name, a letter, guidance)."""


class NotArrived(EmulatorError):
    """The car did not reach the end of the track in time."""


def silent_flash(firmware, work: Path, position: Point) -> Path:
    """A flash image without voices, so without announcements (see above); menus in German. Only where the flash builder
    unit_flash.py is on the path; other builders have an option of their own for it."""
    from unit_flash import make_flash
    return make_flash(firmware, work, position=position, voices=())


# ---------------------------------------------------------------- geometry of a track
EARTH = 6371000.0


def distance(a: Point, b: Point) -> float:
    """Metres between two (lat, lon) in degrees; great circle."""
    la, lb = math.radians(a[0]), math.radians(b[0])
    h = math.sin((lb - la) / 2) ** 2 + math.cos(la) * math.cos(lb) * math.sin(math.radians(wrap(b[1] - a[1])) / 2) ** 2
    return 2 * EARTH * math.asin(min(1.0, math.sqrt(h)))


def bearing(a: Point, b: Point) -> float:
    """Initial bearing in degrees, 0 <= b < 360, 0 = north, 90 = east."""
    la, lb, dl = math.radians(a[0]), math.radians(b[0]), math.radians(b[1] - a[1])
    return math.degrees(math.atan2(math.sin(dl) * math.cos(lb),
                                   math.cos(la) * math.sin(lb) - math.sin(la) * math.cos(lb) * math.cos(dl))) % 360.0


def wrap(angle: float) -> float:
    """The same angle in -180 <= a < 180; the shortest turn from h to b is wrap(b - h), positive = right."""
    return (angle + 180.0) % 360.0 - 180.0


# degrees, and minutes and seconds with straight or typographic marks
_ANGLE = (r"(\d+(?:\.\d+)?)\s*[\u00b0\u00ba]\s*(?:(\d+(?:\.\d+)?)\s*['\u2018\u2019\u2032]\s*)?"
          r"(?:(\d+(?:\.\d+)?)\s*(?:[\"\u201c\u201d\u2033]|''|\u2019\u2019|\u2032\u2032)\s*)?")
_DMS = re.compile(rf"\s*{_ANGLE}([NS])\s*[,;]?\s*{_ANGLE}([EW])\s*", re.IGNORECASE)


def parse_position(text: str) -> Point:
    """(lat, lon) in degrees from two decimal numbers, separated by a comma, a semicolon or spaces, or from degrees, minutes and
    seconds with the letter behind them: 51°23'26.0"N 0°6'16"E. Minutes and seconds may be left out. ValueError otherwise."""
    match = _DMS.fullmatch(text)
    if match:
        angles = []
        for degrees, minutes, seconds, letter in (match.groups()[:4], match.groups()[4:]):
            if float(minutes or 0) >= 60 or float(seconds or 0) >= 60:
                raise ValueError(f"not a position: {text!r}")
            angle = float(degrees) + float(minutes or 0) / 60 + float(seconds or 0) / 3600
            angles.append(-angle if letter in "SsWw" else angle)
        lat, lon = angles
    else:
        numbers = re.split(r"\s*[,;]\s*|\s+", text.strip())
        if len(numbers) != 2:
            raise ValueError(f"not a position: {text!r}")
        lat, lon = float(numbers[0]), float(numbers[1])
    if not (-85 <= lat <= 85 and -180 <= lon <= 180):
        raise ValueError(f"not a position: {text!r}")
    return lat, lon


def parse_track(text: str) -> List[Point]:
    """One position per line, "lat,lon" in degrees or as parse_position() reads it; "#" starts a comment, empty lines are
    skipped, repeated points are dropped."""
    points: List[Point] = []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.split("#")[0].strip()
        if not line:
            continue
        try:
            lat, lon = parse_position(line)
        except ValueError:
            raise ValueError(f"track line {number}: expected <lat>,<lon> in degrees") from None
        if not points or points[-1] != (lat, lon):
            points.append((lat, lon))
    if len(points) < 2:
        raise ValueError("a track needs at least two different points")
    return points


class Fix(NamedTuple):
    """One recorded point."""
    lat: float
    lon: float
    alt: Optional[float] = None                  # metres
    time: Optional[float] = None                 # seconds since 1970


def _utc(text: str) -> Optional[float]:
    match = re.fullmatch(r"\s*(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:?\d\d)?\s*", text)
    if not match:
        return None
    zone = match.group(3) or "Z"                 # without a zone: UTC, as the format demands
    shift = 0 if zone == "Z" else (int(zone[1:3]) * 60 + int(zone[-2:])) * (60 if zone[0] == "+" else -60)
    try:
        whole = datetime.fromisoformat(match.group(1)).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None
    return whole + float(match.group(2) or 0) - shift


def parse_gpx(text: str) -> List[Fix]:
    """The points of a GPX file: those of its tracks, or if there are none of its routes, or else its waypoints."""
    if "<!DOCTYPE" in text:                      # no entities from a downloaded file; GPX has no DTD
        raise ValueError("GPX with a DOCTYPE is not accepted")
    try:
        nodes = list(ElementTree.fromstring(text.lstrip("\ufeff").encode("utf-8")).iter())
    except ElementTree.ParseError as e:
        raise ValueError(f"not a GPX file: {e}") from None
    kind = lambda node: str(node.tag).rsplit("}", 1)[-1]
    for wanted in ("trkpt", "rtept", "wpt"):
        fixes = []
        for node in nodes:
            if kind(node) != wanted:
                continue
            try:
                lat, lon = parse_position("%s,%s" % (node.get("lat"), node.get("lon")))
            except ValueError:
                raise ValueError(f"GPX: {wanted} number {len(fixes) + 1} has no valid position") from None
            inside = {kind(child): child.text or "" for child in node}
            try:
                alt = float(inside["ele"])
                alt = alt if math.isfinite(alt) else None
            except (KeyError, ValueError):
                alt = None
            fixes.append(Fix(lat, lon, alt, _utc(inside.get("time", ""))))
        if fixes:
            return fixes
    raise ValueError("the GPX file has no points")


class Track:
    """A polyline of (lat, lon), addressed by the distance in metres from its start. `altitudes` in metres and `stays`, the
    (arrival, departure) at each point in seconds from the start, belong to a recording and are None without one."""
    JITTER = 3.0                                 # metres
    AT_STOP = 2.0                                # metres, less than JITTER: no two stops are that close

    def __init__(self, points: Sequence[Point], altitudes: Optional[Sequence[float]] = None,
                 stays: Optional[Sequence[Tuple[float, float]]] = None):
        if len(points) < 2:
            raise ValueError("a track needs at least two points")
        self.points = [tuple(p) for p in points]
        self.altitudes, self.stays = altitudes, stays
        self.at = [0.0]
        for a, b in zip(self.points, self.points[1:]):
            self.at.append(self.at[-1] + distance(a, b))

    @classmethod
    def recorded(cls, fixes: Sequence[Fix]) -> "Track":
        """Points closer than JITTER to the last one kept are the same place, with a stay: a receiver at rest does not repeat its
        position exactly, and a leg of a metre points anywhere. Altitudes and times count only if every point has one; time
        may not run backwards."""
        points: List[Point] = []
        altitudes: List[float] = []
        stays: List[List[float]] = []
        times = [f.time for f in fixes]
        timed = None not in times and all(a <= b for a, b in zip(times, times[1:])) and len(fixes) > 1 and times[0] < times[-1]
        high = all(f.alt is not None for f in fixes)
        for f in fixes:
            at = f.time - times[0] if timed else 0.0
            if points and distance(points[-1], (f.lat, f.lon)) < cls.JITTER:
                stays[-1][1] = at
                continue
            points.append((f.lat, f.lon))
            altitudes.append(f.alt if high else 0.0)
            stays.append([at, at])
        return cls(points, altitudes if high else None, [(a, b) for a, b in stays] if timed else None)

    @classmethod
    def load(cls, path) -> "Track":
        """A GPX file, or a text file for parse_track()."""
        text = Path(path).read_text(encoding="utf-8")
        return cls.recorded(parse_gpx(text)) if text.lstrip("\ufeff \t\r\n").startswith("<") else cls(parse_track(text))

    @property
    def length(self) -> float:
        return self.at[-1]

    def _leg(self, s: float) -> int:
        i = 0
        while i < len(self.points) - 2 and s >= self.at[i + 1]:
            i += 1
        return i

    def position(self, s: float) -> Point:
        """Point at `s` metres; before the start and behind the end: the end points."""
        s = min(max(s, 0.0), self.length)
        i = self._leg(s)
        leg = self.at[i + 1] - self.at[i]
        t = (s - self.at[i]) / leg if leg else 0.0
        (la, lo), (lb, mo) = self.points[i], self.points[i + 1]
        return la + (lb - la) * t, wrap(lo + wrap(mo - lo) * t)

    @property
    def duration(self) -> Optional[float]:
        """Seconds from the first point to the last as recorded."""
        return self.stays[-1][0] if self.stays else None

    def altitude(self, s: float) -> Optional[float]:
        if not self.altitudes:
            return None
        s = min(max(s, 0.0), self.length)
        i = self._leg(s)
        leg = self.at[i + 1] - self.at[i]
        return self.altitudes[i] + (self.altitudes[i + 1] - self.altitudes[i]) * ((s - self.at[i]) / leg if leg else 0.0)

    def recorded_at(self, t: float) -> Tuple[float, float]:
        """(metres from the start, metres per second) of the recording `t` seconds after its start."""
        for i in range(len(self.points) - 1):
            leave, arrive = self.stays[i][1], self.stays[i + 1][0]
            if t < leave:
                return self.at[i], 0.0           # it stands there
            if t < arrive:
                speed = (self.at[i + 1] - self.at[i]) / (arrive - leave)
                return self.at[i] + speed * (t - leave), speed
        return self.length, 0.0

    def recorded_left(self, s: float) -> float:
        """Seconds after its start at which the recording went on from `s` metres; at the end: when it came there. A stop up to
        AT_STOP metres ahead counts as reached: a car creeping up to it is not late by the length of the stay."""
        for i in range(len(self.points) - 1):
            leave = self.stays[i][1]
            if s < self.at[i]:                   # see "continue"
                return leave
            if s < self.at[i + 1]:
                if s + self.AT_STOP > self.at[i + 1] and self.stays[i + 1][1] > self.stays[i + 1][0]:
                    continue                     # the next point is such a stop
                return leave + (self.stays[i + 1][0] - leave) * max(s - self.at[i], 0.0) / (self.at[i + 1] - self.at[i])
        return self.stays[-1][0]

    def heading(self, s: float) -> float:
        i = self._leg(min(max(s, 0.0), self.length))
        return bearing(self.points[i], self.points[i + 1])

    def project(self, p: Point, start: float = 0.0, reach: float = math.inf) -> Tuple[float, float]:
        """(metres along the track, metres off it) of the place nearest to `p` between start and start + reach."""
        best = (math.inf, start)
        scale = math.cos(math.radians(p[0]))
        for i, (a, b) in enumerate(zip(self.points, self.points[1:])):
            lo, hi, leg = max(self.at[i], start), min(self.at[i + 1], start + reach), self.at[i + 1] - self.at[i]
            if lo > hi or not leg:
                continue
            ax, ay = wrap(a[1] - p[1]) * scale, a[0] - p[0]
            dx, dy = wrap(b[1] - a[1]) * scale, b[0] - a[0]
            t = -(ax * dx + ay * dy) / (dx * dx + dy * dy)
            s = min(max(self.at[i] + t * leg, lo), hi)
            best = min(best, (distance(p, self.position(s)), s))
        return best[1], best[0]


# ---------------------------------------------------------------- reading the pages (all numbers are pixels of 400 x 234)
CURSOR = bytes.fromhex("e74a00")                 # orange: cursor cell and frame of the selected entry
WHITE, BLACK, LIST_TEXT = b"\xff\xff\xff", b"\0\0\0", bytes.fromhex("bdc6ff")
CELL_W, CELL_H = 14, 20                          # the grid of the speller
ROWS = ((53, 56), (76, 79))                      # its two rows: top of the cells, top of the capital letters
GRID_X = 34
ALPHABET = ("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "1234567890-.,'&/ÄÖÜ")
BACK, SPACE, DELETE = "back", " ", "delete"
GLYPH_ABOVE, GLYPH_H = 3, 19                     # a glyph is cut out from 3 rows above the top of the capitals
WORD_GAP = 6                                     # at least this many empty columns separate words


class Cell(NamedTuple):
    name: str
    x: int
    y: int
    width: int


def _cells() -> List[Cell]:
    out = [Cell(BACK, 3, ROWS[0][0], 29)]
    out += [Cell(c, GRID_X + CELL_W * i, ROWS[0][0], CELL_W) for i, c in enumerate(ALPHABET[0])]
    out += [Cell(c, GRID_X + CELL_W * i, ROWS[1][0], CELL_W) for i, c in enumerate(ALPHABET[1])]
    return out + [Cell(SPACE, 314, ROWS[1][0], 28), Cell(DELETE, 376, ROWS[1][0], 22)]


CELLS = _cells()                                 # in the order in which the knob visits them
ORDER = {c.name: i for i, c in enumerate(CELLS)}


class ListLayout(NamedTuple):
    frame_top: int                               # y of the upper edge of the frame around entry 0
    text_top: int                                # top of the capitals of entry 0
    pitch: int
    rows: int
    x0: int
    x1: int


MENU_LIST = ListLayout(32, 38, 29, 6, 14, 222)      # "Destination input"
WIDE_LIST = ListLayout(31, 37, 29, 6, 14, 366)      # "Country"
SPELL_LIST = ListLayout(99, 103, 27, 4, 36, 390)    # the entries under the speller
HEADER_TOP, HEADER_X = 5, 20                     # the name typed so far is white, the label before it is not; the arrow at x = 8 is


def pixel(frame: Frame, x: int, y: int) -> bytes:
    i = 3 * (y * frame.width + x)
    return frame.rgb[i:i + 3]


def columns(frame: Frame, x0: int, x1: int, top: int, inks: Sequence[bytes]) -> List[int]:
    """The strip of text whose capitals begin at `top` as one bit mask per column."""
    out = [0] * (x1 - x0)
    for bit in range(GLYPH_H):
        y = top - GLYPH_ABOVE + bit
        row = frame.rgb[3 * (y * frame.width + x0):3 * (y * frame.width + x1)]
        for i in range(x1 - x0):
            if row[3 * i:3 * i + 3] in inks:
                out[i] |= 1 << bit
    return out


class Glyphs:
    """Shapes of the characters, learned from a picture of the speller and compared bit for bit."""

    def __init__(self):
        self.shapes: Dict[Tuple[int, ...], str] = {}

    def learn(self, frame: Frame) -> int:
        """Take over every character of the grid, offered (white), not offered or under the cursor (black)."""
        for c in CELLS:
            if len(c.name) != 1 or c.name == SPACE:
                continue
            top = ROWS[0][1] if c.y == ROWS[0][0] else ROWS[1][1]
            strip = columns(frame, c.x, c.x + c.width, top, (WHITE, BLACK))
            if sum(1 for s in columns(frame, c.x, c.x + c.width, top, (CURSOR,)) if s) > c.width // 2:    # under the cursor
                strip = [s ^ ((1 << GLYPH_H) - 1) for s in columns(frame, c.x, c.x + c.width, top, (CURSOR,))]
            while strip and not strip[0]:
                strip.pop(0)
            while strip and not strip[-1]:
                strip.pop()
            if strip:
                self.shapes[tuple(strip)] = c.name
        return len(self.shapes)

    def text(self, strip: Sequence[int]) -> str:
        """The characters in a strip; "?" for a shape that is not known."""
        strip, out, x, blank = list(strip), "", 0, 0
        while x < len(strip):
            if not strip[x]:
                x, blank = x + 1, blank + 1
                continue
            if out and blank >= WORD_GAP:
                out += " "
            blank = 0
            name, width, rest = self._match(strip, x)
            if rest:                             # the next character begins in the last columns of this one ("AY")
                strip[x + width - 2:x + width] = rest
                width -= 2 if rest[0] else 1
            out, x = out + name, x + width
        return out

    def _match(self, strip: Sequence[int], x: int) -> Tuple[str, int, List[int]]:
        """(character, its width, what is left in its last columns)."""
        shapes = sorted(self.shapes.items(), key=lambda item: -len(item[0]))
        for shape, name in shapes:
            if tuple(strip[x:x + len(shape)]) == shape:
                return name, len(shape), []
        for shape, name in shapes:
            w = len(shape)
            part = strip[x:x + w]
            if w >= 5 and len(part) == w and tuple(part[:w - 2]) == shape[:w - 2] and all(p & s == s for p, s in zip(part[-2:], shape[-2:])):
                rest = [p ^ s for p, s in zip(part[-2:], shape[-2:])]
                if any(rest):
                    return name, w, rest
        end = x
        while end < len(strip) and strip[end]:
            end += 1
        return "?", end - x, []


def selected_row(frame: Frame, layout: ListLayout) -> Optional[int]:
    """Number of the visible entry with the orange frame around it, or None."""
    for i in range(layout.rows):
        y = layout.frame_top + i * layout.pitch
        if all(pixel(frame, x, y) == CURSOR for x in range(layout.x0, layout.x0 + 150)):
            return i
    return None


def list_text(frame: Frame, layout: ListLayout, glyphs: Glyphs, row: int) -> str:
    return glyphs.text(columns(frame, layout.x0, layout.x1, layout.text_top + row * layout.pitch, (WHITE, LIST_TEXT)))


class Speller(NamedTuple):
    cursor: Optional[str]                        # name of a cell; None = the cursor is in the list or this is another page
    offered: Tuple[str, ...]                     # cells the knob stops at, without the one under the cursor
    typed: str
    row: Optional[int]                           # selected entry of the list under the grid


def read_speller(frame: Frame, glyphs: Glyphs) -> Speller:
    cursor, offered = None, []
    for c in CELLS:
        seen = [pixel(frame, x, y) for y in range(c.y, c.y + CELL_H) for x in range(c.x, c.x + c.width)]
        if seen.count(CURSOR) * 2 > len(seen):
            cursor = c.name
        elif seen.count(WHITE) >= 2:
            offered.append(c.name)
    typed = glyphs.text(columns(frame, HEADER_X, 380, HEADER_TOP, (WHITE,)))
    return Speller(cursor, tuple(offered), typed, selected_row(frame, SPELL_LIST))


def detents(cursor: str, target: str, offered: Sequence[str]) -> int:
    """Knob detents from one cell to another, positive = right: the knob stops at offered cells only."""
    a, b = ORDER[cursor], ORDER[target]
    if a == b:
        return 0
    if target not in offered:
        raise NavError(f"the speller does not offer {target!r}")
    between = sum(1 for name in offered if min(a, b) < ORDER[name] < max(a, b))
    return (between + 1) * (1 if b > a else -1)


def same_name(read: str, wanted: str) -> bool:
    """Whether a name read from the screen is the wanted one. "?" (a shape the speller does not have, such as an E with
    dots) matches any character that is not in the speller either."""
    known = "".join(ALPHABET) + SPACE
    return len(read) == len(wanted) and all(r == w or (r == "?" and w not in known) for r, w in zip(read, wanted))


def entry_matches(read: str, wanted: str) -> bool:
    """"DARTFORD, KENT" is meant by itself and by "DARTFORD"."""
    return same_name(read, wanted) or ("," not in wanted and same_name(read.split(",")[0], wanted))


PLAIN = str.maketrans("ÄÖÜ", "AOU")


def similar(read: str, wanted: str) -> bool:
    """Whether two names could be spellings of one: "?" may be any character, an umlaut is its vowel."""
    return len(read) == len(wanted) and all("?" in (r, w) or r == w for r, w in zip(read.translate(PLAIN), wanted.translate(PLAIN)))


def namesakes(entries: Sequence[str], name: str) -> Tuple[str, ...]:
    """Those that have the name, or a variant of it, before the comma: none if `name` has an addition itself."""
    return tuple(e for e in entries if similar(e.split(",")[0], name))


class Entry(NamedTuple):
    """What a name led to: the letters that had to be entered by knob, the entry of the list that was taken, and the
    other entries with this name or a variant of it, as far as they were seen: if there are any, the name was ambiguous."""
    typed: str
    chosen: str
    also: Tuple[str, ...] = ()


# ---------------------------------------------------------------- the guidance page
GUIDANCE_PANE = (226, 25, 174, 187)              # right half: distance to the manoeuvre and its arrow (x, y, width, height)
REMAINING_TOP, REMAINING_X = 216, 320            # bottom right: distance to the destination
NEXT_ROAD_TOP, ROAD_TOP, ROAD_X = 4, 192, 228   # upper and lower line of text of that half


def remaining(frame: Frame, glyphs: Glyphs) -> Optional[float]:
    """Metres to the destination as shown at the bottom right of the guidance page; None = nothing readable is there.

    The speller has no small letters: "m" reads as "?" and "km" as "I??", because the stem of the k is an I."""
    text = glyphs.text(columns(frame, REMAINING_X, frame.width, REMAINING_TOP, (WHITE, LIST_TEXT)))
    match = re.fullmatch(r"(\d+(?:\.\d+)?) ?(I\?\?|\?)", text)
    return float(match.group(1)) * (1.0 if match.group(2) == "?" else 1000.0) if match else None


def manoeuvre_shown(frame: Frame) -> bool:
    """Whether the right half of the guidance page shows a manoeuvre: a white arrow or sketch. Without a route it is empty.
    The line with the road name at its lower edge does not count."""
    x, y, width, _ = GUIDANCE_PANE
    pane = crop(frame, (x, y, width, ROAD_TOP - GLYPH_ABOVE - y)).rgb
    return sum(1 for i in range(0, len(pane), 3) if pane[i:i + 3] == WHITE) >= 100


def road_line(frame: Frame, glyphs: Glyphs, top: int) -> str:
    return glyphs.text(columns(frame, ROAD_X, frame.width, top, (WHITE, LIST_TEXT)))


def crop(frame: Frame, pane: Tuple[int, int, int, int]) -> Frame:
    x, y, w, h = pane
    rows = (frame.rgb[3 * (j * frame.width + x):3 * (j * frame.width + x + w)] for j in range(y, y + h))
    return Frame(w, h, frame.on, b"".join(rows))


class Route(NamedTuple):
    pushed_ms: int                               # emulated time at which "Dest. guide" had been pushed
    shown_ms: Optional[int]                      # when a manoeuvre and a distance were on the screen; None = no route
    settled_ms: Optional[int]                    # when the distance took the value that then stayed for 10 s; None = never did
    distances: Tuple[Tuple[int, float], ...]     # (ms, metres to the destination) at every change
    frame: Frame

    @property
    def found(self) -> bool:
        return self.shown_ms is not None

    @property
    def remaining_m(self) -> Optional[float]:
        return self.distances[-1][1] if self.distances else None


class Sample(NamedTuple):
    ms: int
    track_m: float                               # progress along the track
    track_lat: float                             # the place on the track that belongs to it
    track_lon: float
    lat: float                                   # where the emulated car is; what the GPS receiver reports
    lon: float
    heading: float
    kmh: float
    off_track_m: float
    remaining_m: Optional[float]                 # shown by the unit
    road: str                                    # bottom line of the guidance page: the road the unit believes it is on
    next_road: str                               # top line: the road after the next manoeuvre; both are cut at the edge
    guidance: str                                # digest of the pane with the next manoeuvre
    frame: str                                   # digest of the whole picture
    reads: int                                   # READ commands since power-on
    alt: Optional[float] = None                  # metres, reported by the GPS receiver


def stopped_since(samples: Sequence[Sample]) -> int:
    """Emulated time of the first sample with the last picture. Meaningful when the unit does not respond any more."""
    i = len(samples) - 1
    while i and samples[i - 1].frame == samples[i].frame:
        i -= 1
    return samples[i].ms


class Driver:
    """Steering for one step: how fast and which way, from the place and heading of the car. No emulator needed."""
    MAX_TURN = 45.0                              # degrees per second; the unit's gyro input saturates only above 90
    ACCELERATION = 3.0                           # metres per second squared
    NEAR = 30.0                                  # metres; farther off the track the car drives to it and makes no progress
    APPROACH = 30 / 3.6                          # at least so fast to the start of a recording
    CATCH_UP = 3.0                               # seconds in which a car behind the recording wants to be back in time
    FASTEST = 250 / 3.6

    def __init__(self, track: Track, kmh: Optional[float], rate: float = 1.0):
        """`kmh`: the speed on straight road, or None to follow the recorded times, `rate` times as fast."""
        if kmh is not None and kmh <= 0 or rate <= 0:
            raise ValueError("speed must be positive")
        if kmh is None and not track.stays:
            raise ValueError("the track has no times: give a speed")
        self.track, self.top = track, kmh / 3.6 if kmh is not None else 0.0
        self.timed, self.rate, self.clock = kmh is None, rate, 0.0   # clock: seconds driven since the car was first on the track
        self.late, self.latest = 0.0, 0.0        # seconds behind the recording: now, at most
        self.s, self.off, self.speed = 0.0, 0.0, 0.0
        self.driven, self.last, self.worst = 0.0, 0.0, 0.0   # metres driven: in all, in the last step; largest `off` once on the track
        self.joined = False

    @property
    def arrived(self) -> bool:
        return self.track.length - self.s < 2.0

    def step(self, place: Point, heading: float, seconds: float) -> Tuple[float, float]:
        """(speed in km/h, turn rate in degrees/s) for the next `seconds`."""
        s, self.off = self.track.project(place, self.s, 2.0 * self.last)     # no more progress than the car can have made
        if self.off <= self.NEAR:
            self.s, self.joined = s, True
        if self.joined:
            self.worst = max(self.worst, self.off)
        if self.timed:
            self._follow_times(seconds)
        look = self.s + max(8.0, self.speed * 1.2)
        # beyond the end the last leg is prolonged, so that the car does not turn around on the last metres
        over = look - self.track.length
        target = self.track.position(look)
        error = wrap((self.track.heading(self.track.length) if over > 0 else bearing(place, target)) - heading)
        ahead = abs(wrap(self.track.heading(self.s + 8.0 + self.speed * self.speed / (2 * self.ACCELERATION)) - heading))
        wanted = self.top * max(0.35, 1.0 - max(abs(error), ahead) / 90.0)
        change = self.ACCELERATION * seconds
        self.speed = min(max(wanted, self.speed - change), self.speed + change)
        left = self.track.length - self.s
        if self.speed * seconds > left:          # stop at the end
            self.speed = left / seconds
        self.last = self.speed * seconds
        self.driven += self.last
        rate = min(max(error / max(seconds, 0.6), -self.MAX_TURN), self.MAX_TURN)
        if self.timed and not self.speed:        # a standing car does not turn, and its gyro must not say so
            rate = 0.0
        return self.speed * 3.6, rate

    def _follow_times(self, seconds: float) -> None:
        """Take the speed of the recording, corrected by the distance to where it was at this time. Acceleration and the
        slowing down in bends stay those of the car, so it can be late; it makes up for that on the next straight."""
        if not self.joined:                      # the clock waits for the car, also when the recording begins with a stay
            self.top = min(max(self.track.recorded_at(0.0)[1] * self.rate, self.APPROACH), self.FASTEST)
            return
        self.late = max(self.clock - self.track.recorded_left(self.s) / self.rate, 0.0)
        self.latest = max(self.latest, self.late)
        self.clock += seconds
        metres, speed = self.track.recorded_at(self.clock * self.rate)
        self.top = min(max(speed * self.rate + (metres - self.s) / self.CATCH_UP, 0.0), self.FASTEST)


# ---------------------------------------------------------------- the unit
MISSES = 3                                       # so many other names in a row end the search in the list under the speller
LOOK_AT = 200                                    # entries looked at in one list at most


class Selected(NamedTuple):
    """The entry of a list that the cursor is on."""
    row: Optional[int]
    text: str
    frame: Frame
    area: bytes                                  # the visible part of the list


COUNTRY, CITY, ROAD, GUIDANCE = 0, 1, 2, 5       # entries of "Destination input", counted from the top


class Navigator(Unit):
    """Unit with destination entry, guidance and driving. Language of the flash image: any with this list order; tried
    with German and English."""

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.glyphs = Glyphs()
        self.driver: Optional[Driver] = None     # of the last drive()

    def responds(self) -> bool:
        """Whether the software still reacts: the MENU key, or else one detent, changes the picture. Leaves the page."""
        for act in (self.menu, self.right, self.menu):
            before = self.frame()
            act()
            for _ in range(12):
                if self.frame() != before:
                    return True
                self.run(250)
        return False

    # ---- the list "Destination input"
    def _select(self, row: int) -> None:
        """Move the cursor to an entry of the unscrolled list "Destination input"; grey entries are skipped by the unit."""
        for _ in range(12):
            now = selected_row(self.settle(500), MENU_LIST)
            if now is None:
                raise NavError('the list "Destination input" is not open')
            if now == row:
                return
            before = now
            self.turn(1 if row > now else -1)
            now = selected_row(self.settle(500), MENU_LIST)
            if now is not None and now != row and (now > row) != (before > row):
                raise NavError(f'entry {row} of "Destination input" cannot be selected')
        raise NavError(f'entry {row} of "Destination input" was not reached')

    def _open(self, row: int) -> Frame:
        self._select(row)
        self.push()
        self.run(1500)
        return self.settle()

    def _entry(self, layout: ListLayout) -> "Selected":
        frame = self.settle(500)
        row = selected_row(frame, layout)
        text = list_text(frame, layout, self.glyphs, row) if row is not None else ""
        area = (layout.x0, layout.frame_top, layout.x1 - layout.x0, layout.rows * layout.pitch)
        return Selected(row, text, frame, crop(frame, area).rgb)

    def _next(self, layout: ListLayout, now: "Selected") -> Optional["Selected"]:
        """One detent to the right; None at the end of the list, where nothing changes."""
        self.turn(1)
        after = self._entry(layout)
        return None if after.area == now.area else after

    def _take(self) -> None:
        self.push()
        self.run(1500)
        self.settle()

    def _pick(self, layout: ListLayout, wanted: Callable[[str], bool], name: str) -> Entry:
        """A list in which everything can be looked at (countries): push the first wanted entry from the cursor on."""
        seen: List[str] = []
        now: Optional[Selected] = self._entry(layout)
        while now and len(seen) < LOOK_AT:
            if now.text and wanted(now.text):
                self._take()
                return Entry("", now.text)
            seen.append(now.text)
            now = self._next(layout, now)
        raise NavError(f"{name!r} is not in the list: {'; '.join(seen)}")

    def _pick_name(self, name: str, prefix: str, typed: str) -> Entry:
        """The list under the speller, from its top, where the cursor stands. Taken is, in this order: the entry that is
        the wanted text and nothing else ("POTSDAM" behind "POTSDAM, KLEIN BENNEBEK"); the first one that has it before
        the comma. The list goes on to the end of the alphabet, and variants of a name ("MUNCHEN", an AMSTERDAM with an
        accent) stand between its entries: the search ends after MISSES entries in a row that are not even a variant."""
        seen: List[str] = []
        first, misses = None, 0
        now: Optional[Selected] = self._entry(SPELL_LIST)
        while now and misses < MISSES and len(seen) < LOOK_AT:
            seen.append(now.text)
            if same_name(now.text, name):
                below = [list_text(now.frame, SPELL_LIST, self.glyphs, r) for r in range((now.row or 0) + 1, SPELL_LIST.rows)]
                self._take()
                return Entry(typed, now.text, namesakes(seen[:-1] + below, name))
            if first is None and entry_matches(now.text, name):
                first = len(seen) - 1
            near = similar(now.text[:len(prefix)], prefix) if first is None else similar(now.text.split(",")[0], name)
            misses = 0 if near else misses + 1
            now = self._next(SPELL_LIST, now)
        if first is None:
            some = seen if len(seen) <= 8 else seen[:3] + ["..."] + seen[-4:]
            raise NavError(f"{name!r} is not among the {len(seen)} entries looked at below {prefix!r}: {'; '.join(some)}")
        self._to_entry(first, seen[first])
        self._take()
        return Entry(typed, seen[first], namesakes(seen[:first] + seen[first + 1:], name))

    def _to_entry(self, number: int, text: str) -> None:
        """Select an entry of the list under the speller by its number from the top. A list that has scrolled does not
        scroll back: to the left the cursor goes up the four visible rows and then to the speller, and only that brings
        the top of the list back."""
        for _ in range(SPELL_LIST.rows + 1):
            if read_speller(self.settle(500), self.glyphs).cursor:
                break
            self.left()
        self._to_list(read_speller(self.settle(500), self.glyphs))
        self.turn(number)
        if self._entry(SPELL_LIST).text != text:
            raise NavError(f"the cursor does not come back to {text!r}")

    def _to_list(self, now: Speller) -> None:
        """From a cell of the speller to the first entry below."""
        self.turn(1 + sum(1 for c in now.offered if ORDER[c] > ORDER[now.cursor or DELETE]))

    # ---- names
    def _learn(self) -> None:
        """Learn the characters. Without a country there is no speller, so take the first one for that."""
        if self.glyphs.shapes:
            return
        self._open(COUNTRY)
        self.push()                              # the cursor stands on the first country
        self.run(1500)
        self.settle()
        if self.glyphs.learn(self._open(CITY)) < 26:
            raise NavError("this is not the speller")
        self._turn_to(BACK)
        self.push()
        self.run(1500)
        self.settle()

    def _turn_to(self, cell: str) -> None:
        for _ in range(20):
            now = read_speller(self.settle(500), self.glyphs)
            if now.cursor == cell:
                return
            if now.cursor is None:               # in the list below: back to the grid
                self.left()
                continue
            self.turn(detents(now.cursor, cell, now.offered))
        raise NavError(f"the cursor does not reach {cell!r}")

    def _spell(self, name: str) -> Entry:
        """Enter a name on the open speller. The unit completes letters that leave no choice, and goes to the list by
        itself when they are a complete name, also when longer names exist."""
        keys, spaced = "", None
        for _ in range(2 * len(name) + 2):
            now = read_speller(self.settle(1000), self.glyphs)
            if not same_name(now.typed[:len(name)], name[:len(now.typed)]):
                hint = " (? is a character that the speller does not have; write it as on the disc)" if "?" in now.typed else ""
                raise NavError(f"{name!r}: the unit completed the letters to {now.typed!r}{hint}")
            rest = name[len(now.typed):]
            # the picture does not show a space at the end; it is there when it was just entered here or by the unit
            if rest.startswith(SPACE) and (spaced == now.typed or SPACE not in now.offered + (now.cursor,)):
                rest = rest[1:]
            if now.cursor is None and rest[:1] not in now.offered:
                break                            # in the list, and nothing more to enter
            if not rest:                         # complete (or completed beyond it): go down to the list
                self._to_list(now)
                continue
            offers = [c.name for c in CELLS if len(c.name) == 1 and (c.name in now.offered or c.name == now.cursor)]
            if rest[0] not in offers:
                raise NavError(f"{name!r}: after {now.typed!r} the unit offers only {''.join(offers)!r}")
            self._turn_to(rest[0])
            self.push()
            keys += rest[0]
            if rest[0] == SPACE:
                spaced = now.typed
            self._changed(now, name)
        return self._pick_name(name, now.typed[:len(name)], keys)

    def _changed(self, was: Speller, name: str) -> None:
        """Wait until the entered letter shows. A space at the end of the letters cannot be seen: wait 2 s for that."""
        if was.typed and name[len(was.typed):].startswith(SPACE):
            self.run(2000)
            return
        for _ in range(60):
            now = read_speller(self.frame(), self.glyphs)
            if now.typed != was.typed or now.cursor is None:
                return
            self.run(250)
        raise NavError(f"{name!r}: the unit did not take a letter after {was.typed!r}")

    def enter_destination(self, town: str, street: Optional[str] = None, country: Optional[str] = None) -> Dict[str, Entry]:
        """From the list "Destination input" (open_navigation) to a complete destination; the list is open afterwards.

        Names in capitals as the unit writes them. Without a country the first of the unit's list is taken (on the
        European DVDs that is "EUROPE", on others the first country, not the one the car is in). Of several entries with the
        same name the one without an addition is taken, else the first, and Entry.also names the others that were seen; the
        whole text of the list ("NEWPORT, SHROPSHIRE") selects another one, cut where the edge of the screen cuts it. The
        speller has Ä, Ö and Ü, but no other letter with an accent: a name with such a letter is reached only if the unit
        completes it by itself, and must then be given with the accent ("GRAN VÍA CALLE")."""
        self.left(12)                            # to the first entry; the list may be scrolled
        self._learn()
        self._open(COUNTRY)
        out = {}
        if country is None:
            out["country"] = self._pick(WIDE_LIST, lambda text: text != "?", "a country")
        else:
            out["country"] = self._pick(WIDE_LIST, lambda text: same_name(text, country), country)
        for what, row, name in (("town", CITY, town), ("street", ROAD, street)):
            if name:
                self._open(row)
                try:
                    out[what] = self._spell(name)
                except NavError as e:
                    raise NavError(f"{what} in {', '.join(entry.chosen for entry in reversed(list(out.values())))}: {e}") from None
        return out

    # ---- guidance
    def start_guidance(self, timeout: int = 60000, stable: int = 10000) -> Route:
        """Push "Dest. guide" and wait for a route: a manoeuvre in the right half of the page and a distance to the
        destination, the latter unchanged for `stable` ms. The distance alone is no sign: without a route the unit shows
        the distance as the crow flies and no manoeuvre. After `timeout` ms the result says that there is no route."""
        if not self.glyphs.shapes:
            raise NavError("enter a destination first")
        self._select(GUIDANCE)
        self.push()
        pushed, shown, changes = self.ms, None, []
        while True:
            frame = self.frame()
            metres = remaining(frame, self.glyphs)
            if metres is not None and (not changes or changes[-1][1] != metres):
                changes.append((self.ms, metres))
            if shown is None and metres is not None and manoeuvre_shown(frame):
                shown = self.ms
            if shown is not None and self.ms - max(shown, changes[-1][0]) >= stable:
                return Route(pushed, shown, max(shown, changes[-1][0]), tuple(changes), frame)
            if self.ms - pushed >= timeout:
                return Route(pushed, shown, None, tuple(changes), frame)
            self.run(100 if self.ms - pushed < 5000 else 250)

    def finest_scale(self) -> Frame:
        """On the map of the guidance page: the largest scale (100 m), the one with street names."""
        return self.change_scale(-10, menu=False, gap=500, wait=2000)

    # ---- driving
    def face(self, heading: float, rate: float = 45.0) -> None:
        """Turn the car around at walking pace, about 2 m of radius, and put it back to its place.

        The software starts with a heading of its own (north in the runs seen so far), and command H alone changes
        only what the GPS receiver reports. It has to see the turn on the gyro, and the wheels have to turn meanwhile: on the
        spot a turn to the left came out short and one of 10 degrees/s was ignored."""
        before = self.status()
        angle = wrap(heading - before["heading"])
        ms = int(abs(angle) / rate * 1000)
        if ms:
            self.command("V 5")
            self.command("W %.3f" % math.copysign(rate, angle))
            self.run(ms)
            self.command("W 0")
            self.command("V 0")
            self.command("G %.6f,%.6f" % (before["lat"], before["lon"]))
        self.command("H %.3f" % (heading % 360.0))   # the rest, less than a tenth of a degree
        self.run(1000)

    def drive(self, track: Track, kmh: Optional[float], every: int = 1000, step: int = 200, turns: str = "gyro",
              on_sample: Optional[Callable[[Sample, Frame], None]] = None, timeout: Optional[int] = None,
              rate: float = 1.0) -> List[Sample]:
        """Drive along `track` and stop at its end. kmh=None: at the recorded times of the track, `rate` times as fast, with its
        stops; the car still accelerates and takes bends in its own way (driver.latest: seconds it was behind at most). A sample every `every` ms of emulated time, a steering command every
        `step` ms. turns="gyro": the car turns with a rate, which the gyro shows; "jump": the heading is set, the gyro
        shows nothing; "player": the track player of the emulator steers (go()), in the same way as "gyro" but with the car's exact
        place, and `driver` only shows where it is. The car starts where it is; put it on the track before (gps=track.points[0]). NotArrived after
        `timeout` ms, by default four times what the way takes at `kmh`, and a minute. Whether the unit lived to the end is
        for responds() to say, and since when it did not for stopped_since()."""
        if turns not in ("gyro", "jump", "player"):
            raise ValueError("turns: gyro, jump or player")
        if turns == "player" and kmh is None:
            raise ValueError("the track player knows no recorded times: give a speed")
        if step <= 0 or every % step:
            raise ValueError("every must be a multiple of step")
        driver, samples, start = Driver(track, kmh, rate), [], self.ms
        self.driver, status = driver, self.status()
        if timeout is None:
            way = track.length + distance((status["lat"], status["lon"]), track.points[0])
            timeout = 60000 + int(4 * way / (kmh / 3.6) * 1000) if kmh else 60000 + int(2000 * track.duration / rate + 400 * (way - track.length))
        alt = status.get("alt")

        def sample() -> None:
            frame = self.frame()
            on_track = track.position(driver.s)
            samples.append(Sample(self.ms, round(driver.s, 1), round(on_track[0], 6), round(on_track[1], 6), status["lat"],
                                  status["lon"], status["heading"], status["kmh"], round(driver.off, 1),
                                  remaining(frame, self.glyphs), road_line(frame, self.glyphs, ROAD_TOP),
                                  road_line(frame, self.glyphs, NEXT_ROAD_TOP), crop(frame, GUIDANCE_PANE).sha256, frame.sha256,
                                  len(self.reads()), status.get("alt")))
            if on_sample:
                on_sample(samples[-1], frame)

        sample()
        due = self.ms + every
        if turns == "player":
            self.track([(*p, h) for p, h in zip(track.points, track.altitudes)] if track.altitudes else track.points)
            self.go(kmh)
            status = self.status()                   # the one from before may say "arrived" of an earlier track
        while status["track"]["state"] != "arrived" if turns == "player" else not driver.arrived:
            if self.ms - start > timeout:
                raise NotArrived(f"the end of the track was not reached in {timeout} ms: {driver.s:.0f} of {track.length:.0f} m")
            if turns != "player":
                speed, rate = driver.step((status["lat"], status["lon"]), status["heading"], step / 1000)
                if turns == "gyro":
                    self.command("W %.3f" % rate)
                else:
                    self.command("H %.3f" % (wrap(status["heading"] + rate * step / 1000) % 360.0))
                self.command("V %.3f" % speed)
                height = track.altitude(driver.s)
                if height is not None and round(height, 1) != alt:
                    alt = round(height, 1)
                    self.command("G alt=%.1f" % alt)
            self.run(step)
            status = self.status()
            if turns == "player":
                driver.s, driver.off = status["track"]["at_m"], status["track"]["off_m"]
            if self.ms >= due:
                sample()
                due += every
        self.command("W 0")
        self.command("V 0")
        self.run(every)
        status = self.status()
        sample()
        return samples
