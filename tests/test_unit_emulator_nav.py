"""tools/unit_emulator: nav.py and drive_route.py without firmware and without a disc.

The pages of the unit are drawn here from invented character shapes; the fake unit behind the speller offers letters from a
small list of invented names, as the real one does.
"""

import csv
import json
import math
import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools" / "unit_emulator"
sys.path.insert(0, str(TOOL))

import drive_route  # noqa: E402
import nav  # noqa: E402
from nav import NavError, NotArrived, Track  # noqa: E402
from csf import Word  # noqa: E402
from unit import Clip, EmulatorError, Frame, Read  # noqa: E402

W, H = 400, 234
BACKGROUND = b"\x08\x00\x21"


# ---------------------------------------------------------------- track geometry
def test_bearing_and_distance():
    assert nav.distance((51.0, 0.0), (52.0, 0.0)) == pytest.approx(111195, abs=1)
    assert nav.distance((0.0, 179.9995), (0.0, -179.9995)) == pytest.approx(111.2, abs=0.1)
    assert nav.bearing((51.0, 0.0), (52.0, 0.0)) == pytest.approx(0)
    assert nav.bearing((0.0, 0.0), (0.0, 1.0)) == pytest.approx(90)
    assert nav.bearing((52.0, 0.0), (51.0, 0.0)) == pytest.approx(180)
    assert nav.bearing((0.0, 0.0), (0.0, -1.0)) == pytest.approx(270)


@pytest.mark.parametrize("angle, short", [(0, 0), (190, -170), (-190, 170), (180, -180), (359, -1), (721, 1)])
def test_wrap(angle, short):
    assert nav.wrap(angle) == pytest.approx(short)


def test_track_position_heading_and_projection():
    track = Track([(51.0, 0.0), (51.001, 0.0), (51.001, 0.002)])
    north = nav.distance((51.0, 0.0), (51.001, 0.0))
    assert track.length == pytest.approx(north + nav.distance((51.001, 0.0), (51.001, 0.002)))
    assert track.position(-5) == (51.0, 0.0) and track.position(1e9) == pytest.approx((51.001, 0.002))
    assert track.position(north / 2) == pytest.approx((51.0005, 0.0))
    assert track.heading(1) == pytest.approx(0) and track.heading(north + 1) == pytest.approx(90, abs=0.01)
    s, off = track.project((51.0005, 0.0001))
    assert s == pytest.approx(north / 2, abs=0.1) and off == pytest.approx(7.0, abs=0.1)


def test_position_across_180_degrees():
    track = Track([(10.0, 179.999), (10.0, -179.999)])
    lat, lon = track.position(track.length * 0.75)
    assert lat == pytest.approx(10.0) and lon == pytest.approx(-179.9995)


def test_projection_stays_in_its_window():
    """A track that comes back on itself: the car must not jump to the way back."""
    track = Track([(51.0, 0.0), (51.01, 0.0), (51.0, 0.00001)])
    assert track.project((51.001, 0.0), 0.0, 200.0)[0] == pytest.approx(111, abs=1)
    assert track.project((51.001, 0.0), 1800.0, 400.0)[0] == pytest.approx(track.length - 111, abs=1)


def test_parse_track():
    assert nav.parse_track("# a road\n51.5, -0.25  # start\n\n51.5,-0.25\n-51.6,0.25\n") == [(51.5, -0.25), (-51.6, 0.25)]


@pytest.mark.parametrize("text, message", [
    ("51,0\n51.1\n", "line 2"), ("51,0\nx,1\n", "line 2"), ("51,0\n95,1\n", "line 2"), ("51,0\nnan,1\n", "line 2"),
    ("51,0\n51,0,3\n", "line 2"), ("51,0\n", "two different"), ("51,0\n51,0\n", "two different"), ("", "two different")])
def test_parse_track_errors(text, message):
    with pytest.raises(ValueError, match=message):
        nav.parse_track(text)


def simulate(track, kmh, heading, step=0.2, limit=5000):
    """The car as the emulator moves it: heading and place integrated from turn rate and speed."""
    driver, (lat, lon), path = nav.Driver(track, kmh), track.points[0], []
    while not driver.arrived:
        speed, rate = driver.step((lat, lon), heading, step)
        for _ in range(10):
            heading = (heading + rate * step / 10) % 360
            metres = speed / 3.6 * step / 10
            lat += metres * math.cos(math.radians(heading)) / 111195
            lon += metres * math.sin(math.radians(heading)) / (111195 * math.cos(math.radians(lat)))
        path.append((lat, lon, heading, speed, driver.off, rate))
        assert len(path) < limit, "the car does not arrive"
    return path


def test_driver_follows_a_track_with_right_angles():
    corner = [(51.0, 0.0), (51.002, 0.0), (51.002, 0.003), (51.001, 0.003), (51.001, 0.0)]
    path = simulate(Track(corner), 50, 0.0)
    assert max(p[4] for p in path) < 5
    assert 45 < max(p[3] for p in path) <= 50.0001
    assert max(abs(p[5]) for p in path) <= nav.Driver.MAX_TURN
    assert nav.distance(path[-1][:2], corner[-1]) < 3
    assert abs(nav.wrap(path[-1][2] - 270)) < 5


def test_driver_across_north_takes_the_short_way():
    driver = nav.Driver(Track([(51.0, 0.0), (51.01, 0.0002)]), 40)
    assert driver.step((51.0, 0.0), 359.0, 0.2)[1] > 0
    assert driver.step((51.0, 0.0), 3.0, 0.2)[1] < 0


def test_no_progress_without_driving():
    """The car at the far end of the track, 700 m off: it has to drive to the start first, and then all of the track."""
    track = Track([(51.0, 0.0), (51.002, 0.0), (51.002, 0.003), (51.001, 0.003), (51.001, 0.01)])
    driver, place = nav.Driver(track, 40), track.points[-1]
    driver.step(place, 270.0, 0.2)
    assert driver.s == 0 and driver.off > 600 and not driver.joined
    for _ in range(50):                          # it stands still, whatever is asked for
        driver.step(place, 270.0, 0.2)
    assert driver.s == 0 and driver.worst == 0 and not driver.arrived
    driver = nav.Driver(track, 40)
    for _ in range(5):                           # on the track: never farther than twice the way driven
        before, last = driver.s, driver.last
        driver.step(track.position(20.0), 0.0, 0.2)
        assert driver.s - before <= 2 * last + 1e-6


def test_driver_refuses_a_speed_of_zero():
    with pytest.raises(ValueError):
        nav.Driver(Track([(51.0, 0.0), (51.01, 0.0)]), 0)


