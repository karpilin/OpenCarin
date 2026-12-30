#!/usr/bin/env python3
"""Voice files (.csf) of the unit: read them, name the words in what the emulator has spoken, replace words.

    csf.py info FILE...                          layout, language, number of words and phrases, longest word
    csf.py list FILE [--phrases]                 every word: number, bytes, seconds, CRC-32, label; or every phrase with its words
    csf.py export FILE OUT.wav --word N | --phrase N
    csf.py decode PREFIX [OUT.wav] [--voice FILE]... [--flash IMAGE]     what --speech-log PREFIX of mk4emu has written: one line per clip
    csf.py replace FILE OUT.csf N=NEW.wav...     other recordings for these words, everything else unchanged
    csf.py check FILE...                         take the file apart and build it again: byte for byte the same?

    from csf import Voice
    v = Voice.load("gb_f.csf"); v.words[62]; v.phrases[20]; v.find(clip); v.replace(63, samples, rate); v.save("new.csf")

FILE is a voice file, or its form in the flash image (a 48-byte record in front, which is kept). A word is one recording; words are
numbered from 1, as the phrases in the file name them. A phrase is a list of words; phrases are numbered from 0 here, by their
place in the file (the driver of the unit counts them from 1). The unit plays one clip per word, and within a file no two words
have the same bytes, so the word of a clip is certain. Several phrases can have the same words: from clips there are only candidates.

Sound: OKI 4-bit ADPCM, high nibble first, 16000 samples per second (this rate is inferred, no file or register names it), 12-bit
samples; every word is encoded on its own from the zero state."""

from __future__ import annotations

import argparse
import re
import struct
import sys
import wave
import zlib
from array import array
from math import cos, gcd, pi, sin
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Sequence, Tuple, Union

PathLike = Union[str, Path]
RATE = 16000
MAGIC = b"CSF OKI MSM6585\0"
RECORD = 48                      # bytes in front of a voice file in the flash image: its entry in voice.lst

# ---------------------------------------------------------------- ADPCM
STEPS = [int(16 * 1.1 ** n) for n in range(49)]
MOVES = (-1, -1, -1, -1, 2, 4, 6, 8)


def _table() -> List[Tuple[int, int]]:
    """(difference, next index) for index * 16 + code"""
    out = []
    for index, step in enumerate(STEPS):
        for code in range(16):
            d = (step >> 3) + (step if code & 4 else 0) + (step >> 1 if code & 2 else 0) + (step >> 2 if code & 1 else 0)
            out.append((-d if code & 8 else d, min(max(index + MOVES[code & 7], 0), 48)))
    return out


TABLE = _table()


def decode(data: bytes) -> array:
    """16-bit samples of one clip or word."""
    out, value, index = array("h"), 0, 0
    for byte in data:
        for code in (byte >> 4, byte & 15):
            d, index = TABLE[index * 16 + code]
            value = min(max(value + d, -2048), 2047)
            out.append(value * 16)
    return out


def encode(samples: Sequence[int]) -> bytes:
    """ADPCM bytes of 16-bit samples at 16 kHz, from the zero state; an odd number is filled up with a zero sample."""
    out, value, index, high = bytearray(), 0, 0, None
    for x in [*samples, 0] if len(samples) & 1 else samples:
        step, rest = STEPS[index], (x >> 4) - value
        code, rest = (8, -rest) if rest < 0 else (0, rest)
        for bit, part in ((4, step), (2, step >> 1), (1, step >> 2)):
            if rest >= part:
                code, rest = code | bit, rest - part
        d, index = TABLE[index * 16 + code]
        value = min(max(value + d, -2048), 2047)
        if high is None:
            high = code
        else:
            out.append(high << 4 | code)
            high = None
    return bytes(out)


# ---------------------------------------------------------------- WAV
def write_wav(path: PathLike, samples: array, rate: int = RATE) -> None:
    data = array("h", samples)
    if sys.byteorder == "big":
        data.byteswap()
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(data.tobytes())


