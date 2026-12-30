"""tools/unit_emulator: the device models and the lockstep protocol that the tools here rely on, without firmware and without a disc.

Most tests drive the registers of a device from Python: the processor runs a small MIPS program that carries out one register
access after the other, which it finds in RAM (class Registers). Images, clips and tracks are made here. Adapted from the emulator's
own tests in its home project, mk4-nav-re. Skipped where mk4emu cannot be built.
"""

import argparse
import json
import math
import random
import re
import socket
import struct
import subprocess
import time
import urllib.error
import urllib.request
import wave
import zlib

import pytest

from tests.test_unit_emulator import LOOP, RELEASE_HOLD, TOOL, emulator, fake_firmware  # noqa: F401  (TOOL puts the tools on the path)
import csf  # noqa: E402
import flash_image as fi  # noqa: E402
import live  # noqa: E402
import nav  # noqa: E402
import unit  # noqa: E402

LOWBOOT = 0x80020000                 # where the start file is put and entered
NOISE = random.Random(1).randbytes(300000)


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
    """A third boot stage as bootnand.c accepts it: code, then from 0x4308 on modules with a valid CRC. The code writes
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


def test_power_cycle_keeps_flash_disc_and_place(start, tmp_path):
    u = start(RELEASE_HOLD, disc=tmp_path / "disc", gps=(51.5, -0.25), log_dir=tmp_path / "log")
    u.command("G 51.6,-0.3")
    u.command("H 45")
    u.run(100)
    assert 13000 <= u.power_cycle() <= 13600
    s = u.status()
    assert (s["emu_ms"], s["lat"], s["lon"], s["heading"], s["drive"], s["disc_sectors"]) == (0, 51.6, -0.3, 45, 3, 10)
    assert (u.cycles, u.state, u.run(10)) == (1, "running", "running")
    assert u.flash != tmp_path / "flash" and u.flash.read_bytes() == (tmp_path / "flash").read_bytes()
    assert (tmp_path / "log" / "atapi.1.log").exists() and (tmp_path / "log" / "atapi.log").exists()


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

    def sense(self):
        s = self.packet(3, 0, 0, 0, 20)[0]
        return s[2], s[12], s[13]

    def exchange(self, path):
        """Another disc by hand; the software's part, the eject command, is done here."""
        self.u.command(f"D {path}")
        self.u.run(100)
        self.packet(0x1B, 0, 0, 0, 2)
        for _ in range(20):
            self.u.run(500)
            if (self.u.status()["drive"], self.u.status()["disc"]) == (unit.LOADED, str(path)):
                return
        raise AssertionError("the disc is not loaded")


def read12(lba, count):
    return 0xA8, 0, *struct.pack(">II", lba, count)


def image(path, sectors, label=None, raw=False):
    volume = (b"\1CD001\1\0" + bytes(32) + (label or b"").ljust(32)).ljust(2048, b"\0")
    with open(path, "wb") as f:
        for i in range(min(sectors, 40)):
            data = volume if i == 16 and label else struct.pack(">I", i) * 512
            f.write(b"\0" + b"\xff" * 10 + b"\0\0\0\0\1" + data + bytes(288) if raw else data)
        f.truncate(sectors * (2352 if raw else 2048))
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


def test_drive_reports_a_new_disc_once(start, tmp_path):
    u = start(disc=image(tmp_path / "a", 40, b"FIRST DISC"))
    d = Drive(u)
    d.exchange(image(tmp_path / "b", 30, b"SECOND", raw=True))
    assert (u.status()["disc_label"], u.status()["ejects"], u.status()["software_ejects"]) == ("SECOND", 1, 0)
    assert d.packet(0)[1] == 6 and d.sense() == (6, 0x28, 0)     # UNIT ATTENTION, medium may have changed
    assert d.sense() == (0, 0, 0) and d.packet(0)[1] == 0
    assert d.packet(*read12(5, 1))[0] == struct.pack(">I", 5) * 512
    d.packet(0x1B, 0, 0, 0, 2)                                   # nobody pressed the key: the software's own eject
    assert (u.status()["ejects"], u.status()["software_ejects"]) == (2, 1)
    assert d.packet(0)[1] == 2 and d.sense() == (2, 0x3A, 0)     # no disc


