"""tools/build_osm_disc.py: options, what --without leaves, the report and the whole tool, with a made-up network and made-up donor
constants (no disc)."""
import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from carin.osm.extract import read_extract
from carin.osm.jobs import Aside, JobLost, can_share, shared_out
from carin.osm.pois import read_poi_table
from carin.osm.thin import FAR_LINES, FAR_OUTLINES, MINOR_RINGS
from tests.osm_fixture import NODES, elements, lonlat
from tests.poi_fixture import with_poi_blocks
from tests.test_small_disc import made_up_constants
from tools import build_osm_disc as tool

needs_table = pytest.mark.skipif(importlib.util.find_spec("tomllib") is None, reason="the table of points of interest needs Python 3.11")

BOX_QUERY = Path(tool.__file__).with_suffix(".overpassql")


def node(i, xy, **tags):
    lon, lat = lonlat(xy)
    return {"type": "node", "id": i, "lon": lon, "lat": lat, "tags": {k.replace("_", ":"): v for k, v in tags.items()}}


@pytest.fixture()
def extract():
    """The made-up network with two towns, a house, a ban from Apple Lane into Zebra Road, a bollard and a park."""
    out = [e for e in elements() if e["id"] != 4]
    out += [node(4, NODES[4], barrier="bollard"),
            node(50, (1000, 600), place="town", name="Testham"), node(51, (2300, 600), place="town", name="Eastham"),
            node(52, (1030, 115), addr_street="Zebra Road", addr_housenumber="3")]
    corners = {60: (200, 200), 61: (900, 200), 62: (900, 480), 63: (200, 480)}
    out += [node(i, xy) for i, xy in corners.items()]
    out.append({"type": "way", "id": 70, "nodes": [*corners, 60], "tags": {"leisure": "park", "name": "Long Meadow"}})
    members = [("way", 13, "from"), ("node", 2, "via"), ("way", 10, "to")]
    out.append({"type": "relation", "id": 80, "tags": {"type": "restriction", "restriction": "no_left_turn"},
                "members": [{"type": t, "ref": i, "role": role} for t, i, role in members]})
    return out


def test_options():
    base = ["x.json", "--donor", "d.img", "--out", "o.iso"]
    a = tool.parse_args(base + ["--box=-0.1,51.4,0.1,51.5", "--without", "ground", "--without", "numbers", "--centre", "51.4,0.07"])
    assert a.box == (-0.1, 51.4, 0.1, 51.5) and a.without == ["ground", "numbers"] and a.centre == (51.4, 0.07)
    assert a.tertiary == "all" and tool.parse_args(base + ["--tertiary", "numbered"]).tertiary == "numbered"
    assert (a.area_tolerance, a.outline_tolerance, a.small_parks, a.meadows, a.pond, a.old_ground) == (10, None, "usual", "all", 300, False)
    assert (a.far_line_tolerance, a.far_outline_tolerance, a.rings) == (FAR_LINES, FAR_OUTLINES, "all" if MINOR_RINGS else "main")
    assert a.road_tolerance == 2 and tool.parse_args(base + ["--road-tolerance", "0"]).road_tolerance == 0
    for wrong in (["--road-tolerance", "-1"], ["--pond", "-1"], ["--area-tolerance", "nan"], ["--small-parks", "none"], ["--meadows", "few"], ["--tertiary", "some"], ["--box", "0.1,51.4,0,51.5"], ["--without", "roads"], ["--centre", "91,0"], ["--country-code", "xx"]):
        with pytest.raises(SystemExit):
            tool.parse_args(base + wrong)
    with pytest.raises(argparse.ArgumentTypeError):
        tool.box_of("1,2,3")
    far = lambda text: tool.parse_args(base + ["--far-line-tolerance", text]).far_line_tolerance
    assert far("0") == {} and far("15:40,1c:0") == {0x15: 40, 0x14: FAR_LINES[0x14], 0x1D: FAR_LINES[0x1D]}
    assert tool.parse_args(base + ["--far-outline-tolerance", "1E:900"]).far_outline_tolerance == {**FAR_OUTLINES, 0x1E: 900}
    for wrong in ("16:6", "15", "15:-1", "40"):
        with pytest.raises(SystemExit):
            far(wrong)


