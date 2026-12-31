"""tools/unit_emulator: what the tools rely on in the package mk4emu, and live.py, without firmware and without a disc.

Which start file runs from a flash image of this project, how a reset is reported, which READ commands are listed, and that the
emulator understands the command line of live.py. The drive is driven from Python: the processor runs a small MIPS program that
carries out one register access after the other, which it finds in RAM (class Registers). The tests of the emulator itself are
in its own repository. Skipped when mk4emu is not installed, most of it also when the binary cannot be built.
"""

import argparse
import json
import re
import socket
import struct
import subprocess
import time
import urllib.error
import urllib.request

import pytest

pytest.importorskip("mk4emu", reason="needs the package mk4emu: pip install -r tools/unit_emulator/requirements.txt")

from tests.test_unit_emulator import LOOP, emulator, fake_firmware  # noqa: F401  (puts the tools on the path)
import flash_image as fi  # noqa: E402
import live  # noqa: E402
from mk4emu import SOURCES, unit  # noqa: E402

LOWBOOT = 0x80020000                 # where the start file is put and entered


def code(*words):
    return struct.pack(">%dI" % len(words), *words)


# waits for a command word at A0100000: 1 = write, 2 = read, 3 = read N halfwords from one register to RAM; then clears it
MAILBOX = 0xA0100000
AGENT = code(0x3C10A010, 0x8E080000, 0x1100FFFE, 0,              # s0 = mailbox; loop: t0 = command; until it is not 0
             0x8E090004, 0x8E0A0008, 0x240B0001, 0x110B000F, 0,  # t1 = address, t2 = value; 1: write
             0x240B0002, 0x110B000F, 0, 0x8E0C000C,              # 2: read; else t4 = destination, t2 = count
             0x8D2D0000, 0, 0xA18D0000, 0x000D6A02, 0xA18D0001, 0x258C0002, 0x254AFFFF, 0x1540FFF8, 0,
             0x10000006, 0,
             0xAD2A0000, 0x10000003, 0,                          # write
             0x8D2A0000, 0, 0xAE0A0008,                          # read
             0xAE000000, 0x1000FFE1, 0)


class Registers:
    """Word accesses to the unit's bus, each about 1 ms of emulated time."""

    def __init__(self, u):
        self.u = u

    def _do(self, *words):
        self.u.poke(MAILBOX, code(*words))
        for _ in range(1000):
            self.u.run(1)
            if not self.u.word(MAILBOX):
                return
        raise AssertionError("the register program does not answer")

    def write(self, address, value):
        self._do(1, address, value, 0)

    def read(self, address):
        self._do(2, address, 0, 0)
        return self.u.word(MAILBOX + 8)

    def halfwords(self, address, count, to=0xA0110000):
        self._do(3, address, count, to)
        return self.u.mem(to, 2 * count)


@pytest.fixture
def start(emulator, fake_firmware, tmp_path):  # noqa: F811
    """start(program, ...) -> a running Unit whose processor runs `program`."""
    units = []

    def begin(program=AGENT, **options):
        (tmp_path / "lowboot").write_bytes(program)
        units.append(unit.Unit(fake_firmware, tmp_path / "flash", **options))
        return units[-1]
    yield begin
    for u in units:
        u.close()


# ---------------------------------------------------------------- which start file runs
def lowboot(value, damaged=False):
    """A third boot stage as bootnand.c of mk4emu accepts it: code, then from 0x4308 on modules with a valid CRC. The code writes
    `value` to RAM at 80100000."""
    text = code(0x3C08A010, 0x34090000 | value, 0xAD090000, 0x1000FFFF, 0).ljust(0x4308, b"\0")
    module = struct.pack(">II", 0x4DAD0002, 0x60).ljust(0x5D, b"\7")
    crc = 0xFFFFFF
    for byte in module:
        crc ^= byte << 16
        for _ in range(8):
            crc = (crc << 1 ^ 0x800063 if crc & 0x800000 else crc << 1) & 0xFFFFFF
    end = (crc ^ 0xFFFFFF).to_bytes(3, "big")
    return text + module[:-1] + (b"\1" if damaged else b"\7") + end


