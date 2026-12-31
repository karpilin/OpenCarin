"""tools/unit_emulator/image_patch.py and the edits of edit_roundtrip.py, on images built here.

No firmware, no dataset, no run of the emulator: what the unit draws is covered by running edit_roundtrip.py on a real disc."""

import dataclasses
import struct
import sys
import zlib
from pathlib import Path

import pytest

pytest.importorskip("mk4emu", reason="needs the package mk4emu: pip install -r tools/unit_emulator/requirements.txt")

TOOL = Path(__file__).resolve().parents[1] / "tools" / "unit_emulator"
sys.path.insert(0, str(TOOL))

import edit_roundtrip as er  # noqa: E402
import image_patch as ip  # noqa: E402
from mk4emu import unit  # noqa: E402
from carin.parser import cf1  # noqa: E402
from carin.parser.iso import CARIN_WINDOW, CD_SYNC, CarinBlock, CarinVolume, IsoImage  # noqa: E402
from tests.scale_layer_fixture import TABLE, decode, encode, packed_layer  # noqa: E402

SECTOR = 2048


# ---------------------------------------------------------------- a tiny disc
def record(name, lba, size, flags=0):
    r = bytearray(33 + len(name) + (len(name) + 1) % 2)
    r[0], r[25], r[32] = len(r), flags, len(name)
    struct.pack_into("<I", r, 2, lba)
    struct.pack_into("<I", r, 10, size)
    r[33:33 + len(name)] = name
    return bytes(r)


def directory(lba, entries):
    return b"".join([record(b"\0", lba, SECTOR, 2), record(b"\1", lba, SECTOR, 2), *entries]).ljust(SECTOR, b"\0")


