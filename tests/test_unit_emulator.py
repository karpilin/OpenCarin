"""tools/unit_emulator: flash image, settings and position, I-Bus frames, disc patches, PNG, and the C emulator itself.

Synthetic data only. The emulator tests run a small MIPS program that reads sectors through the emulated drive; they
are skipped when mk4emu can neither be built (Linux with a C compiler and make) nor found.
"""

import csv
import io
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import threading
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools" / "unit_emulator"
sys.path.insert(0, str(TOOL))

from carin.parser.iso import IsoFile  # noqa: E402
import disc  # noqa: E402
import flash_image as fi  # noqa: E402
import run_disc  # noqa: E402
import unit  # noqa: E402
import unit_firmware  # noqa: E402
import unit_flash  # noqa: E402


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


def test_of_two_copies_of_a_block_the_whole_one_counts(tmp_path):
    """A power cut during the replacement of a block leaves two. bootnand.c and unit.py follow the same rule."""
    root = fi.Dir()
    fi.put(root, "/f", b"new")
    image = bytearray(fi.build_image(root, 16))
    block = 32 * 528
    at = next(b for b in range(0, len(image), block) if image[b:b + 4] == b"new\0")
    spare = next(b for b in range(at + block, len(image), block) if image[b:b + block] == b"\xff" * block)
    image[spare:spare + block] = image[at:at + block]
    image[at:at + 3] = b"old"
    assert fi.Volume(image).files() == {"/f": b"old"}      # both whole: the first one
    image[at + 31 * 528 + 512:at + block] = b"\xff" * 16                                    # the last page of it was never written
    assert fi.Volume(image).files() == {"/f": b"new"}
    path = tmp_path / "flash"
    path.write_bytes(image)
    assert unit.flash_file(path, "/f") == b"new"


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
    assert unit_flash.parse_position("51.3905,0.1050") == (51.3905, 0.105)
    with pytest.raises(ValueError):
        unit_flash.parse_position("91,0")


def test_position_argument_may_start_with_a_minus():
    assert unit_flash.join_position(["x", "--pos", "-33.5,-70.2", "--lang", "en"]) == ["x", "--pos=-33.5,-70.2", "--lang", "en"]
    assert unit_flash.join_position(["--pos=1,2", "x"]) == ["--pos=1,2", "x"]


def test_car_settings_fix_the_knob_direction():
    assert unit_flash.CAR_SETTINGS["CO_BMBT_WIDESCREEN"] == 0     # README.md, "Knob direction": right = down in lists


def test_installed_files():
    assert unit_flash.tio_to_tib(b"TIO_v1\n[A]\nk~v~w\nx=a~b\n") == b"TIB_v1\n[A]\nk=v~w\nx=a~b\n"
    record = b"\x07" + b"gb_f.csf".ljust(47, b"\0")
    voices = b"\0" * 42 + b"\x01" + b"d_f.csf".ljust(47, b"\0") + record
    assert unit_flash.installed_voice(voices, "gb_f", b"DATA") == record + b"DATA"
    with pytest.raises(ValueError):
        unit_flash.installed_voice(voices, "xx", b"")
    assert b"ReqSpokenTextFile2=d_f.csf\n" in unit_flash.swl_tib(("gb_f", "d_f"))
    assert unit_flash.set_version(b"[X]\nSwVersion=0000\ny=1\n", "1000") == b"[X]\nSwVersion=1000\ny=1\n"
    with pytest.raises(ValueError, match="SwVersion"):
        unit_flash.set_version(b"[X]\n", "1000")
    assert unit_firmware.voice_path(b"1000app_sw/", (b"10000506" + b"Voices/0506/").ljust(96, b"\0")) == "/V_2/Voices/0506/"


def test_the_version_is_in_the_flash():
    """nav.tib gets the version of the update CD; the other files keep what they have."""
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w") as tar:
        for name in ("cfg/nav.tio", "cfg/nav_x.tio"):
            member = tarfile.TarInfo(name)
            member.size = len(text := b"TIO_v1\n[A]\nSwVersion~0000\n")
            tar.addfile(member, io.BytesIO(text))
    fw = SimpleNamespace(version="1000", read=lambda name: packed.getvalue() if name.endswith("tioarch.tar") else b"code")
    files = fi.Volume(fi.build_image(unit_flash.base_tree(fw))).files()
    assert files["/compunit/cfg/nav.tib"] == b"TIB_v1\n[A]\nSwVersion=1000\n"
    assert files["/compunit/cfg/nav_x.tib"] == b"TIB_v1\n[A]\nSwVersion=0000\n"


