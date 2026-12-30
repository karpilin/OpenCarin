"""tools/unit_emulator: disc_blocks.py and trace_disc.py on synthetic databases and a synthetic system call log.

No firmware, no dataset, no emulator: the log lines are composed here in the format of mk4emu --syscalls.
"""

import csv
import json
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools" / "unit_emulator"
sys.path.insert(0, str(TOOL))

from carin.parser.iso import CARIN_WINDOW, CarinVolume, IsoFile, to_carin  # noqa: E402
import disc_blocks as db  # noqa: E402
import run_disc  # noqa: E402
import trace_disc as td  # noqa: E402
from run_disc import LOADED  # noqa: E402
from unit import EmulatorError, Frame, Read, Unit  # noqa: E402

BOX = (*to_carin(0.0, 51.0), *to_carin(0.5, 51.5))


class FakeImage:
    """The part of IsoImage that CarinVolume and trace_disc use."""

    def __init__(self, files):                                   # path -> (first sector, bytes)
        self.data = {path: data for path, (_, data) in files.items()}
        self.files = {path: IsoFile(path, lba, len(data)) for path, (lba, data) in files.items()}

    def read(self, entry, offset, length):
        return self.data[entry.path][offset:offset + length]

    def close(self):
        pass


def chain(blocks, unit, base=0):
    """[(length, type, body from +8 on)] -> bytes, numbered from `base`."""
    out, sector = b"", base
    for length, block_type, body in blocks:
        out += (struct.pack(">IHBB", sector << 8 | length, block_type, 0, length) + body).ljust(length * unit, b"\0")
        sector += length
    return out


def grid(*cells):
    return struct.pack(f">HHI{len(cells)}I", 0x10, len(cells), 1000, *cells)


def tile(block_type):
    return bytes(db.BOX_OFFSET[block_type] - 8) + struct.pack(">4i", *BOX)


def superblock(size, entries):
    body = bytearray(size - 8)
    struct.pack_into(">HH", body, 0x4C - 8, 0x100, len(entries))
    for i, (block_type, index, first, last) in enumerate(entries):
        struct.pack_into(">HHIII", body, 0x100 - 8 + 16 * i, block_type, 0, index, first, last)
    return bytes(body)


def cd():
    """Unit 2048: 0 superblock, 1 grid, 2 cell, 3-5 and 6-9 tiles of type 16, 10-12 tile of type 00, 13 names."""
    entries = [(0x16, 0x101, 0x303, 0x604), (0x00, 0, 0xA03, 0xA03)]
    data = chain([(1, 0x12, superblock(2048, entries)), (1, 0x08, grid(0, 0x201)), (1, 0x09, b""), (3, 0x16, tile(0x16)),
                  (4, 0x16, tile(0x16)), (3, 0x00, tile(0x00)), (1, 0x0D, b"")], 2048)
    return FakeImage({"/BIBLIOGR": (22, b"CD-ID 1\r"), "/carindb": (395, data)})


def dvd():
    """Unit 512: the superblock declares one unit and takes two; DB_1 starts at block 0x400000."""
    root = struct.pack(">IHBB", 1, 0x12, 0, 0) + superblock(1024, [(0x16, 0x201, 0x40000003, 0x40000304)])
    second = chain([(3, 0x16, tile(0x16)), (4, 0x16, tile(0x16)), (1, 0x18, b"")], 512, CARIN_WINDOW)
    first = root + chain([(1, 0x08, grid(0x301)), (1, 0x09, b""), (6, 0x0E, b"")], 512, 2)
    return FakeImage({"/DB/DB_0": (393, first), "/DB/DB_1": (1000, second)})


def blocks_of(image):
    return db.DiscBlocks(CarinVolume(image, sector_size=2048 if "/carindb" in image.files else None))


def shape(hits):
    return [(h.block.sector, h.block.type, h.first, h.units) for h in hits]


# ---------------------------------------------------------------- sectors to blocks
def test_cd_layout():
    b = blocks_of(cd())
    assert b.unit == 2048
    assert b.units_of(384, 64) == [(0, 14)]
    assert b.units_of(400, 2) == [(5, 2)]
    assert b.units_of(0, 395) == [] and b.units_of(409, 5) == []
    assert shape(b.covering(384, 13)) == [(0, 0x12, 0, 1), (1, 0x08, 0, 1)]
    assert shape(b.covering(399, 4)) == [(3, 0x16, 1, 2), (6, 0x16, 0, 2)]        # starts and ends inside a block
    assert [h.whole for h in b.covering(398, 4)] == [True, False]
    assert shape(b.covering(408, 64)) == [(13, 0x0D, 0, 1)]                       # to the end of the file
    assert db.format_types(b.covering(395, 14)) == "12*1 08*1 09*1 16*2 00*1 0D*1"
    assert b.unit_at("/CARINDB", 3 * 2048) == 3


