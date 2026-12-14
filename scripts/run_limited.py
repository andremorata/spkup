"""Run a frozen app on macOS with hard limits, and kill its whole process tree past them.

    python scripts/run_limited.py [--seconds 180] [--processes 8] [--memory-gb 12] -- COMMAND...

Every run of a frozen app goes through here. On 2026-12-14 a frozen test app without
multiprocessing.freeze_support() started itself over and over, loaded the Whisper model in
each copy and froze a 128 GB Mac twice. The timeout of the tool that started it killed nothing.

A process belongs to the run when it descends from the command, was seen descending from it
before, shares its process group, carries the run's environment marker, or runs the same
executable inside the same .app. So a child that leaves the group or loses its parent counts.
"""

from __future__ import annotations

import argparse
import ctypes
import errno
import fcntl
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import NamedTuple

POLL_SECONDS = 0.2
GRACE_SECONDS = 2.0
KILL_SECONDS = 10.0
# Share of memory macOS reports as available (kern.memorystatus_level, in %).
MIN_FREE_PERCENT_TO_START = 40
MIN_FREE_PERCENT_TO_RUN = 20

MARKER = "SPKUP_LIMITED_RUN"
_STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
_ANY_MARKER_RE = re.compile(rf"\b{MARKER}=[0-9a-f]{{32}}\b")
_PS_LINE_RE = re.compile(r"\s*(\d+)\s+(\d+)\s+(\d+)\s+(\S+)\s+(.*)")


class LimitError(Exception):
    """A limit was passed, or the run cannot be measured."""


class Process(NamedTuple):
    pid: int
    parent: int
    group: int
    command: str  # arguments, then the environment when macOS shows it
    started: int
    memory: int


class _RusageInfoV0(ctypes.Structure):
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [
        (name, ctypes.c_uint64)
        for name in (
            "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups", "pageins",
            "wired_size", "resident_size", "phys_footprint", "start_abstime", "exit_abstime",
        )
    ]


def _usage(pid: int) -> tuple[int, int] | None:
    """Return (start time, bytes) of a process, or None when it is gone.

    The footprint is what Activity Monitor shows. Unlike RSS it counts swapped and GPU memory.
    """
    info = _RusageInfoV0()
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.proc_pid_rusage(pid, 0, ctypes.byref(info)) == 0:
        return info.start_abstime, max(info.phys_footprint, info.resident_size)
    if ctypes.get_errno() == errno.ESRCH:
        return None
    raise LimitError(f"cannot measure process {pid}: {os.strerror(ctypes.get_errno())}")