@needs_table
def test_without_a_feature_the_rest_stays(extract):
    data = read_extract(extract, read_poi_table())
    assert data.rules and data.closed and data.addresses and data.ground and {r.filed.town for r in data.graph.roads if r.filed} == {"Testham", "Eastham"}
    left = {"towns": lambda d: d.centres or any(r.filed for r in d.graph.roads), "numbers": lambda d: d.addresses,
            "restrictions": lambda d: d.rules, "barriers": lambda d: d.closed or d.barriers, "ground": lambda d: d.ground,
            "pois": lambda d: d.pois.pois or d.pois.left_out}
    assert {*left, "coarse", "pedestrian"} == set(tool.FEATURES)
    assert tool.leave_out(data, ("coarse", "pedestrian")) == data                  # one is no input, the other is for `read_extract`
    for feature in left:
        less = tool.leave_out(data, [feature])
        assert {name for name, has in left.items() if not has(less)} == {feature}
        assert [r.key for r in less.graph.roads] == [r.key for r in data.graph.roads]


def test_without_barriers_private_streets_are_ordinary_ones(extract):
    private = [dict(e, tags={**e["tags"], "access": "private"}) if e["id"] == 14 else e for e in extract]
    data = read_extract(private)
    assert {r.way for r in data.graph.roads if r.restricted} == {14}
    assert not any(r.restricted for r in tool.leave_out(data, ["barriers"]).graph.roads)


CD_CATEGORIES = (*range(11, 17), *range(20, 27), *range(29, 34), *range(35, 60), 61)


def run(tmp_path, monkeypatch, capsys, found, *options):
    """Exit code, printed lines, error text; the donor is made up."""
    class Donor:
        def close(self):
            pass

    monkeypatch.setattr(tool, "open_image", lambda path: Donor())
    monkeypatch.setattr(tool, "CarinVolume", lambda image: image)
    monkeypatch.setattr(tool, "read_constants", lambda volume, lon, lat: with_poi_blocks(made_up_constants(), CD_CATEGORIES))
    (tmp_path / "x.json").write_text(json.dumps({"elements": found}))
    code = tool.main([str(tmp_path / "x.json"), "--donor", "d.img", "--out", str(tmp_path / "o" / "map.iso"), "--place", "Testham",
                      "--region", "Nowhere", "--country", "Madeupland", *options])
    said = capsys.readouterr()
    return code, said.out.splitlines(), said.err


def test_the_tool_says_what_it_built(extract, tmp_path, monkeypatch, capsys):
    code, lines, _ = run(tmp_path, monkeypatch, capsys, extract, "--without", "ground", "--without", "pois")
    said = "\n".join(lines)
    assert code == 0 and (tmp_path / "o" / "map.iso").stat().st_size > 300 * 2048
    assert "destinations: testham, nowhere: " in said and "destinations: eastham, nowhere: " in said
    assert "house numbers: 1 segments in 1 streets; " in said and "turn restrictions: 1 no_left_turn; 1 entries on the disc" in said
    assert "barriers on the roads of the map: 1; 6 entries on the disc" in said and "  closed: bollard n4 at " in said
    assert "road classes: " in said
    assert "ground: " not in said and "/CARINDB: " in said and "note: no coarse road level 0x03" in said


def test_pedestrian_streets(extract, tmp_path, monkeypatch, capsys):
    walk = {"type": "way", "id": 75, "nodes": [7, 11], "tags": {"highway": "pedestrian", "name": "Market Row"}}

    def said(elements_, *options):
        code, lines, _ = run(tmp_path, monkeypatch, capsys, elements_, "--without", "ground", "--without", "pois", *options)
        assert code == 0
        return [line for line in lines if "edestrian streets" in line], lines[-1].rpartition(" ")[2]

    (line,), digest = said([*extract, walk])
    assert re.fullmatch(r"pedestrian streets: 0\.8 km in \d segments, 1 names; no route leads through one", line)
    without, plain = said([*extract, walk], "--without", "pedestrian"), said(extract)
    assert without == plain == ([], plain[1]) and digest != plain[1]


def test_the_tolerance_for_roads(extract, tmp_path, monkeypatch, capsys):
    middle = [node(90 + i, (100 + 180 * i, 101 + i)) for i in range(1, 10)]                # nine points on the first line of Zebra Road
    bent = [dict(e, nodes=[1, *range(91, 100), *e["nodes"][1:]]) if (e["type"], e["id"]) == ("way", 10) else e for e in extract] + middle

    def said(*options):
        code, lines, _ = run(tmp_path, monkeypatch, capsys, bent, "--without", "ground", "--without", "pois", *options)
        assert code == 0
        return next(line for line in lines if line.startswith("shape points of the roads: ")).split(",")[0].split()[-3::2]

    (few, whole), (every, same) = said(), said("--road-tolerance", "0")
    assert every == same == whole and int(whole) - int(few) == 9


