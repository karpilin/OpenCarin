"""tools/unit_emulator: flash_image.py, unit_firmware.py and disc_blocks.py, the modules that need nothing of mk4emu.

Synthetic data only. These tests run also when the package mk4emu is not installed.
"""

import struct
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools" / "unit_emulator"
sys.path.insert(0, str(TOOL))

from carin.parser.iso import CARIN_WINDOW, CarinVolume, IsoFile, to_carin  # noqa: E402
import disc_blocks as db  # noqa: E402
import flash_image as fi  # noqa: E402
import unit_firmware  # noqa: E402


# ---------------------------------------------------------------- flash image
def small_tree():
    root = fi.Dir()
    files = {"/compunit/cfg/nav.tib": b"TIB_v1\n", "/compunit/data/spokentext/a_rather_long_name.with.dots": b"x" * 40000,
             "/compunit/nav/code/tioarch.tar": bytes(range(256)) * 65, "/compunit/exactly8.abc": b"8.3",
             "/compunit/thirteenchars": b"13", "/compunit/empty": b""}
    for i in range(300):         # a directory that needs more than one cluster
        files[f"/compunit/many/file number {i}"] = b"%d" % i
    for path, content in files.items():
        fi.put(root, path, content)
    fi.put(root, "/compunit/an empty directory", None)
    return root, files


@pytest.mark.parametrize("size_mb", [32, 64, 128])     # FAT12, but FAT16 at 128 MB
def test_flash_round_trip(size_mb):
    root, files = small_tree()
    image = fi.build_image(root, size_mb)
    assert len(image) == size_mb * 1024 * 1024 // 512 * 528
    volume = fi.Volume(image)
    assert volume._fat12 == (size_mb < 128)
    assert volume.files() == files
    assert ("/compunit/an empty directory", None) in list(volume.walk())


@pytest.mark.parametrize("size_mb, root_entries", [(16, 256), (32, 256), (64, 512), (128, 512)])
def test_each_fat_copy_lies_in_one_flash_block(size_mb, root_entries):
    """With a FAT copy across a block boundary the V32 software resets itself a few seconds after the start (run in the emulator)."""
    volume = fi.Volume(fi.build_image(small_tree()[0], size_mb))
    part, = struct.unpack_from("<I", volume.sector(0), 454)
    boot = volume.sector(part)
    reserved, copies, entries = struct.unpack_from("<HBH", boot, 14)
    fat_size, = struct.unpack_from("<H", boot, 22)
    assert (copies, entries) == (2, root_entries)
    for copy in range(copies):
        first = part + reserved + copy * fat_size
        assert first // 32 == (first + fat_size - 1) // 32 and first >= 32
    data = part + reserved + copies * fat_size + entries // 16
    assert data % 32 == 0


def test_flash_is_deterministic():
    assert fi.build_image(small_tree()[0]) == fi.build_image(small_tree()[0])


def test_flash_too_small_and_bad_size():
    root = fi.Dir()
    fi.put(root, "/big", bytes(17 << 20))
    with pytest.raises(ValueError, match="too small"):
        fi.build_image(root, 16)
    with pytest.raises(ValueError, match="flash size"):
        fi.build_image(fi.Dir(), 20)


def test_ecc_of_erased_and_single_bit():
    assert fi.ecc256(b"\xff" * 256) == b"\xff\xff\xff"
    base, one = bytes(256), bytearray(256)
    one[0x5A] = 0x08
    difference = [a ^ b for a, b in zip(fi.ecc256(base), fi.ecc256(bytes(one)))]
    assert sum(bin(d).count("1") for d in difference) == 11       # one of each of the 11 parity pairs
    assert [fi.block_address(n) for n in (0, 1, 999)] == [0x1001, 0x1002, 0x17CF]


