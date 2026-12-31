"""tools/unit_emulator/poi_route.py without firmware and without a disc: the menus of the points of interest are drawn here from invented
character shapes, with the behaviour of the lists that was seen in the emulator.

Skipped when mk4emu is not installed.
"""

import pytest

pytest.importorskip("mk4emu", reason="needs the package mk4emu: pip install -r tools/unit_emulator/requirements.txt")

from tests.test_unit_emulator_nav import Canvas, FakeUnit, glyphs, run_trip, speller_page  # noqa: E402,F401
import drive_route  # noqa: E402  (its directory is on the path now)
import poi_route  # noqa: E402
from mk4emu import nav  # noqa: E402
from mk4emu.nav import NavError  # noqa: E402
from mk4emu.unit import EmulatorError  # noqa: E402

OFFER = {                                                   # group -> categories; an empty group is grey
    "CARS": ["PARKING", "PETROL STATIONS"], "TRAVEL": [], "SHOPS": [], "HOTELS": [], "NATURE": [], "SIGHTS": ["CASTLES", "PARKS"],
    "SHOWS": ["CINEMAS"]}
MANY = [f"KIND {chr(65 + i)}" for i in range(16)]
NEAR = [("BP", "TOWN, SHIRE", 1.1), ("OIL", "TOWN, SHIRE", 1.7), ("BP", "VILLAGE, SHIRE", 2.2), ("OIL", "FAR, SHIRE", 12), ("LAST", "FAR, SHIRE", 13)]


class FakeMenus(nav.Navigator):
    """Pages of a fixed arrow "back" and a list. A detent goes to the next entry that can be chosen if that is visible; else it only scrolls
    the list, and the cursor stays where it is."""

    def __init__(self, glyphs, offer=OFFER, near=NEAR, country=True):       # no emulator process
        self.glyphs, self.offer, self.near = glyphs, offer, near
        self.ms, self.path, self.picked, self.calls = 0, [], None, []
        self.country = country
        self._enter()

    def _entries(self):
        """[(text, can be chosen)] below the arrow."""
        if not self.path:
            return [(t, True) for t in ("COUNTRY", "TOWN", "ROAD", "NUMBER", "GUIDE", "MEMORY", "INFORMATION")]
        if len(self.path) == 1:
            return [("GENERAL", True), ("OTHER", True)]
        if len(self.path) == 2:
            return [("DESTINATION", False), ("LOCATION", True), ("COUNTRY", self.country)]
        if len(self.path) == 3:
            return [(group, bool(found)) for group, found in self.offer.items()]
        return [(name, True) for name in self.offer[self.path[3]]] if len(self.path) == 4 else [(name, True) for name, _, _ in self.near]

    def _enter(self):
        self.at, self.top = -1, 0                           # -1: the arrow

    @property
    def _rows(self):
        return 3 if len(self.path) == 5 else 5              # below the arrow

    def turn(self, steps, gap=500):
        entries, way = self._entries(), 1 if steps > 0 else -1
        for _ in range(abs(steps)):
            following = next((i for i in range(self.at + way, len(entries) if way > 0 else -1, way) if entries[i][1]), None if way > 0 else -1)
            last = len(entries) - self._rows
            if following is not None and (following == -1 or self.top <= following < self.top + self._rows):
                self.at = following
                self.top = 0 if following == -1 else self.top
            elif 0 <= self.top + way <= last:
                self.top += way

    def push(self):
        entries = self._entries()
        if self.at == -1:
            self.path.pop()
        elif len(self.path) == 5:
            self.picked, self.path = self.near[self.at], []
        else:
            self.path.append(entries[self.at][0])
        self._enter()

    def run(self, ms):
        self.ms += ms

    def frame(self):
        page, entries = Canvas(), self._entries()[self.top:self.top + self._rows]
        if len(self.path) == 5:                             # the nearest ones: two lines each
            layout = poi_route.NEAR_LIST
            for i, _ in enumerate(entries):
                name, town, km = self.near[self.top + i]
                y = layout.text_top + layout.pitch * i
                page.text(layout.x0, y, name, nav.LIST_TEXT)
                page.text(layout.x0, y + poi_route.SECOND_LINE, town, nav.LIST_TEXT)
                page.text(320, y, f"{km}I", nav.WHITE)
                for k in (0, 1):                            # "km" is read as "I" and two unknown shapes
                    page.fill(320 + 9 * (len(f"{km}I") + k), y + 6, 7, 5, nav.WHITE)
            row = None if self.at == -1 else self.at - self.top
        else:
            layout = nav.WIDE_LIST
            for i, (text, can) in enumerate(entries):
                page.text(layout.x0, layout.text_top + layout.pitch * (i + 1), text, nav.WHITE if can else poi_route.GREY)
            row = 0 if self.at == -1 else self.at - self.top + 1
        if row is not None:
            page.fill(layout.x0 - 2, layout.frame_top + row * layout.pitch, 300, 2, nav.CURSOR)
        return page.frame()

    def _learn(self):
        self.calls.append("learn")

    def enter_destination(self, town, street, country):
        self.calls.append((town, street, country))
        return {"town": nav.Entry("", town)}


