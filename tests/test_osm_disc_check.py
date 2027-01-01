"""evidence/checks/osm_disc.py: arguments, "cannot run", the image it builds, and how it judges pictures.

No disc and no firmware: the donor's constants are made up, and the emulator is replaced where a run is needed. That the
script ends with 77 without the package mk4emu is tested in test_mk4emu_dep.py.
"""
import functools
import hashlib
import heapq
import math
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("mk4emu", reason="needs the package mk4emu: pip install -r tools/unit_emulator/requirements.txt")

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "tools" / "unit_emulator"), str(REPO / "evidence" / "checks")]

import invented_map  # noqa: E402
import osm_disc  # noqa: E402
import slip_roads  # noqa: E402
import unit_disc  # noqa: E402
from mk4emu.unit import Frame  # noqa: E402
from carin.osm.streets import attributes  # noqa: E402
from carin.parser.cf1.tile00 import Tile00  # noqa: E402
from tests.poi_fixture import with_poi_blocks  # noqa: E402
from tests.test_small_disc import made_up_constants  # noqa: E402
from tools.verify import check_osm_disc  # noqa: E402

ACCEPT = ["unit_disc.py", "--expect", "accepted"]
needs_a_table = pytest.mark.skipif(sys.version_info < (3, 11), reason="the table of the points of interest is read with tomllib")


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
                                  ["donor.img", "symbols"], ["donor.img", "--map", "full", "symbols"], ["donor.img", "--map", "points", "--without", "slow", "symbols"],
                                  ["donor.img", "colours"], ["donor.img", "--map", "full", "colours"], ["donor.img", "--map", "classes", "--without", "coarse", "colours"],
                                  ["donor.img", "edges"], ["donor.img", "--map", "edge", "--without", "coarse", "edges"], ["donor.img", "--map", "edge", "colours"],
                                  ["donor.img", "--map", "points", "poi_route.py", "--category", "BANKS"], ["donor.img", "--map", "full"], ["donor.img", "--map", "other", *ACCEPT], ["donor.img", "--without", "park", *ACCEPT],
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
    return with_poi_blocks(made_up_constants(), (11, 12, 14, 20, 22, 23, 37, 39, 41, 44, 46, 47, 48, 51, 57, 61))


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


@needs_a_table
def test_the_ways_round_are_main_roads(tmp_path, constants):
    """FW-0113 compares a slow street with a way round over Guillemot Road, which has no number."""
    osm_disc.build_invented(constants, tmp_path / "a.iso", "points", ["ground"])
    image, found = osm_disc.IsoImage(str(tmp_path / "a.iso")), {}
    volume = osm_disc.CarinVolume(image)
    for sector in [b.sector for b in volume.walk() if b.type == 0x00]:
        tile = Tile00.parse(volume.block(sector).payload, volume.layout, volume.sector_size)
        for s in tile.segs:
            found.setdefault(tile.text(tile.passive[2][s.name][0][1]), set()).add(s.raw[0x10])
    image.close()
    assert (found["guillemot road"], found["harbour road"], found["puffin road"]) == ({3}, {3}, {5})


def digest(built):
    return hashlib.sha256(built.data).hexdigest()[:16]


@needs_a_table
@pytest.mark.parametrize("name, bytes_then", [
    ("full", "6e8b40f71570d207"), ("points", "005c0d457a2bcd66"),
    ("cameras", "f9b44956a7d5f891"), ("line", "68ec1fe90204af4f"), ("dense", "33e255d84e01fdab")])
def test_the_made_up_maps_with_all_old_options(constants, name, bytes_then):
    """--road-tolerance 0 --tertiary all --old-ground. The digests were taken from the code before there were such options (commit 489aaf8).
    All five changed twice since: by the word of the closing segment record of the coarse tiles (`Tile00.build`), and by 1 m in the distance to the
    coarse level at +0x68 of some street tiles, which is measured at the latitude of the tile now (`step_metres`)."""
    pytest.importorskip("shapely")
    from carin.osm.ground import GroundRules
    data = osm_disc.read_extract(invented_map.elements(invented_map.MAPS[name]), osm_disc.poi_table(name), "all")
    built = osm_disc.build_map(data, constants, osm_disc.PLACE, coarse_level=True, ground_rules=GroundRules(old=True), road_tolerance=0)
    assert digest(built) == bytes_then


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


