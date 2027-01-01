"""How long the stages of a build take, and how much memory.

    watch()                       # from here on; without it `stage` does nothing
    stage("roads")                # what comes now is called so, until the next stage begins
    report()                      # one line for every stage

A process that the program started has a watch of its own: it returns `stages()` with what it found, and the program gives them to `also`. The
processes of --jobs are not watched.

The peak of every stage is its own on Linux, where the kernel lets a process start the count again; elsewhere it is the highest so far, or
missing."""
from __future__ import annotations

import time
from typing import Iterable, List, NamedTuple, Optional, Sequence


class Stage(NamedTuple):
    name: str
    began: float                       # seconds on `time.perf_counter`
    ended: float
    peak: Optional[int]                # bytes


_done: List[Stage] = []
_others: List[Stage] = []              # of another process, beside those of this one
_now: Optional[List] = None            # name and beginning of the running stage; None when nobody watches


def _peak() -> Optional[int]:
    """The most memory since the last call; of the whole run where that cannot be told."""
    try:
        with open("/proc/self/status") as status:
            peak = next(int(line.split()[1]) * 1024 for line in status if line.startswith("VmHWM"))
        with open("/proc/self/clear_refs", "w") as clear:
            clear.write("5")
        return peak
    except (OSError, StopIteration):
        pass
    try:
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    except ImportError:                # Windows
        return None


def running() -> bool:
    return _now is not None


def watch() -> None:
    global _now
    _done.clear()
    _others.clear()
    _peak()
    _now = ["start", time.perf_counter()]


def stage(name: str) -> None:
    """The running stage ends here, and one with this name begins."""
    if _now is not None:
        now = time.perf_counter()
        _done.append(Stage(*_now, now, _peak()))
        _now[:] = name, now


def stages() -> List[Stage]:
    """Ends the running stage and the watch: what was seen, for the process that waits for this one."""
    global _now
    stage("")
    _now = None
    return list(_done)


def also(seen: Iterable[Stage]) -> None:
    """Stages of a process that this one waited for."""
    _others.extend(seen)


def _lines(seen: Sequence[Stage]) -> List[str]:
    out = []
    for name in dict.fromkeys(s.name for s in seen):
        runs = [s for s in seen if s.name == name]
        peaks = [s.peak for s in runs if s.peak is not None]
        out.append(f"time: {sum(s.ended - s.began for s in runs):8.1f} s" + (f", at most {max(peaks) / 2 ** 20:6.0f} MB" if peaks else "")
                   + f"  {name}" + (f" ({len(runs)} times)" if len(runs) > 1 else ""))
    return out


def report() -> List[str]:
    """Ends the running stage and the watch. A stage that ran several times has one line; those of the other process come behind."""
    out = _lines(stages())
    if _done:
        out.append(f"time: {_done[-1].ended - _done[0].began:8.1f} s in all")
    if _others:
        out += ["time: of this, the process that read the file:", *_lines(_others)]
    peaks = [s.peak for s in (*_done, *_others) if s.peak is not None]
    if peaks:
        out.append(f"time: the larger of the two processes had {max(peaks) / 2 ** 20:.0f} MB" if _others else f"time: at most {max(peaks) / 2 ** 20:.0f} MB")
    return out