def test_dvd_layout():
    b = blocks_of(dvd())
    assert b.unit == 512
    assert b.units_of(393, 1) == [(0, 4)]
    assert b.units_of(394, 1000) == [(4, 6), (CARIN_WINDOW, 8)]                   # both files, addresses 0x400000 apart
    assert b.units_of(1001, 1) == [(CARIN_WINDOW + 4, 4)]
    assert shape(b.covering(393, 1)) == [(0, 0x12, 0, 1), (2, 0x08, 0, 1), (3, 0x09, 0, 1)]
    assert shape(b.covering(394, 1)) == [(4, 0x0E, 0, 4)]
    assert shape(b.covering(1001, 1)) == [(CARIN_WINDOW + 3, 0x16, 1, 3), (CARIN_WINDOW + 7, 0x18, 0, 1)]
    assert b.unit_at("/DB/DB_1", 1024) == CARIN_WINDOW + 2
    with pytest.raises(ValueError):
        b.unit_at("/CARINET", 0)


def test_data_that_look_like_a_header_are_no_block():
    body = bytearray(3 * 2048 - 8)
    struct.pack_into(">IHBB", body, 2048 - 8, 2 << 8 | 7, 0x0E, 0, 7)            # in unit 2: "block 2, 7 units"
    data = chain([(1, 0x12, superblock(2048, [])), (3, 0x0C, bytes(body)), (2, 0x0D, b""), (9, 0x0F, b"")], 2048)
    b = blocks_of(FakeImage({"/carindb": (100, data)}))
    assert shape(b.covering(102, 3)) == [(1, 0x0C, 1, 2), (4, 0x0D, 0, 1)]


def test_a_header_without_a_length_is_none():
    data = chain([(1, 0x12, superblock(2048, [])), (1, 0x0D, b"")], 2048) + struct.pack(">IHBB", 2 << 8, 0x0D, 0, 0).ljust(2048, b"\0")
    b = blocks_of(FakeImage({"/carindb": (100, data)}))
    assert [h is not None for h in b._headers(0, 3)] == [True, True, False]


def test_lookup_that_starts_inside_a_block():
    """The look back from unit 340 begins at unit 85, inside a block of 255 units whose data hold false headers."""
    def body(units, *headers):
        data = bytearray(units * 2048 - 8)
        for unit, number, length in headers:
            struct.pack_into(">IHBB", data, unit * 2048 - 8, number << 8 | length, 0x0F, 0, length)
        return bytes(data)

    first = body(255, (200 - 1, 200, 80), (230 - 1, 5, 60))       # right number, but no header at its end; wrong number
    second = body(100, (290 - 256, 7, 66))                        # wrong number; the one at 230 would end here
    data = chain([(1, 0x12, superblock(2048, [])), (255, 0x0C, first), (100, 0x0E, second), (3, 0x0D, b"")], 2048)
    b = blocks_of(FakeImage({"/carindb": (100, data)}))
    assert shape(b.blocks_in(340, 17)) == [(256, 0x0E, 84, 16), (356, 0x0D, 0, 1)]
    assert shape(b.blocks_in(255, 1)) == [(1, 0x0C, 254, 1)]      # the last unit of the longest possible block


def test_grid_in_two_blocks_and_packed_tile():
    root = superblock(2048, [(0x15, 0x101, 0x501, 0x501)])
    b = blocks_of(FakeImage({"/carindb": (100, chain([(1, 0x12, root), (1, 0x08, grid(0x301)), (1, 0x08, grid(0, 0x401)), (1, 0x09, b""),
                                                      (1, 0x09, b""), (1, 0x15, b"")], 2048))}))
    assert [b.layer_type(db.Block(n, 1, t, 0)) for n, t in ((1, 8), (2, 8), (3, 9), (4, 9))] == [0x15] * 4
    packed = db.Block(5, 1, 0x15, 2)
    b.volume.block = lambda sector: SimpleNamespace(data=bytes(8) + tile(0x15))
    assert b.box(packed) == BOX and b.box(packed._replace(comp=0)) is None
    b.volume.block = lambda sector: SimpleNamespace(data=None)
    assert b.box(packed) is None


def test_attribution():
    b = blocks_of(cd())
    one = {h.block.sector: h.block for h in b.covering(395, 14)}
    assert b.block_map[0x16] == db.MapEntry(0x16, 0x101, 0x303, 0x604)
    assert {n: b.layer_type(one[n]) for n in one} == {0: None, 1: 0x16, 2: 0x16, 3: 0x16, 6: 0x16, 10: 0x00, 13: None}
    assert [b.in_block_map(one[n]) for n in (3, 10, 13)] == [True, True, None]
    assert b.box(one[3]) == b.box(one[10]) == BOX and b.box(one[13]) is None
    assert b.holds(one[3], (51.2, 0.1)) is True and b.holds(one[3], (51.6, 0.1)) is False and b.holds(one[0], (51, 0)) is None
    corners = [(51.0, 0.0), (51.5, 0.2), (51.2, 0.5)]            # south-west belongs to the tile, north and east edge do not
    assert [b.holds(one[3], p) for p in corners] == [True, False, False]
    assert 0 not in b._layers()                                  # an empty cell of the grid is no block
    assert b.area(one[3]) == "51.000,0.000..51.500,0.500"
    assert blocks_of(dvd()).layer_type(db.Block(3, 1, 0x09, 0)) == 0x16
    with pytest.raises(ValueError, match="BLOCK_MAP"):
        db.parse_block_map(bytes(0x4C) + b"\x01\x00\x00\x02")