# ---------------------------------------------------------------- "edges"
def test_the_discs_with_a_bridge_on_a_tile_edge(tmp_path, constants):
    """Two roads that do not meet are cut at one point of the edge: in both tiles they have one edge node, or one each."""
    checks = {}
    for name, (shared, ring) in osm_disc.EDGE_DISCS.items():
        path = tmp_path / "a.iso"
        osm_disc.build_invented(constants, path, "edge", shared_cuts=shared)
        assert osm_disc.shared_edge_nodes(path, ring) == (2 if shared else 0)
        assert osm_disc.shared_edge_nodes(path, False) == (2 if shared else 0)              # it changes nothing when it is not asked to
        found = check_osm_disc.check_image(path).kinds()
        checks[name] = {kind: n for kind, n in found.items() if kind not in ("block id", "superblock")}     # those are of the made-up donor
    assert checks == {osm_disc.ONE_EACH: {}, osm_disc.COMES_BACK: {"node chains": 2, "edge nodes": 2, "tile rules": 2}, osm_disc.ONE_FOR_BOTH: {"edge nodes": 2}}


def test_judge_edges():
    round_, short = invented_map.WAY_ROUND, invented_map.SHORT_CUT
    assert round(round_ / 1000) == 89 and round(short / 1000) == 45
    good = {osm_disc.ONE_EACH: 89_000.0, osm_disc.COMES_BACK: None, osm_disc.ONE_FOR_BOTH: 45_000.0}
    holds = lambda **changes: [ok for ok, _ in osm_disc.judge_edges({**good, **{getattr(osm_disc, k): v for k, v in changes.items()}})]
    assert holds() == [True] * 3 == holds(COMES_BACK=61_000.0)
    assert holds(ONE_EACH=45_000.0) == holds(ONE_EACH=None) == [False, True, True]
    assert holds(COMES_BACK=89_000.0) == [True, False, True] and holds(ONE_FOR_BOTH=89_000.0) == holds(ONE_FOR_BOTH=None) == [True, True, False]


# ---------------------------------------------------------------- the maps of invented_map.py
def map_without(*things, invented=invented_map.FULL):
    """The map without these things, and the names of the roads (source, target) of its banned turns."""
    data = osm_disc.leave_out(osm_disc.read_extract(invented_map.elements(invented, [t for t in things if t in invented_map.LEAVE])), things)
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


def test_the_slow_road():
    """The two lengths of the claim: over the slow road, and around it. The slow road is class 5 only with its limit."""
    points = invented_map.POINTS
    around = points._replace(ways=tuple(w for w in points.ways if w[0] != "puffin"))
    for invented, km in ((points, 2.1), (around, 3.4)):
        assert 0 <= km - way(map_without(invented=invented)[0], "Eider Close") / 1000 < 0.3
    for things, road_class in (((), 5), (("slow",), 4)):
        data, _ = map_without(*things, invented=points)
        assert {attributes(r).road_class for r in data.graph.roads if r.name == "Puffin Road"} == {road_class}
        assert 5 not in {attributes(r).road_class for r in data.graph.roads if r.name != "Puffin Road"}


@needs_a_table
def test_the_points(constants):
    """What the claims say about the points: where they are listed, which one is of the country, on which side they lie."""
    table = osm_disc.poi_table("points")
    assert not next(c.on for c in table.categories if c.code == osm_disc.SPEED_CAMERAS) and osm_disc.poi_table("full") is None
    data = osm_disc.read_extract(invented_map.elements(invented_map.POINTS), table)
    pois = {p.name: p for p in osm_disc.build_map(data, constants, osm_disc.PLACE).pois}
    in_town = {(p.town, p.district): set() for p in pois.values()}
    for p in pois.values():
        in_town[p.town, p.district].add(p.name)
    assert in_town["walrusby", ""] == {"bittern", "walrus hospital"} and in_town["testham", "gullwick"] == {"godwit", "gullwick halt"}
    assert [p.name for p in pois.values() if p.national] == ["kraken cave"] and [p.name for p in pois.values() if p.category == 48] == ["testham"]
    assert {name: pois[name].side for name in ("dunlin", "curlew", "avocet", "testham")} == {"dunlin": 0, "curlew": 0, "avocet": 1, "testham": 2}
    more = osm_disc.read_extract(invented_map.elements(invented_map.CAMERAS), osm_disc.poi_table("cameras")).pois.pois
    assert sorted(p.category for p in more) == sorted([28, 28, *(p.category for p in pois.values())])


