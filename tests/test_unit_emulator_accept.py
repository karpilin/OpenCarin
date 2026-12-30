"""evidence/checks/unit_disc.py and tools/unit_emulator/accept_matrix.py: patches, expectations, exit codes.

Synthetic data only: a tiny ISO 9660 image, no firmware; the emulator itself is replaced by a function where a run is needed.
"""

import argparse
import contextlib
import json
import struct
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "tools" / "unit_emulator"), str(REPO / "evidence" / "checks")]

from carin.parser.iso import CD_SYNC, IsoImage  # noqa: E402
import accept_matrix  # noqa: E402
import unit_disc  # noqa: E402
import unit_tool  # noqa: E402
from unit import Read, parse_disc_patch, png_bytes  # noqa: E402

SECTOR = 2048
BIBLIOGR = b"CD-ID  1\rDB-REL  34\rBSW-REL 10 11\rBSW-REL 98 10 11\r"
LONG = b"".join(b"line %04d\r" % i for i in range(300))        # 3000 bytes, two sectors


def record(name, lba, size, directory=False):
    length = 33 + len(name) + (len(name) + 1) % 2
    body = struct.pack("<I", lba) + struct.pack(">I", lba) + struct.pack("<I", size) + struct.pack(">I", size)
    raw = bytes([length, 0]) + body + bytes(7) + bytes([2 if directory else 0, 0, 0]) + struct.pack("<H", 1) + struct.pack(">H", 1)
    return (raw + bytes([len(name)]) + name).ljust(length, b"\0")


def iso_bytes():
    """PVD at 16, root directory at 18, /DB at 19, BIBLIOGR 20, LONG 21-22, database 23-24 (/carindb), /DB/DATA 25."""
    superblock = bytearray(2 * SECTOR)
    struct.pack_into(">IHBB", superblock, 0, 1, 0x12, 0, 0)
    struct.pack_into(">HH", superblock, 0x20, 1, 8)
    files = [(b"BIBLIOGR;1", 20, BIBLIOGR), (b"LONG.TXT;1", 21, LONG), (b"carindb", 23, bytes(superblock))]
    image = bytearray(26 * SECTOR)
    root = record(b"\0", 18, SECTOR, True) + record(b"\1", 18, SECTOR, True) + record(b"DB", 19, SECTOR, True)
    for name, lba, data in files:
        root += record(name, lba, len(data))
        image[lba * SECTOR:lba * SECTOR + len(data)] = data
    pvd = bytearray(SECTOR)
    pvd[:6] = b"\1CD001"
    pvd[40:72] = b"NAV_DB".ljust(32)
    pvd[156:190] = record(b"\0", 18, SECTOR, True)
    sub = record(b"\0", 19, SECTOR, True) + record(b"\1", 18, SECTOR, True) + record(b"DATA;1", 25, 4)
    for lba, data in ((16, pvd), (18, root), (19, sub), (25, b"data")):
        image[lba * SECTOR:lba * SECTOR + len(data)] = data
    return bytes(image)


def raw_cd(flat):
    return b"".join(CD_SYNC + b"\0\0\0\x02" + bytes(8) + flat[i:i + SECTOR] + bytes(280) for i in range(0, len(flat), SECTOR))


@pytest.fixture(params=["flat", "raw"])
def image(request, tmp_path):
    path = tmp_path / "disc.img"
    path.write_bytes(iso_bytes() if request.param == "flat" else raw_cd(iso_bytes()))
    image = IsoImage(str(path))
    yield image
    image.close()


def after(changes, image=None):
    """The user data of the disc with the changes laid over it."""
    out = bytearray(iso_bytes())
    for offset, data in unit_disc.compose(image, changes):
        out[offset:offset + len(data)] = data
    return bytes(out)


# ---------------------------------------------------------------- patches
def test_replace_text(image):
    assert unit_disc.compose(image, [("replace", "/BIBLIOGR:DB-REL  34=DB-REL  32")]) == [(20 * SECTOR + 9, b"DB-REL  32")]
    assert after([("replace", "/bibliogr:DB-REL  34=DB-REL  32")], image)[20 * SECTOR:][:len(BIBLIOGR)] == BIBLIOGR.replace(b"34", b"32")


def test_replace_escapes(image):
    changes = [("replace", r"/BIBLIOGR:34\rBSW-REL 10=34\x3dXSW-REL\x2010")]
    assert unit_disc.compose(image, changes)[0][1] == b"34=XSW-REL 10"


def test_replace_across_a_sector_border(image):
    at = LONG.index(b"line 0204")
    assert at < SECTOR < at + 9
    assert unit_disc.compose(image, [("replace", "/LONG.TXT:line 0204=LINE 9999")]) == [(21 * SECTOR + at, b"LINE 9999")]


@pytest.mark.parametrize("change, message", [
    (("replace", "/BIBLIOGR:DB-REL  34=DB-REL  3"), "10 bytes cannot be replaced by 9"),
    (("replace", "/BIBLIOGR:10 11=10 12"), "occurs 2 times"),
    (("replace", "/BIBLIOGR:DB-REL  35=DB-REL  32"), "occurs 0 times"),
    (("replace", "/NONE:a=b"), "no file /NONE"),
    (("replace", "/BIBLIOGR:abc"), "no '='"),
    (("patch-file", "/BIBLIOGR:%d=0000" % (len(BIBLIOGR) - 1)), "outside /BIBLIOGR"),
    (("patch-file", "/BIBLIOGR:-1=00"), "outside /BIBLIOGR"),
    (("patch-file", "/BIBLIOGR:0="), "no bytes"),
    (("patch", "0x10=0"), "hex"),
    (("patch", "%d=0000" % (26 * SECTOR - 1)), "not on this disc"),
    (("patch", "-5=00"), "not on this disc"),
    (("rename", "/BIBLIOGR=BIB"), "has 8 characters, not 3"),
    (("rename", "/NONE=XXXX"), "no directory record"),
])
def test_changes_that_do_not_fit(image, change, message):
    with pytest.raises(ValueError, match=message):
        unit_disc.compose(image, [change])


def test_changes_build_on_each_other(image):
    changes = [("replace", "/BIBLIOGR:98 10 11=98 10 12"), ("replace", "/BIBLIOGR:10 11=10 13"), ("patch", "0x8028=58")]
    got = after(changes, image)
    assert got[20 * SECTOR:][:len(BIBLIOGR)] == b"CD-ID  1\rDB-REL  34\rBSW-REL 10 13\rBSW-REL 98 10 12\r"
    assert got[0x8028:0x802E] == b"XAV_DB"