def test_drive_time_of_a_read(start, tmp_path):
    """Default: no seek time and 0.4 ms per sector. The options for a slower drive count for the time until the data are there."""
    disc = image(tmp_path / "a", 5000)

    def took(count, *extra):
        u = start(disc=disc, extra=extra)
        d = Drive(u)
        times = []
        for lba in (1000, 1000 + count, 3000):                   # the second one goes on where the first one ends
            begin = u.ms
            assert d.packet(*read12(lba, count), limit=2048)[1] == 0
            times.append(u.ms - begin)
        return times

    plain, slow_rate, seek = took(10), took(10, "--drive-rate", "150"), took(10, "--drive-seek", "200")
    assert max(plain) - min(plain) <= 2
    assert slow_rate[0] - plain[0] == pytest.approx(10 * 2048 / 150 - 4, abs=3)
    assert [round((s - p) / 100) for s, p in zip(seek, plain)] == [2, 0, 2]


# ---------------------------------------------------------------- ADC, speech output
def test_adc_inputs(start):
    """The selector has nine bits: input 0x012 is not the gyro on 0x002."""
    u = start(extra=["--adc", "0x0A0=100"])
    r = Registers(u)

    def convert(selector):
        r.write(0xFF90700C, selector)
        r.write(0xFF907004, 1)
        value = r.read(0xFF907010) >> 8
        r.write(0xFF907004, 0x80)
        return value

    assert [convert(s) for s in (0x002, 0x012, 0x00A, 0x1A0, 0x003, 0x0A0)] == [2048, 1489, 1695, 3475, 2048, 100]
    u.command("W -10")
    assert (convert(0x002), convert(0x012)) == (2048 - 204, 1489)


SPEECH = 0xFF903000


def test_speech_output(start, tmp_path):
    """A clip takes its playing time, 8000 bytes/s; the list of clips, their bytes and --speech-log agree."""
    u = start(extra=["--speech-log", str(tmp_path / "said")])
    r = Registers(u)
    for at in range(0, 4000, 1000):
        u.poke(0x80200000 + at, NOISE[at:at + 1000])
    assert u.speech() == []
    r.write(SPEECH + 8, 9)
    r.write(SPEECH, 0x200000)
    r.write(SPEECH + 4, 800)
    begin = u.ms
    assert r.read(SPEECH + 12) & 2 == 0
    while not r.read(SPEECH + 12) & 2:
        pass
    assert 98 <= u.ms - begin <= 102
    r.write(SPEECH + 8, 0xB)
    assert r.read(SPEECH + 12) & 2 == 0                          # acknowledged
    r.write(SPEECH, 0x80200003)
    r.write(SPEECH + 4, 80)
    u.run(20)
    clips = u.speech()
    assert [(c.number, c.size, c.crc) for c in clips] == [(0, 800, zlib.crc32(NOISE[:800])), (1, 80, zlib.crc32(NOISE[3:83]))]
    assert [u.clip(c.number) for c in clips] == [NOISE[:800], NOISE[3:83]] and u.speech(1) == clips[1:]
    assert u.status()["clips"] == 2
    with pytest.raises(unit.EmulatorError):
        u.clip(2)
    u.save_speech(tmp_path / "own.wav")
    u.close()
    assert [data for _, data in csf.read_log(str(tmp_path / "said"))] == [NOISE[:800], NOISE[3:83]]
    with wave.open(str(tmp_path / "said.wav")) as f:
        assert (f.getframerate(), f.getnchannels(), f.getsampwidth(), f.getnframes()) == (16000, 1, 2, 2 * 880)
        assert f.readframes(9999) == csf.decode(NOISE[:800]).tobytes() + csf.decode(NOISE[3:83]).tobytes()


def test_adpcm_coder():
    tone = [round(9000 * math.sin(i * 0.17) + 6000 * math.sin(i * 0.05)) for i in range(8001)]
    back = csf.decode(csf.encode(tone))
    assert len(back) == 8002
    assert math.sqrt(sum((a - b) ** 2 for a, b in zip(back[200:], tone[200:])) / 7800) < 200


# ---------------------------------------------------------------- debugger
def count_program(n):
    """n times `t0 += 1`, then a loop that changes nothing."""
    return code(*[0x25080001] * n, 0x25290000, 0x1000FFFE, 0)