def test_at_most_four_voices(tmp_path):
    with pytest.raises(ValueError, match="at most four"):
        unit_flash.make_flash(None, tmp_path, voices=["a", "b", "c", "d", "e"])


# ---------------------------------------------------------------- I-Bus, PNG, patches, disc files
def test_ibus_frames():
    assert unit.ibus_frame(0xF0, 0xFF, 0x48, 0x34).hex() == "f004ff483477"      # MENU
    assert unit.ibus_frame(0xF0, 0x3B, 0x49, 0x81).hex() == "f0043b498107"      # knob right
    frame = unit.ibus_frame(0x80, 0xBF, 0x11, 3)
    assert unit.ibus_valid(frame)
    assert not unit.ibus_valid(frame[:-1])
    assert not unit.ibus_valid(frame[:-1] + b"\0")


def test_png():
    rgb = bytes(range(2 * 3 * 3))
    png = unit.png_bytes(2, 3, rgb)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    chunks, o = {}, 8
    while o < len(png):
        n, = struct.unpack_from(">I", png, o)
        body = png[o + 4:o + 8 + n]
        assert struct.unpack_from(">I", png, o + 8 + n)[0] == zlib.crc32(body)
        chunks[body[:4]] = body[4:]
        o += 12 + n
    assert list(chunks) == [b"IHDR", b"IDAT", b"IEND"]
    assert chunks[b"IHDR"] == struct.pack(">IIBBBBB", 2, 3, 8, 2, 0, 0, 0)
    assert zlib.decompress(chunks[b"IDAT"]) == b"".join(b"\0" + rgb[i:i + 6] for i in (0, 6, 12))
    with pytest.raises(ValueError):
        unit.png_bytes(3, 3, rgb)


GOOD_PATCH = "# volume id\n0x8028 58\n\n  10   0a0B 0c  # three bytes\r\n"
BAD_PATCHES = ["0x10", "10 0", "10 0 0", "10 xx", "-1 00", "x 00", "0x 00", "zz"]


def test_disc_patch_parser():
    assert unit.parse_disc_patch(GOOD_PATCH) == [(0x8028, b"X"), (10, b"\x0a\x0b\x0c")]
    assert unit.parse_disc_patch(unit.format_disc_patch([(5, b"ab")])) == [(5, b"ab")]
    for text in BAD_PATCHES:
        with pytest.raises(ValueError, match="line 2"):
            unit.parse_disc_patch("0 00\n" + text)


def test_apply_patches():
    data = bytes(10)
    assert disc.apply_patches(data, 100, [(98, b"abcd"), (109, b"xyz"), (50, b"no"), (101, b"Z")]) == b"cZ" + bytes(7) + b"x"


def test_file_map(tmp_path):
    files = disc.FileMap([("/A", 20, 2049), ("/carindb", 30, 4096), ("/EMPTY", 25, 0)])
    assert files.split(16, 20) == [(disc.NO_FILE, 16, 4), ("/A", 0, 2), (disc.NO_FILE, 22, 8), ("/carindb", 0, 2),
                                   (disc.NO_FILE, 32, 4)]
    assert files.split(31, 1) == [("/carindb", 1, 1)]
    reads = [unit.Read(1.5, 21, 10), unit.Read(2.0, 30, 2)]
    assert files.totals(reads) == {disc.NO_FILE: 8, "/A": 1, "/carindb": 3}
    disc.write_reads(tmp_path / "reads.csv", reads, files)
    rows = list(csv.DictReader(open(tmp_path / "reads.csv")))
    assert rows[0] == {"ms": "1.500", "lba": "21", "count": "10", "file": "/A", "offset": "1",
                       "files": "/A+1:1;(no file)+22:8;/carindb+0:1"}
    assert [disc.is_database(p) for p in ("/carindb", "/DB/DB_0", "/DB/DB_1", "/CARINET")] == [True, True, True, False]