def test_pseudo_files(image):
    assert unit_disc.compose(image, [("patch-file", "@PVD:0x28=58"), ("patch-file", "@SUPERBLOCK:0x22=0009")]) == \
        [(0x8028, b"X"), (23 * SECTOR + 0x22, b"\0\x09")]


@pytest.mark.parametrize("path, new", [("/BIBLIOGR", "XIBLIOGR"), ("/bibliogr", "XIBLIOGR"), ("/DB/DATA", "XATA"), ("/DB", "XB")])
def test_rename(image, tmp_path, path, new):
    changed = tmp_path / "changed.iso"
    changed.write_bytes(after([("rename", f"{path}={new}")], image))
    disc = IsoImage(str(changed))
    names = set(disc.files)
    disc.close()
    assert names ^ set(image.files) == {"/BIBLIOGR": {"/BIBLIOGR", "/XIBLIOGR"}, "/DB/DATA": {"/DB/DATA", "/DB/XATA"},
                                        "/DB": {"/DB/DATA", "/XB/DATA"}}[path.upper()]


def test_rename_behind_a_sector_border_of_the_directory(tmp_path):
    """Records do not cross sectors: the rest of the first sector is zero, and the search goes on in the second."""
    flat = bytearray(iso_bytes())
    entries, first = b"".join(record(b"FILE%03d;1" % i, 25, 4) for i in range(40)), record(b"\0", 26, 2 * SECTOR, True)
    first += entries
    assert len(first) < SECTOR
    second = record(b"LAST.TXT;1", 25, 4)
    flat += first.ljust(SECTOR, b"\0") + second.ljust(SECTOR, b"\0")
    flat[16 * SECTOR + 156:16 * SECTOR + 190] = record(b"\0", 26, 2 * SECTOR, True)
    path = tmp_path / "long.iso"
    path.write_bytes(flat)
    image = IsoImage(str(path))
    assert unit_disc.compose(image, [("rename", "/LAST.TXT=XAST.TXT")]) == [(27 * SECTOR + 33, b"XAST.TXT")]
    image.close()


# ---------------------------------------------------------------- expectations
def options(*argv):
    return unit_disc.parser().parse_args(["disc.img", *argv])


RESULT = {"disc_state": "accepted", "map_drawn": False, "reads": 6, "sectors_read": 368, "last_read": "",
          "sectors_read_by_file": {"/CARINET": 5, "/carindb": 300}, "label": [], "page": "destination-list", "traps": 0,
          "trap_processes": [], "reset_ms": None, "read_errors": 0, "missing_sectors": 0}


@pytest.mark.parametrize("argv, holds", [
    (["--expect", "accepted"], [True]), (["--expect", "refused"], [False]),
    (["--expect-map", "no", "--expect-reads", "6"], [True, True]), (["--expect-map", "yes", "--expect-reads", "7"], [False, False]),
    (["--expect-page", "destination-list"], [True]), (["--expect-page", "please-wait"], [False]),
    (["--expect-reads", ">=6"], [True]), (["--expect-reads", ">=7"], [False]),
    (["--expect-sectors-of", "/CARINDB=300", "--expect-sectors-of", "/carindb>=301"], [True, False]),
    (["--expect-no-read-of", "/ABSTRACT", "--expect-no-read-of", "/CARINET"], [True, False]),
])
def test_compare(argv, holds):
    assert [h for h, _ in unit_disc.compare(RESULT, options(*argv))] == holds


@pytest.mark.parametrize("argv", [["--expect", "ok"], ["--expect-reads", "-1"], ["--expect-sectors-of", "/carindb"], ["--expect-reads", "<5"]])
def test_bad_expectations(argv, capsys):
    with pytest.raises(SystemExit) as e:
        options(*argv)
    assert e.value.code == unit_disc.USAGE


def test_changes_keep_their_order():
    a = options("--replace", "/A:b=c", "--patch", "1=00", "--replace", "/D:e=f")
    assert a.changes == [("replace", "/A:b=c"), ("patch", "1=00"), ("replace", "/D:e=f")]


# ---------------------------------------------------------------- the outcome of one boot
def picture(colour):
    return png_bytes(400, 234, bytes(colour) * (400 * 234))


LIST, WAIT, BLACK = (1, 2, 3), (9, 9, 9), (0, 0, 0)
TRAP = "\ndbq (pid 00000023):\nTrap #0004(Address error during read or fetch) occurred\nmodule \"dbq\" info\n"
NAMELESS = "\n (pid 819D7C38):\nTrap #0020(UTLB Miss (Segmentation violation)) occurred\n"


@pytest.fixture
def boot(monkeypatch, tmp_path):
    """observe() on a synthetic disc, with run_disc.run replaced by a function that writes what a run writes."""
    disc, out = tmp_path / "disc.iso", tmp_path / "out"
    disc.write_bytes(iso_bytes())
    monkeypatch.setattr(unit_disc, "make_flash", lambda fw, work, language, position: ("flash", position))
    monkeypatch.setattr(unit_disc, "LIST_PANE_SHA256", unit_disc.pane_sha256(picture(LIST)))
    monkeypatch.setattr(unit_disc, "WAIT_SHA256", str(WAIT))

    def go(page=LIST, state="accepted", console="", reads="16,48", patches=(), drawn=True, ms=1):
        def run(fw, flash, work, disc, position, out, files):
            assert not (out / "map.png").exists()               # nothing of an earlier run is left
            assert flash == ("flash", (0, 0)) and position == (0, 0)
            go.patches = [p for f in files for p in parse_disc_patch(f.read_text())]
            (out / "log").mkdir(exist_ok=True)
            (out / "navigation.png").write_bytes(picture(page))
            (out / "map.png").write_bytes(b"")
            (out / "reads.csv").write_text(f"ms,lba,count,file,offset,files\n{ms},{reads},/carindb,0,/carindb+0:1\n")
            (out / "log" / "console.txt").write_text("start\n" + console)
            (out / "log" / "atapi.log").write_text("")
            (out / "result.json").write_text("{}")
            return dict(RESULT, disc_state=state, accepted=state == "accepted", map_drawn=drawn, frames={"navigation": str(page)})

        monkeypatch.setattr(unit_disc.run_disc, "run", run)
        return unit_disc.observe(None, tmp_path, disc, (0, 0), patches, out)
    go.disc, go.out = disc, out
    return go