@pytest.mark.parametrize("files, how, started", [
    ({"lowboot": lowboot(1), "lowboo1": lowboot(2)}, "flash", 1),
    ({"lowboot": lowboot(1, damaged=True), "lowboo1": lowboot(2)}, "flash", 2),
    ({"lowboo1": lowboot(2)}, "flash-only", 2),
    ({"lowboot": lowboot(1, damaged=True)}, "flash", 3),
    ({"lowboot": lowboot(1)}, "firmware", 3),
    ({"lowboot": lowboot(1, damaged=True)}, "flash-only", None),
    ({}, "flash-only", None)])
@pytest.mark.parametrize("size_mb", [32, 128])
def test_the_start_file_comes_from_the_flash(emulator, fake_firmware, tmp_path, files, how, started, size_mb):  # noqa: F811
    """lowboot in the flash, else its reserve lowboo1, else the file of the firmware; an image of this builder is read."""
    root = fi.Dir()
    fi.put(root, "/compunit/boot/code", None)
    for name, content in files.items():
        fi.put(root, "/compunit/boot/code/" + name, content)
    (tmp_path / "flash").write_bytes(fi.build_image(root, size_mb))
    (tmp_path / "lowboot").write_bytes(lowboot(3))
    if started is None:
        with pytest.raises(unit.EmulatorError, match="exit code 7"):
            unit.Unit(fake_firmware, tmp_path / "flash", lowboot=how)
        return
    with unit.Unit(fake_firmware, tmp_path / "flash", lowboot=how, log_dir=tmp_path / "log") as u:
        u.run(1)
        assert u.word(0xA0100000) == started
    assert ("NOT from the flash" in (tmp_path / "log" / "stderr.txt").read_text()) == (how == "flash" and started == 3)


# ---------------------------------------------------------------- resets
ASK_FOR_RESET = (0x3C08FF91, 0x24090001, 0xAD098014, 0xAD008014, 0x1000FFFF, 0)       # bit 0 of FF908014 to 1 and back to 0


def test_reset_is_carried_out_and_reported_once(start):
    """The program counts its starts in RAM, which a reset keeps, and asks for one reset after about 20 ms."""
    program = code(0x3C10A010, 0x8E090000, 0x25290001, 0xAE090000, 0x240A0001, 0x112A0003, 0, 0x1000FFFF, 0,
                   0x3C0B0006, 0x256BFFFF, 0x1560FFFE, 0, *ASK_FOR_RESET)
    u = start(program, allow_reset=True)
    states = [u.run(50) for _ in range(3)]
    assert states == ["firmware-reset", "running", "running"] and u.resets == 1
    s = u.status()
    assert (s["state"], s["resets"]) == ("running", 1) and u.word(0xA0100000) == 2
    assert u.ms == s["emu_ms"] and 100 < u.ms < 150              # the run that reported the reset was cut short; time goes on
    with pytest.raises(unit.EmulatorError, match="reset"):       # by default a reset is an error
        start(program).run(50)


def test_reset_loop_stays(start):
    u = start(code(*ASK_FOR_RESET), allow_reset=True)
    with pytest.raises(unit.EmulatorError, match="reset"):
        for _ in range(3):
            u.run(10)
    s = u.status()
    assert (s["state"], s["resets"], s["stop"]) == ("reset-loop", 1, "reset again within 1 ms")
    with pytest.raises(unit.EmulatorError, match="the machine has stopped"):
        u.command("V 10")


# ---------------------------------------------------------------- drive
DRIVE = 0xFFC00000
BSY, DRQ, CHK = 0x80, 8, 1