def test_the_options_for_parks_and_ponds(extract, tmp_path, monkeypatch, capsys):
    pytest.importorskip("shapely")
    corners = {90: (1200, 900), 91: (1220, 900), 92: (1220, 912), 93: (1200, 912)}                 # 16 m by 16 m
    small = [node(i, xy) for i, xy in corners.items()] + [{"type": "way", "id": 95, "nodes": [*corners, 90], "tags": {"natural": "wood"}}]

    def said(*options):
        code, lines, _ = run(tmp_path, monkeypatch, capsys, extract + small, "--without", "pois", *options)
        assert code == 0
        return [line.partition("; ")[0] for line in lines if line.startswith("green areas")]

    assert said() == ["green areas at 1 km and closer: 1", "green areas not drawn: 1 too small"] and said("--old-ground") == []
    rules = []
    monkeypatch.setattr(tool, "build_map", lambda *_, ground_rules, **__: rules.append(ground_rules) or sys.exit(0))
    with pytest.raises(SystemExit):
        said("--area-tolerance", "5", "--outline-tolerance", "0", "--small-parks", "few", "--meadows", "named", "--pond", "600", "--far-line-tolerance", "0", "--far-outline-tolerance", "0",
             "--rings", "main")
    r, = rules
    assert (r.area_tolerance, r.outline_tolerance, r.small_parks, r.meadows, r.pond, r.old) == (5, 0, "few", False, 600, False)
    assert (r.far_lines, r.far_outlines, r.minor_rings) == ({}, {}, False)


@needs_table
def test_the_tool_says_which_tertiary_roads_are_main_roads(extract, tmp_path, monkeypatch, capsys):
    """Apple Lane, 0.8 km, is the one tertiary road of the network, without a number."""
    def said(found, *options):
        code, lines, _ = run(tmp_path, monkeypatch, capsys, found, "--without", "ground", "--without", "pois", *options)
        assert code == 0
        return [line for line in lines if "tertiary" in line]

    minor, main = "0.0 km are main roads, 0.8 km local streets, 0.0 km private or gated", "0.8 km are main roads, 0.0 km local streets, 0.0 km private or gated"
    assert said(extract) == [f"tertiary roads, by the rule 'all': {main}"]
    assert said(extract, "--tertiary", "numbered") == [f"tertiary roads, by the rule 'numbered': {minor}"]
    numbered = [dict(e, tags={**e["tags"], "ref": "C12"}) if (e["type"], e["id"]) == ("way", 13) else e for e in extract]
    assert said(numbered, "--tertiary", "numbered") == [f"tertiary roads, by the rule 'numbered': {main}"]
    assert said([e for e in extract if e["id"] != 13]) == []


def test_the_tool_tells_what_it_changed(extract, tmp_path, monkeypatch, capsys):
    from carin.osm import streets
    from carin.serializer import search
    odd = [dict(e, tags={**e["tags"], "name": "\u6771\u4eac"}) if e["id"] == 14 else e for e in extract]
    monkeypatch.setattr(streets, "MAX_TILE", 800)
    monkeypatch.setattr(search, "MAX_LINKS", 1)
    code, lines, _ = run(tmp_path, monkeypatch, capsys, odd, "--without", "ground", "--without", "pois")
    said = "\n".join(lines)
    assert code == 0 and "note: the streets are dense, so all street tiles are " in said
    assert "note: 1 street names have no letter that the disc can store" in said
    assert "note: zebra road in testham: " in said


def test_the_coarse_level_can_be_left_out(extract, tmp_path, monkeypatch, capsys):
    pytest.importorskip("shapely")
    _, lines, _ = run(tmp_path, monkeypatch, capsys, extract, "--without", "pois")
    assert [line.split(",")[0] for line in lines if "0x03" in line] == ["coarse road level 0x03: 1 tiles"]
    _, lines, _ = run(tmp_path, monkeypatch, capsys, extract, "--without", "pois", "--without", "coarse")
    assert [line.split(",")[0] for line in lines if "0x03" in line] == ["note: no coarse road level 0x03"]


def test_a_map_of_roads_only(tmp_path, monkeypatch, capsys):
    code, lines, _ = run(tmp_path, monkeypatch, capsys, elements(), "--without", "pois")
    assert code == 0 and sum(line.startswith("destinations: ") for line in lines) == 1
    assert not any(line.startswith(("house", "turn", "barriers", "ground")) for line in lines)