def at_groups(glyphs, **kw):
    unit = FakeMenus(glyphs, **kw)
    poi_route.open_groups(unit, "car")
    return unit


def test_the_way_to_the_groups(glyphs):
    assert at_groups(glyphs).path == ["INFORMATION", "GENERAL", "LOCATION"]
    unit = FakeMenus(glyphs)
    poi_route.open_groups(unit, "country")
    assert unit.path[-1] == "COUNTRY"
    with pytest.raises(NavError, match="cannot be selected|was not reached"):
        poi_route.open_groups(FakeMenus(glyphs, country=False), "country")


def test_grey_groups_are_passed_over_or_scrolled(glyphs):
    """CARS, then a detent that only scrolls, SIGHTS, one more that only scrolls, SHOWS. CARS scrolls out of sight; the page then looks as if
    the cursor was on the arrow."""
    unit = at_groups(glyphs)
    rows = [nav.selected_row(frame, nav.WIDE_LIST) for _, frame in poi_route.walk(unit, 10)]
    assert rows == [1, 0, 5, 4, 5]
    assert poi_route.groups(unit) == [1, 3, 5]
    assert poi_route.offered(unit) == [["PARKING", "PETROL STATIONS"], ["CASTLES", "PARKS"], ["CINEMAS"]]
    assert len(unit.path) == 3                              # the groups are open again


def test_the_first_group_can_lie_below_the_page(glyphs):
    """As in the country list: a detent on which the cursor stays on the arrow, the only group, and one that shows the last, grey one."""
    offer = {**{group: [] for group in OFFER}, "SIGHTS": ["CASTLES"]}
    unit = at_groups(glyphs, offer=offer)
    rows = [nav.selected_row(frame, nav.WIDE_LIST) for _, frame in poi_route.walk(unit, 10)]
    assert rows == [0, 5, 4] and poi_route.groups(unit) == [2]
    assert poi_route.offered(unit) == [["CASTLES"]]
    assert poi_route.offered(at_groups(glyphs, offer={group: [] for group in OFFER})) == []


def test_a_category_far_down_its_list(glyphs):
    unit = at_groups(glyphs, offer={**OFFER, "SHOPS": MANY})
    assert poi_route.offered(unit)[1] == MANY
    poi_route.open_category(unit, "KIND M")
    assert unit.path[3:] == ["SHOPS", "KIND M"]
    with pytest.raises(NavError, match="'KIND Z' is not offered, only PARKING; PETROL STATIONS; KIND A"):
        poi_route.open_category(at_groups(glyphs, offer={**OFFER, "SHOPS": MANY}), "KIND Z")


def test_the_nearest_ones(glyphs):
    unit = at_groups(glyphs)
    poi_route.open_category(unit, "PETROL STATIONS")
    entries = poi_route.nearest(unit, 60)
    assert [(e.name, e.town, e.metres) for e in dict.fromkeys(entries)] == [(name, town, 1000 * km) for name, town, km in NEAR]
    assert str(entries[0]) == "BP, TOWN, SHIRE 1.1 km" and str(poi_route.Near("X", "Y", None)) == "X, Y"
    assert len(poi_route.nearest(unit, 2)) == 2
    with pytest.raises(NavError, match="'BP' in FAR is not among the"):
        poi_route.pick_nearest(unit, "BP", "FAR")
    long = FakeMenus(glyphs, near=[("STATION AT THE NORTH END OF TOWN", "TOWN, SHIRE", 3)])
    poi_route.open_groups(long, "car")
    poi_route.open_category(long, "PARKING")
    assert poi_route.pick_nearest(long, "STATION AT THE NORTH END OF TOWN BP").metres == 3000                  # as much of it as fits
    assert poi_route.pick_nearest(unit, "BP", "VILLAGE").metres == 2200 and unit.picked == NEAR[2] and unit.path == []