class Drive(Registers):
    """The ATAPI drive, by programmed I/O."""

    def packet(self, *cdb, limit=0xFFFF):
        """(data, sense key, sizes of the blocks) of one command"""
        for offset, value in ((0x38, 0), (4, 0), (0x10, limit & 255), (0x14, limit >> 8), (0x1C, 0xA0)):
            self.write(DRIVE + offset, value)
        for word in struct.unpack("<6H", bytes(cdb).ljust(12, b"\0")):
            self.write(DRIVE, word)
        data, blocks = b"", []
        while True:
            while (status := self.read(DRIVE + 0x38) & 0xFF) & BSY:
                pass
            if not status & DRQ:
                break
            size = self.read(DRIVE + 0x10) & 0xFF | (self.read(DRIVE + 0x14) & 0xFF) << 8
            blocks.append(size)
            data += self.halfwords(DRIVE, (size + 1) // 2)[:size]
        status = self.read(DRIVE + 0x1C)
        return data, (self.read(DRIVE + 4) & 0xFF) >> 4 if status & CHK else 0, blocks


def read12(lba, count):
    return 0xA8, 0, *struct.pack(">II", lba, count)


def image(path, sectors, label):
    volume = (b"\1CD001\1\0" + bytes(32) + label.ljust(32)).ljust(2048, b"\0")
    with open(path, "wb") as f:
        for i in range(min(sectors, 40)):
            data = volume if i == 16 else struct.pack(">I", i) * 512
            f.write(data)
        f.truncate(sectors * 2048)
    return path


def test_drive_blocks_and_errors(start, tmp_path):
    u = start(disc=image(tmp_path / "a", 40, b"FIRST DISC"))
    d = Drive(u)
    assert u.status()["disc_label"] == "FIRST DISC"
    assert d.packet(0)[1] == 0                                   # a disc present at power-on reports nothing
    data, key, blocks = d.packet(*read12(2, 3), limit=2048)
    assert (key, blocks) == (0, [2048] * 3) and data == b"".join(struct.pack(">I", i) * 512 for i in (2, 3, 4))
    assert d.packet(*read12(2, 3))[2] == [6144]
    assert d.packet(*read12(0, 40))[2] == [65534, 40 * 2048 - 65534]
    assert d.packet(*read12(39, 2))[1] == 5                      # past the end
    assert [r[1:] for r in u.reads()] == [(2, 3), (2, 3), (0, 40)]       # only what delivered data
    before = u.status()
    assert (before["read_errors"], before["unknown_packets"]) == (1, 0)
    assert d.packet(0xA5)[1] == 5 and u.status()["unknown_packets"] == 1


# ---------------------------------------------------------------- live mode
def test_live_car_option(capsys):
    """Telephone and TV each add an entry to the main menu, so they are off unless asked for."""
    assert not {"tv", "tel"} & set(live.CAR) and set(live.CAR) < set(live.MODULES)
    assert live.car_modules("full").split(",") == list(live.MODULES) and live.car_modules("ike,tel") == "ike,tel"
    for bad in ("foo", "ike,", "bmbt,rad"):                      # unknown, empty, no cluster
        with pytest.raises(argparse.ArgumentTypeError):
            live.car_modules(bad)
    with pytest.raises(SystemExit):
        live.main(["disc.img", "--car", "ike", "--no-sim"])
    assert "not allowed with" in capsys.readouterr().err


def free_ports():
    """(page, bus): two neighbours, as live.py uses them."""
    for _ in range(50):
        with socket.socket() as a, socket.socket() as b:
            a.bind(("127.0.0.1", 0))
            port = a.getsockname()[1]
            try:
                b.bind(("127.0.0.1", port + 1))
            except (OSError, OverflowError):
                continue
            return port, port + 1
    raise AssertionError("no two free ports side by side")


@pytest.fixture
def live_command(fake_firmware, tmp_path, monkeypatch):  # noqa: F811
    """The command line that live.py ends in, for options of live.py. Each start must have the binary built, also when it needs no new flash."""
    ran, built = [], []
    (tmp_path / "lowboot").write_bytes(LOOP)
    monkeypatch.setattr(live.mk4emu_dep, "build", built.append)
    monkeypatch.setattr(live, "extract", lambda work, iso: fake_firmware)
    monkeypatch.setattr(live, "make_flash", lambda fw, work, lang, pos: tmp_path / "flash")
    monkeypatch.setattr(live, "emulator_path", lambda: tmp_path / "mk4emu")
    monkeypatch.setattr(live.os, "execv", lambda path, args: ran.append((path, args)))

    def build(*options):
        live.main(["disc", "--discs", str(tmp_path), "--work", str(tmp_path / "work"), *options])
        path, args = ran.pop()
        assert built.pop() == tmp_path / "work" and not built
        assert path == args[0] == str(tmp_path / "mk4emu")
        return args[1:]
    return build


CAR_SETS = [([], ["--car", ",".join(live.CAR)], "4:3"), (["--car", "full", "--monitor", "16:9"], ["--car", ",".join(live.MODULES)], "16:9"),
            (["--external-sim"], ["--vehicle-sim", str(SOURCES / "vehicle_sim.py")], "4:3"), (["--no-sim"], [], "4:3")]


@pytest.mark.parametrize("options, car, monitor", CAR_SETS)
def test_live_command_line(live_command, tmp_path, options, car, monitor):
    """The whole of it: the page serves the flash image, so it must stay on 127.0.0.1 unless --bind says otherwise."""
    state = tmp_path / "work" / "live"
    assert live_command(*options) == [
        *unit.boot_args(tmp_path, state / "nand.img"), "--realtime", "--quiet", "--gps", "%.7f,%.7f" % live.POSITION,
        "--web", "8377", "--web-bind", "127.0.0.1", "--web-page", str(SOURCES / "live.html"), "--bus-sock", "8378",
        "--state", str(state), "--discs", str(tmp_path), "--disc", str(tmp_path / "disc"), "--monitor", monitor, *car]
    assert (state / "nand.img").read_bytes() == (tmp_path / "flash").read_bytes()
    args = live_command(*options, "--bind", "0.0.0.0", "--port", "9000")
    assert (args[args.index("--web-bind") + 1], args[args.index("--web") + 1], args[args.index("--bus-sock") + 1]) == ("0.0.0.0", "9000", "9001")


@pytest.mark.parametrize("options, car, monitor", CAR_SETS)
def test_live_command_line_is_understood(emulator, live_command, options, car, monitor):  # noqa: F811
    """mk4emu ends at once with a usage message when it does not know an option."""
    port, _ = free_ports()
    process = subprocess.Popen([str(emulator), *live_command(*options, "--port", str(port))], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        for _ in range(200):
            assert process.poll() is None, process.stderr.read()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/status", timeout=10) as answer:
                    if json.loads(answer.read()):
                        break
            except urllib.error.URLError:
                pass
            time.sleep(0.05)
        else:
            raise AssertionError("the live server does not get there")
    finally:
        process.terminate()
        process.wait(20)
        process.stderr.close()


@pytest.mark.parametrize("car", [True, False])
def test_live_page_is_served(emulator, tmp_path, car):  # noqa: F811
    """The page, the state behind its panels, and no answer for other sites. The page hides the panel "Car" when `car` is null."""
    (tmp_path / "program").write_bytes(LOOP)
    with socket.socket() as a, socket.socket() as b:
        a.bind(("127.0.0.1", 0))
        b.bind(("127.0.0.1", 0))
        port, bus = a.getsockname()[1], b.getsockname()[1]
    page = (SOURCES / "live.html").read_bytes()
    process = subprocess.Popen([str(emulator), "--load", f"{tmp_path}/program@{LOWBOOT:#x}", "--entry", f"{LOWBOOT:#x}", "--quiet",
                                "--realtime", "--web", str(port), "--web-page", str(SOURCES / "live.html"), "--bus-sock", str(bus),
                                *(["--car", ",".join(live.CAR)] if car else [])],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def get(path, data=None, **headers):
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data, headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as answer:
                return answer.status, answer.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    def state(ready):
        """The state, once `ready` says so: it is empty at first and renewed several times a second."""
        for _ in range(200):
            try:
                if ready(status := json.loads(get("/status")[1])):
                    return status
            except urllib.error.URLError:
                pass
            time.sleep(0.05)
        raise AssertionError("the live server does not get there")

    try:
        status = state(bool)
        assert get("/") == (200, page)
        wanted = set(re.findall(r'data-need="(\w+)"', page.decode("utf-8")))
        assert "car" in wanted and wanted <= set(status)
        assert (set(status["car"]["modules"]) if car else status["car"]) == (set(live.CAR) if car else None)
        assert get("/frame.png")[1].startswith(b"\x89PNG")
        assert get("/cmd", b"V 36\n")[0] == 200 and get("/cmd", b"nonsense\n")[0] == 400
        state(lambda status: status["kmh"] == 36)
        assert get("/status", Host="other.example")[0] == get("/status", Origin="http://other.example")[0] == 403
    finally:
        process.terminate()
        assert process.wait(20) == 0
