"""The limits of scripts/run_limited.py, proved with harmless processes.

Every fake process ends by itself within FAKE_SECONDS, and every fake that starts others has a
fixed count in its code. A bug in the runner can make a test fail, never fill the machine.
"""

import importlib.util
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the runner is macOS-only")

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_limited.py"
FAKE_SECONDS = 15
MB = 10**6

SLEEP = f"import time; time.sleep({FAKE_SECONDS})"
# Leaves the process group and loses its parent, as a daemon does.
ORPHAN = f"""
import os, sys, time
if os.fork() == 0:
    os.setsid()
    if os.fork():
        os._exit(0)
    open(sys.argv[1], "w").write(str(os.getpid()))
    time.sleep({FAKE_SECONDS})
    os._exit(0)
os.wait()
"""


@pytest.fixture
def limited_module():
    spec = importlib.util.spec_from_file_location("run_limited", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def limited(monkeypatch, tmp_path, limited_module):
    monkeypatch.setattr(limited_module, "_free_percent", lambda: 100)
    monkeypatch.setattr(limited_module.tempfile, "gettempdir", lambda: str(tmp_path))
    return limited_module


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _wait_for(condition, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


def _python(code: str, *args: str) -> list[str]:
    return [sys.executable, "-c", code, *args]


def test_returns_the_exit_code_of_a_command_within_the_limits(limited) -> None:
    assert limited.run(_python("raise SystemExit(7)"), seconds=10) == 7


def test_time_limit_kills_the_command(limited, tmp_path) -> None:
    pid_file = tmp_path / "pid"
    code = f"import os, sys; open(sys.argv[1], 'w').write(str(os.getpid())); {SLEEP}"

    with pytest.raises(limited.LimitError, match="still running after 1 s"):
        limited.run(_python(code, str(pid_file)), seconds=1)

    assert not _alive(int(pid_file.read_text()))


def test_process_limit_kills_every_child(limited, tmp_path) -> None:
    pid_file = tmp_path / "pids"
    code = (
        "import subprocess, sys, time\n"
        f"children = [subprocess.Popen([sys.executable, '-c', {SLEEP!r}]) for _ in range(6)]\n"
        "open(sys.argv[1], 'w').write(' '.join(str(child.pid) for child in children))\n"
        f"time.sleep({FAKE_SECONDS})\n"
    )

    with pytest.raises(limited.LimitError, match="processes, limit is 3"):
        limited.run(_python(code, str(pid_file)), seconds=10, processes=3)

    if pid_file.exists():  # the limit can hit before the last child starts
        assert not any(_alive(int(pid)) for pid in pid_file.read_text().split())


def test_memory_limit_counts_the_whole_tree(limited) -> None:
    # Two processes of about 110 MB each: only their sum passes the limit.
    hold = f"data = b'x' * {100 * MB}; {SLEEP}"
    code = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {hold!r}]); {hold}"

    with pytest.raises(limited.LimitError, match=r"GB, limit is 0\.17 GB"):
        limited.run(_python(code), seconds=10, memory_bytes=170 * MB)


def test_orphan_that_left_the_group_is_found_and_killed(limited, tmp_path) -> None:
    pid_file = tmp_path / "pid"

    with pytest.raises(limited.LimitError, match="the command ended but left"):
        limited.run(_python(ORPHAN, str(pid_file)), seconds=10)

    assert not _alive(int(pid_file.read_text()))


def test_failed_measurement_kills_the_command(limited, monkeypatch, tmp_path) -> None:
    pid_file = tmp_path / "pid"
    code = f"import os, sys; open(sys.argv[1], 'w').write(str(os.getpid())); {SLEEP}"

    def broken_usage(pid):
        if pid_file.exists():
            raise limited.LimitError("cannot measure")
        return real_usage(pid)

    real_usage = limited._usage
    monkeypatch.setattr(limited, "_usage", broken_usage)
    monkeypatch.setattr(limited, "KILL_SECONDS", 1)

    with pytest.raises(limited.LimitError):
        limited.run(_python(code, str(pid_file)), seconds=10)

    assert _wait_for(lambda: not _alive(int(pid_file.read_text())), 3)


def test_refuses_to_start_twice_or_low_on_memory_or_with_leftovers(limited, monkeypatch, tmp_path) -> None:
    never = _python("raise SystemExit(0)")
    with (tmp_path / "spkup-run-limited.lock").open("w") as lock:
        limited.fcntl.flock(lock, limited.fcntl.LOCK_EX)
        with pytest.raises(limited.LimitError, match="another limited run"):
            limited.run(never)

    leftover = subprocess.Popen(_python(SLEEP), env={**os.environ, limited.MARKER: "0" * 32})
    try:
        with pytest.raises(limited.LimitError, match="left from an earlier run"):
            limited.run(never)
    finally:
        leftover.kill()
        leftover.wait()

    monkeypatch.setattr(limited, "_free_percent", lambda: 39)
    with pytest.raises(limited.LimitError, match="39% of the memory"):
        limited.run(never)


def test_refuses_the_installed_app(limited) -> None:
    with pytest.raises(limited.LimitError, match="installed app"):
        limited.run(["/Applications/spkup.app/Contents/MacOS/spkup"])


@pytest.mark.parametrize("signum", [signal.SIGTERM, getattr(signal, "SIGKILL", None)])  # no SIGKILL on Windows
def test_command_ends_when_the_runner_is_killed(limited_module, tmp_path, signum) -> None:
    """SIGTERM cleans up at once. After SIGKILL the alarm set before exec ends the command."""
    if limited_module._free_percent() < limited_module.MIN_FREE_PERCENT_TO_START:
        pytest.skip("the real runner refuses to start with so little free memory")
    pid_file = tmp_path / "pid"
    code = f"import os, sys; open(sys.argv[1], 'w').write(str(os.getpid())); {SLEEP}"
    runner = subprocess.Popen(
        [sys.executable, str(SCRIPT), "--seconds", "2", "--", *_python(code, str(pid_file))],
        env={**os.environ, "TMPDIR": str(tmp_path)}, stderr=subprocess.DEVNULL,
    )
    assert _wait_for(lambda: pid_file.exists() and pid_file.read_text(), 2)
    pid = int(pid_file.read_text())

    runner.send_signal(signum)
    runner.wait(timeout=10)

    assert _wait_for(lambda: not _alive(pid), 1 if signum == signal.SIGTERM else 8)