@pytest.mark.parametrize("n", [2000, 3999, 4000, 4001, 8000])    # the CPU looks at the devices every 2000 instructions
def test_breakpoint_stops_in_front_of_the_instruction(start, n):
    u = start(count_program(20000))
    before = u.regs()["r"][8]
    u.set_break(LOWBOOT + 4 * n)
    assert u.run(50) == "stopped"
    assert u.regs()["r"][8] - before == n and u.status()["stop"]
    u.unbreak()
    assert u.run(50) == "running" and u.regs()["r"][8] - before == 20000 and u.places() == []


def test_breakpoints_do_not_change_the_run(start):
    plain = start(count_program(3000))
    plain.run(20)
    u = start(count_program(3000))
    u.set_break(LOWBOOT + 12000)
    stops = 0
    while u.ms < 20 and stops < 5000:
        stops += u.run(20 - u.ms) == "stopped"
    assert stops > 10 and u.regs() == plain.regs()


def test_memory_and_refusals(start):
    u = start(LOOP)
    u.poke(0x80300001, b"abcde")
    assert u.mem(0x80300000, 8) == b"\0abcde\0\0" and u.word(0x80300004) == 0x64650000
    for bad in ('break a"b+10', "clip", "clip x", "run 5 x", "save nand", "speech"[:3], "J door.fl=1", "mem", "T go 40", "T add 91,0"):
        with pytest.raises(unit.EmulatorError):
            u.command(bad)
    assert u.run(5) == "running"                                 # a refused line changes nothing


# ---------------------------------------------------------------- frames on the bus, modules of the car
def test_frames_put_on_the_bus_are_read_back(start):
    u = start(LOOP)
    assert u.frames() == []
    u.send(0xF0, 0xFF, 0x48, 0x34)
    u.send(0xF0, 0x3B, 0x49, 0x81)
    u.run(200)
    frames = u.frames()
    assert [(f.number, f.line, f.sent, f.data) for f in frames] == [(0, 1, False, unit.ibus_frame(0xF0, 0xFF, 0x48, 0x34)),
                                                                    (1, 1, False, unit.ibus_frame(0xF0, 0x3B, 0x49, 0x81))]
    assert u.frames(1) == frames[1:] and frames[0].ms < frames[1].ms


def test_car_modules(start):
    assert start(LOOP).car_state() is None
    u = start(LOOP, extra=["--car", "ike,bmbt,gm"])
    assert set(u.car_state()["modules"]) == {"ike", "bmbt", "gm"}
    u.car(**{"door.fl": 1})
    assert u.car_state()["door.fl"] == 1
    for bad in ("door.fl=2", "door.xx=1", "door.fl=0 gear=7"):
        with pytest.raises(unit.EmulatorError):
            u.command("J " + bad)
    assert u.car_state()["door.fl"] == 1                         # nothing of a refused line is kept


# ---------------------------------------------------------------- track player (track.c)
AT = (1.0, 1.0)
METRE = 1 / 111195.0
TRACK = [(AT[0] + n * METRE, AT[1] + e * METRE / math.cos(math.radians(AT[0])))
         for n, e in ((0, 0), (120, 0), (120, 90), (60, 160), (60, 260), (200, 260), (210, 265), (330, 265))]


def follow(u, piece=1000):
    """Place and heading once a second until the car has arrived."""
    seen = []
    while len(seen) < 300:
        end = u.ms + 1000
        while u.ms < end:
            u.run(min(piece, end - u.ms))
        s = u.status()
        seen.append((s["lat"], s["lon"], s["heading"]))
        if s["track"]["state"] != "driving":
            return seen, s
    raise AssertionError("the car does not arrive")