# ---------------------------------------------------------------- pictures with invented characters
def shape(char):
    """Seven columns: a full stem, the number of the character in bits, a line at the top, a full stem."""
    full, top = ((1 << 13) - 1) << nav.GLYPH_ABOVE, 1 << nav.GLYPH_ABOVE
    return [full, full, top | (ord(char) & 0xFF) << 5, top, top, top, full]


class Canvas:
    def __init__(self):
        self.rgb = bytearray(BACKGROUND * (W * H))

    def fill(self, x, y, w, h, colour):
        for j in range(y, y + h):
            self.rgb[3 * (j * W + x):3 * (j * W + x + w)] = colour * w

    def text(self, x, top, text, colour):
        for c in text:
            if c != " ":
                for i, column in enumerate(shape(c)):
                    for bit in range(nav.GLYPH_H):
                        if column >> bit & 1:
                            self.fill(x + i, top - nav.GLYPH_ABOVE + bit, 1, 1, colour)
            x += 9

    def frame(self):
        return Frame(W, H, True, bytes(self.rgb))


def speller_page(offered, cursor=None, typed="", entries=(), row=None):
    page = Canvas()
    page.text(48, 5, typed, nav.WHITE)                     # the place in German, the leftmost one
    page.fill(8, 6, 9, 12, nav.WHITE)                      # the arrows at the edges that some discs give
    page.fill(386, 6, 9, 12, nav.WHITE)
    for c in nav.CELLS:
        ink = nav.WHITE if c.name in offered else nav.BLACK
        if c.name == cursor:
            page.fill(c.x, c.y, c.width, nav.CELL_H, nav.CURSOR)
            ink = BACKGROUND
        if len(c.name) == 1 and c.name != " ":
            page.text(c.x + 3, nav.ROWS[0][1] if c.y == nav.ROWS[0][0] else nav.ROWS[1][1], c.name, ink)
        else:
            page.fill(c.x + 4, c.y + 8, c.width - 10, 3, ink)
    layout = nav.SPELL_LIST
    for i, entry in enumerate(entries[:layout.rows]):
        page.text(layout.x0 + 2, layout.text_top + i * layout.pitch, entry, nav.LIST_TEXT)
    if row is not None:
        page.fill(layout.x0 - 2, layout.frame_top + row * layout.pitch, 360, 2, nav.CURSOR)
    return page.frame()


@pytest.fixture(scope="module")
def glyphs():
    out = nav.Glyphs()
    assert out.learn(speller_page(["A", "B", "7"], cursor="A")) == 26 + len(nav.ALPHABET[1])
    return out


def test_speller_is_read_back(glyphs):
    page = nav.read_speller(speller_page(["back", "D", "R", "'", " ", "delete"], "T", "DAR", ["DARTFORD, KENT"]), glyphs)
    assert page == nav.Speller("T", ("back", "D", "R", "'", " ", "delete"), "DAR", None)
    in_list = nav.read_speller(speller_page(["back"], None, "DARTFORD", ["DARTFORD, KENT", "B"], row=1), glyphs)
    assert in_list.cursor is None and in_list.row == 1


def test_list_text_and_unknown_shapes(glyphs):
    page = speller_page([], entries=["ST. ANN'S 12", "BELGIË"])
    assert nav.list_text(page, nav.SPELL_LIST, glyphs, 0) == "ST. ANN'S 12"
    assert nav.list_text(page, nav.SPELL_LIST, glyphs, 1) == "BELGI?"
    assert nav.list_text(page, nav.SPELL_LIST, glyphs, 2) == ""


def test_five_empty_columns_are_no_space(glyphs):
    assert glyphs.text(shape("A") + [0] * 5 + shape("B") + [0] * 6 + shape("C")) == "AB C"


def test_characters_that_touch(glyphs):
    a, y = shape("A"), shape("Y")
    a, y = a[:-1] + [0b1000], [0b100000] + y      # invented pair: Y begins in the last column of A
    glyphs = nav.Glyphs()
    glyphs.shapes = {tuple(a): "A", tuple(y): "Y"}
    assert glyphs.text(a[:-1] + [a[-1] | y[0]] + y[1:]) == "AY"


@pytest.mark.parametrize("text, metres", [("19 I", None), ("", None), ("KM", None), ("19", None)])
def test_remaining_needs_a_number_and_a_unit(glyphs, text, metres):
    page = Canvas()
    page.text(330, nav.REMAINING_TOP, text, nav.LIST_TEXT)
    assert nav.remaining(page.frame(), glyphs) == metres


@pytest.mark.parametrize("read, metres", [("19I??", 19000), ("9.7 I??", 9700), ("950 ?", 950), ("950?", 950), ("??", None)])
def test_remaining_units(monkeypatch, read, metres):
    glyphs = nav.Glyphs()
    monkeypatch.setattr(glyphs, "text", lambda strip: read)
    assert nav.remaining(Canvas().frame(), glyphs) == metres


def test_manoeuvre():
    page = Canvas()
    assert not nav.manoeuvre_shown(page.frame())
    page.fill(300, 100, 9, 11, nav.WHITE)                  # 99 pixels: a remnant, no arrow
    assert not nav.manoeuvre_shown(page.frame())
    page.fill(300, 100, 20, 20, nav.WHITE)
    assert nav.manoeuvre_shown(page.frame())


# ---------------------------------------------------------------- planning
def test_detents_count_offered_cells_only():
    offered = ("back", "A", "D", "H", "Z", "'", "delete")
    assert nav.detents("D", "D", offered) == 0
    assert nav.detents("A", "H", offered) == 2
    assert nav.detents("E", "H", offered) == 1          # the cursor may stand on a cell that is not offered
    assert nav.detents("H", "back", offered) == -3
    assert nav.detents("H", "delete", offered) == 3
    with pytest.raises(NavError, match="'B'"):
        nav.detents("A", "B", offered)


@pytest.mark.parametrize("read, wanted, same", [
    ("DARTFORD, KENT", "DARTFORD", True), ("DARTFORD, KENT", "DARTFORD, KENT", True), ("DARTFORD, KENT", "DART", False),
    ("DARTFORD, KENT", "DARTFORD, DEVON", False), ("BELGI?", "BELGIË", True), ("BELGI?", "BELGIE", False)])
def test_entry_matches(read, wanted, same):
    assert nav.entry_matches(read, wanted) is same


def fold(name):
    """The order of the unit's lists: an accent does not count."""
    return name.translate(str.maketrans("ÁÄÍÜ", "AAIU"))