def run_choose(unit, **wish):
    pictures, found = [], {}
    return poi_route.choose(unit, pictures.append, found, poi_route.Wish(**wish)), found, pictures


def test_the_whole_way(glyphs):
    unit = FakeMenus(glyphs)
    entries, found, pictures = run_choose(unit)
    assert entries is None and found == {"groups": "3", "offered": "PARKING; PETROL STATIONS | CASTLES; PARKS | CINEMAS"} and unit.calls == ["learn"]
    entries, found, pictures = run_choose(FakeMenus(glyphs), category="PETROL STATIONS", most=2)
    assert entries is None and found == {"list": "BP, TOWN, SHIRE 1.1 km; OIL, TOWN, SHIRE 1.7 km"} and pictures == ["groups", "PETROL STATIONS", "list"]
    wish = dict(category="PETROL STATIONS", most=2, pick="OIL;FAR")
    entries, found, pictures = run_choose(FakeMenus(glyphs), **wish)
    assert entries is None and found["poi"] == "OIL, FAR, SHIRE 12 km" and pictures[-1] == "destination input"
    entries, _, _ = run_choose(FakeMenus(glyphs), **wish, route=True)
    assert entries == {"poi": nav.Entry("", "OIL, FAR, SHIRE 12 km")}
    unit = FakeMenus(glyphs)
    assert run_choose(unit, source="country", town="TOWN", country="LAND")[0] is None and unit.calls == [("TOWN", None, "LAND")]


# ---------------------------------------------------------------- the list under the speller
class PoiSpeller(FakeUnit):
    """Here the list is there before the first letter, and the cursor can go down to it at once. The entry with the cursor shows its end."""

    def frame(self):
        entries = [text[-38:] if i == self.row else text[:38] for i, text in enumerate(self.matches[self.top:self.top + 4])]
        return speller_page(self._offered(), None if self.row is not None else self.cursor, self.typed, entries, self.row)

    def turn(self, steps, gap=500):
        for _ in range(abs(steps)):
            before = self.cursor, self.row, self.top
            super().turn(1 if steps > 0 else -1)
            if steps > 0 and self.row is None and before == (self.cursor, self.row, self.top):
                self.row = 0


LONG = "CASTLE OF THE OLD KING, HIGH STREET, UPPER TOWN"
SIGHTS = ["ABBEY, NORTH ROAD", "ABBEY, SOUTH ROAD", "BRIDGE", LONG, "DAM, MILL LANE", "FORT", "GATE"]


def test_entries_under_the_speller(glyphs):
    assert poi_route.listed(PoiSpeller(SIGHTS, glyphs), 40) == SIGHTS and poi_route.listed(PoiSpeller(SIGHTS, glyphs), 3) == SIGHTS[:3]
    for name, chosen, also in (("DAM", "DAM, MILL LANE", ()), ("ABBEY", SIGHTS[0], (SIGHTS[1],)), (SIGHTS[1], SIGHTS[1], ()), ("BRIDGE", "BRIDGE", ()),
                               ("CASTLE OF THE OLD KING", LONG, ())):
        unit = PoiSpeller(SIGHTS, glyphs)                   # the list has scrolled, and the entry is out of sight for BRIDGE and ABBEY
        entry = poi_route.pick_listed(unit, poi_route.listed(unit, 40), name)
        assert unit.chosen == entry.chosen == chosen and entry.also == also
    with pytest.raises(NavError, match="'GATE' is not among the first 2 entries"):
        unit = PoiSpeller(SIGHTS, glyphs)
        poi_route.pick_listed(unit, poi_route.listed(unit, 2), "GATE")


def test_a_long_entry_is_put_together():
    assert poi_route.whole("GATE", "GATE") == "GATE" and poi_route.whole("THE OLD MILL, LONG R?", "?ILL, LONG ROAD, TOWN") == "THE OLD MILL, LONG ROAD, TOWN"
    assert poi_route.whole("ABC", "XYZ") == "ABC ... XYZ"


def test_spelling_a_long_name(glyphs, monkeypatch):
    monkeypatch.setattr(poi_route, "SPELLER_X", nav.HEADER_X)         # the letters of the fake are where they are for a town
    castles = ["BRIDGE", "CASTLE, HIGH STREET, UPPER TOWN, SOUTH SHIRE", "CASTLE, MILL LANE"]
    unit = PoiSpeller(castles, glyphs)
    assert poi_route.spell(unit, "CASTLE") == nav.Entry("C", castles[1], (castles[2],)) and unit.chosen == castles[1]
    assert "_pick_name" not in vars(unit)