# ---------------------------------------------------------------- phases
def test_phases():
    marks = [("menu", 100.0), ("navigation", 200.0), ("map", 300.0)]
    assert [td.phase_of(t, marks) for t in (0, 100, 100.5, 200.1, 300, 301)] == ["menu", "menu", "navigation", "map", "map", "later"]


def test_steps():
    class Recorder:
        def __init__(self):
            self.calls = []

        def __getattr__(self, name):
            return lambda *a: self.calls.append((name, *a))

    unit = Recorder()
    for text in ("scale:-2", "drive:50:90:1.5", "wait:20"):
        name, action = td.parse_step(text)
        assert name == text
        action(unit)
    assert unit.calls == [("push",), ("right", 3), ("push",), ("turn", -2), ("run", 15000), ("command", "H 90"),
                          ("command", "V 50"), ("run", 1500), ("command", "V 0"), ("run", 1000), ("run", 20)]
    for text in ("scale:0", "scale:x", "scale:1.5", "scale", "drive:50:90", "drive:50:360:1", "wait:-1", "wait:0.1", "fly:1",
                 "scale:inf", "scale:nan", "drive:inf:0:1", "drive:50:nan:1", "drive:50:0:inf", "wait:inf"):
        with pytest.raises(td.argparse.ArgumentTypeError):
            td.parse_step(text)


def test_open_map_is_that_of_unit():
    """The same keys and times as Unit.open_map, with the mark after the scrolling and before the push."""
    class Recorder:
        def __init__(self):
            self.calls = []

        def __getattr__(self, name):
            return lambda *a, **k: self.calls.append((name, a, k))

    ours, theirs = Recorder(), Recorder()
    td.open_map(ours, lambda: ours.calls.append("listed"))
    Unit.open_map(theirs)
    at = ours.calls.index("listed")
    assert ours.calls[at - 1][0] == "settle" and ours.calls[at + 1][0] == "push"
    assert [c for c in ours.calls if c != "listed"] == theirs.calls


# ---------------------------------------------------------------- the system call log
CODES = {"OPEN": 0x9F, "CLOSE": 0x98, "READ": 0xA0, "SEEK": 0xA2}


def call(ms, name, *words, process="db_bh_read", text="", result="ok"):
    """The two lines of a call as mk4emu writes them; result=None: it has not returned."""
    block = [CODES[name] << 16 | 1, 0, 0x18, *words]
    block += [0] * (8 - len(block))
    line = "%.3f 15 %-12s I_%s%s  [%s] at 02312708 %s+0xc624 ra 02312a50 %s+0xc978\n" % (
        ms, process, name, text, " ".join("%08x" % w for w in block), process, process)
    return line + ("" if result is None else "%.3f 15 %-12s I_%s -> %s  (0.021 ms)\n" % (ms + 0.021, process, name, result))


def opened(ms, path, number, **more):
    return call(ms, "OPEN", 0x1234, text=f" '/c0/_129_{path}'", result="ok +12=00c241a1 +20=%08x" % number if number else "error 000:216", **more)


def test_requests_from_the_log():
    log = opened(1, "/cd/DB", None) + opened(2, "/cd/carindb", 6)                # the first open fails
    log += call(3, "READ", 6, 0x9000, 24, text=" path 6, 24 bytes") + call(3.5, "READ", 6, 0x9000, 99, process="dbd")
    log += opened(4, "/cd/BIBLIOGR", 7) + call(5, "READ", 7, 0x9000, 1) + call(6, "READ", 7, 0x9000, 1) + call(7, "READ", 7, 0x9000, 1)
    log += call(8, "SEEK", 6, 0x2000) + call(9, "READ", 6, 0x9000, 2048) + call(10, "READ", 6, 0x9000, 2048)
    log += call(11, "CLOSE", 7) + opened(12, "/pipe/x", 7) + call(13, "READ", 7, 0x9000, 16) + "no such line\n"
    log += opened(13.5, "/cd@", 8) + call(14, "SEEK", 8, 0) + call(15, "READ", 8, 0x9000, 2048) + call(16, "READ", 3, 0x9000, 5)
    assert list(td.parse_requests(log.splitlines(True))) == [
        td.Request(3.0, "/carindb", 0, 24), td.Request(5.0, "/BIBLIOGR", 0, 3), td.Request(9.0, "/carindb", 0x2000, 2048),
        td.Request(10.0, "/carindb", 0x2800, 2048)]
    assert list(td.parse_requests([])) == []