class FakeUnit(nav.Navigator):
    """The speller and the list below it, with the behaviour seen in the emulator: only letters that can follow are offered,
    letters without a choice are completed, and the cursor goes to the list when the letters are a complete name. The list
    scrolls down when the cursor is in its last row, but never up: from its first row the cursor goes to the speller, and
    then the list starts at its top again."""

    def __init__(self, names, glyphs):              # no emulator process
        self.names, self.glyphs = names, glyphs     # in the order of the list
        self.ms, self.typed, self.row, self.chosen, self.top, self.detents = 0, "", None, None, 0, 0
        self.cursor = "A"
        self._complete()

    def close(self):
        return None

    def _letters(self):
        return {n[len(self.typed)] for n in self.names if n.startswith(self.typed) and len(n) > len(self.typed)}

    def _complete(self):
        while self.typed and len(self._letters()) == 1 and self.typed not in self.names:
            self.typed += self._letters().pop()
        self.matches = [n for n in self.names if fold(n) >= fold(self.typed)]
        if not self._letters() or self.typed in self.names:
            self.row = 0

    def _offered(self):
        can = self._letters()
        return [c.name for c in nav.CELLS if c.name in can or c.name == "back" or (c.name == "delete" and self.typed)]

    def frame(self):
        if self.chosen:
            return Canvas().frame()
        return speller_page(self._offered(), None if self.row is not None else self.cursor, self.typed,
                            self.matches[self.top:self.top + 4] if self.typed else [], self.row)

    def run(self, ms):
        self.ms += ms

    def turn(self, steps, gap=500):
        self.detents += abs(steps)
        for _ in range(abs(steps)):
            stops, at = self._offered(), nav.ORDER[self.cursor]
            if self.row is not None:
                if steps > 0:
                    if self.top + self.row + 1 < len(self.matches):
                        self.row, self.top = (self.row + 1, self.top) if self.row < 3 else (3, self.top + 1)
                elif self.row:
                    self.row -= 1
                else:
                    self.row, self.top, self.cursor = None, 0, stops[-1]
                continue
            later = [c for c in stops if nav.ORDER[c] > at] if steps > 0 else [c for c in reversed(stops) if nav.ORDER[c] < at]
            if later:
                self.cursor = later[0]
            elif steps > 0 and self.typed:
                self.row = 0

    def push(self):
        self.ms += 500
        if self.row is not None:
            self.chosen = self.matches[self.top + self.row]
        else:
            assert self.cursor in self._letters()
            self.typed += self.cursor
            self._complete()


NAMES = ["ABBA, NORTH", "ABBA, SOUTH", "ABBEY", "ABBEY ROAD", "ABBEY WOOD", "BAR", "BARN", "CO ALBA", "CO ANNA", "COLNE", "DALE, EAST", "DALE, NORTH", "DALE",
         "ST. ANN"]


@pytest.mark.parametrize("name, chosen, keys", [
    ("ABBA", "ABBA, NORTH", "AA"), ("ABBA, SOUTH", "ABBA, SOUTH", "AAS"), ("BARN", "BARN", "BN"), ("BAR", "BAR", "B"),
    ("ABBEY", "ABBEY", "AE"), ("ABBEY WOOD", "ABBEY WOOD", "AE W"), ("ST. ANN", "ST. ANN", "S"),
    ("CO ANNA", "CO ANNA", "C N"), ("COLNE", "COLNE", "CL"), ("DALE", "DALE", "D"),
    ("DALE, NORTH", "DALE, NORTH", "D,N")])
def test_spelling(glyphs, name, chosen, keys):
    unit = FakeUnit(NAMES, glyphs)
    entry = unit._spell(name)
    assert unit.chosen == entry.chosen == chosen
    assert entry.typed == keys
    assert entry.also == {"ABBA": ("ABBA, SOUTH",), "DALE": ("DALE, EAST", "DALE, NORTH")}.get(name, ())


@pytest.mark.parametrize("name", ["CAMP", "BARK", "ABBOT", "CO AXE"])
def test_spelling_a_name_that_is_not_there(glyphs, name):
    with pytest.raises(NavError, match=name):
        FakeUnit(NAMES, glyphs)._spell(name)


MANY = ["ELM, " + c for c in ("ASH", "BATH", "CORK", "DEAL", "ELY", "FLINT")]
DOZEN = ["ELM, " + c for c in "ABCDEFGHIJKL"]


@pytest.mark.parametrize("names, name, chosen, also", [
    (MANY + ["ELMS", "FIR", "OAK", "YEW"], "ELM", "ELM, ASH", MANY[1:]),                        # scrolled: there is no way back up
    (MANY + ["ELMS", "FIR", "OAK", "YEW"], "ELM, ELY", "ELM, ELY", []),
    (DOZEN + ["FIR"], "ELM", "ELM, A", DOZEN[1:]),
    (MANY, "ELM", "ELM, ASH", MANY[1:]),                                                    # up to the end of the list
    (["ELM"] + MANY + ["ELMS"], "ELM", "ELM", MANY[:3]),                                    # the plain name is taken at once
    (MANY[:5] + ["ELM"] + MANY[5:], "ELM", "ELM", MANY[:5]),                                # and also when it comes late
    (["ÁSH, X", "ÁSH, Y", "ASH, EAST", "ASH, WEST", "BOX"], "ASH", "ASH, EAST", ["?SH, X", "?SH, Y", "ASH, WEST"]),
    (["ÁSH, X", "ASH, EAST", "ASH, WEST", "BOX"], "ASH, WEST", "ASH, WEST", []),
    (["MÜN, A", "MÜN, B", "MUN", "MÜN, CITY", "MÜNA", "NIL", "OAK", "PEA"], "MÜN", "MÜN, A", ["MÜN, B", "MUN", "MÜN, CITY"]),
    (["MÜN, A", "MÜN, B", "MUN", "MÜN, CITY", "MÜNA"], "MÜN, CITY", "MÜN, CITY", []),
    (["ELM, A", "ELM HILL", "ELM ROAD", "ELM, B", "ELM TOP", "ELM, C", "FIR"], "ELM", "ELM, A", ["ELM, B", "ELM, C"])])      # others in between
def test_same_names_and_variants(glyphs, names, name, chosen, also):
    unit = FakeUnit(names, glyphs)
    entry = unit._spell(name)
    assert unit.chosen == entry.chosen == chosen and entry.also == tuple(also)


