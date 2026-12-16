import base64
import io
import json
import subprocess
import sys
import types
import urllib.error

import pytest
from PySide6.QtWidgets import QApplication

from spkup import read_aloud
from spkup.config import AppConfig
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


class _Socket:
    def __init__(self):
        self.messages = []
        self.frames = []
        self.closed = False

    def send(self, payload):
        self.messages.append(payload)

    def receive(self):
        if not self.frames:
            raise TimeoutError("secret-key")
        frame = self.frames.pop(0)
        if isinstance(frame, bytes):
            return {"audio": base64.b64encode(frame).decode()}
        return frame

    def cancel(self):
        self.closed = True


@pytest.fixture
def socket_stream(monkeypatch):
    socket = _Socket()
    monkeypatch.setattr(read_aloud, "_open_dialogue", lambda language: socket)
    monkeypatch.setattr("sounddevice.RawOutputStream", _FakeOutputStream)
    _FakeOutputStream.writes = []
    return socket


class _FakeOutputStream:
    writes: list[bytes] = []

    def __init__(self, **kwargs):
        _FakeOutputStream.rate = kwargs.pop("samplerate")
        assert kwargs == {"channels": 1, "dtype": "int16"}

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


@pytest.mark.parametrize("language", ["pt", "en"])
def test_dialogue_route(monkeypatch, language):
    from unittest.mock import Mock

    transport = Mock()
    monkeypatch.setitem(sys.modules, "spkup.dialogue_socket", transport)
    read_aloud._open_dialogue(language)
    transport.DialogueSocket.assert_called_once_with(
        "wss://api.elevenlabs.io/v1/text-to-dialogue/stream-input"
        f"?model_id=eleven_v4_turbo&language_code={language}&output_format=pcm_24000",
        10,
    )


@pytest.mark.parametrize(
    "frames",
    [[], [{"is_final": True}], [{"error": "secret-key"}], [{"audio": "!!!"}],
     [b"x", {"is_final": True}]],
)
def test_elevenlabs_failure_falls_back_once(socket_stream, say_calls, frames, caplog):
    socket_stream.frames = frames
    worker = _SpeechWorker("O #306", "secret-key", started_at=0.0)
    notices = []
    worker.notice.connect(notices.append)
    worker.run()
    assert len(say_calls) == 1 and say_calls[0][1].stdin_text == "O #306"
    assert len(notices) == 1 and socket_stream.closed
    assert "secret-key" not in notices[0] + caplog.text
    assert "O #306" not in caplog.text


def test_elevenlabs_streams_whole_int16_frames_to_output(socket_stream, say_calls):
    socket_stream.frames = [
        b"\x01", b"\x02\x03", {"is_final_audio_for_turn": True},
        b"\x04\x05", b"\x06", {"is_final": True},
    ]
    _SpeechWorker("O #306 entrou em 91e37aed.", "secret-key", 0).run()
    voice = "KHmfNHtEjHhLK9eER20w"
    assert socket_stream.messages == [
        {"voices": [voice], "xi_api_key": "secret-key"},
        {"inputs": [{"voice_id": voice, "text": "O número trezentos e seis entrou em 91e37aed.",
                     "new_turn": False}]},
        {"close_socket": True},
    ]
    assert socket_stream.closed and _FakeOutputStream.rate == 24000
    assert all(len(chunk) % 2 == 0 for chunk in _FakeOutputStream.writes)
    assert b"".join(_FakeOutputStream.writes) == b"\x01\x02\x03\x04\x05\x06"
    assert say_calls == []


def test_failure_after_first_write_never_restarts(socket_stream, say_calls):
    socket_stream.frames = [b"ab", {"error": "interrupted"}]
    _SpeechWorker("Olá", "secret-key", 0).run()
    assert _FakeOutputStream.writes == [b"ab"]
    assert socket_stream.closed and not say_calls


def test_stop_during_large_message_aborts_output(monkeypatch, socket_stream, say_calls):
    worker = _SpeechWorker("Olá", "secret-key", 0)
    socket_stream.frames = [b"ab" * 10000]
    events = []

    def stop(self, data):
        events.append(len(data))
        worker.stop()

    monkeypatch.setattr(_FakeOutputStream, "write", stop)
    monkeypatch.setattr(_FakeOutputStream, "abort", lambda self: events.append("aborted"))
    worker.run()
    assert events == [4096, "aborted"]
    assert socket_stream.closed and not say_calls


