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