@pytest.mark.parametrize("given, state, page, drawn", [
    ({}, "accepted", "destination-list", True),
    ({"reads": "16,7"}, "unclear", "destination-list", False),              # the superblock, sector 23, was not read
    ({"page": WAIT}, "unclear", "please-wait", False),
    ({"page": BLACK}, "unclear", "other", False),
    ({"console": TRAP}, "crashed", "destination-list", True),
    ({"console": TRAP, "drawn": False}, "crashed", "destination-list", False),
    ({"console": TRAP, "page": WAIT}, "crashed", "please-wait", False),
    ({"console": NAMELESS, "page": BLACK, "state": "unclear"}, "crashed", "other", False),
    ({"state": "refused", "page": BLACK, "drawn": False}, "refused", "incorrect-disc", False),
    ({"state": "no-disc", "page": BLACK, "drawn": False, "console": TRAP}, "no-disc", "no-disc", False),
])
def test_observe(boot, given, state, page, drawn):
    result = boot(**given)
    assert (result["disc_state"], result["page"], result["map_drawn"]) == (state, page, drawn)
    assert result["accepted"] is (state == "accepted")
    assert result["traps"] == ("console" in given)
    assert result["last_read"].startswith("LBA 16+")


@pytest.mark.parametrize("pages, page", [({"menu": "a", "navigation": str(LIST)}, "destination-list"), ({"menu": "a"}, "none"), ({}, "none")])
@pytest.mark.parametrize("console, traps", [("", 0), (TRAP, 1)])
def test_observe_a_reset(boot, monkeypatch, pages, page, console, traps):
    """The software resets the unit: a result with its own state, whether or not processes crashed before, not an error."""
    boot(console=console)                                     # makes go() install its function, which is wrapped here
    whole = unit_disc.run_disc.run

    def run(fw, flash, work, disc, position, out, files):
        result = whole(fw, flash, work, disc, position, out, files)
        if "navigation" not in pages:
            (out / "navigation.png").unlink()
        (out / "result.json").write_text(json.dumps(dict(result, disc_state="reset", accepted=False, map_drawn=False, frames=pages, reset_ms=33704)))
        raise unit_disc.run_disc.UnitReset("the software reset the unit at 33704 ms")

    monkeypatch.setattr(unit_disc.run_disc, "run", run)
    out = boot.out
    result = unit_disc.observe(None, out.parent, boot.disc, (0, 0), [], out)
    assert (result["disc_state"], result["page"], result["traps"], result["reset_ms"]) == ("reset", page, traps, 33704)
    assert not result["accepted"] and not result["map_drawn"] and result["fingerprint"]
    assert result["last_read"].startswith("LBA 16+")


def test_an_emulator_error_is_not_taken_for_a_reset(boot, monkeypatch):
    boot()
    def run(*a):
        raise unit_disc.EmulatorError("the machine stopped after 5 ms: reset-loop")
    monkeypatch.setattr(unit_disc.run_disc, "run", run)
    with pytest.raises(unit_disc.EmulatorError, match="reset-loop"):
        unit_disc.observe(None, boot.out.parent, boot.disc, (0, 0), [], boot.out)


def test_observe_passes_the_patches_on(boot):
    patches = [(0x8028, b"X"), (5, b"\0\1")]
    boot(patches=patches)
    assert boot.patches == patches
    boot()                                                    # a second run into the same directory
    assert boot.patches == []


def test_fingerprint_covers_the_logs(boot):
    assert boot()["fingerprint"] == boot()["fingerprint"] != boot(console="x")["fingerprint"]


def test_reads_are_compared_without_their_times(boot):
    one, other, elsewhere = boot(), boot(ms=2), boot(reads="17,48")
    assert one["reads_sha256"] == other["reads_sha256"] != elsewhere["reads_sha256"]
    assert one["fingerprint"] != other["fingerprint"]


def test_reads_are_compared_in_their_order(boot):
    one, other = boot(reads="16,48,,,\n2,100,64"), boot(reads="100,64,,,\n2,16,48")
    assert one["reads_sha256"] != other["reads_sha256"]
    assert one["read_set_sha256"] == other["read_set_sha256"] != boot()["read_set_sha256"]
    assert boot(reads="16,48,,,\n2,16,48")["read_set_sha256"] != boot()["read_set_sha256"]      # each as often


@pytest.mark.parametrize("order, reads, options, code", [("b", "a", (), 1), ("b", "a", ("--reads-in-any-order",), 0), ("b", "b", ("--reads-in-any-order",), 1)])
def test_same_reads_in_any_order(fake, order, reads, options, code):
    fake.patched = {"reads_sha256": order, "read_set_sha256": reads}
    assert fake("--expect-same-as-unpatched", *options, *PATCH) == code


@pytest.mark.parametrize("name", ["result.json", "reads.csv", "log/atapi.log", "log/console.txt"])
def test_fingerprint_covers_every_log(tmp_path, name):
    (tmp_path / "log").mkdir()
    for log in unit_disc.LOGS:
        (tmp_path / log).write_text("a")
    before = unit_disc.fingerprint(tmp_path)
    (tmp_path / name).write_text("b")
    assert unit_disc.fingerprint(tmp_path) != before


def test_traps():
    assert unit_disc.traps("start\n" + TRAP + NAMELESS + TRAP) == (3, ["?", "dbq"])
    assert unit_disc.traps("Checkdisk found NO errors\n") == (0, [])


def test_pane_is_the_left_part_only():
    def split(left, right, below):
        rows = [bytes(left) * 225 + bytes(right) * 175] * 210 + [bytes(below) * 400] * 24
        return unit_disc.pane_sha256(png_bytes(400, 234, b"".join(rows)))
    assert split(LIST, WAIT, BLACK) == split(LIST, BLACK, WAIT) != split(BLACK, WAIT, BLACK)