def test_the_search_ends(glyphs):
    """After three other names in a row, not at the end of the alphabet; the message says what was there."""
    unit = FakeUnit(["ASH, EAST", "ASH, WEST"] + [f"B{a}{b}" for a in "ADE" for b in "ABCDEFGH"], glyphs)
    unit.typed, unit.row = "ASH", 0
    unit._complete()
    with pytest.raises(NavError, match="'ASH, NORTH' is not among the 5 entries looked at below 'ASH': ASH, EAST; ASH, WEST; BAA; BAB; BAC"):
        unit._pick_name("ASH, NORTH", "ASH", "")


def test_longer_names_end_the_search_once_an_entry_was_found(glyphs):
    """"ELMA" begins with "ELM", but is another name: three of these are looked at, not all."""
    unit, looked = FakeUnit(["ELM, ASH"] + ["ELM" + c for c in "ABCDEFGH"], glyphs), []
    step = unit._next
    unit._next = lambda layout, now: looked.append(now.text) or step(layout, now)
    assert unit._spell("ELM") == ("E", "ELM, ASH", ())
    assert looked == ["ELM, ASH", "ELMA", "ELMB", "ELMC"]


def test_a_long_list_is_shortened_in_the_message(glyphs):
    unit = FakeUnit(DOZEN + ["FIR", "OAK", "YEW", "ZOO"], glyphs)
    unit.typed, unit.row = "ELM", 0
    unit._complete()
    with pytest.raises(NavError, match="'ELM, NORTH' is not among the 15 entries looked at below 'ELM': "
                                       "ELM, A; ELM, B; ELM, C; ...; ELM, L; FIR; OAK; YEW$"):
        unit._pick_name("ELM, NORTH", "ELM", "")


def test_an_accent_that_the_unit_completes_by_itself(glyphs):
    """It cannot be entered, but a name with one can be reached; it must be asked for with the accent."""
    names = ["GRAN CANAL", "GRAN VÍA CALLE"]
    unit = FakeUnit(names, glyphs)
    assert unit._spell("GRAN VÍA CALLE") == ("GV", "GRAN V?A CALLE", ()) and unit.chosen == names[1]
    with pytest.raises(NavError, match=r"'GRAN VIA CALLE': the unit completed the letters to 'GRAN V\?A CALLE' \(\? is a character"):
        FakeUnit(names, glyphs)._spell("GRAN VIA CALLE")
    with pytest.raises(NavError, match="after 'GRAN V' the unit offers only"):
        FakeUnit(["GRAN VERDE", "GRAN VIEJO", "GRAN VÍA"], glyphs)._spell("GRAN VÍA")


def test_a_cursor_that_does_not_come_back_is_an_error(glyphs):
    unit = FakeUnit(MANY, glyphs)
    unit.typed = "ELM, "
    unit._complete()
    unit.row = 0
    with pytest.raises(NavError, match="does not come back"):
        unit._to_entry(2, "ELM, ASH")


def test_letters_that_are_not_offered(glyphs):
    with pytest.raises(NavError, match="after '' the unit offers only 'ABCDS'"):        # the one under the cursor (A) too
        FakeUnit(NAMES, glyphs)._spell("abba")


@pytest.mark.parametrize("read, wanted, yes", [("M?N", "MÜN", True), ("MUN", "MÜN", True), ("MÖN", "MÜN", False), ("MUNA", "MUN", False)])
def test_similar(read, wanted, yes):
    assert nav.similar(read, wanted) is yes


class FakeCountries(FakeUnit):
    """The wide list: six rows; it scrolls like the other one."""
    def __init__(self, names, glyphs):
        self.glyphs, self.names, self.top, self.row, self.ms, self.chosen = glyphs, names, 0, 0, 0, None

    def frame(self):
        page, layout = Canvas(), nav.WIDE_LIST
        for i, name in enumerate(self.names[self.top:self.top + layout.rows]):
            page.text(layout.x0 + 2, layout.text_top + i * layout.pitch, name, nav.LIST_TEXT)
        page.fill(layout.x0 - 2, layout.frame_top + self.row * layout.pitch, 340, 2, nav.CURSOR)
        return page.frame()

    def turn(self, steps, gap=500):
        assert steps == 1
        if self.top + self.row + 1 < len(self.names):
            self.row, self.top = (self.row + 1, self.top) if self.row < 5 else (5, self.top + 1)

    def push(self):
        self.chosen = self.names[self.top + self.row]


def test_countries(glyphs):
    names = ["EAST", "WEST", "NORTH", "SOUTH", "UP", "DOWN", "IN", "IN", "OUT"]
    unit = FakeCountries(names, glyphs)
    assert unit._pick(nav.WIDE_LIST, lambda text: text == "OUT", "OUT").chosen == unit.chosen == "OUT"
    with pytest.raises(NavError, match="'FAR' is not in the list: " + "; ".join(names) + "$"):
        FakeCountries(names, glyphs)._pick(nav.WIDE_LIST, lambda text: text == "FAR", "FAR")


def test_a_page_without_characters_is_not_the_speller(glyphs):
    unit = object.__new__(nav.Navigator)
    unit.glyphs, unit.push, unit.run, unit.settle = nav.Glyphs(), lambda: None, lambda ms: None, lambda *a: None
    unit._open = lambda row: Canvas().frame()
    with pytest.raises(NavError, match="not the speller"):
        unit._learn()


def test_rows_of_the_destination_list():
    """Country, town, street, "Dest. guide", as they stand in the unit's list."""
    unit, opened = object.__new__(nav.Navigator), []
    unit.left, unit._learn, unit._open = lambda n: opened.append("top" if n >= 6 else n), lambda: None, opened.append
    unit._pick = lambda layout, wanted, name, *rest: nav.Entry("", "THE COUNTRY")
    unit._spell = lambda name: nav.Entry(name, name)
    assert unit.enter_destination("T", "S", "THE COUNTRY")["street"].chosen == "S"
    assert opened == ["top", 0, 1, 2]                      # the list may have been scrolled
    assert nav.GUIDANCE == 5

    def fail(name):
        raise NavError("not offered")
    unit._spell = fail
    with pytest.raises(NavError, match="town in THE COUNTRY: not offered"):
        unit.enter_destination("T")


# ---------------------------------------------------------------- guidance and driving, with a car but without firmware
def guidance_page(km=None, manoeuvre=False, road="", next_road="", mark=0):
    """Places as measured on the unit's page: distance at 216, road at 192, next road at 4."""
    page = Canvas()
    page.fill(10 + mark % 200, 100, 3, 3, nav.WHITE)       # the map moves
    if manoeuvre:
        page.fill(300, 90, 20, 40, nav.WHITE)
    page.text(232, 192, road, nav.WHITE)
    page.text(232, 4, next_road, nav.WHITE)
    if km is not None:
        page.text(340, 216, f"{km}I", nav.WHITE)
        page.fill(340 + 9 * len(f"{km}I"), 222, 7, 5, nav.WHITE)       # "km" is read as "I" and two unknown shapes
        page.fill(340 + 9 * len(f"{km}I") + 9, 222, 7, 5, nav.WHITE)
    return page.frame()