def test_verdict_and_exit_codes():
    control = {run_disc.NO_DISC: "n", run_disc.REFUSED: "r"}
    assert run_disc.verdict(3, 100, "page", control) == run_disc.ACCEPTED
    assert run_disc.verdict(3, 100, "r", control) == run_disc.REFUSED
    assert run_disc.verdict(2, 0, "n", control) == run_disc.NO_DISC
    assert run_disc.verdict(3, 0, "page", control) == run_disc.UNCLEAR
    results = [(True, True, "accepted"), (True, False, "accepted"), (False, False, "no-disc"), (False, False, "refused"),
               (False, False, "unclear")]
    assert [run_disc.exit_code({"accepted": a, "map_drawn": m, "disc_state": s}) for a, m, s in results] == [0, 5, 3, 4, 6]


def test_pane_share():
    plain = unit.Frame(400, 234, True, bytes(400 * 234 * 3))
    assert run_disc.pane_share(plain) == 1.0
    half = unit.Frame(400, 234, True, b"".join(bytes(400 * 3) if y % 2 else b"\xff" * 1200 for y in range(234)))
    assert run_disc.pane_share(half) == 0.5
    assert [run_disc.map_drawn(s) for s in (None, 0.5, 0.849, 0.85, 1.0)] == [False, True, True, False, False]


@pytest.mark.parametrize("car, turns", [(None, [1, 2, 0, 1]), ({"modules": ["ike", "bmbt"]}, [1, 2, 0, 1]),
                                        ({"modules": ["ike", "bmbt", "tel"]}, [1, 2, 0, 2])])
def test_main_menu_bookkeeping(car, turns):
    """open_main turns the knob from the entry it opened last; the menu is a ring of four, of five with a telephone in the car."""
    class Recorder(unit.Unit):
        def __init__(self):
            self._main_item, self._tmp, self.calls = unit.COMPUTER, None, []

        def menu(self):
            self.calls.append("menu")

        def push(self):
            self.calls.append("push")

        def turn(self, steps, gap=500):
            self.calls.append(steps)

        def settle(self, **_):
            pass

        def status(self):
            return {"car": car}

    u = Recorder()
    for item in (unit.GPS_NAVIGATION, unit.SETTINGS, unit.SETTINGS, unit.COMPUTER):
        u.open_main(item)
    assert u.calls == [call for steps in turns for call in ("menu", steps, "push")]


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


def test_missing_sectors(tmp_path):
    image = bytearray(20 * 2048)
    image[16 * 2048:16 * 2048 + 6] = b"\x01CD001"
    image[16 * 2048 + 80:16 * 2048 + 88] = struct.pack("<I", 20) + struct.pack(">I", 20)
    path = tmp_path / "disc"

    class Reader:
        raw_mode = None

        def read(self, entry, offset, length):
            return bytes(image[entry.offset + offset:entry.offset + offset + length])

    for sectors, missing in ((20, 0), (21, 0), (18, 2)):
        path.write_bytes(bytes(sectors * 2048))
        assert run_disc.missing_sectors(path, Reader()) == missing


def test_run_disc_output_directory_and_usage(tmp_path, capsys):
    name = run_disc.default_name
    assert name(None, unit_flash.POSITION, "en", ()) == "none"
    assert name(Path("a/GB.img"), unit_flash.POSITION, "en", ()) == "GB"
    assert name(Path("GB.img"), (-1.5, 2), "de", [Path("x/p1.txt")]) == "GB+-1.5,2+de+p1"
    assert name(Path("GB.img"), (51.39051, 0.105), "en", ()) == "GB+51.39051,0.105"          # 1 m apart are two places
    assert name(Path("GB.img"), (100.0, 0.0), "en", ()) == "GB+100,0"
    out = tmp_path / "out"
    out.mkdir()
    for f in ("result.json", "map.png", "mine.txt"):
        (out / f).write_text("old")
    (tmp_path / "disc").write_bytes(b"")
    common = ["--out", str(out), "--work", str(tmp_path / "w"), "--iso", str(tmp_path / "missing")]
    assert run_disc.main([str(tmp_path / "disc"), *common]) == 1
    assert [p.name for p in out.iterdir()] == ["mine.txt"]        # a failed run leaves no result of an earlier one
    with pytest.raises(SystemExit, match="2"):
        run_disc.main(["none", "--patch", "x", *common])
    assert "--patch needs a disc" in capsys.readouterr().err


# ---------------------------------------------------------------- the C emulator
ENTRY, BUFFER = 0x80020000, 0x100000
LOOP = struct.pack(">II", 0x1000FFFF, 0)           # b self