@needs_table
def test_the_tool_says_which_points_of_interest_it_took(extract, tmp_path, monkeypatch, capsys):
    more = extract + [node(90, (1000, 480), amenity="pub", name="Bell", brand="Inns"), node(91, (1010, 480), amenity="pub", name="Bell"),
                      node(92, (1200, 480), amenity="fuel", name="Oil", brand="Oil"), node(93, (1300, 480), amenity="fuel", name="Gas", brand="Gas")]
    code, lines, _ = run(tmp_path, monkeypatch, capsys, more, "--without", "ground")
    assert code == 0 and "points of interest: 4 in 3 categories, 0 of them in the lists of the country too" in lines and "  39 PARKS AND GARDENS: 1" in lines
    assert "note: 57 ENTERTAINMENT, mapped twice: n91 is n90" in lines and not any("brand" in line for line in lines)

    fitting = lambda pois, *args: ([p._replace(brand="") for p in pois[1:]], [(pois[0], "there is no room")])
    monkeypatch.setattr("carin.osm.disc.fitting_pois", fitting)
    code, lines, _ = run(tmp_path, monkeypatch, capsys, more, "--without", "ground")
    assert code == 0 and "note: 1 points of interest left out, there is no room" in lines
    assert any(re.fullmatch("note: 1 points of interest in (testham|eastham) have no brand on the disc, since its list of brands is full", line) for line in lines)


def test_without_a_reader_for_the_table(extract, tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "tomllib", None)
    code, _, error = run(tmp_path, monkeypatch, capsys, extract, "--without", "ground")
    assert code == 1 and "need Python 3.11 or newer" in error and "--without pois" in error
    assert run(tmp_path, monkeypatch, capsys, extract, "--without", "ground", "--without", "pois")[0] == 0


@needs_table
def test_the_table_of_points_of_interest(extract, tmp_path, monkeypatch, capsys):
    more = extract + [node(90 + i, (1000 + 10 * i, 480), highway="speed_camera") for i in range(3)]
    _, lines, _ = run(tmp_path, monkeypatch, capsys, more, "--without", "ground")
    assert "note: 28 MILITARY BASE, left out, switched off in the table: 3 (n90, n91, n92)" in lines
    _, lines, _ = run(tmp_path, monkeypatch, capsys, more, "--without", "ground", "--without", "pois", "--poi-table", "not there")
    assert not any("points of interest" in line or "MILITARY" in line for line in lines)

    mine = tmp_path / "mine.toml"
    text = tool.TABLE.read_text(encoding="utf-8")
    mine.write_text(text.replace("on = false", "on = true"), encoding="utf-8")
    code, lines, _ = run(tmp_path, monkeypatch, capsys, more, "--without", "ground", "--poi-table", str(mine))
    assert code == 0 and "  28 MILITARY BASE: 3" in lines
    for old, new, message in (("code = 12", "code = 60", "the donor disc has no category 60 (PETROL STATIONS)"), ("branded", "brand", "unknown key 'brand'")):
        mine.write_text(text.replace(old, new), encoding="utf-8")
        code, _, error = run(tmp_path, monkeypatch, capsys, more, "--without", "ground", "--poi-table", str(mine))
        assert code == 1 and error.startswith("error: ") and error.count("\n") == 1 and message in error


@needs_table
def test_an_extract_without_points_of_interest_is_told(tmp_path, monkeypatch, capsys):
    _, lines, _ = run(tmp_path, monkeypatch, capsys, elements())
    assert [line for line in lines if "points of interest" in line] == [
        "note: there are no points of interest in the extract; the query tools/build_osm_disc.overpassql asks for them"]


def test_errors_are_one_line(extract, tmp_path, monkeypatch, capsys):
    code, _, error = run(tmp_path, monkeypatch, capsys, extract, "--without", "ground", "--without", "pois", "--country-code", "de")
    assert code == 1 and error.startswith("error: ") and error.count("\n") == 1

    def no_shapely(*args, **options):
        raise ModuleNotFoundError("No module named 'shapely'", name="shapely")

    monkeypatch.setattr(tool, "build_map", no_shapely)
    code, _, error = run(tmp_path, monkeypatch, capsys, extract, "--without", "pois")
    assert code == 1 and "--without ground" in error

    def lost(*args, **options):
        raise JobLost("no answer")

    monkeypatch.setattr(tool, "build_map", lost)
    code, _, error = run(tmp_path, monkeypatch, capsys, extract, "--without", "ground", "--without", "pois")
    assert code == 1 and error == "error: no answer\n"


