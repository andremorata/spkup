import json
import sys
import types
import urllib.error

import pytest
from PyQt6.QtWidgets import QApplication

from spkup import read_aloud
from spkup.read_aloud import ReadAloud, _SpeechWorker, parse_key_combo

_qapp: QApplication = QApplication.instance() or QApplication(sys.argv[:1])  # type: ignore[assignment]


class _FakeProcess:
    def __init__(self, returncode=0):
        self.returncode = returncode
        self.stdin_text = None

    def poll(self):
        return self.returncode

    def terminate(self):
        pass

    def communicate(self, data):
        self.stdin_text = data.decode("utf-8")


class _SayCalls(list):
    enhanced_missing = False


@pytest.fixture
def say_calls(monkeypatch):
    calls = _SayCalls()

    def _popen(args, stdin=None):
        process = _FakeProcess(returncode=1 if "-v" in args and calls.enhanced_missing else 0)
        calls.append((args, process))
        return process

    monkeypatch.setattr(read_aloud.subprocess, "Popen", _popen)
    return calls


class _FakeResponse:
    def __init__(self, chunks):
        self._chunks = list(chunks)

    def read1(self, _size):
        return self._chunks.pop(0) if self._chunks else b""

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeOutputStream:
    writes: list[bytes] = []

    def __init__(self, **kwargs):
        assert kwargs == {"samplerate": 24000, "channels": 1, "dtype": "int16"}

    def write(self, data):
        _FakeOutputStream.writes.append(bytes(data))

    def abort(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_without_key_reads_with_luciana_enhanced(say_calls):
    worker = _SpeechWorker("Olá, mundo", None, started_at=0.0)

    worker.run()

    assert [args for args, _ in say_calls] == [["say", "-v", "Luciana (Enhanced)"]]
    assert say_calls[0][1].stdin_text == "Olá, mundo"


def test_missing_enhanced_voice_retries_with_default_voice(say_calls):
    say_calls.enhanced_missing = True
    worker = _SpeechWorker("Olá", None, started_at=0.0)

    worker.run()

    assert [args for args, _ in say_calls] == [["say", "-v", "Luciana (Enhanced)"], ["say"]]


def test_elevenlabs_failure_falls_back_to_system_voice_and_notifies(monkeypatch, say_calls):
    def _fail(request, timeout):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(read_aloud.urllib.request, "urlopen", _fail)
    worker = _SpeechWorker("Olá", "secret-key", started_at=0.0)
    notices = []
    worker.notice.connect(notices.append)

    worker.run()

    assert len(say_calls) == 1
    assert len(notices) == 1 and "secret-key" not in notices[0]


def test_elevenlabs_streams_whole_int16_frames_to_output(monkeypatch, say_calls):
    seen = {}

    def _urlopen(request, timeout):
        seen["url"] = request.full_url
        seen["key"] = request.get_header("Xi-api-key")
        seen["body"] = json.loads(request.data)
        return _FakeResponse([b"\x01\x02\x03", b"\x04\x05", b"\x06"])

    monkeypatch.setattr(read_aloud.urllib.request, "urlopen", _urlopen)
    monkeypatch.setattr("sounddevice.RawOutputStream", _FakeOutputStream)
    _FakeOutputStream.writes = []

    _SpeechWorker("Olá", "secret-key", started_at=0.0).run()

    assert seen["url"].endswith(
        "/text-to-speech/KHmfNHtEjHhLK9eER20w/stream?output_format=pcm_24000"
    )
    assert seen["key"] == "secret-key"
    assert seen["body"] == {"text": "Olá", "model_id": "eleven_flash_v2_5", "language_code": "pt"}
    assert all(len(chunk) % 2 == 0 for chunk in _FakeOutputStream.writes)
    assert b"".join(_FakeOutputStream.writes) == b"\x01\x02\x03\x04\x05\x06"
    assert say_calls == []


def test_toggle_reads_accessibility_selection_then_stops(monkeypatch):
    monkeypatch.setattr(read_aloud, "selected_text_via_accessibility", lambda: "texto")
    spoken = []
    monkeypatch.setattr(ReadAloud, "_speak", lambda self, text: spoken.append(text))
    controller = ReadAloud("ctrl+shift+r")

    controller.toggle()
    assert spoken == ["texto"]

    stopped = []
    monkeypatch.setattr(ReadAloud, "is_active", lambda self: True)
    monkeypatch.setattr(ReadAloud, "stop", lambda self: stopped.append(True))
    controller.toggle()
    assert stopped == [True] and spoken == ["texto"]


def test_start_without_accessibility_asks_for_it(monkeypatch):
    monkeypatch.setattr(read_aloud, "is_accessibility_trusted", lambda: False)
    asked = []
    monkeypatch.setattr(read_aloud, "request_accessibility_trust", lambda: asked.append(True))
    added = []
    fake_nsevent = types.SimpleNamespace(
        addGlobalMonitorForEventsMatchingMask_handler_=lambda mask, handler: added.append(mask)
    )
    monkeypatch.setitem(
        sys.modules, "AppKit", types.SimpleNamespace(NSEvent=fake_nsevent, NSEventMaskKeyDown=1024)
    )
    controller = ReadAloud("ctrl+shift+r")
    notices = []
    controller.notice.connect(notices.append)

    controller.start()

    assert asked == [True] and len(notices) == 1 and len(added) == 1


def test_parse_key_combo_maps_to_macos_key_code_and_flags():
    assert parse_key_combo("ctrl+shift+r") == (15, (1 << 18) | (1 << 17))
    assert parse_key_combo("alt+space") == (49, 1 << 19)
    assert parse_key_combo("ctrl+,") is None


def test_handle_key_toggles_on_exact_combo_and_stops_on_esc(monkeypatch):
    calls = []
    monkeypatch.setattr(ReadAloud, "toggle", lambda self: calls.append("toggle"))
    monkeypatch.setattr(ReadAloud, "stop", lambda self: calls.append("stop"))
    controller = ReadAloud("ctrl+shift+r")
    ctrl_shift = (1 << 18) | (1 << 17)

    controller.handle_key(15, ctrl_shift | 0x100)  # device-dependent low bits are ignored
    controller.handle_key(15, ctrl_shift, is_repeat=True)
    controller.handle_key(15, ctrl_shift | (1 << 20))  # Cmd+Ctrl+Shift+R is another shortcut
    controller.handle_key(53, 0)
    controller.handle_key(53, 1 << 20)

    assert calls == ["toggle", "stop"]


class _FakePasteboard:
    def __init__(self, text="original"):
        self.count = 1
        self.text = text

    def changeCount(self):
        return self.count

    def stringForType_(self, _kind):
        return self.text

    def write(self, text):
        self.count += 1
        self.text = text


@pytest.fixture
def copy_flow(monkeypatch):
    """ReadAloud on the Cmd+C path with a fake pasteboard, clock and restore."""
    board = _FakePasteboard()
    clock = {"now": 100.0}
    posted, restored, spoken = [], [], []
    monkeypatch.setitem(
        sys.modules,
        "AppKit",
        types.SimpleNamespace(
            NSPasteboard=types.SimpleNamespace(generalPasteboard=lambda: board),
            NSPasteboardTypeString="public.utf8-plain-text",
        ),
    )
    monkeypatch.setattr(read_aloud.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(read_aloud, "selected_text_via_accessibility", lambda: "")
    monkeypatch.setattr(read_aloud, "_modifiers_held", lambda: False)
    monkeypatch.setattr(read_aloud, "_post_copy", lambda: posted.append(True))
    monkeypatch.setattr(read_aloud, "_snapshot_pasteboard", lambda pb: [pb.text])
    monkeypatch.setattr(
        read_aloud, "_restore_pasteboard", lambda pb, snap: (restored.append(snap[0]), pb.write(snap[0]))
    )
    monkeypatch.setattr(ReadAloud, "_speak", lambda self, text: spoken.append(text))
    controller = ReadAloud("ctrl+shift+r")
    notices = []
    controller.notice.connect(notices.append)
    return types.SimpleNamespace(
        c=controller, board=board, clock=clock, posted=posted, restored=restored,
        spoken=spoken, notices=notices,
    )


def test_copy_is_spoken_and_clipboard_restored(copy_flow):
    f = copy_flow
    f.c.toggle()  # posts Cmd+C on the first poll
    assert f.posted == [True]

    f.board.write("selected")
    f.c._poll_copy()

    assert f.spoken == ["selected"] and f.restored == ["original"]
    assert f.board.text == "original" and not f.c._copy_timer.isActive()


def test_late_copy_after_timeout_is_still_restored(copy_flow):
    f = copy_flow
    f.c.toggle()
    f.clock["now"] += read_aloud.COPY_TIMEOUT_S
    f.c._poll_copy()
    assert f.notices == [read_aloud.NO_SELECTION_MESSAGE] and not f.c.is_active()

    f.clock["now"] += 1.0
    f.board.write("slow copy")
    f.c._poll_copy()

    assert f.board.text == "original" and f.spoken == []
    assert not f.c._copy_timer.isActive()


def test_esc_after_cmd_c_still_restores_the_late_copy(copy_flow):
    f = copy_flow
    f.c.toggle()
    f.c.stop()
    assert not f.c.is_active()

    f.board.write("copy after esc")
    f.c._poll_copy()

    assert f.board.text == "original" and f.spoken == []


def test_late_watch_ends_without_touching_the_clipboard(copy_flow):
    f = copy_flow
    f.c.toggle()
    f.clock["now"] += read_aloud.COPY_TIMEOUT_S
    f.c._poll_copy()
    f.clock["now"] += read_aloud.LATE_COPY_WATCH_S
    f.c._poll_copy()

    assert not f.c._copy_timer.isActive() and f.restored == []


def test_dictation_written_before_cmd_c_is_what_gets_restored(copy_flow, monkeypatch):
    f = copy_flow
    held = {"value": True}
    monkeypatch.setattr(read_aloud, "_modifiers_held", lambda: held["value"])
    f.c.toggle()  # waits for the shortcut's modifiers
    assert f.posted == []

    f.board.write("dictated text")  # a dictation finishes during the wait
    held["value"] = False
    f.c._poll_copy()  # re-snapshots, then posts Cmd+C
    f.board.write("selected")
    f.c._poll_copy()

    assert f.spoken == ["selected"] and f.board.text == "dictated text"
