"""Driver for the emulated RoadRunner (RR) unit, on top of the lockstep mode of mk4emu (README.md, "Lockstep protocol").

    from unit import Unit
    with Unit(firmware, flash, disc="map.iso", gps=(51.3905, 0.1050)) as u:
        u.boot_to_menu(); u.to_map(); u.frame().save("map.png")

Emulated time advances only inside run() and the methods built on it, so the same calls give the same pictures and the
same disc reads. Linux only, like mk4emu. `firmware` is any object whose attribute `unit` is the software's directory (the one
with lowboot), `flash` a flash image that holds the same software.

The methods from boot_to_menu() down know the menus of the unmodified software, and a flash image with the setting
CO_BMBT_WIDESCREEN=0 (4:3 monitor), in which right = down in lists. With 1, the factory value, left is down. The TV module of --car adds an entry to the main
menu, which these methods do not know; that of its telephone they know.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Sequence, Tuple, Union

import csf

HERE = Path(__file__).resolve().parent
PathLike = Union[str, Path]

# I-Bus addresses
NAV_GT, IKE, BMBT, GLOBAL, LOCAL = 0x3B, 0x80, 0xF0, 0xBF, 0xFF
IBUS_LINE = 1


# entries of the main menu in knob order, a ring; the cursor stays where it was when the menu is opened again
COMPUTER, GPS_NAVIGATION, MONITOR_OFF, SETTINGS, TELEPHONE = range(5)      # the last one only with a telephone in the car
SCALE_ENTRY = 3                  # "Scale" in the menu of the map, in detents to the right of its first entry

# loader states of the drive in status()["drive"]; 1 = ejected, in the slot
EMPTY, LOADED, MOVING = 2, 3, 5

# options that name a log which mk4emu starts anew in every process, with the endings it adds to the name
LOGS = {"--atapi-log": ("",), "--power-log": ("",), "--gps-log": ("",), "--nand-log": ("",), "--bus-log": ("",), "--syscalls": ("",), "--gdc-log": ("",),
        "--speech-log": (".txt", ".adpcm", ".wav"), "--spil-log": ("0", "1", "2", "3")}


class EmulatorError(RuntimeError):
    pass


# ---------------------------------------------------------------- small helpers, usable without the emulator
def ibus_frame(source: int, target: int, *data: int) -> bytes:
    """Complete I-Bus frame: source, length (of all that follows it), target, data, XOR checksum."""
    body = bytes((source, len(data) + 2, target)) + bytes(data)
    return body + bytes((ibus_checksum(body),))


def ibus_checksum(body: bytes) -> int:
    x = 0
    for b in body:
        x ^= b
    return x


def ibus_valid(frame: bytes) -> bool:
    return len(frame) >= 5 and frame[1] == len(frame) - 2 and ibus_checksum(frame) == 0


def png_bytes(width: int, height: int, rgb: bytes) -> bytes:
    if len(rgb) != 3 * width * height:
        raise ValueError("picture size does not fit the data")

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    rows = b"".join(b"\0" + rgb[y * 3 * width:(y + 1) * 3 * width] for y in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


def parse_disc_patch(text: str) -> List[Tuple[int, bytes]]:
    """The --disc-patch format, the same rules as atapi_patch() in atapi.c: "<byte offset> <hex bytes>", # comments."""
    out = []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.split("#")[0].strip(" \t\r")
        if not line:
            continue
        try:
            offset, data = line.split(None, 1)
            digits = offset[2:] if offset[:2].lower() == "0x" else offset
            if not digits.isalnum():
                raise ValueError
            value = int(digits, 16 if digits is not offset else 10)
            out.append((value, bytes.fromhex(data)))
        except ValueError:
            raise ValueError(f"line {number}: expected <byte offset> <hex bytes>") from None
    return out


def format_disc_patch(patches: Sequence[Tuple[int, bytes]]) -> str:
    return "".join("0x%x %s\n" % (offset, data.hex()) for offset, data in patches)


# ---------------------------------------------------------------- discs and flash images
def build_disc(folder: PathLike, out: PathLike, label: str = "DISC") -> Path:
    """ISO 9660 image of a folder, with the long lower-case names the update disc has. Needs genisoimage. The image holds the
    time of the call, so two images of the same folder differ in a few bytes."""
    if not Path(folder).is_dir():
        raise EmulatorError(f"{folder} is not a folder")
    if not 0 < len(label) <= 32:
        raise ValueError("a volume label has 1 to 32 characters")
    if shutil.which("genisoimage") is None:
        raise EmulatorError("genisoimage is not installed")
    done = subprocess.run(["genisoimage", "-quiet", "-V", label, "-sysid", "CD-RTOS", "-iso-level", "4", "-l", "-allow-lowercase",
                           "-allow-multidot", "-omit-version-number", "-o", str(out), str(folder)], capture_output=True, text=True)
    if done.returncode:
        raise EmulatorError(f"genisoimage: {done.stderr.strip()[-400:]}")
    return Path(out)


def flash_file(image: PathLike, path: str) -> Optional[bytes]:
    """One file of the FAT volume in a raw flash image (pages of 512 + 16 bytes), None when it is not there."""
    found = _flash_read(image, path)
    return found if isinstance(found, bytes) else None


def flash_names(image: PathLike, path: str) -> List[str]:
    """The names in a directory of the FAT volume, in their order there; empty when there is no such directory."""
    found = _flash_read(image, path)
    return found if isinstance(found, list) else []


VOICES = "/compunit/data/spokentext"


