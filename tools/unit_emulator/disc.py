"""What the image in the drive holds: label lines, and which file a sector belongs to. All offsets count user data
(sectors of 2048 bytes), for raw CD images too."""

from __future__ import annotations

import bisect
import csv
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Sequence, Tuple, Union

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from carin.parser.iso import CD_DB_NAME, DVD_DB_PATHS, ISO_SECTOR, IsoImage  # noqa: E402
import mk4emu_dep  # noqa: E402, F401  (before mk4emu: says what to install when it is missing)
from mk4emu.unit import Read  # noqa: E402

NO_FILE = "(no file)"            # volume descriptors, directories, gaps


def apply_patches(data: bytes, at: int, patches: Iterable[Tuple[int, bytes]]) -> bytes:
    """`data`, read from byte `at` of the disc, with the disc patches laid over it; later patches win."""
    out = bytearray(data)
    for offset, new in patches:
        first, last = max(offset, at), min(offset + len(new), at + len(data))
        if first < last:
            out[first - at:last - at] = new[first - offset:last - offset]
    return bytes(out)


def label_lines(image: IsoImage, patches: Sequence[Tuple[int, bytes]] = ()) -> List[str]:
    """The CD-ID, DB-REL and BSW-REL lines of /BIBLIOGR, with the patches applied. Empty when there are none."""
    for path, entry in image.files.items():
        if path.upper() == "/BIBLIOGR":
            text = apply_patches(image.read(entry, 0, 4096), entry.offset, patches).decode("latin-1")
            return [line.strip() for line in text.replace("\n", "\r").split("\r")
                    if line.startswith(("CD-ID", "DB-REL", "BSW-REL"))]
    return []


def is_database(path: str) -> bool:
    return path in DVD_DB_PATHS or path.lower() == "/" + CD_DB_NAME


class FileMap:
    def __init__(self, files: Iterable[Tuple[str, int, int]]):
        """`files`: (path, first sector, size in bytes)."""
        self._extents = sorted((lba, lba + (size + ISO_SECTOR - 1) // ISO_SECTOR, path) for path, lba, size in files if size)
        self._starts = [e[0] for e in self._extents]

    @classmethod
    def of(cls, image: IsoImage) -> "FileMap":
        return cls((f.path, f.lba, f.size) for f in image.files.values())

    def split(self, lba: int, count: int) -> List[Tuple[str, int, int]]:
        """(path, sector offset in that file, sectors) for a run of sectors; NO_FILE counts from the disc's start."""
        out, end = [], lba + count
        while lba < end:
            i = bisect.bisect_right(self._starts, lba) - 1
            if i >= 0 and lba < self._extents[i][1]:
                first, last, path = self._extents[i]
                n = min(end, last) - lba
                out.append((path, lba - first, n))
            else:
                following = self._starts[i + 1] if i + 1 < len(self._starts) else end
                n = min(end, following) - lba
                out.append((NO_FILE, lba, n))
            lba += n
        return out

    def totals(self, reads: Iterable[Read]) -> Dict[str, int]:
        """Sectors transferred per file; a sector read twice counts twice."""
        out: Dict[str, int] = {}
        for r in reads:
            for path, _, n in self.split(r.lba, r.count):
                out[path] = out.get(path, 0) + n
        return dict(sorted(out.items()))


def write_reads(path: Union[str, Path], reads: Iterable[Read], files: FileMap) -> None:
    """One line per READ. `file` and `offset` belong to its first sector, `files` lists everything it covers."""
    with open(path, "w", newline="") as f:
        out = csv.writer(f, lineterminator="\n")
        out.writerow(("ms", "lba", "count", "file", "offset", "files"))
        for r in reads:
            parts = files.split(r.lba, r.count)
            out.writerow(("%.3f" % r.ms, r.lba, r.count, parts[0][0], parts[0][1],
                          ";".join(f"{p}+{o}:{n}" for p, o, n in parts)))