# ---------------------------------------------------------------- exit codes
@pytest.fixture
def fake(monkeypatch, tmp_path):
    """A disc, and an emulator that refuses it as soon as anything is patched, or does what `fake.patched` says."""
    disc = tmp_path / "disc.iso"
    disc.write_bytes(iso_bytes())

    def observe(fw, work, disc, position, patches, out):
        run.calls.append((position, list(patches)))
        (out / "log").mkdir(parents=True)
        (out / "reads.csv").write_text("")
        plain = dict(RESULT, frames={"navigation": "a"}, reads_sha256="a", read_set_sha256="a")
        if patches and isinstance(run.patched, Exception):
            raise run.patched
        return dict(plain, **run.patched) if patches else plain

    def run(*argv):
        run.calls = []
        return unit_disc.main([str(disc), "--work", str(tmp_path / "work"), *argv])

    run.patched = {"disc_state": "refused", "frames": {"navigation": "b"}, "reads_sha256": "b"}
    monkeypatch.setattr(unit_disc, "prepare", lambda work, iso: None)
    monkeypatch.setattr(unit_disc, "observe", observe)
    return run


PATCH = ("--patch", "0x8028=58")


def test_exit_codes(fake, capsys):
    assert fake("--expect", "accepted") == unit_disc.HOLDS
    assert "PASS disc accepted" in capsys.readouterr().out
    assert fake("--expect", "accepted", *PATCH) == unit_disc.FAILS
    assert "FAIL disc refused, expected accepted" in capsys.readouterr().out


def test_the_boots_get_the_place_and_the_changes(fake, monkeypatch):
    def s6_bits(fw, work, disc, position, patches, out):
        fake.calls.append(("s6", position, list(patches)))
        return {14: [(1, [6])], 16: []}

    monkeypatch.setattr(unit_disc, "s6_bits", s6_bits)
    assert fake("--pos=1.5,-2.5", "--expect-same-as-unpatched", "--expect-s6-bits", "14", *PATCH) == unit_disc.FAILS
    here, change = (1.5, -2.5), [(0x8028, b"X")]
    assert fake.calls == [(here, change), ("s6", here, change), (here, [])]


@pytest.mark.parametrize("frames, reads, code", [("a", "a", 0), ("b", "a", 1), ("a", "b", 1)])
def test_same_as_unpatched(fake, frames, reads, code):
    fake.patched = {"frames": {"navigation": frames}, "reads_sha256": reads}
    assert fake("--expect-same-as-unpatched", *PATCH) == code


def test_a_reset_is_judged(fake, monkeypatch, capsys):
    fake.patched = {"disc_state": "reset", "page": "none", "reset_ms": 33704}
    monkeypatch.setattr(unit_disc, "s6_bits", lambda *a: pytest.fail("no RAM to look at after a reset"))
    assert fake("--expect", "reset", "--expect-page", "none", *PATCH) == unit_disc.HOLDS
    assert "the software reset the unit at 33704 ms" in capsys.readouterr().out
    assert fake("--expect", "accepted", *PATCH) == unit_disc.FAILS
    assert fake("--expect-s6-bits", "14", *PATCH) == unit_disc.ERROR          # says nothing about the width
    assert fake("--expect", "crashed", "--expect-s6-bits", "14", *PATCH) == unit_disc.FAILS
    assert "reset" not in (fake("--expect", "accepted"), capsys.readouterr().out.split("SUMMARY FAIL")[-1])[1]


@pytest.mark.parametrize("change", [{"disc_state": "reset"}, {"disc_state": "crashed"}, {"page": "other"}, {"traps": 1}, {"trap_processes": ["dbq"]}])
def test_a_crash_behind_the_same_pictures_is_not_the_same(fake, change, capsys):
    fake.patched = change
    assert fake("--expect-same-as-unpatched", *PATCH) == unit_disc.FAILS
    out = capsys.readouterr().out
    assert "FAIL state, page and traps differ" in out and "PASS pictures equal" in out and "PASS READ commands" in out


@pytest.mark.parametrize("change, text", [({"read_errors": 33}, "33 READ commands failed"), ({"missing_sectors": 7}, "the image is 7 sectors short")])
def test_a_damaged_image_is_no_answer(fake, change, text, capsys):
    fake.patched = change
    assert fake("--expect", "accepted", *PATCH) == unit_disc.ERROR
    out = capsys.readouterr().out
    assert f"ERROR this run: {text}" in out and "PASS" not in out and "FAIL" not in out
    assert fake("--expect", "accepted", "--allow-damaged", *PATCH) == unit_disc.HOLDS
    assert f"INFO this run: {text}" in capsys.readouterr().out


@pytest.mark.parametrize("error", [unit_disc.EmulatorError("firmware reset"), OSError("disk full"), ValueError("x")])
def test_an_error_is_no_answer_and_leaves_nothing_behind(fake, tmp_path, capsys, error):
    fake.patched = error
    assert fake("--expect", "refused", *PATCH) == unit_disc.ERROR == 3
    out = capsys.readouterr().out
    assert out.startswith("ERROR") and "PASS" not in out and "FAIL" not in out
    assert not list((tmp_path / "work" / "checks").iterdir())


def test_out_is_kept(fake, tmp_path):
    fake("--expect", "refused", "--out", str(tmp_path / "kept"), *PATCH)
    assert (tmp_path / "kept" / "reads.csv").is_file()


@pytest.mark.parametrize("argv", [
    [], ["--expect-same-as-unpatched"], ["--expect", "refused", "--replace", "/BIBLIOGR:abc=de"],
    ["--expect", "accepted", "--patch", "0xFFFFFFFFFF=00"], ["--expect", "accepted", "--patch=-5=00"],
    ["--expect-no-read-of", "/carindbx"], ["--expect-sectors-of", "/TYPO=0"], ["--expect-no-read-of", "@SUPERBLOCK"],
    ["--expect-map", "no"], ["--expect-map", "no", "--expect", "refused"], ["--expect", "refused", "--reads-in-any-order"],
    ["--expect-same-as-unpatched", "--patch", "0x8028=4E"],             # "N" is there already
])
def test_usage_errors(fake, argv, capsys):
    with pytest.raises(SystemExit) as e:
        fake(*argv)
    assert e.value.code == unit_disc.USAGE


def test_section6_needs_a_database(fake, tmp_path, monkeypatch):
    (tmp_path / "disc.iso").write_bytes(iso_bytes().replace(b"carindb", b"nothing"))
    with pytest.raises(SystemExit) as e:
        fake("--expect-s6-bits", "14")
    assert e.value.code == unit_disc.USAGE


