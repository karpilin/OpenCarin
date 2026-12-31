"""tools/build_osm_disc.py: options, what --without leaves, the report and the whole tool, with a made-up network and made-up donor
constants (no disc)."""
import argparse
import json
from pathlib import Path

import pytest

from carin.osm.extract import read_extract
from tests.osm_fixture import NODES, elements, lonlat
from tests.test_small_disc import made_up_constants
from tools import build_osm_disc as tool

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
    for wrong in (["--box", "0.1,51.4,0,51.5"], ["--without", "roads"], ["--centre", "91,0"], ["--country-code", "xx"]):
        with pytest.raises(SystemExit):
            tool.parse_args(base + wrong)
    with pytest.raises(argparse.ArgumentTypeError):
        tool.box_of("1,2,3")


def test_without_a_feature_the_rest_stays(extract):
    data = read_extract(extract)
    assert data.rules and data.closed and data.addresses and data.ground and {r.filed.town for r in data.graph.roads if r.filed} == {"Testham", "Eastham"}
    left = {"towns": lambda d: d.centres or any(r.filed for r in d.graph.roads), "numbers": lambda d: d.addresses,
            "restrictions": lambda d: d.rules, "barriers": lambda d: d.closed or d.barriers, "ground": lambda d: d.ground}
    assert {*left, "coarse"} == set(tool.FEATURES) and tool.leave_out(data, ("coarse",)) == data             # that one is no input
    for feature in left:
        less = tool.leave_out(data, [feature])
        assert {name for name, has in left.items() if not has(less)} == {feature}
        assert [r.key for r in less.graph.roads] == [r.key for r in data.graph.roads]


def test_without_barriers_private_streets_are_ordinary_ones(extract):
    private = [dict(e, tags={**e["tags"], "access": "private"}) if e["id"] == 14 else e for e in extract]
    data = read_extract(private)
    assert {r.way for r in data.graph.roads if r.restricted} == {14}
    assert not any(r.restricted for r in tool.leave_out(data, ["barriers"]).graph.roads)


def run(tmp_path, monkeypatch, capsys, found, *options):
    """Exit code, printed lines, error text; the donor is made up."""
    class Donor:
        def close(self):
            pass

    monkeypatch.setattr(tool, "open_image", lambda path: Donor())
    monkeypatch.setattr(tool, "CarinVolume", lambda image: image)
    monkeypatch.setattr(tool, "read_constants", lambda volume, lon, lat: made_up_constants())
    (tmp_path / "x.json").write_text(json.dumps({"elements": found}))
    code = tool.main([str(tmp_path / "x.json"), "--donor", "d.img", "--out", str(tmp_path / "o" / "map.iso"), "--place", "Testham",
                      "--region", "Nowhere", "--country", "Madeupland", *options])
    said = capsys.readouterr()
    return code, said.out.splitlines(), said.err


def test_the_tool_says_what_it_built(extract, tmp_path, monkeypatch, capsys):
    code, lines, _ = run(tmp_path, monkeypatch, capsys, extract, "--without", "ground")
    said = "\n".join(lines)
    assert code == 0 and (tmp_path / "o" / "map.iso").stat().st_size > 300 * 2048
    assert "destinations: testham, nowhere: " in said and "destinations: eastham, nowhere: " in said
    assert "house numbers: 1 segments in 1 streets; " in said and "turn restrictions: 1 no_left_turn; 1 entries on the disc" in said
    assert "barriers on the roads of the map: 1; 6 entries on the disc" in said and "  closed: bollard n4 at " in said
    assert "ground: " not in said and "/CARINDB: " in said and "note: no coarse road level 0x03" in said


def test_the_tool_tells_what_it_changed(extract, tmp_path, monkeypatch, capsys):
    from carin.osm import streets
    from carin.serializer import search
    odd = [dict(e, tags={**e["tags"], "name": "\u6771\u4eac"}) if e["id"] == 14 else e for e in extract]
    monkeypatch.setattr(streets, "MAX_TILE", 800)
    monkeypatch.setattr(search, "MAX_LINKS", 1)
    code, lines, _ = run(tmp_path, monkeypatch, capsys, odd, "--without", "ground")
    said = "\n".join(lines)
    assert code == 0 and "note: the streets are dense, so all street tiles are " in said
    assert "note: 1 street names have no letter that the disc can store" in said
    assert "note: zebra road in testham: " in said


def test_the_coarse_level_can_be_left_out(extract, tmp_path, monkeypatch, capsys):
    pytest.importorskip("shapely")
    _, lines, _ = run(tmp_path, monkeypatch, capsys, extract)
    assert [line.split(",")[0] for line in lines if "0x03" in line] == ["coarse road level 0x03: 1 tiles"]
    _, lines, _ = run(tmp_path, monkeypatch, capsys, extract, "--without", "coarse")
    assert [line.split(",")[0] for line in lines if "0x03" in line] == ["note: no coarse road level 0x03"]


def test_a_map_of_roads_only(tmp_path, monkeypatch, capsys):
    code, lines, _ = run(tmp_path, monkeypatch, capsys, elements())
    assert code == 0 and sum(line.startswith("destinations: ") for line in lines) == 1
    assert not any(line.startswith(("house", "turn", "barriers", "ground")) for line in lines)


def test_errors_are_one_line(extract, tmp_path, monkeypatch, capsys):
    code, _, error = run(tmp_path, monkeypatch, capsys, extract, "--without", "ground", "--country-code", "de")
    assert code == 1 and error.startswith("error: ") and error.count("\n") == 1

    def no_shapely(*args, **options):
        raise ModuleNotFoundError("No module named 'shapely'", name="shapely")

    monkeypatch.setattr(tool, "build_map", no_shapely)
    code, _, error = run(tmp_path, monkeypatch, capsys, extract)
    assert code == 1 and "--without ground" in error


def test_the_query_has_only_the_two_placeholders():
    query = "\n".join(line for line in BOX_QUERY.read_text(encoding="utf-8").splitlines() if not line.startswith("//"))
    query = query.replace("{{box}}", "").replace("{{placebox}}", "")
    assert "{{" not in query and query.count("(") == query.count(")") and "out body" in query
