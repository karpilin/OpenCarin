"""Work that is shared out to several processes of this program, with the same result as when it is done one after the other.

    drawing = Aside(lambda: draw_ground(...))      goes on beside the program
    ...
    drawn = drawing.result()
    for lines in shared_out(thin_one, tiles, 4):   [thin_one(t) for t in tiles], by four processes
        ...

    for i, lines, stages in each_apart([(make_cell, work, name) for name in names], 2):
        ...                                        calls that share nothing with the program, two at a time, as they end

The processes of the first two are forks: they see all that the program has read, without a copy of it or a word sent to them, and only what they find is sent
back. Where a program cannot be forked safely, on Windows and macOS, everything is done in the one process. Those of `each_apart` are new programs, on any system: each has
the memory of its own work only, and gives all of it back.
"""
from __future__ import annotations

import gc
import multiprocessing
import os
import pickle
import sys
import threading
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from typing import Callable, Generic, Iterator, List, Sequence, Tuple, TypeVar

from . import timing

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


def apart(work: Callable[..., Found], *args) -> Tuple[Found, List[timing.Stage]]:
    """What the call gives, done by a new program that ends with it or with this one, and the stages that it had. The call and its answer are sent, so `work` has to be a
    function of a module."""
    with ProcessPoolExecutor(1, multiprocessing.get_context("spawn")) as other:
        try:
            return other.submit(_alone, work, args).result()
        except BrokenProcessPool:
            raise JobLost("a process was ended from outside before it gave its answer: was there too little memory?") from None


def _alone(work: Callable[..., Found], args: tuple) -> Tuple[Found, List[timing.Stage]]:
    end_with_parent()
    gc.disable()                                               # next to nothing to find, and it takes time; the process ends with its answer
    timing.watch()
    try:
        return work(*args), timing.stages()
    except Exception as e:
        raise _sendable(e)


def each_apart(calls: Sequence[tuple], jobs: int) -> Iterator[Tuple[int, object, List[timing.Stage]]]:
    """(number of the call, what it gives, its stages) of these calls, (function, argument, ...) each, by `apart`; as they end, `jobs` at a time. When one fails, no more are
    begun, and its error is raised once those that run have ended."""
    with ThreadPoolExecutor(jobs) as pool:
        waiting = {pool.submit(apart, *call): i for i, call in enumerate(calls)}
        try:
            for done in as_completed(waiting):
                yield (waiting[done], *done.result())
        finally:
            for other in waiting:
                other.cancel()