def test_cannot_run(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("CARIN_DATASET", raising=False)
    assert unit_disc.main([str(tmp_path / "none.iso"), "--expect", "accepted"]) == unit_disc.CANNOT_RUN
    monkeypatch.setenv("OCUE_EMU", str(tmp_path / "no-emulator"))
    disc = tmp_path / "disc.iso"
    disc.write_bytes(iso_bytes())
    assert unit_disc.main([str(disc), "--expect", "accepted"]) == unit_disc.CANNOT_RUN
    assert capsys.readouterr().out.count("CANNOT RUN") == 2


@pytest.mark.parametrize("old_binary", [True, False])
@pytest.mark.parametrize("make", ["fails", "missing"])
def test_build(tmp_path, monkeypatch, capsys, old_binary, make):
    """An old binary answers only when there is no make, and then with a note; never for sources that do not compile."""
    def run(command, **kwargs):
        assert command == ["make", "-C", str(tmp_path)] and kwargs["check"] is True
        if make == "missing":
            raise FileNotFoundError("make")
        raise unit_disc.subprocess.CalledProcessError(2, "make", output="main.c:1: error: x\nmake: stop\n")

    monkeypatch.delenv("OCUE_EMU", raising=False)
    monkeypatch.setattr(unit_disc, "TOOL", tmp_path)
    monkeypatch.setattr(unit_disc, "locked", lambda work: contextlib.nullcontext())
    monkeypatch.setattr(unit_disc.subprocess, "run", run)
    if old_binary:
        (tmp_path / "build").mkdir()
        (tmp_path / "build" / "mk4emu").write_bytes(b"")
    if old_binary and make == "missing":
        unit_disc.build_emulator(tmp_path)
        assert capsys.readouterr().out.startswith("INFO make is not there")
    else:
        with pytest.raises(unit_disc.CannotRun, match=r"main.c:1: error: x \| make: stop$" if make == "fails" else "cannot be built"):
            unit_disc.build_emulator(tmp_path)


@pytest.mark.skipif(sys.platform == "win32", reason="needs a shell script as make")
def test_build_with_a_make_that_fails(tmp_path, monkeypatch):
    """The real subprocess.run: a make that ends with an error is not passed over, although an old binary is there."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "mk4emu").write_bytes(b"")
    make = tmp_path / "bin" / "make"
    make.write_text('#!/bin/sh\necho "called with $*"\nexit 2\n')
    make.chmod(0o755)
    monkeypatch.delenv("OCUE_EMU", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setattr(unit_disc, "TOOL", tmp_path)
    monkeypatch.setattr(unit_disc, "locked", lambda work: contextlib.nullcontext())
    with pytest.raises(unit_disc.CannotRun, match="called with -C"):
        unit_disc.build_emulator(tmp_path)
    make.write_text("#!/bin/sh\nexit 0\n")
    unit_disc.build_emulator(tmp_path)


@pytest.mark.parametrize("old_binary", [True, False])
def test_a_work_directory_that_cannot_be_made(tmp_path, monkeypatch, capsys, old_binary):
    monkeypatch.delenv("OCUE_EMU", raising=False)
    monkeypatch.setattr(unit_disc, "TOOL", tmp_path)
    if old_binary:
        (tmp_path / "build").mkdir()
        (tmp_path / "build" / "mk4emu").write_bytes(b"")
    (tmp_path / "file").write_bytes(b"")
    with pytest.raises(unit_disc.CannotRun, match="work directory .* cannot be written"):
        unit_disc.build_emulator(tmp_path / "file" / "work")
    assert capsys.readouterr().out == ""


def test_a_given_emulator_is_not_built(tmp_path, monkeypatch):
    given = tmp_path / "mk4emu"
    given.write_bytes(b"")
    monkeypatch.setenv("OCUE_EMU", str(given))
    monkeypatch.setattr(unit_disc.subprocess, "run", lambda *a, **k: pytest.fail("make was called"))
    unit_disc.build_emulator(tmp_path)
    monkeypatch.setenv("OCUE_EMU", str(tmp_path / "none"))
    with pytest.raises(unit_disc.CannotRun, match="no such file"):
        unit_disc.build_emulator(tmp_path)


def test_missing_update_cd(tmp_path, monkeypatch):
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux only")
    monkeypatch.setattr(unit_disc, "build_emulator", lambda work: None)
    with pytest.raises(unit_disc.CannotRun, match="update CD"):
        unit_disc.prepare(tmp_path, tmp_path / "missing.iso")


@pytest.mark.parametrize("error", [OSError("x"), ValueError("not the V32 CD")])
def test_unusable_update_cd(tmp_path, monkeypatch, error):
    def extract(work, iso):
        raise error

    if not sys.platform.startswith("linux"):
        pytest.skip("Linux only")
    (tmp_path / "sw.iso").write_bytes(b"")
    monkeypatch.setattr(unit_disc, "build_emulator", lambda work: None)
    monkeypatch.setattr(unit_disc, "extract", extract)
    with pytest.raises(unit_disc.CannotRun, match="cannot be taken out"):
        unit_disc.prepare(tmp_path, tmp_path / "sw.iso")


def test_dataset_directory(tmp_path, monkeypatch):
    (tmp_path / "x.img").write_bytes(b"")
    monkeypatch.setenv("CARIN_DATASET", str(tmp_path))
    assert unit_disc.find_image("dataset/x.img") == tmp_path / "x.img"
    assert unit_disc.find_image("none") is None


# ---------------------------------------------------------------- the matrix
def test_matrix_cases():
    cases = accept_matrix.all_cases()
    assert len({c.name for c in cases}) == len(cases)
    assert all(c.predicted in (None, accept_matrix.YES, accept_matrix.NO) for c in cases)
    assert "--replace '/BIBLIOGR:BSW-REL 10 11=BSW-REL 10 10' --expect refused" in \
        next(c for c in cases if c.name == "dvd-bsw-only-10").command("refused")


def test_matrix_predictions_at_the_edges_of_the_window():
    cases = {c.name: c for c in accept_matrix.all_cases()}
    for name in ("cd-bsw-no-lists-dbrel-", "cd-bsw-old-list-dbrel-", "dvd-bsw-12-13-dbrel-"):
        assert [cases[name + n].predicted == accept_matrix.YES for n in ("13", "14", "32", "33")] == [False, True, True, False]


def test_matrix_changes_the_sub_revision_to_the_other_one():
    for case in accept_matrix.discs() + accept_matrix.other_cities():
        if case.changes:
            assert case.changes == (("patch-file", "@SUPERBLOCK:0x22=" + ("0009" if case.image.endswith(".img") else "0008")),)


def test_matrix_changes_the_field_it_names():
    changes = {c.name: c.changes for c in accept_matrix.database()}
    for name, change in (("cd-sb-unit-512", "0x2c=0200"), ("cd-sb-subrev-9", "0x22=0009"), ("cd-sb-dbrel-13", "0x1a=000d")):
        assert changes[name] == (("patch-file", "@SUPERBLOCK:" + change),)


def test_matrix_shows_every_disc_unchanged_and_changed_at_two_cities():
    cases = accept_matrix.discs() + accept_matrix.other_cities()
    for image in {c.image for c in cases}:
        plain, changed = ({c.position for c in cases if c.image == image and bool(c.changes) is x} for x in (False, True))
        assert plain == changed and len(plain) >= 2, image


def test_matrix_bad_expression(capsys):
    with pytest.raises(SystemExit) as e:
        accept_matrix.main(["--only", "("])
    assert e.value.code == unit_disc.USAGE and "not a regular expression" in capsys.readouterr().err


def test_section6_width_in_ram(monkeypatch):
    """Two tiles were read; one lies in the RAM as decoded with 14 bits."""
    monkeypatch.setattr(unit_disc, "packed_tiles", lambda volume, reads: iter([b"AAAA", b"BBBB"]))
    same = bytes(range(64))                                   # equal under both widths, so no proof; nor is one repeated byte or a short rest
    monkeypatch.setattr(unit_disc, "sections", lambda volume, raw, subrel: [
        same, bytes([subrel]) * 64, ((raw + b"%dxyz." % subrel) * 10)[:64], b"short%d" % subrel])
    found = unit_disc.widths_in(same + bytes([8]) * 64 + bytes([9]) * 64 + b"short8 short9" + b"AAAA8xyz." * 10 + b"yy", None, [])
    assert found == {14: [(0x41414141, [2])], 16: []}


@pytest.mark.parametrize("n14, n16, holds14, holds16", [
    (5, 0, True, False), (0, 1, False, True), (3, 3, False, False),
    (1, 8, False, True), (2, 1, True, False),                  # single sections match the original width too
])
def test_section6_expectation(n14, n16, holds14, holds16):
    result = dict(RESULT, s6_bits={14: [(1, [6])] * n14, 16: [(1, [6])] * n16})
    for bits, holds in (("14", holds14), ("16", holds16)):
        assert unit_disc.compare(result, options("--expect-s6-bits", bits))[0][0] is holds


def test_sections_are_decoded_with_the_sub_revision_asked_for(monkeypatch):
    """15 entries of offset and count at layout[5]; an empty section, and one at the end of the tile, which is shorter."""
    def decode(raw, table, db_rel, subrel, sector_size, decoder=None):
        assert (raw, table, db_rel, sector_size) == (b"raw", {5: 8}, 33, 512)
        if subrel == 7:
            raise IndexError("off the block")
        entries = b"".join(struct.pack(">HH", 100 + 64 * i, i != 3) for i in range(15))
        body = b"".join(bytes([subrel, i]) * 32 for i in range(15))
        return argparse.Namespace(dst=bytearray(bytes(8) + entries.ljust(92, b"\0") + body[:-10]))

    monkeypatch.setattr(unit_disc.cf1, "decode_ctx", decode)
    volume = argparse.Namespace(layout={5: 8}, db_rel=33, sector_size=512)
    for subrel in (8, 9):
        want = [bytes([subrel, i]) * 32 for i in range(15)]
        want[3], want[14] = b"", want[14][:54]
        assert unit_disc.sections(volume, b"raw", subrel) == want
    assert unit_disc.sections(volume, b"raw", 7) == []


@pytest.mark.parametrize("patches", [[], [(0x8028, b"X")]])
def test_section6_boot(monkeypatch, tmp_path, patches):
    """The second boot gets the disc, the place and the changes, goes to the map and leaves no dump behind."""
    disc, seen = tmp_path / "disc.iso", {}
    disc.write_bytes(iso_bytes())

    class Unit:
        def __init__(self, fw, flash, **given):
            seen.update(given, steps=[], flash=flash)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            assert seen["extra"][0] == "--dump"
            Path(seen["extra"][1]).write_bytes(b"ram")

        def boot_to_menu(self):
            seen["steps"].append("menu")

        def to_map(self):
            seen["steps"].append("map")

        def reads(self):
            return ["reads"]

    monkeypatch.setattr(unit_disc, "Unit", Unit)
    monkeypatch.setattr(unit_disc, "make_flash", lambda fw, work, language, position: position)
    monkeypatch.setattr(unit_disc, "widths_in", lambda ram, volume, reads: (ram, volume.parts[0].lba, reads))
    assert unit_disc.s6_bits(None, tmp_path, disc, (1, 2), patches, tmp_path) == (b"ram", 23, ["reads"])
    assert (seen["disc"], seen["flash"], seen["gps"], seen["steps"]) == (disc, (1, 2), (1, 2), ["menu", "map"])
    assert seen["patches"] == ([patches] if patches else [])
    assert not (tmp_path / "ram.bin").exists()

    def fail(self):
        raise unit_disc.EmulatorError("stopped")

    monkeypatch.setattr(Unit, "to_map", fail)                 # the dump is written all the same
    with pytest.raises(unit_disc.EmulatorError):
        unit_disc.s6_bits(None, tmp_path, disc, (1, 2), patches, tmp_path)
    assert not (tmp_path / "ram.bin").exists()


def test_section6_lines(fake, monkeypatch, capsys):
    monkeypatch.setattr(unit_disc, "s6_bits", lambda *a: {14: [(0x1F9C403, [1, 2])], 16: [(0x10203, [6, 7])] * 2})
    assert fake("--expect-s6-bits", "16") == unit_disc.HOLDS
    assert "INFO tile 0x1f9c403: sections 1, 2 in RAM as decoded with 14 bits" in capsys.readouterr().out
    assert fake("--expect-s6-bits", "14") == unit_disc.FAILS


def test_section6_without_any_tile_is_no_answer(fake, monkeypatch, capsys):
    monkeypatch.setattr(unit_disc, "s6_bits", lambda *a: {14: [], 16: []})
    assert fake("--expect-s6-bits", "16") == unit_disc.ERROR
    out = capsys.readouterr().out
    assert "INFO disc accepted" in out and "ERROR no decoded road tile" in out and "PASS" not in out and "FAIL" not in out
    assert fake("--expect-s6-bits", "16", "--expect", "accepted") == unit_disc.ERROR
    out = capsys.readouterr().out
    assert "PASS disc accepted" in out and "ERROR no decoded road tile" in out and "SUMMARY" not in out


def test_section6_without_any_tile_does_not_hide_a_failure(fake, monkeypatch, capsys):
    monkeypatch.setattr(unit_disc, "s6_bits", lambda *a: {14: [], 16: []})
    assert fake("--expect-s6-bits", "16", "--expect", "accepted", *PATCH) == unit_disc.FAILS
    out = capsys.readouterr().out
    assert "FAIL disc refused" in out and "INFO no decoded road tile" in out and "SUMMARY FAIL 1" in out and "ERROR" not in out


def test_sub_revision_behind_each_width():
    assert unit_disc.S6_BITS == {14: 8, 16: 9}                 # CODEC-0013: 14 bits below sub-revision 9


def test_packed_tiles(tmp_path):
    """Blocks of a database at sector 100: only packed 0x00 tiles that were read as a whole, each once."""
    def block(number, length, kind, comp):
        body = b"".join(struct.pack(">IHBB", (number + i) << 8 | 1, 0, 1, 0).ljust(SECTOR, b"%d" % i) for i in range(length))
        return struct.pack(">IHBB", number << 8 | length, kind, comp, 0) + body[8:]

    data = (block(0, 1, 0x12, 0) + block(1, 2, 0, 1) + block(3, 1, 0, 0) + bytes(SECTOR) + block(5, 1, 0, 1) + block(6, 1, 0x16, 1)
            + block(7, 3, 0, 1))
    volume = argparse.Namespace(sector_size=SECTOR, parts=[argparse.Namespace(lba=100, size=len(data))],
                                read_sectors=lambda at, n: data[at * SECTOR:(at + n) * SECTOR])
    reads = [Read(0.0, 90, 19), Read(1.0, 101, 6), Read(2.0, 500, 64)]
    assert [struct.unpack(">I", raw[:4])[0] for raw in unit_disc.packed_tiles(volume, reads)] == [0x102, 0x501]
    assert [len(raw) for raw in unit_disc.packed_tiles(volume, reads)] == [2 * SECTOR, SECTOR]


def test_packed_tiles_of_the_second_database_file():
    """DB_1: its block numbers start at CARIN_WINDOW, its sectors at its own place on the disc."""
    from carin.parser.iso import CARIN_WINDOW

    def tile(number):
        return struct.pack(">IHBB", number << 8 | 1, 0, 1, 0).ljust(SECTOR, b"x")

    files = {0: tile(0) + tile(1), CARIN_WINDOW: tile(CARIN_WINDOW) + tile(CARIN_WINDOW + 1)}

    def read_sectors(at, n):
        base = at // CARIN_WINDOW * CARIN_WINDOW
        return files[base][(at - base) * SECTOR:(at - base + n) * SECTOR]

    volume = argparse.Namespace(sector_size=SECTOR, read_sectors=read_sectors, parts=[
        argparse.Namespace(lba=100, size=2 * SECTOR), argparse.Namespace(lba=300, size=2 * SECTOR)])
    got = list(unit_disc.packed_tiles(volume, [Read(0.0, 301, 1), Read(1.0, 100, 1)]))
    assert got == [tile(CARIN_WINDOW + 1), tile(0)]


def test_the_superblock_of_a_disc_with_small_units(monkeypatch):
    """512-byte units: the superblock is longer than the one unit its BLOCK_ID declares."""
    for unit, size in ((512, 1024), (2048, 2048)):
        monkeypatch.setattr(unit_disc, "CarinVolume", lambda image: argparse.Namespace(
            sector_size=unit, parts=[argparse.Namespace(lba=23)]))
        assert unit_disc.find_file(None, "@SUPERBLOCK") == unit_disc.IsoFile("@SUPERBLOCK", 23, size)


# ---------------------------------------------------------------- unit_tool.py
@pytest.mark.parametrize("tool, option", unit_tool.PROOF.items())
def test_what_the_code_of_a_tool_means(tmp_path, monkeypatch, capsys, tool, option):
    (tmp_path / "x.img").write_bytes(b"")
    monkeypatch.setenv("OCUE_WORK", str(tmp_path / "work"))
    monkeypatch.setattr(unit_tool, "prepare", lambda work, iso: None)
    for code, seen in ((0, 0), (1, 1 if tool == "edit_roundtrip.py" else 3), (2, 2), (4, 1), (7, 1), (11, 1), (12, 1)):
        monkeypatch.setattr(unit_tool, "run", lambda *a: code)
        assert unit_tool.main([tool, str(tmp_path / "x.img"), option]) == seen
    assert "ended with 12, the software reset the unit (run in the emulator)" in capsys.readouterr().out
    assert unit_tool.main([tool, str(tmp_path / "x.img")]) == 2
    assert unit_tool.main([tool, str(tmp_path / "none.img"), option]) == 77


@pytest.mark.parametrize("script", ["unit_tool.py", "unit_disc.py"])
def test_the_checks_start_by_themselves(script):
    """As the evidence runner starts them: their imports must not lean on the paths this file sets."""
    done = subprocess.run([sys.executable, str(REPO / "evidence" / "checks" / script)], capture_output=True, text=True)
    assert done.returncode == unit_disc.USAGE and "usage:" in done.stderr, done.stderr


def test_superblock_read(tmp_path):
    disc = tmp_path / "disc.iso"
    disc.write_bytes(iso_bytes())
    assert unit_disc.superblock_read(disc, [{"lba": "16", "count": "8"}])
    assert not unit_disc.superblock_read(disc, [{"lba": "16", "count": "7"}, {"lba": "24", "count": "2"}])


def test_matrix_changes_have_equal_length():
    for case in accept_matrix.all_cases():
        for kind, text in case.changes:
            if kind == "replace":
                old, new = text.split(":", 1)[1].split("=")
                assert len(old) == len(new), case.name


def test_matrix_table():
    row = {"case": "c", "changes": [], "disc_state": "refused", "map_drawn": False, "reads": 1, "sectors_read": 48,
           "last_read": "LBA 16+48: x;y", "claim": "FW-1", "agrees": False, "repeatable": False, "page": "incorrect-disc",
           "traps": 0, "trap_processes": [], "damage": ""}
    assert accept_matrix.table([row]).splitlines()[-1] == \
        "| c | none | refused (NOT REPEATABLE) | incorrect-disc | - | 0 | 1 / 48 | LBA 16+48: x | FW-1 DISAGREES |"
    row.update(disc_state="crashed", map_drawn=True, traps=2, trap_processes=["a", "b"], agrees=None, repeatable=True)
    assert "| crashed | incorrect-disc | yes | 2 (a, b) |" in accept_matrix.table([row])
    assert "| 1 / 48 (3 READ commands failed) |" in accept_matrix.table([dict(row, damage="3 READ commands failed")])


def test_matrix_command_states_the_outcome():
    case = accept_matrix.Case("c", "x.img", (("patch", "1=00"),))
    assert case.command("crashed", False).endswith("--patch 1=00 --expect crashed --expect-map no")
    assert case.command("unclear", False, "please-wait").endswith("--expect unclear --expect-page please-wait")
    assert case.command("reset", False, "none").endswith("--expect reset --expect-page none")


@pytest.fixture
def matrix(monkeypatch, tmp_path, capsys):
    """accept_matrix.main with two cases and an emulator that is a function of (case, number of the run)."""
    (tmp_path / "x.img").write_bytes(iso_bytes())
    change = (("patch", "0x8028=58"),)
    cases = [accept_matrix.Case("a", "x.img", claim="FW-1", predicted=accept_matrix.YES),
             accept_matrix.Case("b", "x.img", change, claim="FW-2", predicted=accept_matrix.NO)]
    monkeypatch.setattr(accept_matrix, "all_cases", lambda: cases)
    monkeypatch.setattr(unit_disc, "prepare", lambda work, iso: None)

    def go(outcome, *argv):
        def observe(fw, work, disc, position, patches, out):
            assert bool(patches) == (out.parent.name == "b")
            return dict(RESULT, **outcome(out.parent.name, int(out.name)))
        monkeypatch.setattr(unit_disc, "observe", observe)
        code = accept_matrix.main(["--dataset", str(tmp_path), "--out", str(tmp_path / "out"), "--work", str(tmp_path), "--twice", *argv])
        return code, {r["case"]: r for r in json.loads((tmp_path / "out" / "matrix.json").read_text())}, capsys.readouterr().out
    return go


def test_matrix_agrees_and_repeats(matrix):
    code, rows, out = matrix(lambda case, i: {"disc_state": "accepted" if case == "a" else "refused", "fingerprint": case})
    assert code == 0 and "against their claim: none; with traps: none" in out
    assert [rows[c][k] for c in "ab" for k in ("agrees", "repeatable")] == [True] * 4


def test_matrix_disagrees(matrix):
    code, rows, out = matrix(lambda case, i: {"disc_state": "accepted", "fingerprint": "f", "traps": 1, "trap_processes": ["p"]})
    assert code == 0 and "against their claim: b; with traps: a, b" in out
    assert (rows["a"]["agrees"], rows["b"]["agrees"]) == (True, False)


def test_matrix_with_a_reset(matrix):
    """An outcome of the software, not a failed case; it does not agree with a claim that the disc is accepted."""
    code, rows, out = matrix(lambda case, i: {"disc_state": "reset", "page": "none", "fingerprint": "f", "reset_ms": 9} if case == "a" else
                             {"disc_state": "refused", "fingerprint": "f"})
    assert code == 0 and "| reset | none | - |" in out and "against their claim: a; with traps: none; reset: a" in out
    assert rows["a"]["reset_ms"] == 9 and rows["a"]["command"].endswith("--expect reset --expect-page none")


@pytest.mark.parametrize("state, agrees, text", [
    ("refused", True, "FW-2 agrees"), ("unclear", True, "FW-2 agrees"), ("accepted", False, "FW-2 DISAGREES"),
    ("reset", None, "FW-2 open"), ("crashed", None, "FW-2 open"), ("no-disc", None, "FW-2 open")])
def test_not_accepted_is_more_than_a_run_that_ends_early(matrix, state, agrees, text):
    """A claim that a disc is not accepted is not confirmed by a reset or a crash."""
    code, rows, out = matrix(lambda case, i: {"disc_state": state, "fingerprint": "f", "reset_ms": 9 if state == "reset" else None}, "--only", "b")
    assert code == 0 and rows["b"]["agrees"] is agrees and f"| {text} |" in out


def test_matrix_not_repeatable(matrix):
    code, rows, out = matrix(lambda case, i: {"disc_state": "refused", "fingerprint": f"{case}{i if case == 'b' else ''}"})
    assert code == 1 and "1 failed, not repeatable or" in out
    assert (rows["a"]["repeatable"], rows["b"]["repeatable"]) == (True, False)


def test_matrix_on_a_damaged_image(matrix):
    code, rows, out = matrix(lambda case, i: {"disc_state": "accepted", "fingerprint": "f", "read_errors": 2 if case == "a" else 0})
    assert code == 1 and "(2 READ commands failed)" in out and "1 failed, not repeatable or on a damaged image" in out


def test_matrix_error(matrix):
    def outcome(case, i):
        raise unit_disc.EmulatorError("reset")
    code, rows, _ = matrix(outcome, "--only", "a")
    assert code == 1 and rows["a"]["error"] == "reset"


def test_matrix_runs_once_without_twice(monkeypatch, tmp_path):
    (tmp_path / "x.img").write_bytes(iso_bytes())
    monkeypatch.setattr(accept_matrix, "all_cases", lambda: [accept_matrix.Case("a", "x.img")])
    monkeypatch.setattr(unit_disc, "prepare", lambda work, iso: None)
    runs = []
    monkeypatch.setattr(unit_disc, "observe", lambda *a: runs.append(a) or dict(RESULT, fingerprint=""))
    for argv, n in (((), 1), (("--twice",), 3)):
        assert accept_matrix.main(["--dataset", str(tmp_path), "--out", str(tmp_path / "out"), "--work", str(tmp_path), *argv]) == 0
        assert len(runs) == n