def test_an_old_python(monkeypatch):
    monkeypatch.setattr(osm_disc.sys, "version_info", (3, 10))
    with pytest.raises(osm_disc.CannotRun, match="3.11"):
        osm_disc.poi_table("points")


def listed(path):
    """The categories in block 0x07."""
    image = osm_disc.IsoImage(str(path))
    data = osm_disc.CarinVolume(image).read_sectors(2, 1)
    image.close()
    start, count = osm_disc.struct.unpack_from(">HH", data, 8)
    return [osm_disc.struct.unpack_from(">H", data, start + 6 * i)[0] for i in range(count)]


@needs_a_table
def test_a_category_taken_off_the_list(tmp_path, constants):
    path = tmp_path / "a.iso"
    osm_disc.build_invented(constants, path, "points", ["ground"])
    everything = listed(path)
    assert {12, 48} <= set(everything) and 28 not in everything
    for thing, code in osm_disc.UNLISTED.items():
        osm_disc.build_invented(constants, path, "points", ["ground", thing])
        assert listed(path) == [c for c in everything if c != code]
    with pytest.raises(osm_disc.NotBuilt, match="not in the list"):
        osm_disc.unlist(path, 12)


@needs_a_table
def test_the_checks_of_the_records(tmp_path, constants):
    """poi_records.py and road_class5.py, which the claims run on the original discs, on a disc of our own, and on the same one damaged."""
    path = tmp_path / "a.iso"
    osm_disc.build_invented(constants, path, "points", ["ground"])
    good = path.read_bytes()

    def run(program, *options):
        done = subprocess.run([sys.executable, str(REPO / "evidence" / "checks" / program), str(path), *options], capture_output=True, text=True)
        assert done.returncode == ("FAIL" in done.stdout), done.stdout + done.stderr
        return done.stdout

    points, roads = ("poi_records.py", "--national", "1", "--stride", "1"), ("road_class5.py", "--stride", "1")
    assert "FAIL" not in run(*points) and "FAIL" not in run(*roads)
    image = osm_disc.IsoImage(str(path))
    volume = osm_disc.CarinVolume(image)
    at = {b.type: (volume.parts[0].lba + b.sector) * 2048 for b in volume.walk()}
    image.close()
    word = lambda where: osm_disc.struct.unpack_from(">H", good, where)[0]
    links, flags = at[0x10] + word(at[0x10] + 8 + 16), at[0x06] + word(at[0x06] + 8)
    towns = at[0x0C] + word(at[0x0C] + 20) + 12 * word(at[0x0C] + 22)
    damage = {"side": [(links + 8 * i + 7, 1 - good[links + 8 * i + 7]) for i in range(word(at[0x10] + 26)) if good[links + 8 * i + 7] < 2],
              "in the lists": [(flags + 15, 1 - good[flags + 15])], "0x0C": [(towns + 11, good[towns + 11] ^ 4)]}
    for what, changes in damage.items():
        data = bytearray(good)
        for where, value in changes:
            data[where] = value
        path.write_bytes(data)
        faults = [line for line in run(*points).splitlines() if line.startswith("FAIL")]
        assert len(faults) == 1 and what in faults[0]


@needs_a_table
@pytest.mark.parametrize("name, without, has, has_not", [
    ("points", (), {0x06, 0x10, 0x11, 0x15}, set()), ("points", ("pois",), {0x04, 0x15}, {0x06, 0x10, 0x11}), ("cameras", ("rings-listed",), {0x06}, set())])
def test_an_invented_map_with_points_is_built(tmp_path, constants, name, without, has, has_not):
    test_an_invented_map_is_built(tmp_path, constants, name, without, has, has_not)