def test_the_place_in_a_file_follows_what_was_read():
    """A read that got less than it asked for, one that failed, and one that never returned."""
    log = opened(1, "/cd/carindb", 5) + call(2, "READ", 5, 0x9000, 2048, result="ok +20=00000200") + call(3, "READ", 5, 0x9000, 4096, result="error 000:244")
    log += call(4, "READ", 5, 0x9000, 512) + call(5, "READ", 5, 0x9000, 8, result=None)
    assert [(q.offset, q.length) for q in td.parse_requests(log.splitlines(True))] == [(0, 2048), (512, 4096), (512, 512), (1024, 8)]


def test_lines_as_they_stand_in_a_log():
    """A path number that was in the block before the call is not listed as changed; calls of drivers do not count."""
    log = """5990.429 15 db_bh_read   I_OPEN '/c0/_129_/cd/DB/DB_1'  [009f0001 00c24290 00000018 00c242c0 00010000 00000006 0230e0c8 01a47f00] at 023126fc db_bh_read+0xc624 ra 023129b4 db_bh_read+0xc8dc
5990.500 15 db_bh_read   (system state) I_READ path 6, 9 bytes  [00a00001 00000000 00000018 00000006 00c24140 00000009 0230e0c8 00c24188] at 801a1cdc fm_xcd+0x8fe4 ra 801a1d64 fm_xcd+0x906c
5990.860 15 db_bh_read   I_OPEN -> ok +12=00c242c9  (0.431 ms)
5990.863 15 db_bh_read   I_SEEK path 6 to 1536  [00a20001 00000000 00000014 00000006 00000600 00000073 0230e0c8 00c24178] at 023126fc db_bh_read+0xc624 ra 02312c34 db_bh_read+0xcb5c
5990.872 15 db_bh_read   I_SEEK -> ok  (0.010 ms)
5990.874 15 db_bh_read   I_READ path 6, 512 bytes  [00a00001 00000000 00000018 00000006 00c24140 00000200 0230e0c8 00c24188] at 023126fc db_bh_read+0xc624 ra 02312a50 db_bh_read+0xc978
5990.987 15 db_bh_read   I_READ -> ok  (0.113 ms)
""".splitlines(True)
    assert list(td.parse_requests(log)) == [td.Request(5990.874, "/DB/DB_1", 0x600, 512)]


def test_another_process_that_opens_the_database_is_named():
    log = opened(1, "/cd/carindb", 5) + opened(2, "/cd/CARINDB", 5, process="dbd") + opened(3, "/cd/BIBLIOGR", 6, process="dbq") + "x\n"
    assert td.other_readers(log.splitlines(True)) == ["dbd"] and td.other_readers([]) == []


def test_resolve():
    blocks, files, _, _, _ = sample()
    inside = td.Request(10.0, "/carindb", 3 * 2048 + 1000, 2 * 2048)            # touches three units
    (d,) = td.resolve([inside], [Read(11.0, 395, 3)], files, blocks)             # the drive read blocks 0 to 2 only
    assert shape(d.hits) == [(3, 0x16, 0, 3)] and d.read is False
    assert [td.resolve([inside], [Read(11.0, lba, 1)], files, blocks)[0].read for lba in (397, 398, 400, 401)] == [False, True, True, False]


def test_summary_with_a_block_unit_of_512():
    s = td.summarize_reads([Read(1.0, 394, 1), Read(2.0, 1000, 2)], [("menu", 5.0)], blocks_of(dvd()))
    assert [(t["type"][:2], t["blocks"], t["sectors"]) for t in s["types"]] == [("0E", 1, 1.0), ("16", 2, 1.75), ("18", 1, 0.25)]


# ---------------------------------------------------------------- CSV files and summary
def sample():
    image = cd()
    files = td.DiscFiles((f.path, f.lba, f.size) for f in image.files.values())
    reads = [Read(5.0, 16, 48), Read(50.0, 384, 64), Read(150.0, 400, 2)]
    requests = [td.Request(4.0, "/BIBLIOGR", 0, 8), td.Request(49.0, "/carindb", 0, 2048), td.Request(60.0, "/carindb", 2048, 4096),
                td.Request(140.0, "/CARINDB", 6 * 2048, 7 * 2048)]
    return blocks_of(image), files, reads, [("menu", 100.0), ("map", 200.0)], requests