def read_program(lba, count, eject_key=False):
    """MIPS code: READ(10) by programmed I/O from the ATAPI drive at 0xFFC00000, data to RAM at BUFFER, then a loop; with
    `eject_key` the loop answers the eject key (GPIO pin 5) with START STOP UNIT (eject), as the unit's driver does."""
    s0, t1, t2, t3, t4 = 16, 9, 10, 11, 12
    code = []

    def imm(op, rs, rt, value):
        code.append(op << 26 | rs << 21 | rt << 16 | (value & 0xFFFF))

    def store(value, offset):
        imm(0x0D, 0, t1, value)                                  # ori t1, zero, value
        imm(0x2B, s0, t1, offset)                                # sw t1, offset(s0)

    imm(0x0F, 0, s0, 0xFFC0)                                     # lui s0
    store(0, 0x04)
    store(0xA0, 0x1C)                                            # PACKET
    cdb = struct.pack(">BBIBHBBB", 0x28, 0, lba, 0, count, 0, 0, 0)
    for word in struct.unpack("<6H", cdb):
        store(word, 0)
    imm(0x23, s0, t1, 0x38)                                      # wait: lw t1, status
    code.append(0)
    imm(0x0C, t1, t1, 8)                                         # andi t1, DRQ
    imm(0x04, t1, 0, -4)                                         # beq t1, zero, wait
    code.append(0)
    imm(0x0F, 0, t2, 0x8000 | BUFFER >> 16)                      # lui t2
    imm(0x0D, 0, t4, count * 1024)
    imm(0x23, s0, t3, 0)                                         # copy: lw t3, data
    code.append(0)
    imm(0x28, t2, t3, 0)                                         # sb t3, 0(t2)
    code.append(t3 << 16 | t3 << 11 | 8 << 6 | 2)                # srl t3, 8
    imm(0x28, t2, t3, 1)
    imm(0x09, t2, t2, 2)
    imm(0x09, t4, t4, -1)
    imm(0x05, t4, 0, -8)                                         # bne t4, zero, copy
    code.append(0)
    if eject_key:
        s1 = 17
        imm(0x0F, 0, s1, 0xFF91)
        imm(0x09, s1, s1, -0x8000)                               # s1 = GPIO, 0xFF908000
        imm(0x0D, 0, t1, 0x400)
        imm(0x2B, s1, t1, 8)                                     # interrupt mode 1 for pin 5
        imm(0x23, s1, t1, 0x0C)                                  # key: lw t1, pending
        code.append(0)
        imm(0x04, t1, 0, -3)                                     # beq t1, zero, key
        code.append(0)
        imm(0x2B, s1, t1, 0x10)                                  # acknowledge
        store(0xA0, 0x1C)
        for word in struct.unpack("<6H", bytes((0x1B, 0, 0, 0, 2)) + bytes(7)):
            store(word, 0)
        imm(0x04, 0, 0, -20)                                     # b key
        code.append(0)
    imm(0x04, 0, 0, -1)                                          # loop: b loop
    code.append(0)
    return struct.pack(">%dI" % len(code), *code)


def user_sector(n):
    return bytes((n * 7 + i * 13 + (i >> 8)) & 0xFF for i in range(2048))


def raw_image(mode, sectors):
    head = {1: b"", 2: b"\0\0\x08\0" * 2}[mode]
    out = b""
    for n in range(sectors):
        body = b"\0" + b"\xff" * 10 + b"\0" + bytes((0, 2, n, mode)) + head + user_sector(n)
        out += body.ljust(2352, b"\xEE")
    return out


@pytest.fixture(scope="session")
def emulator(tmp_path_factory):
    if not sys.platform.startswith("linux"):
        pytest.skip("mk4emu needs Linux")
    if shutil.which("make") and shutil.which("cc"):
        out = tmp_path_factory.mktemp("mk4emu")
        built = subprocess.run(["make", "-C", str(TOOL), f"OUT={out}"], capture_output=True, text=True)
        assert built.returncode == 0, built.stderr
        assert "warning" not in built.stderr
        path = out / "mk4emu"
    else:
        path = Path(os.environ.get("OCUE_EMU") or TOOL / "build" / "mk4emu")
        if not path.exists():
            pytest.skip("mk4emu is not built and there is no C compiler")
    old = os.environ.get("OCUE_EMU")
    os.environ["OCUE_EMU"] = str(path)
    yield path
    if old is None:
        del os.environ["OCUE_EMU"]
    else:
        os.environ["OCUE_EMU"] = old