class FakeCar(nav.Navigator):
    """A car as the emulator moves it; `page(ms)` is the picture. Turning on the spot is impossible, as in car.c."""

    def __init__(self, glyphs, place=(51.0, 0.0), page=None):
        self.glyphs, self.driver, self.ms, self.log = glyphs, None, 0, []
        self.lat, self.lon, self.heading, self.kmh, self.rate = *place, 0.0, 0.0, 0.0
        self.page = page or (lambda ms: guidance_page(21, True, "A RD.", "B ST.", ms // 1000))
        self.dead, self.presses = False, 0

    def command(self, line):
        self.log.append((line, self.heading))
        word, value = line.split()
        if word == "V":
            self.kmh = float(value)
        elif word == "W":
            self.rate = float(value)
        elif word == "H":
            self.heading = float(value)
        elif word == "G":
            self.lat, self.lon = (float(x) for x in value.split(","))
        return ""

    def run(self, ms):
        self.ms += ms
        for _ in range(ms // 20):
            if self.kmh:
                self.heading = (self.heading + self.rate * 0.02) % 360
            metres = self.kmh / 3.6 * 0.02
            self.lat += metres * math.cos(math.radians(self.heading)) / 111195
            self.lon += metres * math.sin(math.radians(self.heading)) / (111195 * math.cos(math.radians(self.lat)))

    def status(self):
        return {"lat": self.lat, "lon": self.lon, "heading": self.heading, "kmh": self.kmh}

    def frame(self):
        return guidance_page(mark=0 if self.dead else self.presses) if self.presses or self.dead else self.page(self.ms)

    def reads(self, first=0):
        """One of 16 sectors every 7 s."""
        return [Read(7000.0 * i, 100 + i, 16) for i in range(1, self.ms // 7000 + 1)][first:]

    def menu(self):
        self.presses += 1
        self.run(500)

    def turn(self, steps, gap=500):
        self.menu()

    def _select(self, row):
        assert row == 5

    def push(self):
        self.run(500)


def test_a_distance_alone_is_no_route(glyphs):
    route = FakeCar(glyphs, page=lambda ms: guidance_page(926)).start_guidance(timeout=20000)
    assert not route.found and route.remaining_m == 926000 and route.settled_ms is None
    assert not FakeCar(glyphs, page=lambda ms: guidance_page(None, True)).start_guidance(timeout=20000).found


def test_a_route_is_waited_for_until_the_distance_rests(glyphs):
    route = FakeCar(glyphs, page=lambda ms: guidance_page(12 if ms < 8000 else 21, ms >= 2000)).start_guidance()
    assert route.found and 2000 <= route.shown_ms < 2300 and 8000 <= route.settled_ms <= 8300
    assert [m for _, m in route.distances] == [12000, 21000] and route.remaining_m == 21000
    restless = FakeCar(glyphs, page=lambda ms: guidance_page(10 + ms // 5000, True)).start_guidance(timeout=30000)
    assert restless.found and restless.settled_ms is None
    assert 30000 <= restless.distances[-1][0] <= 31000                     # and not longer


def test_face_turns_the_short_way_with_the_gyro(glyphs):
    for wanted in (195.0, 100.0):
        car = FakeCar(glyphs)
        car.face(wanted)
        turned = [heading for line, heading in car.log if line.startswith("H ")][-1]        # before the heading is set
        assert abs(nav.wrap(turned - wanted)) < 1.5
        assert car.heading == wanted and (car.lat, car.lon) == pytest.approx((51.0, 0.0)) and car.kmh == 0
        rate = float(next(line for line, _ in car.log if line.startswith("W "))[2:])
        assert (rate < 0) == (wanted > 180)


@pytest.mark.parametrize("turns", ["gyro", "jump"])
def test_drive_reaches_the_end_and_reads_the_page(glyphs, turns):
    track, seen = Track([(51.0, 0.0), (51.001, 0.0), (51.001, 0.002), (51.0, 0.002)]), []
    car = FakeCar(glyphs)
    samples = car.drive(track, 40, turns=turns, on_sample=lambda sample, frame: seen.append(sample))
    assert samples == seen and nav.distance((car.lat, car.lon), track.points[-1]) < 3 and car.kmh == 0
    assert car.driver.worst < 5 and car.driver.driven == pytest.approx(track.length, rel=0.05)
    last = samples[-1]
    assert (last.road, last.next_road, last.remaining_m) == ("A RD.", "B ST.", 21000) and last.ms == car.ms
    assert {b.ms - a.ms for a, b in zip(samples[:-1], samples[1:-1])} == {1000}
    assert any(line.startswith("W ") and line != "W 0" for line, _ in car.log) == (turns == "gyro")


def test_drive_in_time_or_not_at_all(glyphs):
    seen = []
    with pytest.raises(NotArrived, match="of 1112 m"):
        FakeCar(glyphs).drive(Track([(51.0, 0.0), (51.01, 0.0)]), 40, timeout=5000, on_sample=lambda s, f: seen.append(s))
    assert len(seen) == 6
    car = FakeCar(glyphs)
    car.kmh = 0
    car.run = lambda ms: setattr(car, "ms", car.ms + ms)                   # the car does not move: the default limit ends it
    with pytest.raises(NotArrived):
        car.drive(Track([(51.0, 0.0), (51.001, 0.0)]), 40)
    assert 60000 < car.ms < 110000


def test_responds(glyphs):
    car = FakeCar(glyphs)
    assert car.responds()
    car.dead = True
    assert not car.responds()


def test_stopped_since():
    class S:
        def __init__(self, ms, frame):
            self.ms, self.frame = ms, frame
    assert nav.stopped_since([S(1, "a"), S(2, "b"), S(3, "c"), S(4, "c"), S(5, "c")]) == 3
    assert nav.stopped_since([S(1, "a"), S(2, "a")]) == 1


# ---------------------------------------------------------------- drive_route.py
def run_trip(tmp_path, monkeypatch, glyphs, track=True, state="accepted", route=True, fail=None, dead_from=None, timeout=None, roads=None, console="",
             reset_at=None, clips=(), **options):
    class Trip(FakeCar):
        def __init__(self, fw, flash, disc, gps, patches, log_dir):
            log_dir.mkdir(exist_ok=True)
            (log_dir / "console.txt").write_text("boot\n" + console)
            page = (lambda ms: guidance_page(21, route, roads(ms) if roads else "A RD.", "B ST.", min(ms, dead_from or ms) // 1000))
            super().__init__(glyphs, gps[:2], page)
            self.resets = 0
            started.append(gps)

        def run(self, ms):
            super().run(ms)
            if reset_at and self.ms >= reset_at and not self.resets:
                self.resets += 1
                raise EmulatorError("the machine stopped: firmware-reset")

        def speech(self, first=0):
            return [Clip(n, float(ms), size, 0) for n, (ms, size, _) in enumerate(clips) if n >= first and ms <= self.ms]

        def spoken(self, first=0):
            return [Word(c.number, c.ms, clips[c.number][2], "") for c in self.speech(first)]

        def __exit__(self, *exc):
            return None

        def boot_to_menu(self):
            self.run(1000)

        def open_navigation(self):
            return self.frame()

        def status(self):
            return {**super().status(), "drive": 3, "sectors": 0, "read_errors": 0}

        def frame(self):
            if dead_from and self.ms >= dead_from:
                return self.page(self.ms)
            return super().frame()

        def face(self, heading):
            calls.append("face")
            super().face(heading)

        def finest_scale(self):
            calls.append("finest_scale")
            self.run(8000)

        def enter_destination(self, town, street, country):
            if fail:
                raise fail
            self.run(15000)
            return {"town": nav.Entry("T", "TOWN, SHIRE", ("TOWN, OTHER",))}

        def drive(self, *args, **kw):
            return super().drive(*args, **kw, timeout=timeout)

    calls, started = [], []
    (tmp_path / "flash").write_bytes(b"x")
    (tmp_path / "disc").write_bytes(b"not a disc")
    monkeypatch.setattr(drive_route, "Navigator", Trip)
    monkeypatch.setattr(drive_route, "controls", lambda *a: None)
    monkeypatch.setattr(drive_route, "verdict", lambda *a: state)
    out = tmp_path / "out"
    drive_route.clear(out)
    trip = drive_route.drive_route(None, tmp_path / "flash", tmp_path, tmp_path / "disc", (51.0, 0.0),
                                   (track if isinstance(track, Track) else Track([(51.0, 0.0), (51.001, 0.0)])) if track else None, out, "TOWN", **options)
    assert json.loads((out / "trip.json").read_text())["result"] == trip["result"]
    trip["calls"], trip["gps"] = calls, started[0]
    return trip


def test_results_of_a_trip(tmp_path, monkeypatch, glyphs):
    def run(**kw):
        return run_trip(tmp_path, monkeypatch, glyphs, **kw)
    trip = run()
    assert trip["result"] == "driven" and trip["responds"] and trip["driven_m"] == pytest.approx(111, abs=4)
    assert trip["facts"]["roads"] == "A RD." and trip["facts"]["route_km"] == "21" and trip["samples"][0]["ms"] < trip["samples"][-1]["ms"]
    assert "TOWN, SHIRE" in drive_route.summary(trip) and "TOWN, OTHER" in drive_route.summary(trip)
    assert run(track=False)["result"] == "route"
    trip = run(route=False)
    assert trip["result"] == "no-route" and not trip["samples"] and "none, 21 km" in drive_route.summary(trip)
    trip = run(state="refused")
    assert trip["result"] == "refused" and trip["destination"] is None and trip["responds"] is None
    trip = run(fail=NavError("no such town"))
    assert trip["result"] == "name-not-found" and trip["message"] == "no such town" and trip["traps"] == 0
    trip = run(fail=NavError("no such town"), console="dbq (pid 1):\nTrap #0004(x) occurred\nTrap #0020(y) occurred\n")
    assert trip["traps"] == 2 and trip["facts"]["traps"] == "2"
    assert trip["message"].startswith("no such town; the software had processor exceptions")
    trip = run(timeout=4000)
    assert trip["result"] == "not-arrived" and len(trip["samples"]) == 5 and "of 111 m" in trip["message"]
    trip = run(dead_from=33000)
    assert trip["result"] == "stopped" and trip["responds"] is False and 32000 <= trip["stopped_ms"] <= 34000
    assert "driven" in trip["message"] and trip["samples"][-1]["ms"] > 35000


def test_a_reset_is_a_result(tmp_path, monkeypatch, glyphs):
    """It ends the run wherever it comes, and what was driven until then is kept."""
    trip = run_trip(tmp_path, monkeypatch, glyphs, reset_at=38000)
    assert trip["result"] == "reset" and 38000 <= trip["reset_ms"] < 38300 and "reset the unit" in trip["message"]
    assert len(trip["samples"]) > 2 and trip["responds"] is None and [p["name"] for p in trip["phases"]][-2:] == ["drive", "reset"]
    assert drive_route.exit_code(trip) == 12 and drive_route.exit_code(trip, [("route_km", "21")]) == 12
    assert drive_route.exit_code(trip, [("result", "driven")]) == 11 and drive_route.exit_code(trip, [("result", "reset")]) == 0
    assert run_trip(tmp_path, monkeypatch, glyphs, reset_at=900)["message"].endswith("until then: no result")
    late = run_trip(tmp_path, monkeypatch, glyphs, track=False, reset_at=run_trip(tmp_path, monkeypatch, glyphs, track=False)["phases"][-1]["end_ms"])
    assert late["result"] == "reset" and late["message"].endswith("until then: route")      # while the last check runs
    with pytest.raises(EmulatorError, match="broken"):                                      # any other error stays one
        run_trip(tmp_path, monkeypatch, glyphs, fail=EmulatorError("broken"))


def test_words_of_a_trip(tmp_path, monkeypatch, glyphs):
    """Clip after clip is one announcement, a pause begins another. Voice "b" shares a recording with "a"."""
    clips = [(20000, 800, {"a": 5}), (20100, 1600, {"b": 9, "a": 7}), (20450, 80, {"a": 5}), (20460.5, 80, {}), (36000, 80, {"a": 1})]
    trip = run_trip(tmp_path, monkeypatch, glyphs, clips=clips)
    assert trip["facts"]["words"] == "5 7; 5 ?; 1"
    assert [(w["voice"], w["word"]) for w in trip["words"]] == [("a", 5), ("a", 7), ("a", 5), (None, None), ("a", 1)]
    assert trip["words"][1] == {"ms": 20100.0, "length_ms": 200.0, "voice": "a", "word": 7}
    silent = run_trip(tmp_path, monkeypatch, glyphs)
    assert silent["words"] == [] and silent["facts"]["words"] == ""


def test_a_recorded_track(tmp_path, monkeypatch, glyphs):
    """Times and altitudes of a GPX file: the car starts at the altitude of the first point and is as slow as the recording."""
    track = Track.recorded([nav.Fix(51.0, 0.0, 80.0, 0.0), nav.Fix(51.0005, 0.0, 85.0, 20.0), nav.Fix(51.001, 0.0, 90.0, 40.0)])
    monkeypatch.setattr(FakeCar, "command", lambda self, line, plain=FakeCar.command: "" if line.startswith("G alt") else plain(self, line))
    trip = run_trip(tmp_path, monkeypatch, glyphs, track=track, kmh=None)
    drive = next(p for p in trip["phases"] if p["name"] == "drive")
    assert trip["result"] == "driven" and trip["gps"] == (51.0, 0.0, 80.0) and trip["speed_kmh"] is None
    assert 39000 <= drive["end_ms"] - drive["start_ms"] <= 46000 and 0 <= trip["late_s"] < 5
    plain = run_trip(tmp_path, monkeypatch, glyphs)
    assert plain["gps"] == (51.0, 0.0) and plain["late_s"] is None


def test_the_track_player_drives_a_trip(tmp_path, monkeypatch, glyphs):
    """The car is where the track player says; the distances of the trip come from the samples, not from Driver."""
    class Played(FakeCar):
        go_ms = None

        def track(self, points):
            assert [p[:2] for p in points] == [(51.0, 0.0), (51.001, 0.0)]

        def go(self, kmh):
            assert kmh == 40.0
            self.go_ms = self.ms

        def status(self):
            at = min(111.2, (self.ms - self.go_ms) / 1000 * 40 / 3.6) if self.go_ms is not None else 0.0
            self.lat = 51.0 + at / 111195
            return {**super().status(), "track": {"state": "arrived" if at == 111.2 else "driving", "at_m": at, "off_m": at / 100}}
    monkeypatch.setitem(run_trip.__globals__, "FakeCar", Played)
    trip = run_trip(tmp_path, monkeypatch, glyphs, turns="player", kmh=40.0)
    assert trip["result"] == "driven" and trip["driven_m"] == 111.2 and trip["max_off_track_m"] == 1.1 and trip["late_s"] is None
    assert [s["track_m"] for s in trip["samples"]] == sorted(s["track_m"] for s in trip["samples"]) and trip["samples"][-1]["track_m"] == 111.2


def test_way_with_the_track_player():
    """The way to the track counts as driven, but not as off the track."""
    def at(metres, off):
        return nav.Sample(0, 0.0, 0.0, 0.0, 51.0 + metres / 111195, 0.0, 0.0, 0.0, off, None, "", "", "", "", 0)
    assert drive_route.way_of_player([at(0, 0.0), at(300, 200.0), at(500, 30.0), at(600, 4.0), at(560, 41.0)]) == (pytest.approx(640, abs=1), 41.0)
    assert drive_route.way_of_player([at(0, 0.0), at(300, 200.0)]) == (pytest.approx(300, abs=1), 0.0)       # as Driver.worst
    assert drive_route.way_of_player([]) == (0, 0.0)


def test_files_and_reads_of_a_trip(tmp_path, monkeypatch, glyphs):
    trip = run_trip(tmp_path, monkeypatch, glyphs, streets=True, pictures=4000)
    assert trip["calls"] == ["face", "finest_scale"] and trip["start_turn"] == "gyro"
    names = [p["name"] for p in trip["phases"]]
    assert names == ["start", "destination", "route", "scale", "drive", "check"]
    ends = [0] + [p["end_ms"] for p in trip["phases"]]
    for a, b, p in zip(ends, ends[1:], trip["phases"]):
        assert (p["start_ms"], p["reads"], p["sectors"]) == (a, b // 7000 - a // 7000, 16 * (b // 7000 - a // 7000))
        assert trip["facts"][p["name"] + "_reads"] == str(p["reads"]) and trip["facts"][p["name"] + "_sectors"] == str(p["sectors"])
    out = tmp_path / "out"
    rows = list(csv.DictReader((out / "reads.csv").open()))
    assert len(rows) == trip["reads"] == ends[-1] // 7000 and rows[0]["lba"] == "101"
    pictures = sorted(p.stem for p in out.glob("*.png"))
    assert pictures == sorted(trip["frames"]) and pictures[0] == "destination" and pictures[-1] == "route"
    times = [int(p[6:]) for p in pictures[1:-1]]
    assert times[0] == trip["samples"][0]["ms"] and [b - a for a, b in zip(times, times[1:-1])] == [4000, 4000]
    digests = {s["ms"]: s["frame"] for s in trip["samples"]}
    assert all(trip["frames"][f"drive_{ms:07d}"] == digests[ms] for ms in times)
    assert run_trip(tmp_path, monkeypatch, glyphs)["calls"] == ["face"]


@pytest.mark.parametrize("options, face, gyro", [
    (dict(turns="jump"), False, False), (dict(turns="jump", start_turn="gyro"), True, False), (dict(start_turn="jump"), False, True)])
def test_start_turn_and_turns_are_separate(tmp_path, monkeypatch, glyphs, options, face, gyro):
    seen = []
    drive = FakeCar.drive
    monkeypatch.setattr(FakeCar, "drive", lambda self, *a, **kw: (seen.append(kw["turns"]), drive(self, *a, **kw))[1])
    trip = run_trip(tmp_path, monkeypatch, glyphs, **options)
    assert trip["calls"] == ["face"] * face and seen == ["gyro" if gyro else "jump"]


def test_a_road_that_comes_back_is_named_twice(tmp_path, monkeypatch, glyphs):
    trip = run_trip(tmp_path, monkeypatch, glyphs, roads=lambda ms: "A RD., TOWN" if ms // 3000 % 2 else "B ST.")
    assert trip["facts"]["roads"].startswith(("A RD.; B ST.; A RD.", "B ST.; A RD.; B ST."))


def test_expectations():
    trip = {"result": "driven", "facts": {"result": "driven", "route_km": "21", "roads": "A RD.; B ST."}}
    assert drive_route.exit_code(trip, [("route_km", "21"), ("roads", "A RD.; B ST.")]) == 0
    assert drive_route.exit_code(trip, [("route_km", "21"), ("roads", "A RD.")]) == 11
    assert drive_route.exit_code(trip, [("no_such_key", "1")]) == 11
    lost = {"result": "no-route", "facts": {"result": "no-route"}}
    assert drive_route.exit_code(lost, [("result", "no-route")]) == 0
    assert drive_route.exit_code(lost, [("result", "route")]) == 11
    assert drive_route.exit_code(lost, [("route_km", "21")]) == 8


@pytest.mark.parametrize("result, code", [("driven", 0), ("no-disc", 3), ("refused", 4), ("unclear", 6),
                                          ("name-not-found", 7), ("no-route", 8), ("route", 0), ("not-arrived", 9), ("stopped", 10), ("reset", 12)])
def test_exit_codes(result, code):
    assert drive_route.exit_code({"result": result}) == code


@pytest.fixture
def trip_args(tmp_path):
    (tmp_path / "disc.iso").write_bytes(b"")
    (tmp_path / "track.txt").write_text("51,0\n51.01,0\n")
    return [str(tmp_path / "disc.iso"), "--track", str(tmp_path / "track.txt"), "--town", "X", "--work", str(tmp_path / "work")]


def test_command_line_errors(trip_args, tmp_path, monkeypatch, capsys):
    (tmp_path / "bad.txt").write_text("51\n")
    for more in (["--track", str(tmp_path / "bad.txt")], ["--speed", "0"], ["--pictures", "0"], ["--track", str(tmp_path / "no")],
                 ["--pos", "52,0"], ["--expect", "route_km"], ["--replay"], ["--replay", "--speed", "30"]):
        with pytest.raises(SystemExit) as e:
            drive_route.main(trip_args + more)
        assert e.value.code == 2
    with pytest.raises(SystemExit) as e:         # neither a track nor a place
        drive_route.main([trip_args[0], "--town", "X"])
    assert e.value.code == 2
    monkeypatch.setattr(drive_route, "extract", lambda work, iso: (_ for _ in ()).throw(EmulatorError("broken")))
    assert drive_route.main(trip_args) == 1
    assert "broken" in capsys.readouterr().err


def test_main_starts_at_the_track_and_clears_old_output(trip_args, tmp_path, monkeypatch, capsys):
    out = tmp_path / "out"
    out.mkdir()
    for name in ("trip.json", "drive_0000001.png", "mine.txt"):
        (out / name).write_text("old")
    seen = {}

    def fake(fw, flash, work, disc, position, track, *rest):
        seen["position"], seen["flash"] = position, flash
        return {"result": "no-route", "message": None, "samples": [], "destination": None, "facts": {}, "reads": 3, "sectors_read": 9, "read_errors": 0, "traps": 0}

    monkeypatch.setattr(drive_route, "extract", lambda work, iso: None)
    monkeypatch.setattr(drive_route, "make_flash", lambda fw, work, position: "voices")
    monkeypatch.setattr(drive_route, "silent_flash", lambda fw, work, position: "silent")
    monkeypatch.setattr(drive_route, "drive_route", fake)
    assert drive_route.main(trip_args + ["--out", str(out)]) == 8
    assert seen == {"position": (51.0, 0.0), "flash": "silent"}
    assert sorted(p.name for p in out.iterdir()) == ["mine.txt"]
    assert "no-route" in capsys.readouterr().out
    drive_route.main(trip_args + ["--out", str(out), "--speech"])
    assert seen["flash"] == "voices"


@pytest.mark.parametrize("options, kmh", [([], 40.0), (["--speed", "30"], 30.0), (["--replay"], None)])
def test_speed_or_recorded_times(trip_args, tmp_path, monkeypatch, options, kmh):
    """--replay hands no speed to the trip, which is how it asks for the recorded times."""
    points = "".join(f'<trkpt lat="{lat}" lon="0"><time>2026-01-01T00:00:{s:02d}Z</time></trkpt>' for lat, s in ((51.0, 0), (51.001, 20)))
    (tmp_path / "track.txt").write_text(f"<gpx><trk><trkseg>{points}</trkseg></trk></gpx>")
    seen = []

    def fake(fw, flash, work, disc, position, track, out, town, street, country, kmh, *rest):
        seen.append(kmh)
        return {"result": "route", "message": None, "samples": [], "destination": None, "facts": {}, "reads": 3, "sectors_read": 9,
                "read_errors": 0, "traps": 0}

    for name in ("silent_flash", "extract"):
        monkeypatch.setattr(drive_route, name, lambda *a, **k: None)
    monkeypatch.setattr(drive_route, "drive_route", fake)
    assert drive_route.main(trip_args + options) == 0 and seen == [kmh]


def test_trips_with_other_options_get_other_directories(trip_args, tmp_path, monkeypatch, capsys):
    seen = []

    def fake(fw, flash, work, disc, position, track, out, *rest):
        seen.append(out)
        return {"result": "route", "message": None, "samples": [], "destination": None, "facts": {"traps": "0"}, "reads": 3,
                "sectors_read": 9, "read_errors": errors, "traps": 0}

    errors = 0
    for name in ("make_flash", "silent_flash", "extract"):
        monkeypatch.setattr(drive_route, name, lambda *a, **k: None)
    monkeypatch.setattr(drive_route, "drive_route", fake)
    others = [["--town", "Y"], ["--street", "Z"], ["--country", "C"], ["--pos", "51.001,0"], ["--speech"], ["--streets"], ["--speed", "30"],
              ["--turns", "jump"], ["--turns", "player"], ["--start-turn", "jump"], ["--patch", "p.txt"], ["--pictures", "500"]]
    for more in ([], *others):
        assert drive_route.main(trip_args + more) == 0
    assert len(set(seen)) == len(others) + 1 and {p.parent for p in seen} == {tmp_path / "work" / "trips"}
    assert drive_route.main(trip_args + ["--expect", "traps=0", "--start-turn", "gyro"]) == 0 and seen[-1] == seen[0]
    errors = 5
    assert drive_route.main(trip_args) == 0 and "5 READ ERRORS" in capsys.readouterr().out
    assert drive_route.main(trip_args + ["--expect", "traps=0"]) == 1


def test_summary_has_a_line_per_change():
    samples = [dict(ms=1000 * i, track_m=10.0 * i, road=r, next_road=n, remaining_m=m)
               for i, (r, n, m) in enumerate([("", "", None), ("A RD.", "", 1500.0), ("A RD.", "", 1500.0), ("A RD.", "B ST.", 1400.0)])]
    lines = drive_route.summary({"samples": samples, "destination": None, "route": None}).splitlines()
    assert len(lines) == 3 and "left: -" in lines[0] and "1.5 km" in lines[1] and "B ST." in lines[2]


def test_the_example_track_is_valid():
    track = Track.load(TOOL.parents[1] / "examples" / "08_unit_emulator" / "track_orpington.txt")
    assert 900 < track.length < 1200
    assert all(5 < b - a < 300 for a, b in zip(track.at, track.at[1:]))
    json.dumps(track.points)