def test_csv_files(tmp_path):
    blocks, files, reads, marks, requests = sample()
    td.write_blocks(tmp_path / "blocks.csv", reads, marks, files, blocks)
    assert (tmp_path / "blocks.csv").read_text().splitlines() == [
        "ms,phase,lba,count,file,block,blocks,types", "5.000,menu,16,48,(no file),,0,",
        "50.000,menu,384,64,/carindb,0,7,12*1 08*1 09*1 16*2 00*1 0D*1", "150.000,map,400,2,/carindb,3,2,16*2"]
    demands = td.resolve(requests, reads, files, blocks)
    assert [d.read for d in demands] == [True, True, False, True]
    td.write_demand(tmp_path / "demand.csv", demands, marks, blocks, (51.2, 0.1))
    with open(tmp_path / "demand.csv", newline="") as f:
        rows = list(csv.DictReader(f))
    assert [(r["request"], r["phase"], r["read"], r["block"], r["type"], r["units"], r["layer"], r["start_position"]) for r in rows] == [
        ("0", "menu", "1", "", "", "", "", ""), ("1", "menu", "1", "0", "12", "1", "", ""), ("2", "menu", "0", "1", "08", "1", "16", ""),
        ("2", "menu", "0", "2", "09", "1", "16", ""), ("3", "map", "1", "6", "16", "4", "16", "1"), ("3", "map", "1", "10", "00", "3", "00", "1")]


def test_summary(capsys):
    blocks, files, reads, marks, requests = sample()
    s = td.summarize_reads(reads, marks, blocks)
    assert (s["reads"], s["sectors"], s["by_phase"]) == (3, 114, {"menu": {"reads": 2, "sectors": 112}, "map": {"reads": 1, "sectors": 2}})
    assert [t["type"][:2] for t in s["types"]] == ["12", "08", "09", "16", "00", "0D"]
    assert s["types"][3] == {"type": "16 area/line layer 16", "first_ms": 50.0, "phase": "menu", "blocks": 2, "sectors": 9.0}
    d = td.summarize_demand(td.resolve(requests, reads, files, blocks), marks, blocks)
    assert (d["requests"], d["requests_that_read"], d["bytes"], d["distinct_blocks"], d["distinct_bytes"]) == (3, 2, 20480, 5, 20480)
    assert [(t["type"][:2], t["layer"], t["phase"]) for t in d["types"]] == [
        ("12", None, "menu"), ("08", "16", "menu"), ("09", "16", "menu"), ("16", "16", "map"), ("00", "00", "map")]
    looks = [td.Request(1.0, "/carindb", 0, 24), td.Request(2.0, "/carindb", 0, 4096), td.Request(3.0, "/carindb", 3 * 2048, 4 * 2048)]
    few = td.summarize_demand(td.resolve(looks, reads, files, blocks), marks, blocks)     # a header, the superblock, 3-5 and part of 6
    assert (few["header_looks"], few["distinct_blocks"], few["by_phase"]["menu"]["types"]) == (1, 2, "12*1 16*1")
    assert {name: p["requests_that_read"] for name, p in d["by_phase"].items()} == {"menu": 1, "map": 1}
    assert [d["by_phase"][name]["requests"] for name in ("menu", "map")] == [2, 1]
    result = {"disc": "x.img", "disc_state": "accepted", "unit": 2048, "reads": s, "demand": d, "read_errors": 0, "missing_sectors": 0}
    td.print_summary(result)
    out = capsys.readouterr().out
    assert "08 layer grid of 16" in out and "ERRORS" not in out and "shorter" not in out
    td.print_summary({**result, "read_errors": 33, "missing_sectors": 9})
    out = capsys.readouterr().out
    assert "33 READ ERRORS" in out and "9 sectors shorter" in out