@pytest.mark.parametrize("name, without, has, has_not", [
    ("full", (), {0x03, 0x04, 0x14, 0x15, 0x16, 0x1C, 0x1D, 0x1E}, set()), ("full", ("numbers", "coarse"), {0x15}, {0x03, 0x04}),
    ("full", ("ground",), {0x03, 0x04, 0x16}, {0x15}), ("full", ("park", "railway"), {0x15}, set()),
    ("classes", (), {0x15}, {0x03, 0x04}), ("line", ("coarse",), {0x16}, {0x03, 0x04}), ("line", (), {0x03}, {0x04})])
def test_an_invented_map_is_built(tmp_path, constants, name, without, has, has_not):
    if name not in ("line", "dense") and "ground" not in without:
        pytest.importorskip("shapely")
    text = osm_disc.build_invented(constants, tmp_path / "a.iso", name, without)
    types = {int(part.split(" x ")[0], 16) for part in text.split(", ")}
    assert types == set(osm_disc.expected_types(name, without)) and has <= types and not has_not & types


def test_the_discs_of_the_road_classes(tmp_path, constants):
    """`build_classes` reads back what it wrote; that the classes are the wanted ones is its own check."""
    pytest.importorskip("shapely")
    path, sizes = tmp_path / "a.iso", set()
    for name, (in_tiles, as_lines) in osm_disc.COLOUR_DISCS.items():
        assert "0x15 x " in osm_disc.build_classes(constants, path, in_tiles, as_lines), name
        image = osm_disc.IsoImage(str(path))
        sizes.add(tuple(osm_disc.CarinVolume(image).block(3).payload[0x14:0x28]))
        image.close()
    assert len(sizes) == 1                                                     # the root square: all discs have the same extent
    osm_disc.build_classes(constants, path, (4, 1), (0, None))
    assert osm_disc.classes_of(path) == ({(4, 0), (1, 1)}, {0x16: {0}, 0x15: {0}})


def test_a_disc_with_another_class_is_no_proof(tmp_path, constants, monkeypatch):
    pytest.importorskip("shapely")
    tags = list(invented_map.CLASS_TAGS)
    tags[3] = tags[4]
    monkeypatch.setattr(invented_map, "CLASS_TAGS", tuple(tags))
    with pytest.raises(osm_disc.NotBuilt, match="the disc has streets"):
        osm_disc.build_classes(constants, tmp_path / "a.iso", (3, None), (None, None))


def run_check(program, path, *options):
    """The output of a check that reads a disc."""
    done = subprocess.run([sys.executable, str(REPO / "evidence" / "checks" / program), str(path), *options], capture_output=True, text=True)
    assert done.returncode == ("FAIL" in done.stdout), done.stdout + done.stderr
    return done.stdout


def parallel_roads():
    """A road of each class, 10 km long and 1.1 km apart, joined by a street at their west end."""
    ways = [(f"road {c}", ((0, 1100 * c), (5000, 1100 * c), (10_000, 1100 * c)), {**invented_map.CLASS_TAGS[c], "name": f"Road {chr(97 + c)}"}) for c in range(7)]
    return invented_map.Invented(ways=(*ways, ("joins", tuple((0, 1100 * c) for c in range(7)), invented_map.street("Otter Lane")),
                                       ("land", invented_map._rectangle(-1000, -1000, 11_000, 7600), {"landuse": "residential"})))


def test_the_check_of_the_scale_layers(tmp_path, constants):
    """scale_layers.py on a disc of our own, and on the same one damaged."""
    pytest.importorskip("shapely")
    built = osm_disc.build_map(osm_disc.read_extract(invented_map.elements(parallel_roads())), constants, osm_disc.PLACE, coarse_level=True)
    path = tmp_path / "a.iso"
    path.write_bytes(osm_disc.build_image(built.data, constants, "x", 90_001))
    good = path.read_bytes()
    assert "FAIL" not in run_check("scale_layers.py", path, "roads")
    image = osm_disc.IsoImage(str(path))
    volume = osm_disc.CarinVolume(image)
    categories = {}                                                            # (block type, category of a line): places of its byte
    for block in volume.walk():
        if block.type in (0x16, 0x15):
            at = (volume.parts[0].lba + block.sector) * 2048
            start, count = osm_disc.struct.unpack_from(">HH", good, at + 8)
            for i in range(count):
                categories.setdefault((block.type, good[at + start + 4 * i]), []).append(at + start + 4 * i)
    image.close()
    for block_type in (0x16, 0x15):
        for old, new in ((0x68, 0x69), (0x69, 0x6A), (0x6A, 0x66)):
            data = bytearray(good)
            for where in categories[block_type, old]:
                data[where] = new
            path.write_bytes(data)
            faults = [line for line in run_check("scale_layers.py", path, "roads").splitlines() if line.startswith("FAIL")]
            assert faults and all(f"{block_type:#04x}: " in line for line in faults), (block_type, old)
    path.write_bytes(good)
    assert "FAIL" not in run_check("scale_layers.py", path, "smallest", "--least", "15:5:102e6")     # 12 x 8.6 km
    for wrong in ("15:5:104e6", "15:5:90e6", "15:3:1"):
        assert "FAIL" in run_check("scale_layers.py", path, "smallest", "--least", wrong), wrong


