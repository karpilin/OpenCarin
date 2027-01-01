"""Work that is shared out to several processes of this program, with the same result as when it is done one after the other.

    drawing = Aside(lambda: draw_ground(...))      goes on beside the program
    ...
    drawn = drawing.result()
    for lines in shared_out(thin_one, tiles, 4):   [thin_one(t) for t in tiles], by four processes
        ...

The processes are forks: they see all that the program has read, without a copy of it or a word sent to them, and only what they find is sent
back. Where a program cannot be forked safely, on Windows and macOS, everything is done in the one process.
"""
from __future__ import annotations

import gc
import multiprocessing
import os
import pickle
import sys
import threading
from typing import Callable, Generic, Iterator, List, Sequence, TypeVar

Part, Found = TypeVar("Part"), TypeVar("Found")


def can_share() -> bool:
    return sys.platform.startswith("linux")


class JobLost(RuntimeError):
    """A process was ended from outside before it gave its answer."""


def end_with_parent() -> None:
    """From here on this process, one that `multiprocessing` started, ends when the program that started it does, however that ended. Else it would
    go on for nobody and keep its memory."""
    parent = multiprocessing.parent_process()

    def wait() -> None:
        parent.join()
        os._exit(1)

    threading.Thread(target=wait, daemon=True).start()


def _sendable(e: Exception) -> Exception:
    """The same, or its text where the other side could not make it again: an error whose class wants more than one value."""
    try:
        if type(pickle.loads(pickle.dumps(e))) is type(e):
            return e
    except Exception:
        pass
    return RuntimeError(f"{type(e).__name__}: {e}")


class _Process:
    """A fork that sends the answers of `work` back, one after the other."""

    def __init__(self, work: Callable[[], Iterator[object]]):
        context = multiprocessing.get_context("fork")
        self.answers, there = context.Pipe(duplex=False)
        sys.stdout.flush()
        self.process = context.Process(target=self._run, args=(work, self.answers, there))
        self.process.start()
        there.close()

    @staticmethod
    def _run(work: Callable[[], Iterator[object]], answers, there) -> None:
        answers.close()                                        # else writing into it waits for ever when the program was killed
        gc.freeze()                                            # else the collector writes into all that was read, and each process gets its own copy
        try:
            try:
                for found in work():
                    there.send_bytes(pickle.dumps((True, found), pickle.HIGHEST_PROTOCOL))
            except Exception as e:
                there.send_bytes(pickle.dumps((False, _sendable(e)), pickle.HIGHEST_PROTOCOL))
        except OSError:
            pass                                               # nobody waits for it any more

    def next(self) -> object:
        try:
            fine, found = pickle.loads(self.answers.recv_bytes())
        except EOFError:
            self.process.join()
            raise JobLost(f"a process ended without an answer, exit code {self.process.exitcode}"
                               + (": was there too little memory? Use fewer --jobs" if self.process.exitcode == -9 else ""))
        if not fine:
            raise found
        return found

    def stop(self) -> None:
        if self.process.is_alive():
            self.process.terminate()
        self.process.join()
        self.answers.close()


class Aside(Generic[Found]):
    """A call that is done in a process of its own."""

    def __init__(self, work: Callable[[], Found]):
        self._process = _Process(lambda: iter([work()]))
        self._found: List[Found] = []

    def result(self) -> Found:
        """Waits for it. What the call raised is raised here."""
        if not self._found:
            self._found.append(self._process.next())
            self._process.stop()
        return self._found[0]

    def stop(self) -> None:
        if not self._found:
            self._process.stop()


def shared_out(work: Callable[[Part], Found], parts: Sequence[Part], jobs: int) -> Iterator[Found]:
    """`work` of every part, in their order, by `jobs` processes. They stop when nobody asks for more."""
    jobs = min(jobs, len(parts))
    if jobs < 2 or not can_share():
        yield from map(work, parts)
        return
    processes = []
    try:
        for k in range(jobs):
            processes.append(_Process(lambda own=parts[k::jobs]: map(work, own)))
        for i in range(len(parts)):
            yield processes[i % jobs].next()
    finally:
        for process in processes:
            process.stop()