def test_track_player_drives_like_nav_driver(start):
    """The car of the player stays within 0.2 m of one steered by nav.Driver, and pauses of the script do not matter."""
    u = start(LOOP, gps=AT)
    u.track(TRACK)
    track = nav.Track(TRACK)
    assert (u.track_state()["state"], u.track_state()["points"]) == ("ready", len(TRACK))
    assert u.track_state()["length_m"] == pytest.approx(track.length, abs=0.01)
    u.command("I 3")
    u.go(50)
    seen, s = follow(u)
    driver, place, heading, want = nav.Driver(track, 50), TRACK[0], 0.0, []
    while True:                                                  # the car of sensors.c
        speed, rate = driver.step(place, heading, 0.2)
        if driver.arrived:
            break
        heading = (heading + (rate * 0.2 if speed else 0)) % 360
        step = speed / 3.6 * 0.2 / 111320
        lat = place[0] + step * math.cos(math.radians(heading))
        place = lat, place[1] + step * math.sin(math.radians(heading)) / math.cos(math.radians(lat))
        want.append(place)
    apart = [min(nav.distance(p[:2], q) for q in want[5 * i + 3:5 * i + 5]) for i, p in enumerate(seen) if 5 * i + 3 < len(want)]
    assert len(apart) > 40 and max(apart) < 0.2 and abs(len(seen) - len(want) / 5) <= 1.2
    assert max(track.project(p[:2])[1] for p in seen) < driver.worst + 0.5
    assert (s["track"]["state"], s["kmh"], s["turn"], s["track"]["left_s"]) == ("arrived", 0, 0, 0)
    again = start(LOOP, gps=AT)
    again.track(TRACK)
    again.command("I 3")
    again.go(50)
    assert follow(again, 37)[0] == seen


def test_track_player_gives_way_to_the_script(start):
    u = start(LOOP, gps=AT)
    u.track([(*p, 100 + 10 * i) for i, p in enumerate(TRACK)])
    u.command("T seek 60")
    s = u.status()
    assert s["track"]["at_m"] == pytest.approx(60, abs=0.01) and s["alt"] == pytest.approx(105, abs=0.1)
    for command, state, kmh in (("V 30", "ready", 30), ("W 5", "ready", None), ("T stop", "ready", 0), ("I 0", "ready", 0)):
        u.command("I 3")
        u.go(50)
        u.run(1000)
        assert u.track_state()["state"] == "driving"
        u.command(command)
        u.run(300)
        s = u.status()
        assert s["track"]["state"] == state and kmh in (None, s["kmh"]), command
    with pytest.raises(unit.EmulatorError):                      # ignition off
        u.go(50)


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
    """The command line that live.py ends in, for options of live.py."""
    ran = []
    (tmp_path / "lowboot").write_bytes(LOOP)
    monkeypatch.setattr(live, "extract", lambda work, iso: fake_firmware)
    monkeypatch.setattr(live, "make_flash", lambda fw, work, lang, pos: tmp_path / "flash")
    monkeypatch.setattr(live, "emulator_path", lambda: tmp_path / "mk4emu")
    monkeypatch.setattr(live.os, "execv", lambda path, args: ran.append((path, args)))

    def build(*options):
        live.main(["disc", "--discs", str(tmp_path), "--work", str(tmp_path / "work"), *options])
        path, args = ran.pop()
        assert path == args[0] == str(tmp_path / "mk4emu")
        return args[1:]
    return build


CAR_SETS = [([], ["--car", ",".join(live.CAR)], "4:3"), (["--car", "full", "--monitor", "16:9"], ["--car", ",".join(live.MODULES)], "16:9"),
            (["--external-sim"], ["--vehicle-sim", str(TOOL / "vehicle_sim.py")], "4:3"), (["--no-sim"], [], "4:3")]


@pytest.mark.parametrize("options, car, monitor", CAR_SETS)
def test_live_command_line(live_command, tmp_path, options, car, monitor):
    """The whole of it: the page serves the flash image, so it must stay on 127.0.0.1 unless --bind says otherwise."""
    state = tmp_path / "work" / "live"
    assert live_command(*options) == [
        *unit.boot_args(tmp_path, state / "nand.img"), "--realtime", "--quiet", "--gps", "%.7f,%.7f" % live.POSITION,
        "--web", "8377", "--web-bind", "127.0.0.1", "--web-page", str(TOOL / "live.html"), "--bus-sock", "8378",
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
    page = (TOOL / "live.html").read_bytes()
    process = subprocess.Popen([str(emulator), "--load", f"{tmp_path}/program@{LOWBOOT:#x}", "--entry", f"{LOWBOOT:#x}", "--quiet",
                                "--realtime", "--web", str(port), "--web-page", str(TOOL / "live.html"), "--bus-sock", str(bus),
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