def test_the_check_of_the_slip_roads(tmp_path, constants):
    """A motorway with a road onto it and one off it. The made-up map has too few of them for the whole check."""
    link = {"highway": "motorway_link", "oneway": "yes"}
    roads = invented_map.Invented(ways=(
        ("motorway", ((-2000, 0), (-300, 0), (300, 0), (2000, 0)), {"highway": "motorway", "oneway": "yes"}),
        ("on", ((0, -300), (300, 0)), link), ("off", ((-300, 0), (0, -300)), link), ("street", ((0, -300), (0, -900)), invented_map.street("Otter Lane"))))
    path = tmp_path / "a.iso"
    data = osm_disc.build_database(osm_disc.read_extract(invented_map.elements(roads)).graph, constants, osm_disc.PLACE).data
    path.write_bytes(osm_disc.build_image(data, constants, "x", 90_001))
    image, found = osm_disc.IsoImage(str(path)), {}
    volume = osm_disc.CarinVolume(image)
    for sector in [b.sector for b in volume.walk() if b.type == 0x00]:
        for key, n in slip_roads.at_motorways(Tile00.parse(volume.block(sector).payload, volume.layout, volume.sector_size)).items():
            found[key] = found.get(key, 0) + n
    image.close()
    assert found == {(1, "arrives", 0): 1, (2, "leaves", 0): 1}
    assert "FAIL 1" not in run_check("slip_roads.py", path, "--stride", "1") and "1 of 1 slip roads of form 1" in run_check("slip_roads.py", path, "--stride", "1")


def test_the_check_of_the_chains(tmp_path, constants):
    """road_chains.py on a disc of our own with two roads on one edge node and a roundabout, and on the same one damaged in one place."""
    u16 = lambda data, at: osm_disc.struct.unpack_from(">H", data, at)[0]
    x, y = invented_map.EDGE.ways[-1][1][0]                                   # the end of the trip, in the north
    ring = ((x, y), (x + 60, y + 60), (x, y + 120), (x - 60, y + 60), (x, y))
    roads = invented_map.Invented(ways=(*invented_map.EDGE.ways, ("ring", ring, {"highway": "primary", "junction": "roundabout", "oneway": "yes"})))
    path = tmp_path / "a.iso"
    built = osm_disc.build_map(osm_disc.read_extract(invented_map.elements(roads)), constants, osm_disc.PLACE, coarse_level=True, grid=invented_map.EDGE_GRID,
                               shared_cuts=True)
    path.write_bytes(osm_disc.build_image(built.data, constants, "x", 90_001))
    good = path.read_bytes()

    def faults(*options):
        return [line.split(":")[0] for line in run_check("road_chains.py", path, *options).splitlines() if line.startswith("FAIL")]

    assert faults() == [] and faults("--edge-nodes", "0:1") == ["FAIL 0x00"]
    image, places = osm_disc.IsoImage(str(path)), {}
    volume = osm_disc.CarinVolume(image)
    for block in volume.walk():
        if block.type in (0x00, 0x03):
            at = (volume.parts[0].lba + block.sector) * 2048
            size = 26 if block.type else 32
            (s4, n4), (s5, n5) = ((u16(good, at + 8 + 4 * k), u16(good, at + 10 + 4 * k)) for k in (4, 5))
            places.setdefault(("closing", block.type), at + s4 + size * n4)
            for o in range(at + s5, at + s5 + 8 * n5, 8):
                first = at + u16(good, o + 4)
                link = first + (6 if at + u16(good, first) == o else 8)
                if at + u16(good, link) != first:                              # a node with two segments or more
                    places.setdefault("node", (o, u16(good, link), link))
            for o in range(at + s4, at + s4 + size * n4, size):
                if good[o + 0x11] & 15 == 6:
                    places.setdefault("roundabout", o + 0x0A)
    image.close()
    node, second, link = places["node"]
    damage = {"order": (node + 4, second), "inner nodes": (link, 0), "edge bit": (node + 6, u16(good, node + 6) | 0x2000),
              "roundabouts": (places["roundabout"], u16(good, places["roundabout"]) & 0xFFF0 | 2)}
    for rule, (at, value) in [*damage.items(), ("closing", (places["closing", 0x03], 0)), ("closing", (places["closing", 0x00], 60))]:
        data = bytearray(good)
        osm_disc.struct.pack_into(">H", data, at, value)
        path.write_bytes(data)
        assert faults() == [f"FAIL {rule}"]
    path.write_bytes(good)
    assert osm_disc.shared_edge_nodes(path, True) == 2 and faults() == ["FAIL edge nodes"]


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
    track = {"TRACK": tmp_path / "t", "EASTWARD": tmp_path / "e"}
    assert osm_disc.tool_options(["--expect", "accepted"], track) == ["--pos", "54.0,2.0", "--expect", "accepted"]
    for given in (["--pos", "1,2"], ["--pos=1,2"]):
        assert osm_disc.tool_options(given, track) == given
    assert osm_disc.tool_options(["--track", "TRACK", "--town", "TRACK"], track) == ["--track", str(tmp_path / "t"), "--town", "TRACK"]
    assert osm_disc.tool_options(["--track", "EASTWARD"], track) == ["--track", str(tmp_path / "e")]