# ---------------------------------------------------------------- settings and position
def test_change_config():
    table = [fi.Setting("HEAD", "", "m", -1, 0, 0), fi.Setting("A", "", "n", 5, 0, 9), fi.Setting("S1", "", "s", 4, 0, 0),
             fi.Setting("S2", "", "s", 6, 0, 0)]
    strings = 0x18 + 8 * len(table)
    config = bytearray(strings + 10)
    struct.pack_into(">H6xH6xH", config, 0, 289, len(config), strings)
    new = fi.change_config(bytes(config), table, {"A": 7, "S2": "abc"})
    assert struct.unpack_from(">h", new, 0x18 + 8)[0] == 7
    assert new[strings:] == b"\0\0\0\0abc\0\0\0"
    assert sum(a != b for a, b in zip(config, new)) == 4
    for changes in ({"A": 10}, {"NONE": 1}, {"S1": "long"}):
        with pytest.raises(ValueError):
            fi.change_config(bytes(config), table, changes)
    with pytest.raises(ValueError, match="size field"):
        fi.change_config(bytes(config) + b"\0", table, {})


def test_position():
    saved = b"DP_N_DP_MODE = 4\rDP_PM_LAT = 1\rDP_PM_LON = 2\r"
    new = fi.change_position(51.3905, 0.105, saved)
    assert new.startswith(b"DP_N_DP_MODE = 4\rDP_PM_LAT = 285502778\r")
    assert fi.read_position(new) == pytest.approx((51.3905, 0.105), abs=1e-6)
    assert fi.read_position(fi.change_position(-33.5, -70.25)) == pytest.approx((-33.5, -70.25), abs=1e-6)


# ---------------------------------------------------------------- the update CD and the work directory
class FakeUpdateCd:
    """IsoImage with the files of a small update CD; `cut` = name of a file whose data end too early."""

    def __init__(self, cut=None, voices=True):
        lng = (b"1000" + b"V001" + b"Voices/1/").ljust(88, b"\0")
        self.data = {unit_firmware.UNIT_DIR + "sw_rel.tbl": b"1000", unit_firmware.UNIT_DIR + "lng_rel.tbl": lng,
                     unit_firmware.UNIT_DIR + "app_sw/bsw2": b"b" * 5000}
        if voices:
            self.data["/V_2/Voices/1/voice.lst"] = b"v" * 100
        self.files = {p: IsoFile(p, 0, len(d)) for p, d in self.data.items()}
        if cut:
            self.data[unit_firmware.UNIT_DIR + cut] = b"b" * 3000

    def read(self, entry, offset, length):
        return self.data[entry.path][offset:offset + length]

    def close(self):
        pass


def test_incomplete_update_cd_is_not_cached(tmp_path, monkeypatch, capsys):
    iso = tmp_path / "cd.iso"
    iso.write_bytes(b"not the real one")
    monkeypatch.setattr(unit_firmware, "REFERENCE", tmp_path / "none")
    for cd, reason in ((FakeUpdateCd(cut="app_sw/bsw2"), "ends inside .*bsw2"), (FakeUpdateCd(voices=False), "no voices")):
        monkeypatch.setattr(unit_firmware, "IsoImage", lambda path, cd=cd: cd)
        with pytest.raises(ValueError, match=reason):
            unit_firmware.extract(tmp_path / "work", iso)
        assert not (tmp_path / "work" / "firmware" / "manifest.json").exists()
    monkeypatch.setattr(unit_firmware, "IsoImage", lambda path: FakeUpdateCd())
    fw = unit_firmware.extract(tmp_path / "work", iso)           # the complete CD works afterwards
    assert fw.version == "1000" and sorted(fw.files) == ["BMWC01S/app_sw/bsw2", "BMWC01S/lng_rel.tbl",
                                                         "BMWC01S/sw_rel.tbl", "voices/voice.lst"]
    assert fw.read("app_sw/bsw2") == b"b" * 5000
    assert "WARNING" in capsys.readouterr().err


def test_work_directory_lock(tmp_path):
    pytest.importorskip("fcntl")
    entered = threading.Event()

    def second():
        with unit_firmware.locked(tmp_path):
            entered.set()

    thread = threading.Thread(target=second)
    with unit_firmware.locked(tmp_path):
        thread.start()
        assert not entered.wait(0.3)
    assert entered.wait(10)
    thread.join()


# ---------------------------------------------------------------- a synthetic database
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