def test_cancel_before_dispatch(socket_stream, say_calls):
    worker = _SpeechWorker("Olá", "secret-key", 0)
    worker.stop()
    worker.run()
    assert not socket_stream.messages and not say_calls


@pytest.mark.parametrize("speed", ["1.0", "0.7"])
def test_quit_during_shortcut_speech_with_blocked_stream(speed):
    script = r"""
import io
import os
import sys
import threading
from unittest.mock import Mock
from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QApplication
from spkup import read_aloud
from spkup.app import App

reading = threading.Event()
released = threading.Event()
def receive():
    reading.set()
    released.wait(5)
    raise OSError()

read_aloud._open_dialogue = lambda language: Mock(receive=receive, cancel=released.set)
class Response(io.BytesIO):
    def read1(self, size):
        return receive()

    def close(self):
        released.set()
        super().close()

read_aloud._opener.open = lambda *a, **kw: Response()
read_aloud.urllib.request.urlopen = lambda *a, **kw: os._exit(86)
read_aloud.get_first_secret = lambda *a: "test"
read_aloud.selected_text_via_accessibility = lambda: "sample"
read_aloud._SpeechWorker._speak_system = lambda self: os._exit(88)

app = App.__new__(App)
QObject.__init__(app)
app._app = QApplication([])
app._settings_dialog = app._update_check_worker = app._update_download_worker = None
app._recorder = Mock()
app._playback_mute = Mock(restore_pending=False)
app._read_aloud = read_aloud.ReadAloud("ctrl+shift+r")
app._read_aloud.config.read_aloud_speed = float(sys.argv[1])
app._app.aboutToQuit.connect(app._cleanup)
app._read_aloud.toggle()
if not reading.wait(5):
    os._exit(87)
QTimer.singleShot(50, app._app.quit)
code = app.run()
# Catch the regression before Python destroys a running QThread and aborts.
os._exit(89 if app._read_aloud.is_active() else code)
"""
    result = subprocess.run(
        [sys.executable, "-W", "error", "-c", script, speed], capture_output=True, text=True, timeout=12
    )
    assert result.returncode == 0, result.stderr
    assert "QThread: Destroyed" not in result.stderr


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


def test_custom_system_voice_and_speed_map_to_say_rate(say_calls):
    config = AppConfig(read_aloud_system_voice="Eddy (Portuguese (Brazil))", read_aloud_speed=1.2)

    _SpeechWorker("Olá", None, 0.0, config).run()

    assert [args for args, _ in say_calls] == [
        ["say", "-v", "Eddy (Portuguese (Brazil))", "-r", "210"]
    ]


def test_speed_out_of_range_is_clamped_for_say(say_calls):
    say_calls.enhanced_missing = True
    _SpeechWorker("Olá", None, 0.0, AppConfig(read_aloud_speed=0.2)).run()

    # 175 wpm x 0.7; the fallback to the default voice keeps the rate.
    assert [args for args, _ in say_calls] == [
        ["say", "-v", "Luciana (Enhanced)", "-r", "122"],
        ["say", "-r", "122"],
    ]