def test_the_query_has_only_the_two_placeholders():
    query = "\n".join(line for line in BOX_QUERY.read_text(encoding="utf-8").splitlines() if not line.startswith("//"))
    query = query.replace("{{box}}", "").replace("{{placebox}}", "")
    assert "{{" not in query and query.count("(") == query.count(")") and "out body" in query


@pytest.mark.skipif(not can_share(), reason="processes are not shared out here")
def test_several_processes_build_the_same_image(extract, tmp_path, monkeypatch, capsys):
    pytest.importorskip("shapely")
    images = []
    for jobs in "1", "2", "5":
        assert run(tmp_path, monkeypatch, capsys, extract, "--without", "pois", "--jobs", jobs)[0] == 0
        images.append((tmp_path / "o" / "map.iso").read_bytes())
    assert images[0] == images[1] == images[2]


@pytest.mark.skipif(not can_share(), reason="processes are not shared out here")
def test_work_that_is_shared_out():
    assert list(shared_out(lambda x: x * x, range(9), 4)) == [x * x for x in range(9)]
    with pytest.raises(ZeroDivisionError):
        list(shared_out(lambda x: 1 // x, [1, 2, 0, 3], 2))
    beside = Aside(lambda: {"a": 1})
    assert beside.result() == beside.result() == {"a": 1}
    with pytest.raises(JobLost, match="exit code 3"):
        Aside(lambda: os._exit(3)).result()
    with pytest.raises(RuntimeError, match="Odd: 1 and 2"):               # its class wants two values, so it cannot be sent as it is
        Aside(lambda: odd(1, 2)).result()


class Odd(Exception):
    def __init__(self, a, b):
        super().__init__(f"{a} and {b}")


def odd(a, b):
    raise Odd(a, b)


ORPHANS = {                              # a program that prints the numbers of the processes it starts, and is killed
    "shared out": """
import os, signal
from {module} import Aside
beside = [Aside(lambda: (time.sleep(1), bytes(1_000_000))[1]) for _ in range(3)]
print(*(getattr(b, "_process", b).process.pid for b in beside), flush=True)
time.sleep(60)""",
    "apart": """
from tools.build_osm_disc import read_apart
read_apart({file!r}, None, None, "all", True)"""}


@pytest.mark.skipif(not can_share(), reason="looks for the processes in /proc")
@pytest.mark.parametrize("kind, module", [("shared out", "carin.osm.jobs"), ("shared out", "tools.verify.check_osm_disc"), ("apart", "")])
def test_no_process_stays_when_the_program_is_killed(tmp_path, kind, module):
    """They would keep their memory, and wait for ever for somebody to read their answers."""
    script, file = tmp_path / "program.py", tmp_path / "map.json"
    os.mkfifo(file)                                                    # who reads it waits for somebody who writes
    script.write_text("import time\nfrom pathlib import *\nif __name__ == '__main__':" + ORPHANS[kind].format(module=module, file=file).replace("\n", "\n    "))
    root = Path(tool.__file__).resolve().parents[1]
    program = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": str(root)})
    if kind == "apart":
        writing = os.open(file, os.O_WRONLY)                           # goes on when the other process has the file open
        others = [p.parent.name for p in Path("/proc").glob("[0-9]*/cmdline") if b"spawn_main" in p.read_bytes() and Path(p.parent, "stat").read_text()
                  .rpartition(")")[2].split()[1] == str(program.pid)]
    else:
        others = program.stdout.readline().split()
    program.kill()
    program.wait()

    def running(pid):
        try:
            return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] != "Z"
        except OSError:
            return False

    until = time.monotonic() + 20
    while any(map(running, others)) and time.monotonic() < until:
        time.sleep(0.1)
    assert others and not any(map(running, others))
    if kind == "apart":
        os.close(writing)


def test_towns_without_a_region_are_told(extract, tmp_path, monkeypatch, capsys):
    _, lines, _ = run(tmp_path, monkeypatch, capsys, extract, "--without", "ground", "--without", "pois")
    assert "note: 2 of 2 towns have no region in the extract and are in Nowhere: Eastham, Testham" in lines


def test_processes_where_there_can_be_none(extract, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(tool, "can_share", lambda: False)
    code, _, error = run(tmp_path, monkeypatch, capsys, extract, "--without", "ground", "--without", "pois", "--jobs", "2")
    assert code == 0 and "--jobs does nothing here" in error