def batch(emulator, folder, program, *options):
    (folder / "program").write_bytes(program)
    return subprocess.run([str(emulator), "--load", f"{folder}/program@{ENTRY:#x}", "--entry", f"{ENTRY:#x}", "--quiet",
                           *map(str, options)], stdin=subprocess.DEVNULL, capture_output=True)


@pytest.mark.parametrize("kind", ["flat", "mode1", "mode2"])
def test_emulated_drive_reads_images_and_patches(emulator, tmp_path, kind):
    sectors = 12
    flat = b"".join(user_sector(n) for n in range(sectors))
    image = tmp_path / "disc.img"
    image.write_bytes(flat if kind == "flat" else raw_image(int(kind[-1]), sectors))
    before = image.read_bytes()
    patches = [(6 * 2048 - 2, b"PATCH"), (8 * 2048 - 1, b"!!"), (4 * 2048 - 1, b"ab"), (6 * 2048, b"Q")]
    (tmp_path / "a.patch").write_text(unit.format_disc_patch(patches[:2]))
    (tmp_path / "b.patch").write_text(unit.format_disc_patch(patches[2:]))
    run = batch(emulator, tmp_path, read_program(4, 4), "--disc", image, "--disc-patch", tmp_path / "a.patch",
                "--disc-patch", tmp_path / "b.patch", "--max-insn", 3000000, "--dump", tmp_path / "ram",
                "--atapi-log", tmp_path / "log", "--shot", tmp_path / "shot.png")
    assert run.returncode == 0, run.stderr
    data = (tmp_path / "ram").read_bytes()[BUFFER:BUFFER + 4 * 2048]
    assert data == disc.apply_patches(flat[4 * 2048:8 * 2048], 4 * 2048, patches)
    assert data != flat[4 * 2048:8 * 2048]
    reads = [line.split() for line in (tmp_path / "log").read_text().splitlines() if line.startswith("READ ")]
    assert [r[2:] for r in reads] == [["4", "4"]]
    assert image.read_bytes() == before
    assert (tmp_path / "shot.png").read_bytes().startswith(b"\x89PNG")


@pytest.mark.parametrize("offset, value", [(18, 0x28), (15, 1), (0, 0xAA)])      # Form 2, another mode, no sync
def test_emulated_drive_refuses_unusable_raw_sectors(emulator, tmp_path, offset, value):
    image = bytearray(raw_image(2, 12))
    image[6 * 2352 + offset] = value
    (tmp_path / "disc").write_bytes(image)
    for lba, good in ((2, True), (4, False)):                    # sectors 2-5 and 4-7
        run = batch(emulator, tmp_path, read_program(lba, 4), "--disc", tmp_path / "disc", "--max-insn", 3000000,
                    "--atapi-log", tmp_path / "log")
        assert run.returncode == 0
        log = (tmp_path / "log").read_text()
        assert ("sense 3/11/00" not in log, "\nREAD " in log) == (good, good)


# writes the power hold (FF905110 bit 1) high, then low, and loops: a unit that lets itself be switched off
RELEASE_HOLD = struct.pack(">8I", 0x3C08FF90, 0x35085110, 0x24090002, 0xAD090000, 0xAD000000, 0, 0x1000FFFF, 0)
RESET_ENTRY = struct.pack(">4I", 0x3C09BFC0, 0x35290400, 0x01200008, 0)      # jump to the reset entry BFC00400


def test_exit_codes(emulator, fake_firmware, tmp_path):
    loop = LOOP
    assert batch(emulator, tmp_path, loop, "--max-insn", 1000).returncode == 0
    assert batch(emulator, tmp_path, loop, "--disc", tmp_path / "missing").returncode == 1
    (tmp_path / "odd").write_bytes(bytes(3000))
    assert batch(emulator, tmp_path, loop, "--disc", tmp_path / "odd").returncode == 1
    assert batch(emulator, tmp_path, loop, "--no-such-option").returncode == 2
    assert batch(emulator, tmp_path, RESET_ENTRY, "--max-insn", 10000).returncode == 3
    again = batch(emulator, tmp_path, RESET_ENTRY, "--max-insn", 10000, "--reset-continue")
    assert again.returncode == 3 and b"reset loop" in again.stderr                   # it resets again at once
    assert batch(emulator, tmp_path, loop, "--break", f"{ENTRY:#x}", "--max-insn", 10000).returncode == 4
    assert subprocess.run([str(emulator)], capture_output=True).returncode == 2
    off = batch(emulator, tmp_path, RELEASE_HOLD, "--power-off-at", 0.1, "--max-insn", 60_000_000 * 30)
    assert off.returncode == 6 and b"power hold" in off.stderr
    nothing = subprocess.run([str(emulator), *unit.boot_args(tmp_path, tmp_path / "flash", "flash-only"), "--quiet"],
                             stdin=subprocess.DEVNULL, capture_output=True)
    assert nothing.returncode == 7                                                   # a blank flash and no --boot-fallback