@pytest.mark.parametrize("tool, module", [("unit_disc.py", "unit_disc"), ("drive_route.py", "unit_tool"), ("poi_route.py", "unit_tool")])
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


def symbol_views(*symbols, far=False, stray=False):
    """Maps with a square at each of these places, at 100 m where it lies and at 200 m and 500 m somewhere; at 1 km only when `far`."""
    def squares(points):
        return picture(*(((x - 10, y + k), (x + 8, y + k)) for x, y in points for k in range(-10, 11)))

    centre = invented_map.lonlat(osm_disc.LOOK)[::-1]
    here = [osm_disc.pixel("map_100m", centre, *invented_map.lonlat(p)) for p in symbols] + ([(60, 180)] if stray else [])
    some = squares([(30 + 40 * i, 50) for i, _ in enumerate(symbols)])
    return {"1 km": some if far else picture(), "500 m": some, "200 m": some, "100 m": squares(here)}


def test_judge_symbols():
    ring, petrol, camera = osm_disc.RING, osm_disc.DUNLIN, osm_disc.CAMERA
    none, rings = symbol_views(), symbol_views(ring)
    good = {"points": (rings, symbol_views(ring, petrol, far=True)), "none": (none, none), "unlisted": (none, symbol_views(far=True)),
            "cameras": (rings, symbol_views(ring, camera, far=True))}
    checks = osm_disc.judge_symbols(*good.values())
    assert all(holds for holds, _ in checks), checks
    late = {**none, "200 m": picture(((5, 5), (9, 5)))}                        # a street label that comes only after other scales were shown
    assert not all(holds for holds, _ in osm_disc.judge_symbols(*{**good, "unlisted": (none, late)}.values()))
    for rounds in ((none, late), (none, none, late)):
        assert all(holds for holds, _ in osm_disc.judge_symbols(*{**good, "none": rounds, "unlisted": (none, late)}.values()))
        for view in osm_disc.FINE:                                             # a symbol beside the label is still seen
            stray = {**none, **late, view: symbol_views(petrol)[view]}
            assert not all(holds for holds, _ in osm_disc.judge_symbols(*{**good, "none": rounds, "unlisted": (none, stray)}.values())), view
    for name, wrong in (("points", (none, symbol_views(petrol, far=True))), ("points", (rings, rings)), ("points", (rings, symbol_views(ring, petrol, far=True, stray=True))),
                        ("points", (symbol_views(ring, petrol), symbol_views(ring, petrol, far=True))), ("unlisted", (rings, none)), ("unlisted", (none, symbol_views(petrol))),
                        ("cameras", (rings, rings)), ("cameras", (symbol_views(ring, camera), symbol_views(ring, camera))), ("cameras", (rings, symbol_views(ring, petrol)))):
        assert not all(holds for holds, _ in osm_disc.judge_symbols(*{**good, name: wrong}.values())), (name, wrong)