def test_the_letters_begin_farther_left_on_this_speller():
    usual, seen = nav.HEADER_X, []

    class Unit:
        def _spell(self, name):
            seen.append(nav.HEADER_X)
            if name == "NO":
                raise NavError(name)
            return name
    assert poi_route.spell(Unit(), "GATE") == "GATE"
    with pytest.raises(NavError):
        poi_route.spell(Unit(), "NO")
    assert seen == [poi_route.SPELLER_X] * 2 and nav.HEADER_X == usual


# ---------------------------------------------------------------- the run
def test_a_run_through_the_menus(tmp_path, monkeypatch, glyphs):
    def chosen(unit, picture, found):
        picture("PETROL STATIONS")
        picture("list")
        found["list"] = "BP"
        return result
    result = None
    trip = run_trip(tmp_path, monkeypatch, glyphs, track=False, choose=chosen)
    assert trip["result"] == "chosen" and trip["route"] is None and trip["responds"] and trip["facts"]["list"] == "BP"
    assert [p["name"] for p in trip["phases"]] == ["start", "menus", "check"] and drive_route.exit_code(trip) == 0
    assert sorted(p.name for p in (tmp_path / "out").glob("*.png")) == ["menu_01_petrol_stations.png", "menu_02_list.png"]
    result = {"poi": nav.Entry("", "BP, TOWN")}
    trip = run_trip(tmp_path, monkeypatch, glyphs, track=False, streets=True, choose=chosen)
    assert trip["result"] == "route" and trip["facts"]["poi"] == "BP, TOWN" and trip["calls"] == ["finest_scale"] and "scale" in trip["frames"]
    assert run_trip(tmp_path, monkeypatch, glyphs, choose=chosen)["result"] == "driven"

    def nothing(unit, picture, found):
        raise NavError("not offered")
    trip = run_trip(tmp_path, monkeypatch, glyphs, track=False, choose=nothing)
    assert trip["result"] == "name-not-found" and trip["responds"] is True and drive_route.exit_code(trip) == 7
    assert run_trip(tmp_path, monkeypatch, glyphs, track=False, choose=nothing, dead_from=1000)["result"] == "stopped"


@pytest.fixture
def disc(tmp_path):
    path = tmp_path / "disc.iso"
    path.write_bytes(b"")
    return str(path)


def test_command_line_errors(disc, tmp_path):
    here = [disc, "--pos", "51,0"]
    for wrong in ([disc], here + ["--from", "destination"], here + ["--from", "country"], here + ["--pick", "X"], here + ["--category", "C", "--route"],
                  here + ["--category", "C", "--pick", "X", "--spell"], here + ["--category", "C", "--list", "0"], here + ["--expect", "list"],
                  [str(tmp_path / "none"), "--pos", "51,0"], here + ["--category", "C", "--pick", "X", "--track", str(tmp_path / "none")]):
        with pytest.raises(SystemExit) as e:
            poi_route.main(wrong)
        assert e.value.code == 2


def test_main_hands_the_wish_over(disc, tmp_path, monkeypatch, capsys):
    seen = {}

    def run(fw, flash, work, image, position, track, out, *rest, choose, **more):
        seen.update(position=position, out=out, streets=more["streets"])
        monkeypatch.setattr(poi_route, "choose", lambda unit, picture, found, wish: seen.update(wish=wish))
        choose(None, None, {})
        facts = {"result": "chosen", "list": "BP"}
        return {"result": "chosen", "message": None, "destination": None, "facts": facts, "reads": 5, "traps": 0, "responds": True, "read_errors": 0}
    monkeypatch.setattr(poi_route, "drive_route", run)
    monkeypatch.setattr(poi_route, "extract", lambda work, iso: None)
    monkeypatch.setattr(poi_route, "make_flash", lambda fw, work, position: None)
    args = [disc, "--work", str(tmp_path), "--pos", "51,-0.5", "--from", "destination", "--town", "TOWN", "--category", "C", "--expect"]
    assert poi_route.main(args + ["list=BP"]) == 0 and "list: BP" in capsys.readouterr().out
    assert seen["wish"] == poi_route.Wish("destination", "TOWN", None, "C") and seen["position"] == (51.0, -0.5)
    assert poi_route.main(args + ["list=OIL"]) == 11
    monkeypatch.setattr(poi_route, "extract", lambda work, iso: (_ for _ in ()).throw(EmulatorError("broken")))
    assert poi_route.main(args + ["list=BP"]) == 1 and "broken" in capsys.readouterr().err