def test_emulator_and_python_agree_on_patch_files(emulator, tmp_path):
    loop = LOOP
    (tmp_path / "disc").write_bytes(bytes(17 * 2048))
    for text, code in [(GOOD_PATCH, 0), *((t, 1) for t in BAD_PATCHES), ("34816 00", 1), ("34815 00", 0)]:
        (tmp_path / "p").write_text(text)
        run = batch(emulator, tmp_path, loop, "--disc", tmp_path / "disc", "--disc-patch", tmp_path / "p", "--max-insn", 10)
        assert run.returncode == code, text


@pytest.fixture
def fake_firmware(tmp_path):
    (tmp_path / "lowboot").write_bytes(read_program(3, 2))
    (tmp_path / "flash").write_bytes(b"\xff" * 528 * 32)
    (tmp_path / "disc").write_bytes(raw_image(2, 10))
    return SimpleNamespace(unit=tmp_path)


def test_lockstep(emulator, fake_firmware, tmp_path):
    def session(name):
        with unit.Unit(fake_firmware, tmp_path / "flash", disc=tmp_path / "disc", gps=(51.5, -0.25),
                       log_dir=tmp_path / name) as u:
            start = u.status()
            assert (start["emu_ms"], start["reads"], start["drive"], start["disc_sectors"]) == (0, 0, 3, 10)
            u.run(5)
            assert u.ms == 5
            u.command("H 90")
            u.command("V 36")                                    # 10 m/s to the east for 10 s
            u.run(10000)
            u.command("V 0")
            state = u.status()
            assert state["heading"] == 90
            assert state["lat"] == pytest.approx(51.5, abs=1e-6)
            assert state["lon"] == pytest.approx(-0.25 + 100 / (111320 * 0.62251), abs=1e-5)
            frame = u.frame()
            assert (frame.width, frame.height, frame.on) == (400, 234, False)
            for bad in ("nonsense", "run -1", "run", "H 1000", "R 1 zz", "R 1 F0 09 3B 49 01", "D /no/such/image", "V"):
                with pytest.raises(unit.EmulatorError):
                    u.command(bad)
            reads = u.reads()
            assert [r[1:] for r in reads] == [(3, 2)] and u.reads(1) == []
            u.command("E")                                       # this program does not answer the eject key
            u.run(3000)
            assert u.status()["drive"] == 3
            result = (frame.sha256, reads, u.status())
            assert u.close() == 0
        return result, (tmp_path / name / "atapi.log").read_bytes()

    assert session("one") == session("two")


def test_disc_exchange_needs_the_software(emulator, fake_firmware, tmp_path):
    """A loaded disc leaves the drive only when the software ejects it; then the next one goes in."""
    (tmp_path / "lowboot").write_bytes(read_program(3, 2, eject_key=True))
    (tmp_path / "other").write_bytes(bytes(17 * 2048))
    with unit.Unit(fake_firmware, tmp_path / "flash", disc=tmp_path / "disc") as u:
        u.run(100)
        u.command(f"D {tmp_path / 'other'}")
        states = []
        for _ in range(80):
            s = u.status()
            if not states or states[-1] != (s["drive"], s["disc_sectors"]):
                states.append((s["drive"], s["disc_sectors"]))
            u.run(100)
        assert states == [(3, 10), (1, 10), (2, 0), (5, 17), (3, 17)]
        assert u.status()["disc"] == str(tmp_path / "other")
        u.eject()
        assert u.status()["drive"] == 2
        u.insert(tmp_path / "disc")
        u.insert(tmp_path / "other")
        assert (u.status()["drive"], u.status()["disc_sectors"]) == (3, 17)
        with pytest.raises(unit.EmulatorError, match="cannot insert"):
            u.insert(tmp_path / "missing")
        assert u.status()["disc_sectors"] == 17
        u.command(f"D {tmp_path / 'disc'}")                      # a change under way: insert() waits for the loader
        while u.status()["drive"] != unit.MOVING:
            u.run(500)
        u.insert(tmp_path / "other")
        assert u.status()["disc"] == str(tmp_path / "other")