@pytest.mark.parametrize("speed", [0.7, 1.0, 1.2, 5.0])
def test_elevenlabs_preserves_stream_pitch(monkeypatch, socket_stream, say_calls, speed):
    import numpy as np
    from unittest.mock import Mock

    # Simulate a server that already applied the requested tempo to a 440 Hz tone.
    effective = min(speed, 1.2)
    duration = 0.84 / effective
    t = np.arange(round(24000 * duration)) / 24000
    pcm = (16000 * np.sin(2 * np.pi * 440 * t)).astype("<i2").tobytes()
    socket_stream.frames = [pcm[:3], pcm[3:], {"is_final": True}]
    http = Mock(return_value=io.BytesIO(pcm))
    monkeypatch.setattr(read_aloud._opener, "open", http)
    config = AppConfig(read_aloud_elevenlabs_voice_id="abc/123", read_aloud_speed=speed)
    _SpeechWorker("O #306 entrou em 91e37aed.", "secret-key", 0, config).run()
    spoken = "O número trezentos e seis entrou em 91e37aed."
    if speed == 1:
        http.assert_not_called()
        assert socket_stream.messages[0]["voices"] == ["abc/123"]
        assert socket_stream.messages[1]["inputs"][0] == {
            "voice_id": "abc/123", "text": spoken, "new_turn": False,
        }
    else:
        assert not socket_stream.messages
        http.assert_called_once()
        request, = http.call_args.args
        assert http.call_args.kwargs == {"timeout": 10}
        assert request.full_url == (
            "https://api.elevenlabs.io/v1/text-to-speech/abc%2F123/stream?output_format=pcm_24000"
        )
        assert request.unredirected_hdrs["Xi-api-key"] == "secret-key"
        assert json.loads(request.data) == {
            "text": spoken, "language_code": "pt", "model_id": "eleven_flash_v2_5",
            "voice_settings": {"speed": effective},
        }
    audio = b"".join(_FakeOutputStream.writes)
    assert audio == pcm and not say_calls
    samples = np.frombuffer(audio, dtype="<i2")
    seconds = len(samples) / _FakeOutputStream.rate
    assert seconds == pytest.approx(duration)
    crossings = np.count_nonzero((samples[:-1] <= 0) & (samples[1:] > 0))
    assert crossings / seconds == pytest.approx(440, abs=1 / seconds)


@pytest.mark.parametrize("first", [b"", b"ab"])
def test_flash_fallback_only_before_playback(monkeypatch, socket_stream, say_calls, first, caplog):
    class Response(io.BytesIO):
        def read1(self, size):
            if self.tell():
                raise TimeoutError("secret-key")
            return super().read1(size)

    monkeypatch.setattr(read_aloud._opener, "open", lambda *a, **kw: Response(first))
    _SpeechWorker("Olá", "secret-key", 0, AppConfig(read_aloud_speed=0.7)).run()
    assert len(say_calls) == (0 if first else 1)
    assert "secret-key" not in caplog.text and not socket_stream.messages


_SAY_LIST = """\
Albert              en_US    # Hello! My name is Albert.
Eddy (Portuguese (Brazil)) pt_BR    # Olá, meu nome é Eddy.
Joana               pt_PT    # Olá! Chamo-me Joana.
Luciana (Portuguese (Brazil)) pt_BR    # Olá, meu nome é Luciana.
Luciana (Portuguese (Brazil)) pt_BR    # Olá, meu nome é Luciana.
Luciana (Enhanced)  pt_BR    # Olá, meu nome é Luciana.
"""


def test_list_system_voices_keeps_unique_pt_br_names(monkeypatch):
    monkeypatch.setattr(
        read_aloud.subprocess, "run", lambda *a, **k: types.SimpleNamespace(stdout=_SAY_LIST)
    )

    assert read_aloud.list_system_voices() == [
        "Eddy (Portuguese (Brazil))",
        "Luciana (Portuguese (Brazil))",
        "Luciana (Enhanced)",
    ]


def test_list_system_voices_returns_empty_when_say_is_missing(monkeypatch):
    def _missing(*a, **k):
        raise FileNotFoundError("say")

    monkeypatch.setattr(read_aloud.subprocess, "run", _missing)

    assert read_aloud.list_system_voices() == []


@pytest.mark.parametrize("stability", [0.0, 0.5, 1.0, -1, 1.1, True, "bad"])
def test_dialogue_language_and_registration(monkeypatch, socket_stream, say_calls, stability):
    from unittest.mock import Mock

    connect = Mock(return_value=socket_stream)
    monkeypatch.setattr(read_aloud, "_open_dialogue", connect)
    socket_stream.frames = [b"ab", {"is_final": True}]
    config = AppConfig(read_aloud_language="en", read_aloud_stability=stability)
    _SpeechWorker("See #306 at 11:30.", "fake", 0, config).run()
    connect.assert_called_once_with("en")
    registration, inputs, close = socket_stream.messages
    if type(stability) is float and 0 <= stability <= 1:
        assert registration["voice_settings"] == {"stability": stability}
    else:
        assert "voice_settings" not in registration
    assert inputs["inputs"][0]["text"] == "See #306 at 11:30."
    assert "voice_settings" not in inputs and close == {"close_socket": True}
    assert not say_calls