def _ps() -> list[tuple[int, int, int, str]]:
    """Return (pid, parent, group, command and environment) of the user's live processes."""
    try:
        output = subprocess.run(
            ["/bin/ps", "-xwwE", "-o", "pid=,ppid=,pgid=,state=,command="],
            capture_output=True, text=True, errors="replace", timeout=5, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise LimitError(f"cannot list processes: {exc}") from exc
    matches = [_PS_LINE_RE.fullmatch(line) for line in output.splitlines()]
    rows = [
        (int(m[1]), int(m[2]), int(m[3]), m[5]) for m in matches if m and not m[4].startswith("Z")
    ]
    if not rows:
        raise LimitError("cannot list processes: ps returned nothing")
    return rows


def _free_percent() -> int:
    try:
        output = subprocess.run(
            ["/usr/sbin/sysctl", "-n", "kern.memorystatus_level"],
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout
        return int(output)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise LimitError(f"cannot read the free memory: {exc}") from exc


def _app_executable(command: list[str]) -> str | None:
    """Return the executable when it lives in an .app. Anything else, such as a Python
    interpreter, may also run programs that have nothing to do with this one."""
    path = str(Path(command[0]).resolve())
    return path if ".app/Contents/MacOS/" in path and "/Python.app/" not in path else None


def _runs_executable(command: str, executable: str | None) -> bool:
    return executable is not None and (command + " ").startswith(executable + " ")


class Tree:
    """The processes of one run, from its first process to the last orphan."""

    def __init__(self, root: int, marker: str, executable: str | None) -> None:
        self._root = root
        self._marker = f"{MARKER}={marker}"
        self._executable = executable
        # pid -> start time. Never forgotten, so a pid that macOS hands to another program is not ours.
        self._seen: dict[int, int] = {}
        self._last = [root]

    def members(self) -> list[Process]:
        rows = {row[0]: row for row in _ps() if row[0] != os.getpid()}
        found: dict[int, Process] = {}

        def add(pid: int) -> None:
            usage = _usage(pid)
            if usage is not None and self._seen.setdefault(pid, usage[0]) == usage[0]:
                found[pid] = Process(*rows[pid], *usage)

        for pid, _, group, command in rows.values():
            if (
                pid in self._seen or group == self._root or self._marker in command
                or _runs_executable(command, self._executable)
            ):
                add(pid)
        while True:
            before = len(found)
            for pid, parent, _, _ in rows.values():
                if parent in found and pid not in found:
                    add(pid)
            if len(found) == before:
                self._last = list(found)
                return list(found.values())

    def kill(self) -> None:
        """Kill until nothing is left. Stopping everything first keeps it from spreading."""
        deadline = time.monotonic() + KILL_SECONDS
        while True:
            try:
                left = [process.pid for process in self.members()]
            except LimitError:
                left = self._last  # blind, so use the last good picture
            if not left:
                return
            if time.monotonic() > deadline:
                raise LimitError(f"processes {left} survived SIGKILL")
            for signum in (signal.SIGSTOP, signal.SIGKILL):
                for pid in left:
                    try:
                        os.kill(pid, signum)
                    except ProcessLookupError:
                        pass
            time.sleep(0.05)


def _check_before_start(executable: str | None, min_free_percent: int) -> None:
    if executable and executable.startswith(("/Applications/", str(Path.home() / "Applications"))):
        raise LimitError(f"{executable} is an installed app; run a build from this checkout")
    leftovers = [
        pid for pid, _, _, command in _ps()
        if _ANY_MARKER_RE.search(command) or _runs_executable(command, executable)
    ]
    if leftovers:
        raise LimitError(f"processes {leftovers} are left from an earlier run; look at them first")
    free = _free_percent()
    if free < min_free_percent:
        raise LimitError(f"only {free}% of the memory is free, {min_free_percent}% needed to start")


def _raise_interrupted(signum, _frame) -> None:
    for other in _STOP_SIGNALS:
        signal.signal(other, signal.SIG_IGN)  # a second signal must not cut the cleanup short
    raise LimitError(f"stopped by {signal.Signals(signum).name}")


def run(
    command: list[str],
    *,
    seconds: float = 180,
    processes: int = 8,
    memory_bytes: int = 12 * 10**9,
    min_free_percent: int = MIN_FREE_PERCENT_TO_START,
) -> int:
    """Run command and return its exit code. Raise LimitError once its tree is dead."""
    with open(Path(tempfile.gettempdir()) / "spkup-run-limited.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise LimitError("another limited run is in progress") from exc
        executable = _app_executable(command)
        _check_before_start(executable, min_free_percent)

        if executable:
            command = [executable, *command[1:]]  # ps shows the path exactly as started
        marker = uuid.uuid4().hex
        # The alarm survives exec: if this script itself is killed, macOS still ends the command.
        child = subprocess.Popen(
            command, env={**os.environ, MARKER: marker}, start_new_session=True,
            preexec_fn=lambda: signal.alarm(int(seconds) + 5),
        )
        tree = Tree(child.pid, marker, executable)
        peak_processes = peak_memory = 0
        deadline = time.monotonic() + seconds
        ended = 0.0
        try:
            while True:
                members = tree.members()
                memory = sum(process.memory for process in members)
                peak_processes = max(peak_processes, len(members))
                peak_memory = max(peak_memory, memory)
                if len(members) > processes:
                    raise LimitError(f"{len(members)} processes, limit is {processes}")
                if memory > memory_bytes:
                    raise LimitError(f"{memory / 1e9:.2f} GB, limit is {memory_bytes / 1e9:.2f} GB")
                if time.monotonic() > deadline:
                    raise LimitError(f"still running after {seconds:g} s")
                if _free_percent() < MIN_FREE_PERCENT_TO_RUN:
                    raise LimitError(f"less than {MIN_FREE_PERCENT_TO_RUN}% of the memory is free")
                if child.poll() is not None:
                    if not members:
                        return child.returncode
                    # A helper may take a moment to notice that its parent is gone.
                    ended = ended or time.monotonic()
                    if time.monotonic() - ended > GRACE_SECONDS:
                        raise LimitError(f"the command ended but left {[p.pid for p in members]}")
                time.sleep(POLL_SECONDS)
        finally:
            tree.kill()
            child.wait(timeout=KILL_SECONDS)
            print(
                f"run_limited: at most {peak_processes} processes and "
                f"{peak_memory / 1e9:.2f} GB; nothing left running",
                file=sys.stderr,
            )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seconds", type=float, default=180)
    parser.add_argument("--processes", type=int, default=8)
    parser.add_argument("--memory-gb", type=float, default=12)
    parser.add_argument("command", nargs="+")
    args = parser.parse_args()
    for signum in _STOP_SIGNALS:
        signal.signal(signum, _raise_interrupted)
    try:
        return run(
            args.command, seconds=args.seconds, processes=args.processes,
            memory_bytes=int(args.memory_gb * 1e9),
        )
    except LimitError as exc:
        print(f"run_limited: {exc}", file=sys.stderr)
        return 125


if __name__ == "__main__":
    raise SystemExit(main())