def test_switching_off(emulator, fake_firmware, tmp_path):
    """P 0: the power line drops 13 s after the ignition; a unit that never says that it has saved is off 120 s later."""
    (tmp_path / "lowboot").write_bytes(LOOP)
    with unit.Unit(fake_firmware, tmp_path / "flash") as u:
        u.run(1000)
        u.command("P 0")
        seen = []
        for ms in (12900, 200, 119800, 200):
            u.run(ms)
            seen.append((u.status()["power"], u.state))
        assert seen == [("closing", "running"), ("saving", "running"), ("saving", "running"), ("off", "switched-off")]
        assert u.status()["off_by"] == "limit"
    with unit.Unit(fake_firmware, tmp_path / "flash") as u:
        with pytest.raises(unit.EmulatorError, match="still not switched off"):                     # as an error where the caller waits less
            u.switch_off(limit=20000)


def test_switched_off_by_the_software(emulator, fake_firmware, tmp_path):
    """A unit that has released the power hold is off as soon as the power line drops, 13 s after the ignition."""
    (tmp_path / "lowboot").write_bytes(RELEASE_HOLD)
    with unit.Unit(fake_firmware, tmp_path / "flash") as u:
        u.run(1000)
        assert u.status()["power"] == "on"                                           # low hold bit, but the car still gives power
        took = u.switch_off(step=100)
        assert (u.state, u.status()["off_by"]) == ("switched-off", "hold")
        assert 12900 <= took <= 13300


def test_injected_frame_is_not_delayed_by_the_bus_script(emulator, fake_firmware, tmp_path):
    """While the processor idles, the emulator jumps to the next event: the nearer one of queue and bus script."""
    (tmp_path / "lowboot").write_bytes(LOOP)
    (tmp_path / "script").write_text("5000 1 F0 04 FF 48 34\n")
    with unit.Unit(fake_firmware, tmp_path / "flash",
                   extra=["--bus-script", str(tmp_path / "script"), "--bus-log", str(tmp_path / "bus")]) as u:
        for _ in range(2):
            u.send(unit.BMBT, unit.NAV_GT, 0x49, 0x81)
        u.run(400)
    times = [float(line.split()[0]) for line in (tmp_path / "bus").read_text().splitlines()]
    assert len(times) == 2 and times[0] < 20 and times[1] < 50


def test_gyro_scale(emulator, fake_firmware, tmp_path):
    """The ADC reads 0x800 plus 20.48 steps per degree/s on input 2: 25 mV per degree/s, 12 bits over 5 V (sensors.c)."""
    code = [0x3C10FF90, 0x26107000, 0x24090002, 0xAE09000C,      # s0 = 0xFF907000; channel 2
            0x3C0A8010, 0x8E090010, 0, 0xAD490000, 0x1000FFFC, 0]     # copy the result to BUFFER again and again
    (tmp_path / "lowboot").write_bytes(struct.pack(">%dI" % len(code), *code))
    with unit.Unit(fake_firmware, tmp_path / "flash", extra=["--dump", str(tmp_path / "ram")]) as u:
        u.command("W 10")
        u.run(10)
    assert struct.unpack_from(">I", (tmp_path / "ram").read_bytes(), BUFFER)[0] >> 8 == 0x800 + 204


def test_emulator_ends_when_its_client_is_gone(emulator, fake_firmware, tmp_path):
    (tmp_path / "lowboot").write_bytes(struct.pack(">III", 0x25290001, 0x1000FFFE, 0))    # counts, so nothing is skipped
    u = unit.Unit(fake_firmware, tmp_path / "flash")
    try:
        u._sock.sendall(b"run 80000000\n")                       # hours of host time
        u._in.close()
        u._sock.close()
        assert u._process.wait(20) == 5
    finally:
        u._process.kill()
        u._process.wait()
        u._sock = None
        u._tmp.cleanup()


def test_lockstep_reports_a_failed_start(emulator, fake_firmware, tmp_path):
    with pytest.raises(unit.EmulatorError, match="exit code 1"):
        unit.Unit(fake_firmware, tmp_path / "flash", disc=tmp_path / "missing")