def flash_voices(image: PathLike) -> List[csf.Voice]:
    """The voice files installed in a flash image, in the order of the directory."""
    return [csf.Voice(flash_file(image, f"{VOICES}/{name}"), name) for name in flash_names(image, VOICES) if name not in (".", "..")]


def _flash_read(image: PathLike, path: str) -> Union[bytes, List[str], None]:
    """The bytes of a file or the names in a directory."""
    data, block = Path(image).read_bytes(), 32 * 528
    def whole(at: int) -> bool:
        return data[at + 518:at + 520] == data[at + 31 * 528 + 518:at + 31 * 528 + 520]

    where = {}                   # logical block -> offset; the spare area of its first page names it
    for at in range(0, len(data) - block + 1, block):
        mark = data[at + 518] << 8 | data[at + 519]
        if data[at + 517] == 0xFF and mark >> 11 == 2 and not bin(mark).count("1") & 1:
            key = at // block // 1024 * 1000 + (mark >> 1 & 0x3FF)
            old = where.get(key)
            if old is None or (whole(at) and not whole(old)):       # two copies after a power cut: the same choice as bootnand.c
                where[key] = at

    def sectors(first: int, count: int) -> bytes:
        out = []
        for n in range(first, first + count):
            at = where.get(n // 32)
            out.append(b"\xff" * 512 if at is None else data[at + n % 32 * 528:][:512])
        return b"".join(out)

    start, = struct.unpack_from("<I", sectors(0, 1), 454)
    boot = sectors(start, 1)
    per_cluster, (reserved,), (roots,) = boot[13], struct.unpack_from("<H", boot, 14), struct.unpack_from("<H", boot, 17)
    (total,), (fat_size,) = struct.unpack_from("<H", boot, 19), struct.unpack_from("<H", boot, 22)
    if boot[510:] != b"\x55\xaa" or not per_cluster or not fat_size:
        raise EmulatorError(f"{image} holds no FAT volume")
    total = total or struct.unpack_from("<I", boot, 32)[0]
    fat = sectors(start + reserved, fat_size)
    root = start + reserved + boot[16] * fat_size
    first = root + roots // 16
    clusters = (total - (first - start)) // per_cluster
    small = clusters < 4086      # FAT12

    def chain(cluster: int) -> bytes:
        out = []
        while 2 <= cluster < clusters + 2 and len(out) <= clusters:
            out.append(sectors(first + (cluster - 2) * per_cluster, per_cluster))
            if small:
                pair, = struct.unpack_from("<H", fat, cluster * 3 // 2)
                cluster = pair >> 4 if cluster & 1 else pair & 0xFFF
            else:
                cluster, = struct.unpack_from("<H", fat, cluster * 2)
        return b"".join(out)

    def entries(directory: bytes):
        long = {}
        for at in range(0, len(directory), 32):
            e = directory[at:at + 32]
            if not e[0]:
                return
            if e[11] == 0x0F and e[0] != 0xE5:
                long[e[0] & 0x3F] = e[1:11] + e[14:26] + e[28:32]
                continue
            name = b"".join(long[k] for k in sorted(long)).decode("utf-16-le", "replace").split("\0")[0]
            long = {}
            if e[0] == 0xE5 or e[11] & 8:
                continue
            short = e[:8].decode("latin1").rstrip() + ("." + e[8:11].decode("latin1")).rstrip(" .")
            yield (name or short), bool(e[11] & 16), struct.unpack_from("<HI", e, 26)

    here, parts = sectors(root, roots // 16), [p for p in path.split("/") if p]
    for depth, part in enumerate(parts, 1):
        for name, is_dir, (cluster, size) in entries(here):
            if name.lower() == part.lower() and (is_dir or depth == len(parts)):
                here = chain(cluster)
                if not is_dir:
                    return here[:size]
                break
        else:
            return None
    return [name for name, _, _ in entries(here)]


def software_version(image: PathLike) -> Optional[str]:
    """Version of the software installed in a flash image, as its configuration names it. None: there is none. The updater
    writes 9999 while it is at work, so that stands for an unfinished update."""
    text = flash_file(image, "/compunit/cfg/nav.tib")
    found = re.search(rb"SwVersion=(\w+)", text or b"")
    return found.group(1).decode() if found else None


# ---------------------------------------------------------------- the emulator process
def emulator_path() -> Path:
    """$OCUE_EMU, or the binary that make leaves in build/ or beside this file. Whether it is up to date is not checked."""
    named = os.environ.get("OCUE_EMU")
    places = [Path(named)] if named else [HERE / "build" / "mk4emu", HERE / "mk4emu"]
    for path in places:
        if path.exists():
            return path
    raise EmulatorError(f"{places[0]} is missing; build it with: make -C {HERE}")


def boot_args(unit_dir: PathLike, flash: PathLike, lowboot: str = "flash") -> List[str]:
    """Options that start the software the way the (missing) second boot stage leaves the machine.

    lowboot: "flash" = the third boot stage in the flash image or its reserve copy, the one in unit_dir when neither is
    usable; "flash-only" = EmulatorError (exit code 7) then; "firmware" = always the one in unit_dir. A changed lowboot in
    unit_dir needs a new flash image or "firmware". Options --load, --poke and --entry that follow win in all cases."""
    if lowboot not in ("flash", "flash-only", "firmware"):
        raise ValueError("lowboot: flash, flash-only or firmware")
    file = Path(unit_dir) / "lowboot"
    if lowboot == "firmware":
        args = ["--load", f"{file}@0x80020000", "--entry", "0x80020000",
                "--poke", "0x80004004=0x04000000",                   # RAM size
                "--poke", f"0x80004008={file.stat().st_size}",       # size and address of lowboot
                "--poke", "0x8000400C=0x80020000"]
    else:
        args = ["--boot-nand"] + (["--boot-fallback", str(file)] if lowboot == "flash" else [])
    return [*args, "--reg", "0xFFFEA01C=0x42434E53",                 # boot word "BCNS": boot with console
            "--tlb", "--nand", str(flash)]


class Read(NamedTuple):
    """One READ command of the drive that delivered data. lba and count are in sectors of 2048 bytes."""
    ms: float
    lba: int
    count: int


class ConsoleLine(NamedTuple):
    """One line the software wrote on its console; ms = emulated time at which the line ended."""
    number: int
    ms: int
    text: str


class BusFrame(NamedTuple):
    """One frame on a bus line (line 1 is the I-Bus), checksum included. `sent`: the unit sent it, and `ms` is when it
    was complete, two byte times after its last byte; else it was put on the bus for the unit and `ms` is its start."""
    number: int                  # counted from 0 over the whole run, both directions
    ms: float
    line: int
    sent: bool
    data: bytes


class Clip(NamedTuple):
    """One clip of the speech output: the unit plays every word of an announcement as a clip of its own."""
    number: int                  # counted from 0 since the start of the emulator process
    ms: float                    # emulated time at which it starts
    size: int                    # ADPCM bytes, 8000 per second
    crc: int                     # CRC-32 of these bytes


class Module(NamedTuple):
    """An OS-9000 module in the kernel's module directory."""
    name: str
    address: int
    size: int
    links: int
    users: int                   # processes running it or using it


def frame_matcher(pattern) -> Callable[["BusFrame"], bool]:
    """A test for wait_frame(): a function is taken as it is; a text of hex bytes such as "3b .. 80 10" matches frames
    of the unit that start with these bytes, `..` standing for any byte."""
    if callable(pattern):
        return pattern
    want = [None if word in ("..", "??") else int(word, 16) for word in pattern.split()]

    def match(frame: "BusFrame") -> bool:
        return (frame.sent and len(frame.data) >= len(want)
                and all(w is None or w == b for w, b in zip(want, frame.data)))
    return match


def _where(place) -> str:
    """An address as the debug commands want it: hex that starts with a digit; "MODULE+OFFSET" is passed on."""
    return place if isinstance(place, str) else "%08x" % place


class Frame(NamedTuple):
    width: int
    height: int
    on: bool                     # False: the display is switched off, the picture is black
    rgb: bytes

    @property
    def sha256(self) -> str:
        """Digest of the RGB bytes, not of a PNG file."""
        return hashlib.sha256(self.rgb).hexdigest()

    def png(self) -> bytes:
        return png_bytes(self.width, self.height, self.rgb)

    def save(self, path: PathLike) -> None:
        Path(path).write_bytes(self.png())


class Unit:
    """One emulated unit in its car, from power-on. The car is at `gps` (lat, lon) or (lat, lon, altitude in m); None = no GPS receiver connected.

    `patches`: files in the --disc-patch format, or lists of (byte offset, bytes). `log_dir`: directory for
    console.txt (the firmware's console), stderr.txt and atapi.log. `extra`: more mk4emu options.
    `allow_reset`: run() returns when the software resets the unit, instead of raising EmulatorError.
    `lowboot`: which third boot stage is started, see boot_args(); stderr.txt says which one it was.
    """

    def __init__(self, firmware, flash: PathLike, disc: Optional[PathLike] = None,
                 gps: Optional[Tuple[float, ...]] = None, patches: Sequence = (), ignition: int = 0,
                 log_dir: Optional[PathLike] = None, extra: Sequence[str] = (), allow_reset: bool = False,
                 lowboot: str = "flash"):
        self._sock: Optional[socket.socket] = None
        self._process: Optional[subprocess.Popen] = None
        self.ms = 0
        self.state = "running"
        self.allow_reset = allow_reset   # False: a reset asked for by the software is an error in run()
        self.resets = 0                  # such resets so far
        self.cycles = 0                  # power cycles so far (power_cycle)
        self.console_open = ""
        self._main_item = COMPUTER
        self._tmp = tempfile.TemporaryDirectory(prefix="ocue-")
        self._logs = Path(log_dir) if log_dir else Path(self._tmp.name)
        self._logs.mkdir(parents=True, exist_ok=True)
        self._stderr, self._console = self._logs / "stderr.txt", self._logs / "console.txt"
        self._unit_dir, self.flash, self._nvram, self._lowboot = firmware.unit, Path(flash), None, lowboot
        args = ["--ignition", str(ignition), "--quiet", "--atapi-log", str(self._logs / "atapi.log")]
        if gps is not None:
            args += ["--gps", ",".join("%.7f" % x for x in gps)]
        for i, patch in enumerate(patches):
            if not isinstance(patch, (str, Path)):
                name = Path(self._tmp.name) / f"patch{i}.txt"
                name.write_text(format_disc_patch(patch))
                patch = name
            args += ["--disc-patch", str(patch)]
        if disc is not None:
            args += ["--disc", str(disc)]
        self._args = [*args, *extra]
        self._start()

    def _start(self) -> None:
        """Start the emulator process on self.flash; after a power cycle console.txt and stderr.txt are continued."""
        args = [str(emulator_path()), *boot_args(self._unit_dir, self.flash, self._lowboot), *self._args]
        if self._nvram is not None:
            args += ["--nvram", str(self._nvram)]
        ours, theirs = socket.socketpair()
        self._sock = ours
        self._in = ours.makefile("rb")
        mode = "ab" if self.cycles else "wb"
        self._console_start = self._console.stat().st_size if self.cycles else 0
        with theirs, open(self._console, mode) as out, open(self._stderr, mode) as err:
            self._process = subprocess.Popen([*args, "--control", f"fd:{theirs.fileno()}"], stdin=subprocess.DEVNULL,
                                             stdout=out, stderr=err, pass_fds=(theirs.fileno(),))
        self.ms, self.state = 0, "running"
        self._voices: Optional[List[csf.Voice]] = None
        try:
            self._answer()
        except EmulatorError:
            self.close()
            raise

    def __enter__(self) -> "Unit":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> Optional[int]:
        """End the emulator (files such as --nand-save are written now). Returns its exit code."""
        code = self._stop()
        self._tmp.cleanup()
        return code

    def _stop(self) -> Optional[int]:
        code = None
        if self._sock is not None:
            try:
                self._sock.sendall(b"quit\n")
            except OSError:
                pass
            if self._process is not None:
                try:
                    code = self._process.wait(60)
                except subprocess.TimeoutExpired:
                    self._process.kill()
                    code = self._process.wait()
            self._in.close()
            self._sock.close()
            self._sock = None
        return code

    def _keep_logs(self) -> None:
        """Number the logs of the process that has just ended, or the next one would empty them: atapi.log -> atapi.1.log.
        console.txt and stderr.txt are appended to instead."""
        for option, name in zip(self._args, self._args[1:]):
            for ending in LOGS.get(option, ()):
                path = Path(name + ending)
                if path.is_file():
                    path.replace(path.with_name(f"{path.stem}.{self.cycles + 1}{path.suffix}"))

    # ---- protocol
    def _answer(self) -> str:
        line = self._in.readline()
        if not line.endswith(b"\n"):
            self._process.wait()
            text = self._stderr.read_text(errors="replace").strip()[-800:]
            raise EmulatorError(f"mk4emu ended with exit code {self._process.returncode}: {text}")
        word, _, rest = line.decode("utf-8", "replace").rstrip("\n").partition(" ")
        if word != "ok":
            raise EmulatorError(rest)
        return rest

    def command(self, line: str) -> str:
        """Send one protocol line and return what follows "ok"; EmulatorError when it is refused."""
        if self._sock is None:
            raise EmulatorError("the emulator has been closed")
        try:
            self._sock.sendall(line.encode() + b"\n")
        except OSError:
            pass                 # the reason is found by _answer
        return self._answer()

    def run(self, ms: int, until_frame: bool = False) -> str:
        """Advance emulated time by `ms`. Returns the state: "running" or "switched-off" at the end of the time, or,
        when the run was paused before that, "stopped" (set_break() or watch(stop=True); status()["stop"] says which)
        or "frame" (with until_frame: the unit has completed a frame on a bus line). The next run() goes on from the
        pause; `ms` then counts from the whole millisecond the pause fell in, so `end - unit.ms` reaches `end` exactly.
        The methods below that are built on run() do not look at the state: they go on after a pause.

        When the software resets the unit the run ends early with the state "firmware-reset"; the emulator has then reset the
        unit in place (RAM, flash and time are kept) and the next run goes on from there. That is an EmulatorError unless
        allow_reset is set; either way `resets` counts it and the unit can be used further. The state "reset-loop" (a second
        reset within 1 ms, or no lowboot left in the flash) is always an EmulatorError: nothing runs on."""
        now, self.state = self.command("run %d%s" % (ms, " frame" if until_frame else "")).split()
        self.ms = int(now)
        if self.state == "firmware-reset":
            self.resets += 1
            if self.allow_reset:
                return self.state
        if self.state not in ("running", "switched-off", "stopped", "frame"):
            raise EmulatorError(f"the machine stopped after {self.ms} ms: {self.state}")
        return self.state

    def status(self) -> dict:
        return json.loads(self.command("status"))

    def reads(self, first: int = 0) -> List[Read]:
        """Disc reads so far, from number `first` on."""
        return [Read(*r) for r in json.loads(self.command("reads %d" % first))]

    def frame(self) -> Frame:
        width, height, on, size = (int(x) for x in self.command("frame").split())
        rgb = self._in.read(size)
        if len(rgb) != size:
            raise EmulatorError("the emulator ended inside a picture")
        return Frame(width, height, bool(on), rgb)

    # ---- the console of the software (its serial port)
    def type(self, text: str = "") -> None:
        """Type a line at the console, Enter included: at most 200 printable ASCII characters. The bytes arrive at the
        speed of the serial port (about 1 ms each at 9600 baud) while run() advances time."""
        if not (text.isascii() and (not text or text.isprintable())):
            raise ValueError("only printable ASCII can be typed; type_bytes() sends control characters")
        self.command("K " + text)

    def type_bytes(self, data: bytes) -> None:
        """Type raw bytes, at most 256 a call: control characters, or a line without Enter."""
        self.command("B " + bytes(data).hex(" "))

    def console(self, first: int = 0) -> List[ConsoleLine]:
        """Console lines from number `first` on; the emulator keeps the last 4096. Empty lines are left out and only
        printable characters are kept. What the line being written holds so far, a prompt for example, is put in
        `console_open`."""
        got = json.loads(self.command("console %d" % first))
        self.console_open = got["open"]
        return [ConsoleLine(got["first"] + i, ms, text) for i, (ms, text) in enumerate(got["lines"])]

    def console_text(self) -> str:
        """Everything the software has written on its console since power-on, as one text (console.txt)."""
        return self._console.read_bytes()[self._console_start:].decode(errors="replace")

    def wait_console(self, text: str, timeout: int, step: int = 100, bad: Sequence[str] = ()) -> None:
        """Run until the console shows `text`; EmulatorError when it shows one of `bad` or `timeout` ms are over."""
        end = self.ms + timeout
        while True:
            shown = self.console_text()
            if text in shown:
                return
            wrong = [b for b in bad if b in shown]
            if wrong or self.ms >= end:
                raise EmulatorError("%s; the console ends with: %s" % (
                    f"the console shows {wrong[0]!r}" if wrong else f"no {text!r} on the console after {timeout} ms", shown[-300:].strip()))
            self.run(step)

    def _bytes(self, line: str) -> bytes:
        """A command whose answer is "ok <count>" and that many bytes."""
        size = int(self.command(line).split()[0])
        data = self._in.read(size)
        if len(data) != size:
            raise EmulatorError("the emulator ended inside an answer")
        return data

    # ---- what the unit says
    def speech(self, first: int = 0) -> List[Clip]:
        """Clips sent to the speech output, from number `first` on. The emulator keeps the last 1024, at most 8 MB; the numbers
        of older ones are missing in the list. A clip is listed when it starts."""
        return [Clip(*c) for c in json.loads(self.command("speech %d" % first))]

    def clip(self, number: int) -> bytes:
        """The ADPCM bytes of a clip; csf.decode() gives the samples."""
        return self._bytes("clip %d" % number)

    def save_speech(self, path: PathLike, first: int = 0) -> int:
        """Write the clips from number `first` on as a WAV file (16 kHz, mono), one after the other without the pauses between
        announcements. Returns how many."""
        clips = self.speech(first)
        sound = csf.array("h")
        for c in clips:
            sound.extend(csf.decode(self.clip(c.number)))
        csf.write_wav(path, sound)
        return len(clips)

    def voices(self) -> List[csf.Voice]:
        """The voice files in the flash of the unit, read at the first call after a start."""
        if self._voices is None:
            image = Path(self._tmp.name) / "voices.img"
            self.save_flash(image)
            self._voices = flash_voices(image)
            image.unlink()
        return self._voices

    def spoken(self, first: int = 0) -> List[csf.Word]:
        """What the clips from number `first` on are: word numbers by voice, {"gb_f": 62}. The bytes are compared, so the number is certain;
        the dictionary is empty for a clip that is no word of an installed voice. Phrase numbers can only be guessed: csf.Voice.candidates()."""
        return [csf.identify(c.number, c.ms, self.clip(c.number), self.voices()) for c in self.speech(first)]

    # ---- the bus as the unit sees it
    def frames(self, first: int = 0) -> List[BusFrame]:
        """Frames on the bus lines from number `first` on: those the unit sent and those it was sent. The emulator keeps
        the last 65536."""
        return [BusFrame(n, ms, line, way == "T", bytes.fromhex(data))
                for n, ms, line, way, data in json.loads(self.command("bus %d" % first))]

    def wait_frame(self, pattern, limit: int = 5000, first: Optional[int] = None) -> Optional[BusFrame]:
        """Run until a frame matches `pattern` (frame_matcher()) and return it; None after `limit` ms, or when the unit
        is switched off or a breakpoint paused the run. Frames from number `first` on are looked at, by default those
        that come from now on. The run ends at the frame itself, so what is sent next can be an answer in time."""
        match, end = frame_matcher(pattern), self.ms + limit
        number = self.status()["frames"] if first is None else first
        while True:
            for frame in self.frames(number):
                number = frame.number + 1
                if match(frame):
                    return frame
            if self.ms >= end or self.run(end - self.ms, until_frame=True) in ("stopped", "switched-off"):
                return None

    # ---- looking inside: memory, registers, the kernel's tables (work with any software that runs on OS-9000)
    def mem(self, address: int, length: int) -> bytes:
        """Bytes of RAM. Addresses are those the software uses (8xxxxxxx, or the same without the top bit)."""
        return self._bytes("mem %08x %x" % (address, length))

    def word(self, address: int) -> int:
        return struct.unpack(">I", self.mem(address, 4))[0]

    def poke(self, address: int, data: bytes) -> None:
        """Write bytes into RAM. After this the run is no longer the unmodified software's."""
        for at in range(0, len(data), 900):          # a command line holds 2047 characters
            self.command("poke %08x %s" % (address + at, data[at:at + 900].hex()))

    def regs(self) -> dict:
        """pc, where (module+offset), r (32 registers), hi, lo, sr, cause, epc, badva, insn, pid, process."""
        return json.loads(self.command("regs"))

    def bt(self, pid: Optional[int] = None) -> dict:
        """Where the CPU stands, or where process `pid` stands: {"pid", "name", "frames": [{"state": "system" | "user",
        "pc": [address, "module+offset"], "ra": [...], "sp", "callers": [[address, "module+offset"], ...]}]}. A process
        held in a system call has two frames: where the kernel left off, and the program at its call."""
        return json.loads(self.command("bt" if pid is None else "bt %d" % pid))

    def modules(self) -> List[Module]:
        """The kernel's module directory, in the order of the addresses."""
        return [Module(*m) for m in json.loads(self.command("mods"))]

    def module(self, name: str) -> Module:
        for m in self.modules():
            if m.name.lower() == name.lower():
                return m
        raise EmulatorError(f"no module {name} in RAM")

    def ps(self) -> List[dict]:
        """The kernel's process table. Each entry: pid, name, parent, children, priority, queue (the kernel's letter:
        * running, a ready, s sleeping, w waiting for a child, e for an event, p for a semaphore), call (the system
        call the program is in, in words), inside (the call the kernel holds it in when that is another one, such as a
        driver's sleep), pc and where (the program's place), and more."""
        return json.loads(self.command("ps"))

    def events(self) -> List[dict]:
        """The kernel's events: id, name, value, wait_inc, signal_inc, links, waiting (process ids)."""
        return json.loads(self.command("events"))

    def services(self) -> list:
        """The kernel's two service tables: [code, name, system-state handler, "module+offset", user-state handler,
        "module+offset"] for every code that is installed."""
        return json.loads(self.command("svcs"))

    # ---- breakpoints, hooks, watch, call trace. `where`: an address, or "MODULE+OFFSET" (offset in hex), which waits
    #      for the module if the kernel does not know it yet
    def set_break(self, where, name: str = "") -> str:
        """Pause run() in front of this instruction (state "stopped"); returns the address in hex, or "pending".
        `name` is one word in the log (blanks become underscores)."""
        return self.command(f"break {_where(where)} {name.replace(' ', '_')}".rstrip())

    def unbreak(self, where=None) -> None:
        """Remove one breakpoint, or all."""
        self.command("unbreak" if where is None else f"unbreak {_where(where)}")

    def hook(self, where, name: str = "") -> str:
        """Write a line to the log every time this instruction is reached: time, name, process, a0-a3, gp, sp, return
        address and callers. One place holds one hook or breakpoint; at most 2000 places."""
        return self.command(f"hook {_where(where)} {name.replace(' ', '_')}".rstrip())

    def unhook(self, where=None) -> None:
        self.command("unhook" if where is None else f"unhook {_where(where)}")

    def places(self) -> list:
        """[kind, where, address (0 = waits for its module), name, hits] for every hook and breakpoint."""
        return json.loads(self.command("places"))

    def watch(self, first: int, end: int, stop: bool = False) -> None:
        """Log every store of the CPU into [first, end); with `stop` also pause in front of it. One range."""
        self.command("watch %08x %08x%s" % (first, end, " stop" if stop else ""))

    def unwatch(self) -> None:
        self.command("watch off")

    def calltrace(self, first, end: Optional[int] = None, file: Optional[PathLike] = None) -> None:
        """Log every call made by the code in [first, end), or in the module named by `first`: time, caller, target,
        return address (+offset when inside the range), sp, a0-a3. Into `file` if given, else into the log."""
        span = first if end is None else "%08x %08x" % (first, end)
        self.command(f"calltrace {span} {file or ''}".rstrip())

    def calltrace_off(self) -> None:
        self.command("calltrace off")

    def log(self) -> str:
        """The lines of hooks, breakpoints, watch and call trace since the last call."""
        return self._bytes("log").decode("utf-8", "replace")

    # ---- the car
    def send(self, source: int, target: int, *data: int) -> None:
        """Queue one I-Bus frame; it goes out as soon as the bus is free."""
        self.command("R %d %s" % (IBUS_LINE, ibus_frame(source, target, *data).hex(" ")))

    def ignition(self, state: int) -> None:
        """0 off, 1 KL-R (radio), 3 KL-15 (on), 7 start."""
        self.command("I %d" % state)

    def track(self, points: Sequence[Sequence[float]]) -> None:
        """Give the emulator a new track: (lat, lon) or (lat, lon, altitude in m) in degrees; the altitudes count only if every
        point has one. A point less than 3 m from the one before is left out. The car stays where it is; "T seek 0" puts it on the
        first point."""
        self.command("T clear")
        words = [",".join("%.7f" % x for x in p) for p in points]
        for i in range(0, len(words), 40):               # 40 of at most 37 characters fit into a command
            self.command("T add " + " ".join(words[i:i + 40]))

    def go(self, kmh: float) -> None:
        """Drive along the track from here, at `kmh` where the road is straight, and stop at its end; run() moves the car. The car turns
        with a turn rate, so the gyro shows it. The ignition must be on. "T stop" stops the car."""
        self.command("T go %.3f" % kmh)

    def track_state(self) -> dict:
        """state (none, ready, driving, arrived), points, length_m, at_m along the track, off_m beside it, kmh, left_s."""
        return self.status()["track"]

    def car(self, **changes) -> dict:
        """Change the modules of the car (option --car) and return the new car_state(): car(gear="r", door_fl=1, radio_power=1).
        The underscore stands for the dot of a name. All changes are made, or none (EmulatorError). NOTES.md lists the names."""
        self.command("J " + " ".join("%s=%s" % (k.replace("_", "."), int(v) if isinstance(v, bool) else v) for k, v in changes.items()))
        return self.car_state()

    def car_state(self) -> Optional[dict]:
        """The car by the names of NOTES.md, with "modules" and "radio.title"; None without the option --car."""
        return self.status()["car"]

    # ---- power
    def save_flash(self, path: PathLike) -> None:
        """Write the flash image as it is now."""
        self.command(f"save nand {path}")

    def save_nvram(self, path: PathLike) -> None:
        """Write the 8192 bytes of the NVSRAM as they are now."""
        self.command(f"save nvram {path}")

    def switch_off(self, limit: int = 140000, step: int = 500, command: str = "P 0") -> int:
        """Switch off as the car does (command "P 0": ignition off, 13 s later the power line) and run until the software
        has saved its settings and released its power; returns the ms that took. With the stock software about 72 s.
        EmulatorError after `limit` ms; the emulator's own fallback fires 133 s after the command, so keep it above that.
        With the emulator option --auto-power the ignition alone does it, when it has been on: command "I 0", about 60 s;
        "P 0" takes as long there. 0 if the unit is off already."""
        if self.state == "switched-off":
            return 0
        start = self.ms
        self.command(command)
        while self.state != "switched-off":
            if self.ms - start >= limit:
                raise EmulatorError(f"still not switched off {limit} ms after {command}")
            self.run(step)
        return self.ms - start

    def power_cycle(self, limit: int = 140000, command: str = "P 0") -> int:
        """Switch off (switch_off), keep flash and NVSRAM, and start again from them in a new emulator process: RAM is
        lost, as without power. Emulated time starts again at 0 (`ms`), the ignition is as at the first start, the disc
        stays in the drive, the car stands where it was (place, heading, GPS on or off and the settings of
        the receiver; speed and turn rate are 0) and keeps its track (go() drives on when the ignition is on again) and the state of the modules of --car. Breakpoints, hooks and the numbers of frames, clips and console lines start anew. The flash file
        given at the start is not changed; `flash` names the image in use. Returns the ms the switch-off took.
        Logs: console.txt and stderr.txt are continued; atapi.log and the logs named in `extra` start anew, those from
        before the first cycle are then called atapi.1.log and so on. Other options in `extra` count again from the new
        start, --power-off-at for example.
        The software also remembers its place in the map menu: switched off with the map open, the next to_map() counts its
        steps from another entry and changes the scale, as a second to_map() without a power cycle does. Leave the map
        with menu() before."""
        took = self.switch_off(limit, command=command)
        flash, nvram = (Path(self._tmp.name) / f"{name}{self.cycles + 1}" for name in ("flash", "nvram"))
        self.save_flash(flash)
        self.save_nvram(nvram)
        before, points = self.status(), self.command("track").split()
        disc, drive = before["disc"], before["drive"]
        self._stop()
        self._keep_logs()
        old, self.flash, self._nvram = self.flash, flash, nvram
        if self.cycles:
            old.unlink()
        if "--disc" in self._args:                      # the drive keeps what it held when the power went
            at = self._args.index("--disc")
            del self._args[at:at + 2]
        if drive == LOADED:
            self._args += ["--disc", disc]
        self.cycles += 1
        self._main_item = COMPUTER
        self._start()
        for i in range(0, len(points), 20):              # with all digits, up to 65 characters a point
            self.command("T add " + " ".join(points[i:i + 20]))
        if len(points) > 1:
            self.command("T seek %.2f" % before["track"]["at_m"])        # moves the car, which goes back to its place now
        now = self.status()
        if (now["lat"], now["lon"]) != (before["lat"], before["lon"]):
            self.command("G %.6f,%.6f" % (before["lat"], before["lon"]))
        if now["heading"] != before["heading"]:
            self.command("H %.2f" % before["heading"])
        if now["gps"] != before["gps"]:
            self.command("G on" if before["gps"] else "G off")
        for setting in before["gps_settings"].split():
            if setting not in now["gps_settings"].split():
                self.command("G " + setting)
        if before["car"]:                                # its clock goes on from where it was
            self.command("J " + " ".join("%s=%s" % x for x in before["car"].items() if x[0] not in ("modules", "radio.title", "tel.screen")))
        return took

    def eject(self) -> None:
        """Press the unit's eject key and take the disc out when the software has ejected it."""
        self._loader_at_rest()
        self.command("E")
        self._drive(EMPTY)

    def insert(self, disc: PathLike) -> None:
        """Put a disc in, after ejecting the one in the drive; returns when it is loaded. The software looks at it in
        the next seconds; use open_navigation() to see what it says."""
        self._loader_at_rest()
        self.command(f"D {disc}")
        if self.status()["drive"] == LOADED:     # still the old one
            self._drive(EMPTY)
        self._drive(LOADED)
        loaded = self.status()["disc"]
        if loaded != str(disc):
            raise EmulatorError(f"the drive holds {loaded}, not {disc}")

    def insert_folder(self, folder: PathLike, label: str = "DISC", out: Optional[PathLike] = None) -> Path:
        """Build a disc image from a folder and insert it. The image goes to `out`, or to a file that close() removes."""
        if out is None:
            fd, out = tempfile.mkstemp(suffix=".iso", dir=self._tmp.name)
            os.close(fd)
        self.insert(build_disc(folder, out, label))
        return Path(out)

    def _loader_at_rest(self) -> None:
        """An earlier E or D may still move the loader; the software does not answer the eject key then."""
        while self.status()["drive"] == MOVING:
            self.run(500)

    def _drive(self, state: int, timeout: int = 20000) -> None:
        for _ in range(timeout // 500):
            if self.status()["drive"] == state:
                return
            self.run(500)
        raise EmulatorError(f"the drive is still in state {self.status()['drive']} after {timeout} ms")

    # ---- the knob and the MENU key
    def turn(self, steps: int, gap: int = 500) -> None:
        """Turn the knob detent by detent, positive = right (clockwise), `gap` ms of emulated time each."""
        for _ in range(abs(steps)):
            self.send(BMBT, NAV_GT, 0x49, 0x81 if steps > 0 else 0x01)
            self.run(gap)

    def right(self, n: int = 1) -> None:
        self.turn(n)

    def left(self, n: int = 1) -> None:
        self.turn(-n)

    def push(self) -> None:
        self._key(NAV_GT, 0x05)

    def menu(self) -> None:
        self._key(LOCAL, 0x34)

    def _key(self, target: int, code: int) -> None:
        self.send(BMBT, target, 0x48, code)
        self.run(200)
        self.send(BMBT, target, 0x48, code | 0x80)
        self.run(300)

    # ---- waiting
    def settle(self, stable: int = 1500, timeout: int = 30000, step: int = 250) -> Frame:
        """Run until the picture has not changed for `stable` ms; EmulatorError after `timeout` ms."""
        end, last, since = self.ms + timeout, self.frame(), self.ms
        while self.ms - since < stable:
            if self.ms >= end:
                raise EmulatorError(f"the picture is still changing after {timeout} ms")
            self.run(step)
            now = self.frame()
            if now != last:
                last, since = now, self.ms
        return last

    # ---- the way to the map
    def boot_to_menu(self) -> Frame:
        """From power-on to the open main menu, cursor on "Computer". A disc is recognised on the way."""
        self.run(16000)
        self.ignition(3)
        self.run(8000)
        self.menu()
        return self.settle()

    def open_main(self, item: int) -> None:
        """Open an entry of the main menu. Counts from the entry this method opened last, so do not turn the knob in
        the main menu by hand."""
        self.menu()
        self.settle()
        self.turn((item - self._main_item) % (5 if self._telephone() else 4))
        self._main_item = item
        self.push()

    def _telephone(self) -> bool:
        """Whether the main menu has the entry "Telephone": the last one in knob order, there with the module `tel` of --car."""
        return "tel" in (self.status()["car"] or {"modules": ()})["modules"]

    def open_navigation(self) -> Frame:
        """Main menu, GPS navigation: the list "Destination input", or a message page when the disc is not accepted.
        After open_map() this shows the map again, not the list."""
        self.open_main(GPS_NAVIGATION)
        self.run(3000)
        return self.settle()

    def open_map(self, before_push: Optional[Callable[[], None]] = None) -> Frame:
        """From a freshly opened list "Destination input" to the map; returns the settled picture. `before_push` is
        called when the cursor stands on "Map", just before the push: the place to note what was read until then.

        Map is the last entry but one that can be selected: the entries above it change with the destination,
        "Traffic information" below it is skipped while there is none.
        """
        self.right(12)
        self.left()
        self.settle()
        if before_push:
            before_push()
        self.push()
        self.run(5000)
        return self.settle(stable=3000, timeout=60000)

    def change_scale(self, steps: int, menu: bool = True, gap: int = 300, wait: int = 5000) -> Frame:
        """Change the scale of the map by `steps` detents, positive = right = coarser, and confirm it; returns the settled
        picture. From the start-up scale of 1 km, -1, -2, -3 are 500 m, 200 m and 100 m, the finest; at either end of the
        range more detents do nothing.

        `menu`: open the menu of the map and take its entry "Scale", as the map of open_map() needs it. On the map of the
        guidance page the knob changes the scale at once: menu=False. The scale box closes by itself about 2 s after the last detent,
        so nothing here waits for a still picture while it is open; `gap` ms between detents must stay below that."""
        if menu:
            self.push()
            self.settle()
            self.right(SCALE_ENTRY)
            self.push()
            self.run(300)
        self.turn(steps, gap)
        self.push()
        self.run(wait)
        return self.settle(stable=3000, timeout=60000)

    def to_map(self) -> Frame:
        """Main menu, GPS navigation, Map. The picture is a map only when the disc is accepted and has data here."""
        self.open_navigation()
        return self.open_map()

# ---------------------------------------------------------------- update discs
class Update(NamedTuple):
    before: Optional[str]        # software version in the flash image, None = no software
    after: Optional[str]
    ejected_ms: int              # emulated time at which the software ejected the disc: everything is installed
    ms: int                      # end of the run, the settings are saved and the unit waits to be started again
    console: str


def run_update(firmware, flash: PathLike, disc: PathLike, software: str, out: PathLike, log_dir: Optional[PathLike] = None,
               timeout: int = 900000, extra: Sequence[str] = ()) -> Update:
    """Install the software of an update disc on a flash image and write the result to `out`; `flash` is not changed.

    The unit starts with the lowboot of the flash image, `firmware`/lowboot when it has none, in the boot menu, boots the update system from the disc and is
    left alone until the software ejects the disc by itself. Then the disc is taken out and the message confirmed with the knob.
    `software`: directory on the disc that holds loader.ini, such as "/V_2/RR/0101/<application>". The flash image must name the type of
    the unit and the voices to load. EmulatorError when the disc is not accepted or nothing happens for `timeout` ms."""
    with tempfile.TemporaryDirectory(prefix="ocue-") as tmp:
        args = ["--reg", "0xFFFEA01C=0x424D4E55", "--nand-save", str(Path(tmp) / "flash.img"), *extra]
        with Unit(firmware, flash, disc=disc, log_dir=log_dir, extra=args) as u:
            u.wait_console("Select a boot", 20000)
            u.run(200)
            u.type(f"cd bootfile={software.rstrip('/')}/loader.ini checkcrc")
            u.wait_console("bootfile was found", 60000, bad=("booter error",))
            u.run(4000)
            u.ignition(3)
            end = u.ms + timeout
            while not u.status()["software_ejects"]:
                if u.ms >= end:
                    raise EmulatorError(f"the disc has not been ejected after {timeout} ms; the console ends with: {u.console_text()[-300:].strip()}")
                u.run(500)
            ejected = u.status()["software_eject_ms"]
            u.eject()
            page = u.settle()
            u.allow_reset, end = True, u.ms + 20000
            u.push()             # it saves its settings within 2 s and may then reset the unit; that is the end of the update too
            while not u.resets and u.ms < end:
                u.run(500)       # a unit that had software before says nothing on the console
            if not u.resets and u.frame() == page:
                raise EmulatorError("the software does not react to the knob after the update")
            ms, console = u.ms, u.console_text()
            code = u.close()
        if code:
            raise EmulatorError(f"mk4emu ended with exit code {code}")
        shutil.move(str(Path(tmp) / "flash.img"), str(out))
    return Update(software_version(flash), software_version(out), ejected, ms, console)