def read_wav(path: PathLike) -> Tuple[List[int], int]:
    """(16-bit samples, rate) of an uncompressed WAV file with 8, 16, 24 or 32 bits; several channels are averaged."""
    try:
        with wave.open(str(path), "rb") as f:
            channels, width, rate, raw = f.getnchannels(), f.getsampwidth(), f.getframerate(), f.readframes(f.getnframes())
    except (wave.Error, EOFError) as e:
        raise ValueError(f"{path}: no uncompressed WAV file ({e})") from None
    if width == 1:
        flat = [(b - 128) << 8 for b in raw]
    else:                        # the two upper bytes of each sample
        flat = [struct.unpack_from("<h", raw, at + width - 2)[0] for at in range(0, len(raw) - width + 1, width)]
    return [sum(flat[at:at + channels]) // channels for at in range(0, len(flat) - channels + 1, channels)], rate


def resample(samples: Sequence[int], rate: int, target: int = RATE) -> List[int]:
    """Another sample rate, with a low-pass filter below half of the lower rate (windowed sinc, 16 zero crossings to each side)."""
    if rate == target:
        return list(samples)
    common = gcd(rate, target)
    up, down = target // common, rate // common          # output sample n lies at n * down / up of the input
    cut = min(1.0, target / rate) * 0.95
    reach = int(16 / cut) + 1
    tables: Dict[int, List[float]] = {}

    def weights(phase: int) -> List[float]:
        if phase not in tables:
            row = []
            for k in range(-reach, reach + 1):
                x = k - phase / up
                row.append((cut if x == 0 else sin(pi * cut * x) / (pi * x)) * (0.5 + 0.5 * cos(pi * x / (reach + 1))))
            total = sum(row)
            tables[phase] = [w / total for w in row]
        return tables[phase]

    padded = [0] * reach + list(samples) + [0] * (reach + 1)
    out = []
    for n in range(len(samples) * up // down):
        whole, phase = divmod(n * down, up)
        out.append(min(max(round(sum(w * s for w, s in zip(weights(phase), padded[whole:whole + 2 * reach + 1]))), -32768), 32767))
    return out


def to_word(samples: Sequence[int], rate: int = RATE) -> bytes:
    """A recording as the ADPCM bytes of a word; its last 5 ms are faded out, so that it ends at zero like the others."""
    out = resample(samples, rate)
    fade = min(RATE // 200, len(out))
    for i in range(fade):
        out[len(out) - 1 - i] = out[len(out) - 1 - i] * i // fade
    return encode(out)


# ---------------------------------------------------------------- the voice files
class Voice:
    """One voice file. Both layouts have a header, a phrase table and a word table; the older one (male voices, 1998) has no
    magic, 16-bit phrase offsets and 8-bit word numbers. The tables are found through the header, as the unit's driver does it.

    words[n - 1] = ADPCM bytes of word n; phrases[p] = word numbers of phrase p; record = 48 bytes of the flash form, or b"" """

    def __init__(self, data: bytes, name: str = ""):
        self.name, self.record = name, b""
        for skip in (0, RECORD):
            body = data[skip:]
            modern = body[:20] == MAGIC + b"0002"
            at = 24 if modern else 4             # record 0; the word in front of it is the number of records
            if len(body) >= at + 16 and struct.unpack_from(">I", body, at - 4)[0] == 1 and struct.unpack_from(">I", body, at + 12)[0] == len(body):
                break
        else:
            raise ValueError(f"{name or 'data'}: no voice file, or its size is not the one in its header")
        self.record, self.modern = data[:skip], modern
        self.language, self.flag = body[at:at + 3].rstrip(b"\0").decode("latin1"), body[at + 3]
        phrases, words = struct.unpack_from(">II", body, at + 4)
        self._head, self._at = body[:phrases], at
        kind = ">%dI" if modern else ">%dH"
        size = 4 if modern else 2
        try:
            count, = struct.unpack_from(kind % 1, body, phrases)
            offsets = struct.unpack_from(kind % (count + 1), body, phrases + size)
            if phrases + size * (count + 2) != phrases + offsets[0] or phrases + offsets[-1] > words or list(offsets) != sorted(offsets):
                raise ValueError("phrase table")
            self.phrases: List[Tuple[int, ...]] = []
            for a, b in zip(offsets, offsets[1:]):
                part = body[phrases + a:phrases + b]
                self.phrases.append(struct.unpack(">%dI" % (len(part) // 4), part) if modern else tuple(part))
            self._gap = body[phrases + offsets[-1]:words]
            count, = struct.unpack_from(">I", body, words)
            offsets = struct.unpack_from(">%dI" % (count + 1), body, words + 4)
            if offsets[0] != 4 * (count + 2) or words + offsets[-1] > len(body) or list(offsets) != sorted(offsets):
                raise ValueError("word table")
            self.words: List[bytes] = [body[words + a:words + b] for a, b in zip(offsets, offsets[1:])]
            self._tail = body[words + offsets[-1]:]
            if len(self._gap) > 3 or len(self._tail) > 3:
                raise ValueError("unknown data between the tables")
            if any(not 1 <= w <= count for p in self.phrases for w in p):
                raise ValueError("a phrase names a word that is not there")
        except (struct.error, ValueError) as e:
            raise ValueError(f"{name or 'data'}: damaged voice file ({e})") from None
        self._index: Optional[Dict[bytes, int]] = None

    @classmethod
    def load(cls, path: PathLike) -> "Voice":
        return cls(Path(path).read_bytes(), Path(path).stem)

    def build(self) -> bytes:
        """The file, with the record in front if it had one. Unchanged words and phrases give back the bytes it was read from."""
        word = ">%dI" if self.modern else ">%dH"
        size = 4 if self.modern else 2
        if not self.modern and len(self.words) > 255:
            raise ValueError("this layout holds at most 255 words")
        lists = [struct.pack(">%dI" % len(p), *p) if self.modern else bytes(p) for p in self.phrases]
        offsets = [size * (len(lists) + 2)]
        for part in lists:
            offsets.append(offsets[-1] + len(part))
        if not self.modern and offsets[-1] > 0xFFFF:
            raise ValueError("this layout holds at most 65535 bytes of phrases")
        phrases = struct.pack(word % (len(offsets) + 1), len(lists), *offsets) + b"".join(lists)
        phrases += _padding(len(self._head) + len(phrases), self._gap)
        offsets = [4 * (len(self.words) + 2)]
        for part in self.words:
            offsets.append(offsets[-1] + len(part))
        words = struct.pack(">%dI" % (len(offsets) + 1), len(self.words), *offsets) + b"".join(self.words)
        at = len(self._head) + len(phrases)
        words += _padding(at + len(words), self._tail)
        head = bytearray(self._head)
        struct.pack_into(">II", head, self._at + 8, at, at + len(words))
        return self.record + bytes(head) + phrases + words

    def save(self, path: PathLike) -> None:
        Path(path).write_bytes(self.build())

    def find(self, clip: bytes) -> Optional[int]:
        """The number of the word with these bytes, None = no word of this voice."""
        if self._index is None:
            self._index = {w: n for n, w in enumerate(self.words, 1)}
        return self._index.get(bytes(clip))

    def replace(self, number: int, samples: Sequence[int], rate: int = RATE) -> None:
        """Another recording for a word, in every phrase that uses it."""
        if not 1 <= number <= len(self.words):
            raise ValueError(f"{self.name}: words are numbered 1 to {len(self.words)}")
        data = to_word(samples, rate)
        if not data:
            raise ValueError("an empty recording")
        self.words[number - 1], self._index = data, None

    def label(self, number: int) -> str:
        return label(self.words[number - 1])

    def candidates(self, words: Sequence[int]) -> List[Tuple[int, int, List[int]]]:
        """Phrases that could have given these words in a row: (first word, how many, phrase numbers), always the longest phrase that
        fits. Only a guess where one phrase is the beginning of another or several have the same words."""
        by_words: Dict[Tuple[int, ...], List[int]] = {}
        for number, phrase in enumerate(self.phrases):
            by_words.setdefault(phrase, []).append(number)
        out, at, longest = [], 0, max(map(len, by_words), default=0)
        while at < len(words):
            for n in range(min(longest, len(words) - at), 0, -1):
                if tuple(words[at:at + n]) in by_words:
                    out.append((at, n, by_words[tuple(words[at:at + n])]))
                    break
            else:
                n = 1
            at += n
        return out


def _padding(length: int, old: bytes) -> bytes:
    """Fill up to a multiple of 4: the bytes the file had there if they still fit, else zeros."""
    need = -length % 4
    return old if len(old) == need else bytes(need)


class Word(NamedTuple):
    """A clip and what it is: `voices` has the word number in every voice that holds exactly these bytes, normally one."""
    clip: int
    ms: float
    voices: Dict[str, int]
    label: str


def identify(clip: int, ms: float, data: bytes, voices: Sequence[Voice]) -> Word:
    found = {v.name: n for v in voices for n in [v.find(data)] if n}
    return Word(clip, ms, found, label(data))


def read_log(prefix: str) -> List[Tuple[float, bytes]]:
    """(start in ms, bytes) of the clips in PREFIX.txt and PREFIX.adpcm"""
    raw, at, out = Path(prefix + ".adpcm").read_bytes(), 0, []
    for line in Path(prefix + ".txt").read_text().splitlines():
        m = re.match(r"([\d.]+) ms (\d+) bytes", line)
        if not m or at + int(m[2]) > len(raw):
            raise ValueError(f"{prefix}.txt and {prefix}.adpcm do not belong together")
        out.append((float(m[1]), raw[at:at + int(m[2])]))
        at += int(m[2])
    return out


# Our own names for recordings of gb_f whose meaning the software itself shows, by CRC-32 of their bytes. How each was found: NOTES.md,
# "Speech". Everything else stays a number.
LABELS: Dict[int, str] = {
    0x391142AC: "left", 0x46CB634E: "left", 0x83158DD6: "right", 0x27DA6EC9: "right",            # words 51, 55, 56, 57
    0xD756009B: "one", 0x0AC8D8AB: "three", 0xF5A17430: "hundred",                               # 110, 145, 141
    0x78502B7E: "metre", 0x5BDB39B5: "yards", 0xA089DD57: "louder", 0x893939BF: "quieter",       # 148, 152, 120, 122
}


def label(data: bytes) -> str:
    """Name of a recording, "" = not known. A recording that never exceeds about 1 % of full scale is a pause."""
    return LABELS.get(zlib.crc32(data)) or ("pause" if max(map(abs, decode(data)), default=0) < 400 else "")


# ---------------------------------------------------------------- command line
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("info"); p.add_argument("file", nargs="+")
    p = sub.add_parser("check"); p.add_argument("file", nargs="+")
    p = sub.add_parser("list"); p.add_argument("file"); p.add_argument("--phrases", action="store_true")
    p = sub.add_parser("export"); p.add_argument("file"); p.add_argument("out")
    g = p.add_mutually_exclusive_group(required=True); g.add_argument("--word", type=int); g.add_argument("--phrase", type=int)
    p = sub.add_parser("decode"); p.add_argument("prefix"); p.add_argument("out", nargs="?")
    p.add_argument("--voice", action="append", default=[], metavar="FILE"); p.add_argument("--flash", metavar="IMAGE")
    p = sub.add_parser("replace"); p.add_argument("file"); p.add_argument("out"); p.add_argument("word", nargs="+", metavar="N=NEW.wav")
    a = ap.parse_args()
    if a.cmd == "info":
        for name in a.file:
            v = Voice.load(name)
            print("%s: %s layout%s, language %s, flag %02x, %d words (%.1f s, longest %d bytes), %d phrases with %d different word lists" % (
                name, "modern" if v.modern else "old", " in flash form" if v.record else "", v.language, v.flag, len(v.words),
                sum(map(len, v.words)) * 2 / RATE, max(map(len, v.words), default=0), len(v.phrases), len(set(v.phrases))))
    elif a.cmd == "check":
        bad = 0
        for name in a.file:
            same = Voice.load(name).build() == Path(name).read_bytes()
            bad += not same
            print("%s: %s" % (name, "the same bytes" if same else "DIFFERENT"))
        return 1 if bad else 0
    elif a.cmd == "list":
        v = Voice.load(a.file)
        if a.phrases:
            for number, phrase in enumerate(v.phrases):
                print("%4d: %s" % (number, " ".join("%d%s" % (w, "(%s)" % v.label(w) if v.label(w) else "") for w in phrase)))
        else:
            for number, word in enumerate(v.words, 1):
                print(("%4d %6d bytes %5.2f s %08x %s" % (number, len(word), len(word) * 2 / RATE, zlib.crc32(word), v.label(number))).rstrip())
    elif a.cmd == "export":
        v = Voice.load(a.file)
        try:
            if min(x for x in (a.word, a.phrase) if x is not None) < (a.word is not None):
                raise IndexError
            words = (a.word,) if a.word is not None else v.phrases[a.phrase]
            samples = array("h")
            for w in words:
                samples.extend(decode(v.words[w - 1]))
        except IndexError:
            raise ValueError(f"{a.file} has words 1 to {len(v.words)} and phrases 0 to {len(v.phrases) - 1}") from None
        write_wav(a.out, samples)
        print("%s: words %s, %.2f s" % (a.out, " ".join(map(str, words)), len(samples) / RATE))
    elif a.cmd == "decode":
        voices = [Voice.load(f) for f in a.voice]
        if a.flash:
            from unit import flash_voices
            voices += flash_voices(a.flash)
        sound = array("h")
        for number, (ms, data) in enumerate(read_log(a.prefix)):
            samples = decode(data)
            sound.extend(samples)
            w = identify(number, ms, data, voices)
            print(("%4d %10.1f ms %5.2f s  peak %5d, last sample %5d  %s  %s" % (number, ms, len(samples) / RATE, max(map(abs, samples)), samples[-1],
                  ", ".join("%s word %d" % x for x in w.voices.items()) or ("no word of these voices" if voices else ""), w.label)).rstrip())
        if a.out:
            write_wav(a.out, sound)
    else:
        v = Voice.load(a.file)
        for item in a.word:
            number, _, wav = item.partition("=")
            if not number.isdigit() or not wav:
                ap.error("N=NEW.wav, not " + item)
            v.replace(int(number), *read_wav(wav))
        v.save(a.out)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError) as e:
        sys.exit(f"csf.py: {e}")