def test_unasked_patch():
    blocks, files, reads, marks, requests = sample()
    demands = td.resolve(requests[:3], reads, files, blocks)     # asked for: blocks 0, 1 and 2
    assert td.unasked_patch(reads, demands, blocks) == [((395 + n) * 2048, bytes(2048)) for n in range(3, 14)]
    long = td.resolve([td.Request(1.0, "/carindb", 6 * 2048, 4 * 2048)], reads, files, blocks)      # a block of 4 units
    assert [offset // 2048 - 395 for offset, _ in td.unasked_patch(reads, long, blocks)] == [0, 1, 2, 3, 4, 5, 10, 11, 12, 13]
    blocks = blocks_of(dvd())
    files = td.DiscFiles((f.path, f.lba, f.size) for f in dvd().files.values())
    demands = td.resolve([td.Request(1.0, "/DB/DB_0", 0, 512)], [], files, blocks)
    assert td.unasked_patch([Read(1.0, 393, 1), Read(2.0, 1001, 1)], demands, blocks) == [
        (393 * 2048 + 512 * n, bytes(512)) for n in (2, 3)] + [(1001 * 2048 + 512 * n, bytes(512)) for n in range(4)]


def test_expect():
    assert td.parse_expect("map=12 0b") == ("map", ["12", "0B"]) and td.parse_expect("2=") == ("2", [])
    for text in ("map", "0=12", "map=1", "map=12,07", "x=12", "map=1207"):
        with pytest.raises(td.argparse.ArgumentTypeError):
            td.parse_expect(text)
    demand = {"types": [{"type": "08 layer grid", "phase": "menu"}, {"type": "08 layer grid", "phase": "list"}, {"type": "15 x", "phase": "1 scale:1"}],
              "by_phase": {"menu": {"types": "08*2"}, "10 wait:5": {"types": ""}, "1 scale:1": {"types": "08*1 15*3"}}}
    assert [td.types_asked(demand, w) for w in ("map", "1", "10")] == [["08", "08"], ["08", "15"], []]


@pytest.fixture
def image(tmp_path, monkeypatch):
    path = tmp_path / "x.img"
    path.write_bytes(b"")
    monkeypatch.setattr(db.DiscBlocks, "open", classmethod(lambda cls, path: blocks_of(cd())))
    monkeypatch.setattr(td, "missing_sectors", lambda path, image: 0)
    monkeypatch.setenv("OCUE_WORK", str(tmp_path / "work"))
    return path


def test_from_a_directory_of_run_disc(tmp_path, image, capsys):
    folder = tmp_path / "run"
    folder.mkdir()
    (folder / "reads.csv").write_text("ms,lba,count,file,offset,files\n50.000,384,64,/carindb,0,x\n120.500,400,2,/carindb,5,x\n")
    result = {"disc": "x.img", "position": [51.2, 0.1], "disc_state": "accepted", "patches": [], "read_errors": 0, "emulated_ms": {"menu": 100, "navigation": 110, "map": 120}}
    (folder / "result.json").write_text(json.dumps(result))
    assert td.main([str(image), "--run", str(folder)]) == 0
    trace = json.loads((folder / "trace.json").read_text())
    assert trace["reads"]["by_phase"]["later"] == {"reads": 1, "sectors": 2} and "demand" not in trace
    assert [name for name, _ in trace["phases"]] == ["menu", "navigation", "list+map"]
    first = (folder / "blocks.csv").read_bytes()
    assert td.main([str(image), "--run", str(folder)]) == 0 and (folder / "blocks.csv").read_bytes() == first
    for option in (["--step", "wait:5"], ["--expect", "map=12"]):
        with pytest.raises(SystemExit, match="2"):
            td.main([str(image), "--run", str(folder), *option])
    (folder / "result.json").write_text(json.dumps({**result, "patches": ["p3.txt"]}))      # the image has other blocks than the unit got
    assert td.main([str(image), "--run", str(folder)]) == 1 and "patches (p3.txt)" in capsys.readouterr().err
    assert (folder / "blocks.csv").read_bytes() == first
    (folder / "result.json").write_text(json.dumps({**result, "disc_state": "refused"}))
    assert td.main([str(image), "--run", str(folder)]) == 4
    assert "disc: refused" in capsys.readouterr().out


def test_a_wrong_call_keeps_the_files_of_an_earlier_one(tmp_path, image, monkeypatch, capsys):
    folder = tmp_path / "trace"
    folder.mkdir()
    for name in td.OUTPUTS:
        (folder / name).write_text("precious")
    assert td.main([str(image), "--run", str(folder)]) == 1                      # a directory of trace_disc.py
    (folder / "result.json").write_text('{"disc": "x.img"}')
    (tmp_path / "other.img").write_bytes(b"")
    assert td.main([str(tmp_path / "other.img"), "--run", str(folder)]) == 1     # a run with another disc
    assert "is a run with x.img" in capsys.readouterr().err
    assert td.main([str(image), "--run", str(tmp_path / "none")]) == 1 and not (tmp_path / "none").exists()

    def cut_off(cls, path):
        raise struct.error("unpack_from requires a buffer")

    monkeypatch.setattr(db.DiscBlocks, "open", classmethod(cut_off))
    assert td.main([str(image), "--out", str(folder)]) == 1
    assert "error: unpack_from" in capsys.readouterr().err
    assert [(folder / name).read_text() for name in td.OUTPUTS] == ["precious"] * 3


def test_exit_codes_of_a_run(tmp_path, image, monkeypatch, capsys):
    out, patch = tmp_path / "out", tmp_path / "new" / "patch.txt"        # the directory of the patch is made as well
    marks = [("menu", 100.0), ("navigation", 110.0), ("list", 120.0), ("map", 130.0), ("1 wait:5", 200.0)]
    requests = [td.Request(49.0, "/carindb", 0, 2048), td.Request(55.0, "/carindb", 2048, 2048), td.Request(140.0, "/carindb", 3 * 2048, 3 * 2048)]
    state, errors = ["accepted"], [0]
    monkeypatch.setattr(td, "run", lambda *a: ([Read(50.0, 384, 64)], marks, requests,
                                               {"disc_state": state[0], "map_drawn": True, "read_errors": errors[0]}))
    call = [str(image), "--out", str(out), "--step", "wait:5", "--unasked-patch", str(patch)]
    assert td.main([*call, "--expect", "map=12 08", "--expect", "1=16"]) == 0 and patch.exists()
    (out / "step9.png").write_bytes(b"old")
    assert td.main([*call, "--expect", "map=12 07"]) == 7
    assert "expected 12 07; found 12 08" in capsys.readouterr().err and not (out / "step9.png").exists()
    assert td.main([*call, "--expect", "map=08 12"]) == 7                        # the order counts
    errors[0] = 33                                                               # a damaged image proves nothing
    assert td.main(call) == 0 and td.main([*call, "--expect", "map=12 08"]) == 1 and "damaged" in capsys.readouterr().err
    assert json.loads((out / "trace.json").read_text())["read_errors"] == 33
    errors[0] = 0
    monkeypatch.setattr(td, "missing_sectors", lambda path, image: 5)
    assert td.main([*call, "--expect", "map=12 08"]) == 1
    monkeypatch.setattr(td, "missing_sectors", lambda path, image: 0)
    with pytest.raises(SystemExit, match="2"):
        td.main([*call, "--expect", "2=16"])
    for state[0], code in (("refused", 4), ("no-disc", 3), ("unclear", 6)):
        assert td.main([*call, "--expect", "map=12 08"]) == code and not patch.exists()

    def broken(*a):
        raise EmulatorError("stopped")

    monkeypatch.setattr(td, "run", broken)
    assert td.main(call) == 1 and not (out / "trace.json").exists()              # nothing old looks like a result of this run


class ScriptedUnit:
    """Stands in for unit.Unit in td.run: a clock, a picture that differs at every moment, and the system call log."""
    page, silent, resets_at = b"list", False, None

    def __init__(self, fw, flash, disc, gps, log_dir, extra):
        assert extra[2:] == ["--syscalls-only", "I_OPEN,I_CLOSE,I_READ,I_SEEK"]
        (log_dir / "console.txt").write_text("boot\nTrap #0004(x)\n")
        self.resets = 0
        self.ms, self.log, self.started = 0.0, Path(extra[extra.index("--syscalls") + 1]), (fw, flash, disc, gps, log_dir)
        self.keys = []
        type(self).last = self

    def __enter__(self):
        return self

    def __exit__(self, *exc):                                    # the log is complete only when the emulator has ended
        self.log.write_text("" if self.silent else opened(1, "/cd/carindb", 6) + call(2, "READ", 6, 0x9000, 2048))

    def run(self, ms):
        self.ms += ms
        if self.resets_at and self.ms >= self.resets_at:
            self.resets += 1
            raise EmulatorError("the machine stopped: firmware-reset")

    def turn(self, n=1):
        self.keys.append(n)

    right = turn

    def left(self):
        self.turn(-1)

    def push(self):
        self.keys.append("push")

    def settle(self, **timing):
        self.ms += 10
        return self.frame()

    def boot_to_menu(self):
        self.ms = 100.0

    def open_navigation(self):
        self.ms = 200.0
        return Frame(1, 1, True, self.page)

    def frame(self):
        return Frame(300, 240, True, struct.pack(">I", int(self.ms)).ljust(3 * 300 * 240, b"\1"))

    def status(self):
        return {"drive": LOADED, "read_errors": 4}

    def reads(self):
        return [Read(150.0, 384, 64)]


@pytest.mark.parametrize("keep_log", [False, True])
@pytest.mark.parametrize("page, state", [(b"list", "accepted"), (b"no!", "refused")])
def test_the_run_itself(tmp_path, monkeypatch, page, state, keep_log):
    def digest(text):
        return Frame(1, 1, True, text).sha256

    monkeypatch.setattr(td, "extract", lambda work, iso: "fw")
    monkeypatch.setattr(td, "make_flash", lambda *a: "flash")
    monkeypatch.setattr(td, "controls", lambda *a: {"refused": digest(b"no!"), "no-disc": digest(b"none")})
    monkeypatch.setattr(td, "Unit", ScriptedUnit)
    monkeypatch.setattr(ScriptedUnit, "page", page)
    files = td.DiscFiles((f.path, f.lba, f.size) for f in cd().files.values())
    reads, marks, requests, more = td.run(Path("x.img"), files, tmp_path, Path("iso"), "en", (51.0, 0.0), tmp_path / "out",
                                          [td.parse_step("wait:7"), td.parse_step("wait:9")], keep_log)
    unit = ScriptedUnit.last
    assert unit.started == ("fw", "flash", Path("x.img"), (51.0, 0.0), tmp_path / "out" / "log")
    assert requests == [td.Request(2.0, "/carindb", 0, 2048)] and reads == [Read(150.0, 384, 64)]
    assert more["traps"] == 1 and more["other_readers"] == []
    assert more["disc_state"] == state and more["read_errors"] == 4 and unit.log.exists() == keep_log
    start = [("menu", 100.0), ("navigation", 200.0)]
    pictures = {p.stem for p in (tmp_path / "out").glob("*.png")}
    if state == "accepted":
        assert marks == start + [("list", 210.0), ("map", 5220.0), ("1 wait:7", 5227.0), ("2 wait:9", 5236.0)]
        assert pictures == {"menu", "navigation", "list", "map", "step1", "step2"} and len(set(more["frames"].values())) == 6
        assert unit.keys == [12, -1, "push"]
    else:
        assert marks == start and pictures == set(more["frames"]) == {"menu", "navigation"} and unit.keys == []
        assert more["map_drawn"] is False


def scripted(tmp_path, monkeypatch, **behaviour):
    monkeypatch.setattr(td, "extract", lambda work, iso: "fw")
    monkeypatch.setattr(td, "make_flash", lambda *a: "flash")
    monkeypatch.setattr(td, "controls", lambda *a: {"refused": "r", "no-disc": "n"})
    monkeypatch.setattr(td, "Unit", ScriptedUnit)
    for name, value in behaviour.items():
        monkeypatch.setattr(ScriptedUnit, name, value)


def test_a_reset_ends_the_run_with_its_own_code(tmp_path, image, monkeypatch, capsys):
    scripted(tmp_path, monkeypatch, resets_at=5230)              # in the step after the map
    out = tmp_path / "out"
    assert td.main([str(image), "--out", str(out), "--step", "wait:50", "--expect", "map=12"]) == 12
    assert "reset the unit at" in capsys.readouterr().err and not (out / "trace.json").exists() and not (out / "log" / "syscalls.txt").exists()


def test_a_log_without_the_database_is_an_error(tmp_path, image, monkeypatch, capsys):
    """For example when the log has another format than the parser expects."""
    scripted(tmp_path, monkeypatch, silent=True)
    assert td.main([str(image), "--out", str(tmp_path / "out")]) == 1
    assert "no read of the database by db_bh_read" in capsys.readouterr().err

# ---------------------------------------------------------------- run_disc.py, whose results trace_disc.py reads
class PlainUnit(ScriptedUnit):
    def __init__(self, fw, flash, disc, gps, patches, log_dir):
        self.ms, self.resets = 0.0, 0
        log_dir.mkdir(exist_ok=True)
        (log_dir / "console.txt").write_text("dbq (pid 1):\nTrap #0004(x)\nTrap #0020(x)\n")

    def __exit__(self, *exc):
        return None

    def boot_to_menu(self):
        self.ms = 100.0
        return self.frame()

    def open_navigation(self):
        self.ms = 200.0
        return self.frame()

    def open_map(self):
        self.run(5000)
        return self.frame()

    def status(self):
        return {**super().status(), "disc_sectors": 9, "sectors": 64, "check_conditions": 0}


def test_a_reset_and_traps_show_in_the_result_of_run_disc(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OCUE_WORK", str(tmp_path / "work"))
    (tmp_path / "flash").write_bytes(b"x")
    (tmp_path / "x.img").write_bytes(b"no disc")
    monkeypatch.setattr(run_disc, "extract", lambda work, iso: "fw")
    monkeypatch.setattr(run_disc, "make_flash", lambda *a: tmp_path / "flash")
    monkeypatch.setattr(run_disc, "controls", lambda *a: {"refused": "r", "no-disc": "n"})
    monkeypatch.setattr(run_disc, "is_database", lambda path: True)
    monkeypatch.setattr(run_disc.FileMap, "totals", lambda self, reads: {"/carindb": 64})
    monkeypatch.setattr(run_disc, "Unit", PlainUnit)
    call, result = [str(tmp_path / "x.img"), "--out", str(tmp_path / "out")], tmp_path / "out" / "result.json"
    assert run_disc.main(call) == 5                              # the picture of the stand-in has one colour
    assert "2 PROCESSOR EXCEPTIONS" in capsys.readouterr().out
    found = json.loads(result.read_text())
    assert (found["disc_state"], found["traps"], found["reset_ms"]) == ("accepted", 2, None)
    monkeypatch.setattr(PlainUnit, "resets_at", 3000)            # while the map opens
    assert run_disc.main(call) == 12
    assert "the software reset the unit at 5" in capsys.readouterr().out
    found = json.loads(result.read_text())
    assert (found["disc_state"], found["accepted"], found["map_drawn"], found["reads"]) == ("reset", False, False, 1) and found["reset_ms"] > 5000
    assert set(found["frames"]) == {"menu", "navigation"}

    def broken(self):
        raise EmulatorError("broken")
    monkeypatch.setattr(PlainUnit, "resets_at", None)
    monkeypatch.setattr(PlainUnit, "open_map", broken)
    assert run_disc.main(call) == 1 and "broken" in capsys.readouterr().err and not result.exists()