def iso(root_entries, sectors):
    """Image with the root directory at sector 18; `sectors`: {lba: bytes}."""
    pvd = bytearray(SECTOR)
    pvd[0:6] = b"\x01CD001"
    pvd[156:190] = record(b"\0", 18, SECTOR, 2)
    parts = {16: bytes(pvd), 18: directory(18, root_entries), **sectors}
    out = bytearray()
    for lba in sorted(parts):
        out = out.ljust(lba * SECTOR, b"\0") + parts[lba]
    return bytes(out.ljust(-(-len(out) // SECTOR) * SECTOR, b"\0"))


def block(sector, length, unit_size, body=b"", btype=0x05, comp=0, usize=0):
    return (struct.pack(">IHBB", sector << 8 | length, btype, comp, usize) + body).ljust(length * unit_size, b"\0")


def cd():
    """/carindb at sector 20: blocks 0 (1 sector), 1 (2 sectors), 3 (zlib, 1 sector), 4 (1 sector), then a sector that no block
    covers. The second sector of block 1 begins like the header of another block."""
    packed = zlib.compress(b"packed text".ljust(SECTOR - 8, b"\0"), 9)
    body = bytes(range(200)).ljust(SECTOR - 8, b"\0") + struct.pack(">I", 7 << 8 | 1)
    db = (block(0, 1, SECTOR, b"zero") + block(1, 2, SECTOR, body) + block(3, 1, SECTOR, packed, comp=2, usize=1)
          + block(4, 1, SECTOR, b"four") + bytes(SECTOR))
    return iso([record(b"CARINDB;1", 20, len(db)), record(b"OTHER;1", 30, 5)], {20: db, 30: b"other"})


def dvd():
    """/DB/DB_0 at sector 20 (8 sectors of 512), /DB/DB_1 at sector 24; block addresses go on at 0x400000."""
    db0 = b"".join(block(i, 1, 512, b"a%d" % i) for i in range(8))
    db1 = b"".join(block(CARIN_WINDOW + 2 * i, 2, 512, b"b%d" % i) for i in range(4))
    return iso([record(b"DB", 19, SECTOR, 2)],
               {19: directory(19, [record(b"DB_0;1", 20, len(db0)), record(b"DB_1;1", 24, len(db1))]), 20: db0, 24: db1})


def raw_cd(flat, mode):
    out = b""
    for i in range(0, len(flat), SECTOR):
        head = CD_SYNC + bytes((0, 0, 0, mode)) + (bytes(8) if mode == 2 else b"")
        out += (head + flat[i:i + SECTOR]).ljust(2352, b"\xee")
    return out


@pytest.fixture
def save(tmp_path):
    def write(name, data):
        (tmp_path / name).write_bytes(data)
        return tmp_path / name
    return write


def volume(path, patches=()):
    return CarinVolume(ip.PatchedImage(path, patches))


def applied(image, patches):
    out = bytearray(image)
    for offset, data in patches:
        out[offset:offset + len(data)] = data
    return bytes(out)


# ---------------------------------------------------------------- patches from block edits
def test_edit_on_a_cd_lands_in_carindb(save):
    path = save("cd.iso", cd())
    vol = volume(path)
    assert vol.sector_size == SECTOR
    patches = ip.patch_blocks(vol, [ip.BlockEdit(1, 2050, b"\xAA\xBB")])
    assert patches == [((20 + 1) * SECTOR + 2050, b"\xAA\xBB")]


def test_edit_on_a_dvd_lands_in_the_right_file(save):
    path = save("dvd.iso", dvd())
    vol = volume(path)
    assert vol.sector_size == 512
    assert ip.block_address(vol, "/DB/DB_1:2") == CARIN_WINDOW + 2 and ip.block_address(vol, "0x5") == 5
    edits = [ip.BlockEdit(3, 8, b"XY"), ip.BlockEdit(CARIN_WINDOW + 2, 8, b"QQ")]
    patches = ip.patch_blocks(vol, edits)
    assert patches == [(20 * SECTOR + 3 * 512 + 8, b"XY"), (24 * SECTOR + 2 * 512 + 8, b"QQ")]
    after = volume(path, patches)
    assert after.block(3).payload[8:10] == b"XY" and after.block(CARIN_WINDOW + 2).payload[8:10] == b"QQ"
    assert after.block(CARIN_WINDOW + 4).payload == vol.block(CARIN_WINDOW + 4).payload
    with pytest.raises(ip.PatchError):
        ip.block_address(vol, "/DB/DB_7:0")


def test_whole_block_is_padded_and_only_changes_are_sent(save):
    path = save("cd.iso", cd())
    new = block(1, 2, SECTOR, b"new")[:11]
    patches = ip.patch_blocks(volume(path), [ip.BlockEdit(1, 0, new, True), ip.BlockEdit(1, 100, b"later")])
    got = volume(path, patches).block(1).payload
    assert got == new.ljust(100, b"\0") + b"later" + bytes(2 * SECTOR - 105)
    assert sum(len(d) for _, d in patches) < 250


def test_the_superblock_on_small_units_is_longer_than_it_declares(save, tmp_path, capsys):
    """Its BLOCK_ID says one unit of 512 bytes; the second one, which has no header, belongs to it as well."""
    flat = bytearray(dvd())
    flat[20 * SECTOR:20 * SECTOR + 1024] = block(0, 2, 512, b"root", btype=0x12)
    flat[20 * SECTOR + 3] = 1
    flat[20 * SECTOR + 0x21C:20 * SECTOR + 0x220] = b"map!"
    path, base = save("dvd.iso", bytes(flat)), 20 * SECTOR
    vol = volume(path)
    assert len(ip.raw_block(vol, 0)) == 1024 and len(ip.raw_block(vol, 2)) == 512
    assert ip.patch_blocks(vol, [ip.BlockEdit(0, 0x210, b"\xff\xff")]) == [(base + 0x210, b"\xff\xff")]
    with pytest.raises(ip.PatchError):
        ip.patch_blocks(vol, [ip.BlockEdit(0, 1023, b"ab")])
    whole = ip.patch_blocks(vol, [ip.BlockEdit(0, 0, bytes(flat[base:base + 8]), True)])          # one unit given: the second stays
    assert applied(flat, whole)[base:base + 1024] == bytes(flat[base:base + 8]).ljust(512, b"\0") + bytes(flat[base + 512:base + 1024])
    touched, outside = ip.touched_blocks(path, [(base + 0x21C, bytes(4)), (base + 2 * 512 + 8, b"X")])
    assert [t.block for t in touched] == [0, 2] and outside == 0
    ip.save_patch(tmp_path / "p.txt", [(base + 0x21C, bytes(4))])
    assert ip.main(["check", str(path), str(tmp_path / "p.txt")]) == 0
    assert "block 0x0 type 0x12 compression 0: readable, 4 decoded bytes differ" in capsys.readouterr().out


@pytest.mark.parametrize("edit", [
    ip.BlockEdit(1, 0, bytes(2 * SECTOR + 1), True), ip.BlockEdit(1, 2 * SECTOR - 1, b"ab"), ip.BlockEdit(1, 3, b""),
    ip.BlockEdit(1, -1, b"a"), ip.BlockEdit(2, 0, b"a"), ip.BlockEdit(99, 0, b"a"), ip.BlockEdit(CARIN_WINDOW, 0, b"a")])
def test_edits_that_do_not_fit_are_refused(save, edit):
    with pytest.raises(ip.PatchError):
        ip.patch_blocks(volume(save("cd.iso", cd())), [edit])


# ---------------------------------------------------------------- differences
@pytest.mark.parametrize("mode", [None, 1, 2])
def test_diff_of_a_flat_copy_against_any_original(save, mode):
    flat = cd()
    edited = bytearray(flat)
    edited[0x8028] ^= 1                       # volume descriptor, outside every file
    edited[21 * SECTOR + 9:21 * SECTOR + 12] = b"xyz"
    edited[-1] ^= 0xFF
    original = save("original.img", flat if mode is None else raw_cd(flat, mode))
    patches = ip.diff_images(original, save("edited.iso", bytes(edited)))
    assert applied(flat, patches) == bytes(edited) and len(patches) == 3


def test_diff_across_a_chunk_border(monkeypatch, save):
    monkeypatch.setattr(ip, "CHUNK", 1000)
    a = bytes(5000)
    b = bytearray(a)
    b[990:1010] = b"\x01" * 20
    with open(save("a", a), "rb") as fa, open(save("b", bytes(b)), "rb") as fb:
        assert ip.diff_streams(fa, fb, 5000, 7) == [(997, b"\x01" * 20)]


def test_diff_of_a_database_file(save):
    path = save("cd.iso", cd())
    db = bytearray(IsoImage(str(path)).read(IsoImage(str(path)).files["/CARINDB"], 0, 1 << 20))
    db[3 * SECTOR + 7] = 9
    assert ip.diff_images(path, save("carindb", bytes(db)), "/CARINDB") == [(23 * SECTOR + 7, b"\x09")]
    with pytest.raises(ip.PatchError):
        ip.diff_images(path, save("short", bytes(db[:-1])), "/CARINDB")
    with pytest.raises(ip.PatchError):
        ip.diff_images(path, save("longer.iso", cd() + bytes(SECTOR)))


def test_differences_are_joined_over_small_gaps_only():
    old, new = bytes(100), bytearray(100)
    new[10], new[15], new[60] = 1, 2, 3
    assert ip.differences(old, bytes(new)) == [(10, b"\1\0\0\0\0\2"), (60, b"\3")]
    assert ip.differences(old, bytes(new), 5, gap=0) == [(15, b"\1"), (20, b"\2"), (65, b"\3")]
    new = bytearray(100)
    new[10] = new[11 + ip.GAP] = new[13 + 2 * ip.GAP] = 1       # GAP equal bytes between, then one more
    assert [len(d) for _, d in ip.differences(old, bytes(new))] == [ip.GAP + 2, 1]
    with pytest.raises(ip.PatchError):
        ip.differences(old, old[1:])


# ---------------------------------------------------------------- the overlay reader
@pytest.mark.parametrize("mode", [None, 1, 2])
def test_overlay_equals_a_patched_copy(save, mode):
    flat = cd()
    patches = [(19 * SECTOR - 3, b"123456"), (20 * SECTOR + 5, b"\x07"), (20 * SECTOR + 5, b"\x06"),
               (18 * SECTOR + flat[18 * SECTOR:].index(b"OTHER"), b"RENAM")]
    laid = ip.PatchedImage(save("disc.img", flat if mode is None else raw_cd(flat, mode)), patches)
    real = IsoImage(str(save("patched.iso", applied(flat, patches))))
    assert laid.files == real.files and "/RENAM" in laid.files
    for name, entry in real.files.items():
        assert laid.read(entry, 0, entry.size) == real.read(entry, 0, entry.size)


def test_touched_blocks_reports_unreadable_blocks_and_bytes_outside(save):
    path = save("cd.iso", cd())
    base = 20 * SECTOR
    patches = [(base + 2 * SECTOR + 9, b"!"), (base + 3 * SECTOR + 10, b"\xff" * 20), (base + 4 * SECTOR, b"\xff"),
               (base + 5 * SECTOR + 3, b"gap"), (30 * SECTOR + 1, b"xx")]
    touched, outside = ip.touched_blocks(path, patches)
    assert [t.block for t in touched] == [1, 3, 4] and outside == 5
    assert touched[0].after.payload[SECTOR + 9:SECTOR + 10] == b"!"
    assert touched[1].after is None and "error" in touched[1].error
    assert touched[2].after is None and "BLOCK_ID" in touched[2].error
    assert touched[1].before.payload[8:19] == b"packed text"


def test_truncated_images_and_patches_outside_are_errors(save, tmp_path, capsys):
    path, out = str(save("cut.iso", cd()[:22 * SECTOR])), str(tmp_path / "p.txt")      # ends inside block 1
    for place in ("0x1+0=00", "0x3+0=00"):
        assert ip.main(["blocks", path, "-o", out, "--edit", place]) == 1
        assert "the image ends before" in capsys.readouterr().err
    path = str(save("cd.iso", cd()))
    size = len(cd())
    for offset, code in ((size - 1, 0), (size, 1), (0xFFFFFFFFF, 1)):
        ip.save_patch(out, [(offset, b"X")])
        assert ip.main(["check", path, out]) == code
    ip.save_patch(out, [(size - 1, b"XY")])
    assert ip.main(["check", path, out]) == 1 and "outside the image" in capsys.readouterr().err


def test_patch_file_round_trip_through_the_parser_of_the_unit(tmp_path):
    patches = [(0x8028, b"X"), (5 << 30, bytes(range(256)) * 40)]
    ip.save_patch(tmp_path / "p.txt", patches, "two\nlines")
    assert (tmp_path / "p.txt").read_text().startswith("# two\n# lines\n")
    assert unit.parse_disc_patch((tmp_path / "p.txt").read_text()) == patches == ip.load_patch(tmp_path / "p.txt")


def test_command_line(save, tmp_path, capsys):
    path, out = str(save("dvd.iso", dvd())), str(tmp_path / "p.txt")
    whole = save("block.bin", block(CARIN_WINDOW, 2, 512, b"whole"))
    assert ip.main(["blocks", path, "-o", out, "--edit", "/DB/DB_1:0+0x8=6869", "--block", f"/DB/DB_1:0={whole}"]) == 0
    assert volume(path, ip.load_patch(out)).block(CARIN_WINDOW).payload[8:13] == b"hiole"
    assert ip.main(["check", path, out, "--dump", str(tmp_path / "d")]) == 0
    assert "1 blocks, 0 patched bytes outside" in capsys.readouterr().out
    assert (tmp_path / "d" / "400000_after.bin").read_bytes()[8:10] == b"hi"
    assert ip.main(["blocks", path, "-o", out, "--edit", "0x3+0=ffff"]) == 0
    assert ip.main(["check", path, out]) == 1
    assert ip.main(["blocks", path, "-o", out, "--edit", "0x3=ffff"]) == 1
    edited = save("edited.iso", applied(dvd(), [(24 * SECTOR + 9, b"!")]))
    assert ip.main(["diff", path, str(edited), "-o", out]) == 0
    assert ip.load_patch(out) == [(24 * SECTOR + 9, b"!")]


# ---------------------------------------------------------------- the edits
def test_an_area_is_read_from_a_scale_layer():
    decoded = decode(packed_layer())
    (area,) = er.areas(decoded, TABLE)
    assert (area.name, area.category, len(area.vertices)) == ("old town", 3, 3)
    assert er.vertex_range(decoded, area) == [100, 200, 105, 207]
    assert er.areas(er.rename(decoded, "old town", "new city"), TABLE)[0].name == "new city"


def test_names_must_be_whole_and_of_equal_length():
    assert er.rename(b"\0mill\0mill lane\0mill\0mill\0", "mill", "pond") == b"\0pond\0mill lane\0pond\0pond\0"
    for old, new in (("mill", "ponds"), ("lane", "pond")):
        with pytest.raises(ValueError):
            er.rename(b"\0mill\0mill lane\0", old, new)


# ---------------------------------------------------------------- judging a run
def test_changed_pixels_and_their_box():
    a = unit.Frame(4, 3, True, bytes(36))
    b = bytearray(36)
    b[3 * (1 * 4 + 1)] = 1
    b[3 * (2 * 4 + 3) + 2] = 1
    assert er.changed(a, unit.Frame(4, 3, True, bytes(b))) == {"pixels": 2, "box": [1, 1, 3, 2]}
    assert er.changed(a, a) == {"pixels": 0, "box": None}


def test_traps_are_taken_from_the_console():
    text = b"boot\n\ndbq (pid 00000027):\nTrap #0004(Address error) occurred\nmodule \"dbq\" info\n"
    assert er.traps(text) == ["dbq: Trap #0004(Address error) occurred"] and er.traps(b"boot\n") == []


W, H = 230, 212
LINE = [[144, 129], [189, 80]]


def picture(*boxes):
    """A frame of random-looking ground with filled boxes (x0, y0, x1, y1, grey value)."""
    rgb = bytearray(b"".join(bytes((x * 7 % 251, y * 5 % 241, (x ^ y) & 255)) for y in range(H) for x in range(W)))
    for x0, y0, x1, y1, grey in boxes:
        for y in range(y0, y1 + 1):
            rgb[3 * (y * W + x0):3 * (y * W + x1 + 1)] = bytes((grey,)) * (3 * (x1 - x0 + 1))
    return unit.Frame(W, H, True, bytes(rgb))


PLAIN = picture()
ORIGINAL = {"frames": {"map_1km": PLAIN, "map_100m": PLAIN}, "console": b"boot"}


def run(near=PLAIN, far=PLAIN, **fields):
    """The result of a sound run with these maps."""
    return {"frames": {"map_1km": far, "map_100m": near}, "blocks_read_at_ms": [[1.0]], "stopped": None, "traps": [],
            "disc_state": "accepted", "read_errors": 0, "parser_reads_edit": True, "same_reads": True, "console": b"boot",
            "predicted": None, "tile_box": [0, 0, 191, 209], **fields}


def label(**fields):
    return {"view": "map_1km", "box": [140, 120, 220, 145], "least": 300, "line": None, **fields}


DRAWN = picture((150, 125, 200, 135, 9))                        # 561 pixels inside the box of label()


def test_a_drawn_label_passes_and_every_condition_counts():
    good = run(far=DRAWN, predicted=label())
    assert er.problems("place-name", good, ORIGINAL) == []
    for bad in ({"stopped": "reset"}, {"blocks_read_at_ms": [[1.0], []]}, {"read_errors": 1}, {"disc_state": "refused"},
                {"traps": ["dbq: x"]}, {"parser_reads_edit": False}, {"same_reads": False}, {"console": b"other"},
                {"frames": {"map_1km": DRAWN}}, {"frames": {"map_1km": DRAWN, "map_100m": DRAWN}}):
        assert len(er.problems("place-name", dict(good, **bad), ORIGINAL)) == 1, bad


@pytest.mark.parametrize("far", [
    PLAIN, picture((191, 125, 193, 125, 9)),                    # nothing; a few pixels in the right place
    picture((150, 125, 200, 135, 9), (10, 10, 10, 10, 9)),      # one pixel elsewhere
    picture((0, 0, 223, 209, 9))])                              # the tile is gone
def test_an_edit_that_is_not_drawn_fails(far):
    assert er.problems("place-name", run(far=far, predicted=label()), ORIGINAL)


def test_known_pictures_are_compared():
    good, digests = run(far=DRAWN, predicted=label()), (DRAWN.sha256[:12], PLAIN.sha256[:12])
    assert er.problems("place-name", good, ORIGINAL, digests) == []
    assert er.problems("place-name", good, ORIGINAL, digests[::-1])
    assert all(set(maps) <= set(er.SCENARIOS) for maps in er.KNOWN_MAPS.values())


def test_reencode_must_change_nothing():
    assert er.problems("reencode", run(), ORIGINAL) == []
    assert er.problems("reencode", run(near=DRAWN), ORIGINAL) and er.problems("reencode", run(far=DRAWN), ORIGINAL)


def test_a_new_street_must_be_drawn_from_end_to_end():
    def stroke(n):
        return picture(*[(144 + 45 * i // 49, 129 - i, 146 + 45 * i // 49, 129 - i, 9) for i in range(n)])
    predicted = {"view": "map_100m", "box": [129, 65, 204, 175], "least": 49, "line": LINE}
    assert er.problems("new-street", run(near=stroke(50), predicted=predicted), ORIGINAL) == []
    assert "points on the new line" in er.problems("new-street", run(near=stroke(35), predicted=predicted), ORIGINAL)[0]


def test_one_tile_passes_only_when_the_old_label_stays():
    assert er.problems("one-tile", run(far=picture((10, 10, 12, 10, 9)), predicted=label()), ORIGINAL) == []
    assert len(er.problems("one-tile", run(far=DRAWN, predicted=label()), ORIGINAL)) == 2


def test_damaged_blocks_must_do_what_was_seen():
    gone, near = picture((0, 0, 191, 209, 9)), picture((0, 0, 9, 9, 9))
    bad_id = run(near, gone)
    assert er.problems("bad-id", bad_id, ORIGINAL) == []
    for bad in ({"traps": ["dbq: x"]}, {"same_reads": False}, {"disc_state": "refused"}, {"stopped": "reset"},
                {"frames": {"map_1km": gone, "map_100m": PLAIN}}, {"frames": {"map_1km": DRAWN, "map_100m": near}}):
        assert er.problems("bad-id", dict(bad_id, **bad), ORIGINAL), bad
    dead = {"traps": ["dbq: x"], "same_reads": False}
    assert er.problems("bad-offset", run(near, gone, **dead), ORIGINAL) == []
    assert er.problems("bad-offset", run(near, gone, same_reads=False), ORIGINAL)
    assert er.problems("bad-size", run(near, **dead), ORIGINAL) == []
    assert er.problems("bad-size", run(near, **dict(dead, traps=["dbq: x", "ui: x"])), ORIGINAL)
    hung = run(frames={}, disc_state=er.NO_REACTION, **dead)
    assert er.problems("bad-count", hung, ORIGINAL) == []
    assert er.problems("bad-count", dict(hung, disc_state="accepted"), ORIGINAL)


def test_pixels_of_places():
    here = (51.3905, 0.1050)
    assert er.pixel("map_1km", here, 0.1050, 51.3905) == [112, 100]
    assert er.pixel("map_100m", here, 0.10777, 51.39095) == [189, 80]       # seen at 190, 83
    assert er.box_around([[5, 100], [220, 90]], 10, 3) == [0, 87, 223, 103]


# ---------------------------------------------------------------- one run
class FakeUnit:
    reacts = True

    def __init__(self, *a, log_dir, **k):
        self.ms = 1
        log_dir.mkdir(parents=True)
        (log_dir / "console.txt").write_bytes(b"boot")

    def boot_to_menu(self):
        return PLAIN

    def open_navigation(self):
        return DRAWN if self.reacts else PLAIN

    def open_map(self):
        return DRAWN

    def status(self):
        return {"drive": 3, "read_errors": 0}

    def reads(self):
        return []

    def close(self):
        pass


def test_a_hung_unit_is_not_called_accepted(save, tmp_path, monkeypatch):
    path = save("cd.iso", cd())
    monkeypatch.setattr(er, "Unit", FakeUnit)
    monkeypatch.setattr(er, "scale", lambda u, n: PLAIN)
    monkeypatch.setattr(er, "verdict", lambda *a: er.ACCEPTED)
    result = er.drive(None, path, {}, path, (0, 0), tmp_path / "a", None)
    assert (result["disc_state"], list(result["frames"])) == ("accepted", ["map_1km", "map_100m"])
    monkeypatch.setattr(FakeUnit, "reacts", False)
    result = er.drive(None, path, {}, path, (0, 0), tmp_path / "b", None)
    assert (result["disc_state"], result["frames"]) == (er.NO_REACTION, {})


def test_an_emulator_error_is_kept_in_the_result(save, tmp_path, monkeypatch):
    """Also a reset by the software, which Unit.run() raises: the run is a result with a reason, and problems() names it."""
    def ends(self):
        raise unit.EmulatorError("the machine stopped: firmware-reset")
    path = save("cd.iso", cd())
    monkeypatch.setattr(er, "Unit", FakeUnit)
    monkeypatch.setattr(FakeUnit, "open_navigation", ends)
    result = er.drive(None, path, {}, path, (0, 0), tmp_path / "a", None)
    assert result["stopped"] == "the machine stopped: firmware-reset"
    assert (result["disc_state"], result["frames"], result["reads"], result["ms"], result["console"]) == (None, {}, [], 1, b"boot")


def test_scenario_compares_the_whole_block(save, tmp_path, monkeypatch):
    """In the second case the name is read as intended and another byte of the block is not."""
    path = save("cd.iso", cd())
    monkeypatch.setattr(er, "drive", lambda *a: {"reads": [unit.Read(5.0, 24, 1)]})

    def edit(wanted, name):
        def change(vol, position):
            b = vol.block(4)
            raw = b.raw[:8] + b"FOUR" + b.raw[12:]
            return er.Change([(b, raw)], lambda data, table: data[8:12], [name], [wanted(raw)])
        return change
    for wanted, name, ok in ((lambda raw: raw, b"FOUR", True), (lambda raw: raw[:-1] + b"x", b"FOUR", False), (lambda raw: raw, b"FIVE", False)):
        monkeypatch.setitem(er.SCENARIOS, "test", edit(wanted, name))
        result = er.scenario("test", path, (0, 0), tmp_path / "out", None, None, None)
        assert result["parser_reads_edit"] is ok and result["blocks_read_at_ms"] == [[5.0]]
    monkeypatch.setitem(er.SCENARIOS, "test", lambda vol, p: er.Change([(vol.block(4), vol.block(4).raw)], len, [1]))
    assert "nothing to test" in er._job(("test", path, (0, 0), tmp_path / "out", None, None, None))["skipped"]
    monkeypatch.setitem(er.SCENARIOS, "test", lambda vol, p: [][0])
    assert er._job(("test", path, (0, 0), tmp_path / "out", None, None, None))["error"].startswith("IndexError")


def test_shift_moves_vertices_and_label_together(monkeypatch):
    raw = packed_layer()
    tile = CarinBlock(7, 1, 0x16, 1, 1, raw, decode(raw))

    class Vol:
        layout, db_rel, subrel, sector_size = TABLE, 34, 8, SECTOR
    monkeypatch.setattr(er, "tile_under", lambda *a: tile)
    monkeypatch.setattr(er, "PLACES", {"old town": ("new town", 1000)})
    change = er.shift(Vol, (0.0, 0.0))
    (area,), (old,) = change.read(change.payloads[0], TABLE), change.read(tile.payload, TABLE)
    assert [area] == change.wanted[0] and area["range"] == [1100, 200, 1105, 207]
    assert area["label"][0] - old["label"][0] == pytest.approx(0.01152, abs=2e-5)
    monkeypatch.setattr(er, "PLACES", {"old town": ("new town", -1000)})
    with pytest.raises(ValueError, match="leave the tile"):
        er.shift(Vol, (0.0, 0.0))


# ---------------------------------------------------------------- what the edits predict
HERE = (51.3905, 0.1050)


def test_predictions_have_these_pixels():
    """Fixed values: on a disc without known pictures they are the only check of what is drawn."""
    assert er.pixel("map_1km", HERE, 0.12546, 51.3850) == [183, 131]        # east 71.05, south 30.58
    assert er.pixel("map_100m", HERE, 0.1060, 51.3900) == [140, 122]
    name = er.Area(0, 3, "derry downs", (0.12546, 51.3850), range(0))
    assert er.label_box(HERE, name) == [183 - 48, 131 - 9, 223, 131 + 9]
    assert er.label_box(HERE, name._replace(name="a", label=(0.1050, 51.3905))) == [104, 91, 120, 109]
    (x0, y0), (x1, y1) = er.to_carin(0.0900, 51.3850), er.to_carin(0.12546, 51.3950)
    assert er.tile_box(bytes(0x20) + struct.pack(">4i", x0, y0, x1, y1), HERE) == [60, 75, 183, 131]
    p = er.along(HERE, [[(0.1050, 51.3905), (0.1060, 51.3900)]], 7)
    assert p == ("map_100m", [97, 85, 155, 137], 7, None)
    assert er.along(HERE, [[(0.1050, 51.3905)]], 7, [(0.1050, 51.3905), (0.1060, 51.3900)]).line == [[112, 100], [140, 122]]


class LayerVol:
    layout, db_rel, subrel, sector_size = TABLE, 34, 8, SECTOR


@pytest.fixture
def layer(monkeypatch):
    """The packed layer as the tile under the car, its label put at (0.12546, 51.3850)."""
    raw = packed_layer()
    data = bytearray(decode(raw))
    struct.pack_into(">ii", data, 64 + 8, *er.to_carin(0.12546, 51.3850))
    raw = encode(bytes(data), raw)
    tile = CarinBlock(7, 1, 0x16, 1, 1, raw, decode(raw))
    monkeypatch.setattr(er, "tile_under", lambda *a: tile)
    monkeypatch.setattr(er, "blocks_with", lambda *a: [tile])
    monkeypatch.setattr(er, "PLACES", {"old town": ("new city", 1000)})
    return tile


def test_prediction_of_a_renamed_place(layer, monkeypatch):
    change = er.place_name(LayerVol, HERE)
    assert change.predicted == ("map_1km", [183 - 36, 122, 183 + 36, 140], 200, None)       # 8 letters
    assert change.read(change.payloads[0], TABLE) == change.wanted[0] and change.wanted[0][0]["name"] == "new city"
    with pytest.raises(er.NotHere, match="only one tile"):
        er.one_tile(LayerVol, HERE)
    other = dataclasses.replace(layer, sector=9)
    monkeypatch.setattr(er, "blocks_with", lambda *a: [layer, other])
    assert [b.sector for b, _ in er.place_name(LayerVol, HERE).blocks] == [7, 9]
    assert [b.sector for b, _ in er.one_tile(LayerVol, HERE).blocks] == [7]


def test_prediction_of_a_moved_area(layer, monkeypatch):
    """The box holds the label and the area, before and after, and three pixels around; here the area lies on the car."""
    monkeypatch.setattr(er, "_tile_point", lambda block, x, y: (0.1050 + (x - 100) * 1e-5, 51.3905))
    p = er.shift(LayerVol, HERE).predicted
    # area: 112 to 147 (x 1105 = 0.01005 degrees further); label: 183 - 36 to 223 (cut), 122 to 140
    assert p == ("map_1km", [109, 97, 223, 143], 200, None)


def test_prediction_of_a_renamed_street(monkeypatch):
    tile = CarinBlock(7, 1, 0x00, 0, 0, bytes(SECTOR), b"\0hood avenue\0".ljust(SECTOR, b"\0"))
    line = [[0.1050, 51.3905], [0.1060, 51.3900]]
    monkeypatch.setattr(er, "blocks_with", lambda *a: [tile])
    monkeypatch.setattr(er, "road_segments", lambda data, table: [
        {"name": data[1:12].decode(), "coords": line}, {"name": "elsewhere", "coords": [[0.2, 51.0]]}])
    change = er.street_name(LayerVol, HERE)
    assert change.predicted == ("map_100m", [97, 85, 155, 137], 275, None)
    assert change.wanted == [{"hood avenue": [], "carin alley": [line]}] == [change.read(change.payloads[0], TABLE)]


def test_a_disc_without_a_layer_directory_does_not_fit():
    class Vol:
        db_rel, walk = 34, staticmethod(lambda part: iter(()))
    with pytest.raises(er.NotHere, match="0x07"):
        er.tile_under(Vol(), 0, HERE)
    Vol.db_rel = 22
    with pytest.raises(er.NotHere, match="DB-REL"):
        er.tile_under(Vol(), 0, HERE)


def test_half_a_blank_tile_is_not_a_missing_tile():
    half = picture((0, 0, 96, 209, 9))
    (text,) = er.problems("bad-id", run(DRAWN, half), ORIGINAL)
    assert "one colour covers 51%" in text


def test_reads_count_only_for_the_block_they_overlap(save, tmp_path, monkeypatch):
    """Block 1 lies in sectors 21 and 22; a patched byte outside the blocks is not what was asked for."""
    path = save("cd.iso", cd())
    monkeypatch.setitem(er.SCENARIOS, "test", lambda vol, p: er.Change(
        [(vol.block(1), vol.block(1).raw[:-1] + b"x")], lambda d, t: len(d), [2 * SECTOR], [vol.block(1).raw[:-1] + b"x"]))
    reads = [unit.Read(1.0, 20, 1), unit.Read(2.0, 20, 2), unit.Read(3.0, 22, 1), unit.Read(4.0, 23, 1)]
    monkeypatch.setattr(er, "drive", lambda *a: {"reads": reads})
    result = er.scenario("test", path, (0, 0), tmp_path / "out", None, None, None)
    assert result["blocks_read_at_ms"] == [[2.0, 3.0]] and result["parser_reads_edit"] is True
    real = er.touched_blocks
    monkeypatch.setattr(er, "touched_blocks", lambda *a: (real(*a)[0], 1))
    assert er.scenario("test", path, (0, 0), tmp_path / "out", None, None, None)["parser_reads_edit"] is False


# ---------------------------------------------------------------- the command line and its exit code
class InProcess:
    def __init__(self, jobs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def map(self, f, items, chunksize=1):
        return [f(i) for i in items]


@pytest.fixture
def command(save, tmp_path, monkeypatch, capsys):
    """Run main() with ready-made results in place of the unit: command({scenario: result}, options...) -> exit code, output."""
    disc = str(save("disc.img", b""))
    for name, value in (("ProcessPoolExecutor", InProcess), ("extract", lambda *a: None), ("make_flash", lambda *a: None),
                        ("controls", lambda *a: {})):
        monkeypatch.setattr(er, name, value)
    monkeypatch.setattr(er, "KNOWN_MAPS", {})

    def call(results, *options, original=None):
        first = dict(run(), reads=[unit.Read(1.0, 20, 1)], **original or {})
        monkeypatch.setattr(er, "_job", lambda args: first if args[0] is None else dict(results[args[0]], scenario=args[0]))
        code = er.main([disc, "--work", str(tmp_path), "--only", ",".join(results), *options])
        return code, "".join(capsys.readouterr())
    return call


def finished(at=7.0, lba=20, **fields):
    return dict(run(**fields), reads=[unit.Read(at, lba, 1)], blocks=["0x1"], type="0x16", patches=1, patched_bytes=2)


SOUND = {"far": DRAWN, "predicted": label()}


def test_exit_code_of_the_runs(command, tmp_path):
    good, skipped, broken = finished(**SOUND), {"skipped": "no such name"}, {"error": "IndexError: x"}
    code, text = command({"place-name": good, "reencode": finished()})
    assert code == 0 and text.count("ok  ") == 2 and "FAIL" not in text
    assert '"problems": []' in (tmp_path / "edit" / "disc" / "result.json").read_text()
    code, text = command({"place-name": good, "shift": skipped})
    assert code == 0 and "skip shift        no such name" in text
    code, text = command({"place-name": good, "shift": broken})
    assert code == 1 and "FAIL shift        IndexError: x" in text and "ok   place-name" in text
    code, text = command({"shift": skipped})
    assert code == 1 and "no scenario fits this disc" in text
    for bad in (finished(predicted=label()), finished(lba=21, **SOUND), finished(**SOUND, console=b"boot\nTrap #0004 x\n")):
        code, text = command({"place-name": bad, "reencode": finished()})
        assert code == 1 and "FAIL place-name" in text and "ok   reencode" in text
    assert command({"place-name": good}, original={"frames": {}})[0] == 1
    dead = finished(lba=21, near=DRAWN, far=picture((0, 0, 191, 209, 9)), console=b"dbq (pid 0027):\nTrap #0004 x\n")
    assert command({"bad-offset": dead})[0] == 0 and command({"bad-offset": dict(dead, console=b"boot")})[0] == 1


def test_a_run_that_ends_early_leaves_no_old_result(command, tmp_path):
    command({"place-name": finished(**SOUND)})
    out = tmp_path / "edit" / "disc"
    for name in ("original/map_1km.png", "place-name/map_1km.png", "place-name/patch.txt", "shift/map_1km.png"):
        (out / name).parent.mkdir(exist_ok=True)
        (out / name).write_text("old")
    assert (out / "result.json").exists() and command({"place-name": finished()}, original={"frames": {}})[0] == 1
    assert [str(p.relative_to(out)).replace("\\", "/") for p in out.rglob("*") if p.is_file()] == ["shift/map_1km.png"]     # not asked for


def test_known_pictures_and_strict(command, monkeypatch):
    good, plain = finished(**SOUND), PLAIN.sha256[:12]
    code, text = command({"place-name": good})
    assert code == 0 and "no known picture" in text
    code, text = command({"place-name": good}, "--strict")
    assert code == 1 and "FAIL place-name" in text
    for digests, expected in (((DRAWN.sha256[:12], plain), 0), ((plain, plain), 1)):
        monkeypatch.setattr(er, "KNOWN_MAPS", {plain + plain: {"place-name": digests}})
        for options in ((), ("--strict",)):
            assert command({"place-name": good}, *options)[0] == expected
    monkeypatch.setattr(er, "KNOWN_MAPS", {plain + plain: {"place-name": (DRAWN.sha256[:12], plain)}})
    assert command({"place-name": good, "shift": {"skipped": "x"}})[0] == 0
    code, text = command({"place-name": good, "shift": {"skipped": "x"}}, "--strict")
    assert code == 1 and "FAIL shift        skipped: x" in text


@pytest.mark.parametrize("answers, code, strict", [
    (["equal", "equal"], 0, 0), (["equal", "other bits, same content"], 0, 1), (["equal", "other content"], 1, 1),
    (["error: x", "equal"], 1, 1), ([], 1, 1)])
def test_exit_code_of_repack(save, monkeypatch, capsys, answers, code, strict):
    class Vol:
        def __init__(self, image):
            pass

        def walk(self):
            layers = [CarinBlock(i, 1, 0x16, 1, 1, b"", b"") for i in range(len(answers))]
            return [CarinBlock(90, 1, 0x16, 2, 1, b"", b""), CarinBlock(91, 1, 0x00, 1, 1, b"", b""), *layers]
    monkeypatch.setattr(er, "CarinVolume", Vol)
    monkeypatch.setattr(er, "ProcessPoolExecutor", InProcess)
    monkeypatch.setattr(er, "_repack", lambda args: answers[args[1]])
    path = str(save("cd.iso", cd()))
    assert er.main([path, "--repack", "1"]) == code
    assert f"{len(answers)} packed scale layer blocks" in capsys.readouterr().out
    assert er.main([path, "--repack", "1", "--strict"]) == strict


def test_repack_tells_equal_bits_from_equal_content(save, monkeypatch):
    path = save("cd.iso", cd())
    raw = IsoImage(str(path))
    old = CarinVolume(raw).block(4)
    raw.close()
    monkeypatch.setattr(er.cf1, "decode_block", lambda raw, *a: old.payload if raw[-1:] != b"!" else b"")
    for new, answer in ((old.raw, "equal"), (old.raw[:-1] + b"?", "other bits, same content"), (old.raw[:-1] + b"!", "other content")):
        monkeypatch.setattr(er, "pack", lambda *a: new)
        assert er._repack((path, 4)) == answer

    def refuse(*a):
        raise cf1.Cf1Error("no")
    monkeypatch.setattr(er, "pack", refuse)
    assert er._repack((path, 4)) == "error: no"


def test_check_calls_garbage_readable(save, tmp_path, capsys):
    """Exit 0 of `check` means that decoding raised no error, no more (as its help says)."""
    path, out = str(save("cd.iso", cd())), str(tmp_path / "p.txt")
    assert ip.main(["blocks", path, "-o", out, "--edit", "0x1+0x10=ffffff"]) == 0
    assert ip.main(["check", path, out]) == 0 and "readable, 3 decoded bytes differ" in capsys.readouterr().out