@pytest.mark.parametrize("language", ["fr", "de", "it", "es", "pt&seed=123"])
def test_flash_language_and_stability(monkeypatch, socket_stream, say_calls, language):
    from unittest.mock import Mock

    http = Mock(return_value=io.BytesIO(b"ab"))
    monkeypatch.setattr(read_aloud._opener, "open", http)
    config = AppConfig(read_aloud_language=language, read_aloud_stability=0.0, read_aloud_speed=1.2)
    _SpeechWorker("O #306", "fake", 0, config).run()
    payload = json.loads(http.call_args.args[0].data)
    assert payload["voice_settings"] == {"speed": 1.2, "stability": 0.0}
    if "&" in language:
        assert payload["language_code"] == "pt" and payload["text"] == "O número trezentos e seis"
    else:
        assert payload["language_code"] == language and payload["text"] == "O #306"
    assert not socket_stream.messages and not say_calls


def test_list_elevenlabs_voices_parses_account_voices(monkeypatch):
    seen = {}

    def _urlopen(request, timeout):
        assert "Xi-api-key" not in request.headers
        seen["url"] = request.full_url
        seen["key"] = request.get_header("Xi-api-key")
        return io.BytesIO(
            json.dumps({"voices": [
                {"voice_id": "v1", "name": "Ana", "category": "premade"},
                {"voice_id": "v2", "name": "Alex", "labels": {"language": "en", "accent": "US"},
                 "verified_languages": [{"locale": "pt-BR", "accent": "Brazilian"}]},
                {"voice_id": "v3", "labels": {"accent": "British"}, "verified_languages": None},
            ]})
            .encode()
        )

    monkeypatch.setattr(read_aloud.urllib.request, "urlopen", _urlopen)

    assert read_aloud.list_elevenlabs_voices("k") == [
        ("v1", "Ana", "", ""), ("v2", "Alex", "pt-BR", "Brazilian"), ("v3", "v3", "", "British"),
    ]
    assert seen == {"url": "https://api.elevenlabs.io/v1/voices", "key": "k"}


def test_voice_list_worker_reports_failure(monkeypatch):
    def _fail(api_key):
        raise urllib.error.HTTPError("u", 401, "Unauthorized", {}, None)

    monkeypatch.setattr(read_aloud, "list_elevenlabs_voices", _fail)
    worker = read_aloud.VoiceListWorker("bad-key")
    failures, loaded = [], []
    worker.failed.connect(failures.append)
    worker.loaded.connect(loaded.append)

    worker.run()

    assert loaded == [] and failures == ["HTTP 401"]


def test_reading_uses_the_config_set_after_save(monkeypatch):
    workers = []
    monkeypatch.setattr(read_aloud, "get_first_secret", lambda *a: None)
    monkeypatch.setattr(
        read_aloud, "_SpeechWorker", lambda *args: workers.append(args) or _FakeWorker()
    )
    controller = ReadAloud("ctrl+shift+r", AppConfig())
    controller.config = AppConfig(read_aloud_speed=0.8)

    controller._speak("texto")

    assert workers[0][3].read_aloud_speed == 0.8


def test_system_voice_preference_never_reads_elevenlabs_key(monkeypatch):
    from unittest.mock import Mock

    get = Mock(side_effect=AssertionError("The system voice requires no key"))
    speech = Mock(return_value=_FakeWorker())
    monkeypatch.setattr(read_aloud, "get_first_secret", get)
    monkeypatch.setattr(read_aloud, "_SpeechWorker", speech)
    controller = ReadAloud("ctrl+shift+r", AppConfig(read_aloud_use_system_voice=True))

    controller._speak("texto")

    get.assert_not_called()
    assert speech.call_args.args[1] is None


def test_denied_key_read_falls_back_and_notifies_once(monkeypatch):
    from unittest.mock import Mock

    get = Mock(side_effect=RuntimeError("private error"))
    speech = Mock(return_value=_FakeWorker())
    monkeypatch.setattr(read_aloud, "get_first_secret", get)
    monkeypatch.setattr(read_aloud, "_SpeechWorker", speech)
    controller = ReadAloud("ctrl+shift+r", AppConfig())
    notices = []
    controller.notice.connect(notices.append)

    controller._speak("texto")
    controller._speak("texto")

    assert [call.args[1] for call in speech.call_args_list] == [None, None]
    assert len(notices) == 1 and "Enter it again" in notices[0]


class _FakeWorker:
    notice = types.SimpleNamespace(connect=lambda slot: None)

    def start(self):
        pass
