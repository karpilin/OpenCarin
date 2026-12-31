"""evidence/checks/osm_disc.py: arguments, "cannot run", the image it builds, and how it judges pictures.

No disc and no firmware: the donor's constants are made up, and the emulator is replaced where a run is needed. That the
script ends with 77 without the package mk4emu is tested in test_mk4emu_dep.py.
"""
import heapq
import math
import sys
from pathlib import Path

import pytest

pytest.importorskip("mk4emu", reason="needs the package mk4emu: pip install -r tools/unit_emulator/requirements.txt")

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "tools" / "unit_emulator"), str(REPO / "evidence" / "checks")]

import invented_map  # noqa: E402
import osm_disc  # noqa: E402
import unit_disc  # noqa: E402
from mk4emu.unit import Frame  # noqa: E402
from tests.test_small_disc import made_up_constants  # noqa: E402

ACCEPT = ["unit_disc.py", "--expect", "accepted"]


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A machine that has a donor and a compiler, but no update CD."""
    monkeypatch.setenv("OCUE_WORK", str(tmp_path / "work"))
    monkeypatch.setenv("CARIN_DATASET", str(tmp_path))
    monkeypatch.setattr(unit_disc, "build_emulator", lambda work: None)
    (tmp_path / "work").mkdir()
    (tmp_path / "donor.img").write_bytes(b"no disc")
    return tmp_path


@pytest.mark.parametrize("argv", [[], ["donor.img"], ["donor.img", "unit_disc.py"], ["donor.img", "drawn", "--expect"],
                                  ["donor.img", "drive_route.py", "--town", "TESTHAM"], ["donor.img", "edit_roundtrip.py", "--expect", "x"],
                                  ["donor.img", "ground"], ["donor.img", "--map", "full", "drawn"], ["donor.img", "--map", "full", "--without", "park", "ground"],
                                  ["donor.img", "--map", "full"], ["donor.img", "--map", "other", *ACCEPT], ["donor.img", "--without", "park", *ACCEPT],
                                  ["donor.img", "--map", "full", "--without", "roads", *ACCEPT]])
def test_usage(argv, capsys):
    """A tool without --expect proves nothing."""
    assert osm_disc.main(argv) == 2
    assert "usage: osm_disc.py DONOR" in capsys.readouterr().err


@pytest.mark.parametrize("donor, reason", [("dataset/other.img", "no such image: dataset/other.img"), ("none", "a donor disc is needed"),
                                           ("dataset/donor.img", "update CD is not there" if sys.platform == "linux" else "needs Linux")])
def test_cannot_run(machine, capsys, donor, reason):
    for what in (ACCEPT, ["drawn"]):
        assert osm_disc.main([donor, *what]) == 77
        last = capsys.readouterr().out.splitlines()[-1]
        assert last.startswith("CANNOT RUN: ") and reason in last


def test_a_donor_that_is_none(machine, monkeypatch, capsys):
    monkeypatch.setattr(unit_disc, "prepare", lambda work, iso: None)
    assert osm_disc.main(["dataset/donor.img", *ACCEPT]) == 3
    assert "says nothing about the software" in capsys.readouterr().out


# ---------------------------------------------------------------- the image
@pytest.fixture(scope="module")
def constants():
    return made_up_constants()


def test_the_network(tmp_path, constants):
    """What the claims say about the disc: these blocks, all plain, several street tiles, one street that stands alone."""
    text = osm_disc.build(constants, tmp_path / "a.iso")
    count = {int(t, 16): int(n) for t, n in (part.split(" x ") for part in text.split(", "))}
    assert tuple(count) == osm_disc.TYPES and count[0x00] > 1
    osm_disc.build(constants, tmp_path / "b.iso", **osm_disc.RENAMED)
    data = (tmp_path / "b.iso").read_bytes()
    assert b"lemur road\0" in data and b"zebra road" not in data and b"harbour road" not in data
    ends = {tags["name"]: set(nodes) for _, nodes, tags in osm_disc.WAYS}
    alone = ends.pop("Island Close")
    assert not alone & set().union(*ends.values())
    ways = [set(zip(nodes, nodes[1:])) | set(zip(nodes[1:], nodes)) for _, nodes, _ in osm_disc.WAYS]
    assert all(step in set().union(*ways) for step in zip(osm_disc.WAY_TO_WALRUS, osm_disc.WAY_TO_WALRUS[1:]))


@pytest.mark.parametrize("block_type, at, value, reason", [(0x16, 6, 1, "not plain"), (0x13, 8, 1, "0x13 is not empty"),
                                                           (0x13, 5, 0x14, "the image has blocks"), (0x07, 0, 1, "the image has blocks")])
def test_another_kind_of_disc_is_no_proof(tmp_path, constants, block_type, at, value, reason):
    path = tmp_path / "a.iso"
    osm_disc.build(constants, path)
    image = osm_disc.IsoImage(str(path))
    volume = osm_disc.CarinVolume(image)
    sector = next(b.sector for b in volume.walk() if b.type == block_type)
    start = volume.parts[0].lba
    image.close()
    data = bytearray(path.read_bytes())
    data[(start + sector) * 2048 + at] = value
    path.write_bytes(data)
    with pytest.raises(osm_disc.NotBuilt, match=reason):
        osm_disc.contents(path)


def test_a_network_that_cannot_be_built(tmp_path, constants):
    with pytest.raises(osm_disc.NotBuilt, match="cannot be built"):
        osm_disc.build(constants, tmp_path / "a.iso", without=[tags["name"] for _, _, tags in osm_disc.WAYS])


# ---------------------------------------------------------------- the maps of invented_map.py
def map_without(*things):
    """The full map without these things, and the names of the roads (source, target) of its banned turns."""
    data = osm_disc.leave_out(osm_disc.read_extract(invented_map.elements(invented_map.FULL, [t for t in things if t in invented_map.LEAVE])), things)
    return data, {(data.graph.roads[b.source].name, data.graph.roads[b.target].name) for b in data.rules}


def test_the_full_map():
    data, bans = map_without()
    assert bans == {("Quarry Highway", "Otter Lane"), ("Quarry Highway", "Raven Street")} and not data.rules_left_out
    assert len(data.closed) == 1 and {r.name for r in data.graph.roads if r.restricted} == {"Walrus Way"}
    assert {r.name for r in data.graph.roads if r.oneway} == {"Lemur Lane"}
    assert {(r.filed.town, r.filed.district) for r in data.graph.roads} == {("Testham", ""), ("Testham", "Gullwick"), ("Walrusby", "")}
    assert {r.filed.town for r in data.graph.roads if r.name == "High Street"} == {"Testham", "Walrusby"}
    assert sorted(a.number for a in data.addresses) == list(range(1, 151))
    assert not map_without("restrictions")[1] and not map_without("barriers")[0].closed
    assert not any(r.oneway for r in map_without("oneway")[0].graph.roads)


def way(data, name):
    """Metres from the car to the middle of the short street `name`, by a search of our own that knows the rules of the map."""
    roads, car = data.graph.roads, invented_map.lonlat((0, 0))
    long = [sum(math.dist((a[0] * 65433, a[1] * 111200), (b[0] * 65433, b[1] * 111200)) for a, b in zip(r.points, r.points[1:])) for r in roads]
    banned = {(b.source, b.via, b.target) for b in data.rules}
    wanted = [i for i, r in enumerate(roads) if r.name == name]
    middle, = [i for i, r in enumerate(roads) if car in r.points]
    west = (car[0] - roads[middle].points[0][0]) * 65433
    queue = [(west if back else long[middle] - west, (middle,), roads[middle].start if back else roads[middle].end) for back in (0, 1)]
    done = set()
    while queue:
        metres, last, node = heapq.heappop(queue)
        if last[-1] in wanted:
            return metres
        if (last, node) in done or node in data.closed:
            continue
        done.add((last, node))
        for i, r in enumerate(roads):
            if node in (r.start, r.end) and i != last[-1] and r.leaves(node) and (last[-1], (), i) not in banned and (last[0], last[1:], i) not in banned:
                if r.restricted and i not in wanted:
                    continue
                heapq.heappush(queue, (metres + long[i], (*last[-1:], i), r.end if r.start == node else r.start))
    return None


@pytest.mark.parametrize("street, thing, shown, without", [
    ("Ferret Close", "restrictions", 3.6, 0.8), ("Newt Close", "restrictions", 4.8, 1.9), ("Badger Row", "barriers", 4, 1.2),
    ("Cactus Close", "barriers", 5.2, 2.4), ("Pigeon Row", "oneway", 4.4, 1.6)])
def test_the_lengths_in_the_claims(street, thing, shown, without):
    """What the software showed is the length of the way that keeps, or need not keep, the rule; it measures a little more."""
    for data, km in ((map_without()[0], shown), (map_without(thing)[0], without)):
        assert 0 <= km - way(data, street) / 1000 < 0.3


@pytest.mark.parametrize("name, without, has, has_not", [
    ("full", (), {0x03, 0x04, 0x14, 0x15, 0x16, 0x1C, 0x1D, 0x1E}, set()), ("full", ("numbers", "coarse"), {0x15}, {0x03, 0x04}),
    ("full", ("ground",), {0x03, 0x04, 0x16}, {0x15}), ("full", ("park", "railway"), {0x15}, set()),
    ("line", ("coarse",), {0x16}, {0x03, 0x04}), ("line", (), {0x03}, {0x04})])
def test_an_invented_map_is_built(tmp_path, constants, name, without, has, has_not):
    if name == "full" and "ground" not in without:
        pytest.importorskip("shapely")
    text = osm_disc.build_invented(constants, tmp_path / "a.iso", name, without)
    types = {int(part.split(" x ")[0], 16) for part in text.split(", ")}
    assert types == set(osm_disc.expected_types(name, without)) and has <= types and not has_not & types


def test_a_ban_over_a_tile_edge(constants):
    built = osm_disc.build_map(map_without("ground")[0], constants, osm_disc.PLACE)
    turns = [(built.block_ids[key], turn) for key, street in built.tiles.items() for s in street.tile.segs for turn in s.turns]
    assert sorted(turn[2] for _, turn in turns) == [0, 0, 1, 1, 2, 3]
    assert sorted(turn[2] for own, turn in turns if turn[0] != own) == [0, 1]


def test_level_marks(tmp_path, constants):
    """The words +0x60 to +0x68 of every street tile."""
    for without, value in ((("coarse",), 0x0020C49B), (("coarse", "level-marks"), osm_disc.FALSE_LEVEL)):
        osm_disc.build_invented(constants, tmp_path / "a.iso", "line", without)
        image = osm_disc.IsoImage(str(tmp_path / "a.iso"))
        volume = osm_disc.CarinVolume(image)
        words = {osm_disc.struct.unpack_from(">3I", volume.read_sectors(b.sector, 1), 0x60) for b in volume.walk() if b.type == 0}
        image.close()
        assert words == {(value,) * 3}


def test_the_dense_map():
    ways = {w["tags"].get("name") for w in invented_map.elements(invented_map.DENSE) if w["type"] == "way"}
    assert ways == {None, "Quarry Highway", "Badger Row", "Walrus Way"}


# ---------------------------------------------------------------- the tools
def test_options(tmp_path):
    track = tmp_path / "t"
    assert osm_disc.tool_options(["--expect", "accepted"], track) == ["--pos", "54.0,2.0", "--expect", "accepted"]
    for given in (["--pos", "1,2"], ["--pos=1,2"]):
        assert osm_disc.tool_options(given, track) == given
    assert osm_disc.tool_options(["--track", "TRACK", "--town", "TRACK"], track) == ["--track", str(track), "--town", "TRACK"]


@pytest.mark.parametrize("tool, module", [("unit_disc.py", "unit_disc"), ("drive_route.py", "unit_tool")])
def test_the_code_of_the_tool_is_returned(machine, monkeypatch, constants, tool, module):
    seen = []

    def run(argv):
        track = Path(argv[argv.index("--track") + 1])
        image = next(Path(a) for a in argv if a.endswith(".iso"))
        seen.append((argv[0], image.is_file(), track.read_text().splitlines()))
        return 1

    monkeypatch.setattr(unit_disc, "prepare", lambda work, iso: None)
    monkeypatch.setattr(osm_disc, "donor_constants", lambda donor: constants)
    monkeypatch.setattr(getattr(osm_disc, module), "main", run)
    assert osm_disc.main(["dataset/donor.img", tool, "--track", "TRACK", "--expect", "x"]) == 1
    (first, is_file, track), = seen
    assert is_file and len(track) == len(osm_disc.WAY_TO_WALRUS) and track[-1] == "%.7f,%.7f" % osm_disc.lonlat(30)[::-1]
    assert (first == tool) == (module == "unit_tool")
    assert not list((machine / "work").glob("osm-*"))


# ---------------------------------------------------------------- "drawn"
WIDTH, HEIGHT = 400, 240


def picture(*lines):
    """A frame with lines of pixels between two points."""
    rgb = bytearray(b"\xc0" * (3 * WIDTH * HEIGHT))
    for (xa, ya), (xb, yb) in lines:
        n = max(abs(xa - xb), abs(ya - yb))
        for i in range(n + 1):
            for wide in range(4):
                at = 3 * ((round(ya + (yb - ya) * i / n)) * WIDTH + round(xa + (xb - xa) * i / n) + wide)
                rgb[at:at + 3] = b"\0\0\0"
    return Frame(WIDTH, HEIGHT, True, bytes(rgb))


def views(streets=True, ferret=True, harbour=True, label=True, stray=False):
    pixel = lambda view, street: [osm_disc.pixel(view, osm_disc.CENTRE, *p) for p in osm_disc.line(street)]
    ferrets = [pixel("map_100m", "Ferret Close")] if ferret and streets else []
    x, y = pixel("map_100m", "Zebra Road")[1]
    text = [((x - 20, y - up), (x + 20, y - up)) for up in (4, 6, 8)] if label else []
    strays = [((10, 200), (60, 200))] if stray else []
    p = pixel("map_1km", "Harbour Road")
    roads = [pair for pair in zip(p, p[1:])] if harbour else []
    fine, coarse = picture(*ferrets, *text, *strays), picture(*roads)
    return {name: coarse if name in ("1 km", "2 km", "5 km") else fine for name, _ in osm_disc.VIEWS}


def test_judge():
    plain, renamed, shorter = views(), views(harbour=False, label=False), views(ferret=False)
    assert all(holds for holds, _ in osm_disc.judge(plain, renamed, shorter))
    for others in ((plain, shorter), (renamed, plain), (views(harbour=False, label=False, stray=True), shorter),
                   (renamed, views(ferret=False, stray=True)), (renamed, views(ferret=False, harbour=False))):
        assert not all(holds for holds, _ in osm_disc.judge(plain, *others))


def test_drawn(machine, monkeypatch, constants, capsys):
    monkeypatch.setattr(osm_disc, "donor_constants", lambda donor: constants)
    monkeypatch.setattr(osm_disc, "make_flash", lambda *a: None)
    monkeypatch.setattr(unit_disc, "prepare", lambda work, iso: None)
    pictures = {"plain": views(), "renamed": views(harbour=False, label=False), "shorter": views(ferret=False)}
    for traps, code in ((0, 0), (1, 1)):
        monkeypatch.setattr(osm_disc, "maps", lambda fw, flash, image, log: (pictures[image.stem], traps))
        assert osm_disc.main(["dataset/donor.img", "drawn"]) == code
        assert ("SUMMARY PASS" if code == 0 else "SUMMARY FAIL 1") in capsys.readouterr().out


def ground_views(**less):
    """Pictures of the full map; what is missing in them is False."""
    def box(view, points):
        return [osm_disc.pixel(osm_disc.PIXEL_VIEW[view], osm_disc.CENTRE, *invented_map.lonlat(p)) for p in points]

    out = {}
    for name, _ in osm_disc.ALL_VIEWS:
        lines = [((100, 105), (110, 105))] if less.get("town", True) else []
        if name in osm_disc.PIXEL_VIEW and less.get("park", True):
            (x0, y0), _, (x1, y1), *_ = box(name, invented_map.PARK)
            lines += [((x0, y), (x1 - 3, y)) for y in range(y1, y0)]
        if name == "1 km" and less.get("railway", True):
            points = [(0, box(name, invented_map.RAILWAY)[1][1]), (219, box(name, invented_map.RAILWAY)[1][1])]
            lines += [tuple(points)]
        if name == "1 km" and less.get("name", True):
            (x, y), = box(name, [invented_map.FOXHOLE])
            lines += [((x - 25, y + k), (x + 25, y + k)) for k in (-2, 0, 2, 4)]
        if name == "1 km" and less.get("numbers", True):
            lines += [((20, 60), (40, 60))]
        lines += [((10, 20), (20, 20))] if less.get("stray") else []
        out[name] = picture(*lines)
    return out


def test_judge_ground():
    less = {"town-area": ground_views(town=False), "park": ground_views(park=False), "railway": ground_views(railway=False),
            "map-name": ground_views(name=False), "road-numbers": ground_views(numbers=False)}
    assert tuple(less) == osm_disc.GROUND
    checks = osm_disc.judge_ground(ground_views(), less)
    assert all(holds for holds, _ in checks), checks
    for thing in osm_disc.GROUND:
        assert not all(holds for holds, _ in osm_disc.judge_ground(ground_views(), {**less, thing: ground_views()}))
    for thing in ("park", "railway", "name"):
        key = "map-name" if thing == "name" else thing
        assert not all(holds for holds, _ in osm_disc.judge_ground(ground_views(), {**less, key: ground_views(stray=True, **{thing: False})}))


def test_the_names_are_of_one_length():
    (old, new), = osm_disc.RENAMED["rename"].items()
    assert len(old) == len(new)