RGB = {"red": b"\xde\0\x10", "yellow": b"\xff\xef\0", "brown": b"\x73\x18\0", "grey": b"\x31\x31\x31"}
WIDTHS = (6, 4, 4, 3, 3, 3, 2, 4)                                              # by class, and of a slip road
COLOURS_BY_CLASS = ("yellow", "red", "yellow", "yellow", "brown", "brown", "grey", "red")


def class_view(road=None, ring=False):
    """A map with the test road of this class (or SLIP), and the ring."""
    rgb = bytearray(b"\x9c\x94\xad" * (WIDTH * HEIGHT))

    def dot(x, y, name):
        rgb[3 * (y * WIDTH + x):3 * (y * WIDTH + x) + 3] = RGB[name]

    if road is not None:
        for x in range(224):
            for i in range(WIDTHS[road]):
                dot(x, 40 + i, "red" if road == 0 and i in (0, WIDTHS[0] - 1) else COLOURS_BY_CLASS[road])
    if ring:
        for p in invented_map.RING_POINTS:
            dot(*osm_disc.pixel("map_100m", osm_disc.CENTRE, *invented_map.lonlat(p)), "red")
    return Frame(WIDTH, HEIGHT, True, bytes(rgb))


def class_views():
    """What the claims say of each of COLOUR_DISCS."""
    out = {}
    for name, ((road, ring), (line, ring_line)) in osm_disc.COLOUR_DISCS.items():
        from_line = line if line in (0, 1, invented_map.SLIP) else None        # at 100 to 500 m
        fine = class_view(from_line if from_line is not None else None if road in (0, 1, invented_map.SLIP) else road, ring_line is not None)
        out[name] = {**dict.fromkeys(osm_disc.FINE, fine), **dict.fromkeys(osm_disc.COARSE_VIEWS, class_view(line, ring_line is not None))}
    return out


def test_judge_colours(monkeypatch):
    for name in ("changed", "cross_section"):                                  # the same few pictures are compared again and again
        monkeypatch.setattr(osm_disc, name, functools.lru_cache(None)(getattr(osm_disc, name)))
    good = class_views()
    for views in good.values():                                                # at 500 m the red edges cannot be told from the rest
        views["500 m"] = Frame(WIDTH, HEIGHT, True, views["500 m"].rgb.replace(RGB["red"] * 224, b"\xbd\x42\x52" * 224) if views["500 m"] == class_view(0) else views["500 m"].rgb)
    checks = osm_disc.judge_colours(good)
    assert all(holds for holds, _ in checks), [text for holds, text in checks if not holds]

    def wrong(name, views, picture):
        return not all(holds for holds, _ in osm_disc.judge_colours({**good, name: {**good[name], **dict.fromkeys(views, picture)}}))

    for c in range(7):
        for other in {*range(7)} - {c} - ({4, 5} if c in (4, 5) else set()):
            for view in ("200 m", "100 m"):
                assert wrong(f"class {c}", (view,), class_view(other)), (c, other, view)
    for view in osm_disc.FINE:
        for name in ("class 0 without a line", "class 1 without a line", "ring without a line"):
            assert wrong(name, (view,), class_view(1, ring=True)), (name, view)
        assert wrong("class 2 without a line", (view,), class_view()) and wrong("class 4 with the line of class 2", (view,), class_view(2))
        assert wrong("class 4 with the line of class 1", (view,), class_view(4)) and wrong("a slip road of class 0", (view,), class_view(0))
        assert wrong("ring", (view,), class_view())
    for view in osm_disc.COARSE_VIEWS:
        assert wrong("class 3", (view,), class_view(3)) and wrong("class 4 with the line of class 2", (view,), class_view(4))
        assert wrong("class 2", (view,), class_view(1)) and wrong("class 1 without a line", (view,), class_view(1))


def test_the_names_are_of_one_length():
    (old, new), = osm_disc.RENAMED["rename"].items()
    assert len(old) == len(new)
