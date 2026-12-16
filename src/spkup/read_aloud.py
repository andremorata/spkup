"""Read the selected text aloud (macOS only).

Selection: the Accessibility API first, which leaves the clipboard alone. When the
focused app does not expose its selection (Chrome, Electron, terminals), spkup
posts Cmd+C, reads the copy and restores the previous clipboard.

Shortcut: an NSEvent global key-down monitor, not another pynput listener. It runs on
the main thread, and a second pynput listener starting next to the dictation one
crashes the process (both threads call the keyboard-layout API off the main thread).

Voice: the ElevenLabs voice from the config (Fernanda by default) streamed as raw PCM
into a sounddevice output stream, so playback starts with the first chunk. Without an
API key, or when the request fails before any audio plays, the configured system voice
reads it through `say`. One speed setting drives both.
"""

from __future__ import annotations

import base64
import json
import logging
import math
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from contextlib import ExitStack, closing
from typing import NamedTuple

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from spkup.accessibility import is_accessibility_trusted, request_accessibility_trust
from spkup.config import AppConfig
from spkup.hotkey import _MACOS_ANSI_VK, parse_hotkey
from spkup.keychain import api_key_accounts, get_first_secret, key_read_warning
from spkup.post_processing import _opener, request_error
from spkup.settings_workers import settings_workers
from spkup.speech_text import normalize_pt_br

_log = logging.getLogger(__name__)

KEYRING_SERVICE = "spkup"
KEYRING_USERNAME = "elevenlabs-api-key"
ELEVENLABS_MODEL = "eleven_v4_turbo"
FLASH_MODEL = "eleven_flash_v2_5"
ELEVENLABS_API = "https://api.elevenlabs.io/v1"
SAMPLE_RATE = 24000
REQUEST_TIMEOUT_SECONDS = 10
SPEED_MIN, SPEED_MAX = 0.7, 1.2
# shortcut: `say` has no relative speed, so the speed scales a fixed base rate; voices whose
# own default differs from 175 wpm shift a little. Upgrade by reading the voice's rate via AppKit.
SAY_BASE_RATE_WPM = 175
SYSTEM_VOICE_LOCALE = "pt_BR"
READING_LANGUAGES = {
    "pt": ("Português", "Olá! Esta é a voz que vai ler o texto selecionado."),
    "en": ("English", "Hello! This voice will read the selected text."),
    "es": ("Español", "¡Hola! Esta voz leerá el texto seleccionado."),
    "fr": ("Français", "Bonjour ! Voici la voix qui lira le texte sélectionné."),
    "it": ("Italiano", "Ciao! Questa voce leggerà il testo selezionato."),
    "de": ("Deutsch", "Hallo! Diese Stimme liest den ausgewählten Text vor."),
}
# `say -v ?` line: name (may hold spaces and parentheses), locale, "# sample".
_SAY_VOICE_LINE = re.compile(r"^(.+?)\s+([a-z]{2,3}_[A-Za-z0-9]+)\s+#")

COPY_POLL_MS = 20
MODIFIER_RELEASE_TIMEOUT_S = 1.0
COPY_TIMEOUT_S = 0.5
# A Cmd+C that lands after the timeout still replaces the clipboard; watch this long to undo it.
LATE_COPY_WATCH_S = 2.0
_VK_ANSI_C = 8
_VK_ESCAPE = 53
_SPECIAL_VK = {
    "space": 49, "enter": 36, "tab": 48, "backspace": 51, "escape": _VK_ESCAPE, "esc": _VK_ESCAPE,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}
# NSEventModifierFlag Shift, Control, Option, Command.
_FLAG = {"shift": 1 << 17, "ctrl": 1 << 18, "alt": 1 << 19, "cmd": 1 << 20}
_MODIFIER_MASK = sum(_FLAG.values())
NO_SELECTION_MESSAGE = "Select some text first, then press the read-aloud shortcut."


def elevenlabs_key_accounts(config: AppConfig) -> tuple[str, ...]:
    return api_key_accounts(KEYRING_SERVICE, KEYRING_USERNAME, config.retired_key_accounts)


def selected_text_via_accessibility() -> str:
    """Selected text of the focused UI element, or "" when the app does not expose it."""
    try:
        from ApplicationServices import (
            AXUIElementCopyAttributeValue,
            AXUIElementCreateSystemWide,
            AXUIElementSetMessagingTimeout,
            kAXErrorSuccess,
            kAXFocusedUIElementAttribute,
            kAXSelectedTextAttribute,
        )

        system = AXUIElementCreateSystemWide()
        # A hung app would otherwise block the main thread for the 6 s AX default.
        AXUIElementSetMessagingTimeout(system, 0.5)
        err, focused = AXUIElementCopyAttributeValue(system, kAXFocusedUIElementAttribute, None)
        if err != kAXErrorSuccess or focused is None:
            return ""
        AXUIElementSetMessagingTimeout(focused, 0.5)
        err, text = AXUIElementCopyAttributeValue(focused, kAXSelectedTextAttribute, None)
        if err != kAXErrorSuccess or not text:
            return ""
        return str(text).strip()
    except Exception:
        _log.exception("Accessibility selection lookup failed")
        return ""


def reading_speed(config: AppConfig) -> float:
    try:
        speed = float(config.read_aloud_speed)
    except (TypeError, ValueError):
        return 1.0
    return min(max(speed, SPEED_MIN), SPEED_MAX) if math.isfinite(speed) else 1.0


def reading_stability(config: AppConfig) -> float | None:
    value = config.read_aloud_stability
    if type(value) in (float, int) and 0 <= value <= 1:
        return float(value)
    return None


def list_system_voices(locale: str = SYSTEM_VOICE_LOCALE) -> list[str]:
    """Names of the installed `say` voices for a locale, or [] when `say` fails."""
    try:
        output = subprocess.run(
            ["say", "-v", "?"], capture_output=True, text=True, timeout=5, check=True
        ).stdout
    except Exception as exc:
        _log.warning("Could not list the system voices: %s", exc)
        return []
    names: list[str] = []
    for line in output.splitlines():
        match = _SAY_VOICE_LINE.match(line)
        if match and match.group(2) == locale and match.group(1) not in names:
            names.append(match.group(1))
    return names


class AccountVoice(NamedTuple):
    voice_id: str
    name: str
    language: str = ""
    accent: str = ""

    @property
    def portuguese(self) -> bool:
        code = self.language.lower().replace("_", "-").split("-")[0]
        return code in ("pt", "portuguese", "português")

    @property
    def label(self) -> str:
        language = self.language
        if language in READING_LANGUAGES:
            language = READING_LANGUAGES[language][0]
        return " · ".join(filter(None, (self.name, language, self.accent)))


def _account_voice(voice: dict) -> AccountVoice:
    voice_id = voice["voice_id"]
    name = voice.get("name") or voice_id
    best = AccountVoice(voice_id, name)
    # Prefer a Portuguese sample, keeping its accent paired with its language.
    for meta in [voice.get("labels") or {}, *(voice.get("verified_languages") or [])]:
        language = meta.get("locale") or meta.get("language") or ""
        candidate = AccountVoice(voice_id, name, language, meta.get("accent") or "")
        if candidate.portuguese:
            return candidate
        if not best.language and (language or not best.accent):
            best = candidate
    return best


def list_elevenlabs_voices(api_key: str) -> list[AccountVoice]:
    request = urllib.request.Request(f"{ELEVENLABS_API}/voices")
    request.add_unredirected_header("xi-api-key", api_key)
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
        voices = json.load(response)["voices"]
    return [_account_voice(voice) for voice in voices]


class VoiceListWorker(QThread):
    """Fetches the ElevenLabs voice list off the Qt main thread."""

    loaded = Signal(list)
    failed = Signal(str)

    def __init__(self, api_key: str) -> None:
        super().__init__()
        self._api_key = api_key

    def run(self) -> None:
        try:
            voices = list_elevenlabs_voices(self._api_key)
            if not self.isInterruptionRequested():
                self.loaded.emit(voices)
        except Exception as exc:
            if self.isInterruptionRequested():
                return
            reason = request_error(exc)
            _log.warning("Could not list ElevenLabs voices: %s", reason)
            self.failed.emit(reason)


def parse_key_combo(hotkey: str) -> tuple[int, int] | None:
    """(macOS key code, NSEvent modifier flags) for a hotkey string, or None if unmappable."""
    modifiers, trigger = parse_hotkey(hotkey)
    key_code = _MACOS_ANSI_VK.get(trigger, _SPECIAL_VK.get(trigger))
    if key_code is None:
        return None
    return key_code, sum(_FLAG[modifier] for modifier in modifiers)


def _modifiers_held() -> bool:
    from Quartz import (
        CGEventSourceFlagsState,
        kCGEventFlagMaskAlternate,
        kCGEventFlagMaskCommand,
        kCGEventFlagMaskControl,
        kCGEventFlagMaskShift,
        kCGEventSourceStateCombinedSessionState,
    )

    mask = (
        kCGEventFlagMaskAlternate
        | kCGEventFlagMaskCommand
        | kCGEventFlagMaskControl
        | kCGEventFlagMaskShift
    )
    return bool(CGEventSourceFlagsState(kCGEventSourceStateCombinedSessionState) & mask)


def _post_copy() -> None:
    from Quartz import (
        CGEventCreateKeyboardEvent,
        CGEventPost,
        CGEventSetFlags,
        CGEventSourceCreate,
        kCGEventFlagMaskCommand,
        kCGEventSourceStatePrivate,
        kCGHIDEventTap,
    )

    # A private source keeps other keyboards' modifier state out of the posted flags.
    source = CGEventSourceCreate(kCGEventSourceStatePrivate)
    for key_down in (True, False):
        event = CGEventCreateKeyboardEvent(source, _VK_ANSI_C, key_down)
        CGEventSetFlags(event, kCGEventFlagMaskCommand)
        CGEventPost(kCGHIDEventTap, event)


def _snapshot_pasteboard(pasteboard) -> list[dict]:
    return [
        {kind: item.dataForType_(kind) for kind in item.types()}
        for item in (pasteboard.pasteboardItems() or [])
    ]


def _restore_pasteboard(pasteboard, snapshot: list[dict]) -> None:
    from AppKit import NSPasteboardItem

    pasteboard.clearContents()
    items = []
    for kinds in snapshot:
        item = NSPasteboardItem.alloc().init()
        for kind, data in kinds.items():
            if data is not None:
                item.setData_forType_(data, kind)
        items.append(item)
    if items:
        pasteboard.writeObjects_(items)


def _open_dialogue(language: str):
    from spkup.dialogue_socket import DialogueSocket

    return DialogueSocket(
        "wss://api.elevenlabs.io/v1/text-to-dialogue/stream-input"
        f"?model_id={ELEVENLABS_MODEL}&language_code={language}&output_format=pcm_{SAMPLE_RATE}",
        REQUEST_TIMEOUT_SECONDS,
    )


class _SpeechWorker(QThread):
    notice = Signal(str)

    def __init__(
        self, text: str, api_key: str | None, started_at: float, config: AppConfig | None = None
    ) -> None:
        super().__init__()
        self._text = text
        self._api_key = api_key
        self._started_at = started_at
        self._config = config or AppConfig()
        self._stopped = threading.Event()
        self._process: subprocess.Popen | None = None
        self._socket = None
        self._response = None
        self._playback_started = False

    def stop(self) -> None:
        if self._stopped.is_set():
            return
        self._stopped.set()
        process = self._process
        if process is not None and process.poll() is None:
            process.terminate()
        socket = self._socket
        if socket is not None:
            socket.cancel()
        response = self._response
        if response is not None:
            # BufferedReader.close can wait for a read holding the buffer lock.
            threading.Thread(target=self._close_response, args=(response,), daemon=True).start()

    @staticmethod
    def _close_response(response) -> None:
        try:
            response.close()
        except Exception:
            pass

    def run(self) -> None:
        if self._stopped.is_set():
            return
        if self._api_key:
            try:
                self._speak_elevenlabs()
                return
            except Exception as exc:
                if self._stopped.is_set():
                    return
                reason = request_error(exc)
                if self._playback_started:
                    _log.warning("ElevenLabs stream interrupted: %s", reason)
                    return
                _log.warning("ElevenLabs read-aloud failed, using the system voice: %s", reason)
                self.notice.emit(f"ElevenLabs failed ({reason}). Reading with the system voice.")
        if not self._stopped.is_set():
            self._speak_system()

    def _speak_elevenlabs(self) -> None:
        import sounddevice as sd

        voice = self._config.read_aloud_elevenlabs_voice_id
        language = self._config.read_aloud_language
        if not isinstance(language, str) or language not in READING_LANGUAGES:
            language = "pt"
        text = normalize_pt_br(self._text) if language == "pt" else self._text
        stability = reading_stability(self._config)
        settings = {}
        if stability is not None:
            settings["stability"] = stability
        speed = reading_speed(self._config)
        # Dialogue has no speed field. Keep server-side tempo to avoid shifting pitch.
        if speed == 1.0:
            model = ELEVENLABS_MODEL
            chunks = self._dialogue_audio(voice, text, language, settings)
        else:
            model = FLASH_MODEL
            settings["speed"] = speed
            chunks = self._flash_audio(voice, text, language, settings)
        with closing(chunks), ExitStack() as stack:
            out = None
            pending = b""
            for chunk in chunks:
                if self._stopped.is_set():
                    break
                pending += chunk
                whole = len(pending) - len(pending) % 2
                if whole and out is None:
                    out = stack.enter_context(
                        sd.RawOutputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16")
                    )
                    _log.info(
                        "Read aloud: first ElevenLabs audio after %.2f s (model=%s, %d chars)",
                        time.monotonic() - self._started_at, model, len(self._text),
                    )
                for offset in range(0, whole, 4096):
                    if self._stopped.is_set():
                        break
                    out.write(pending[offset:min(whole, offset + 4096)])
                    self._playback_started = True
                pending = pending[whole:]
            if self._stopped.is_set():
                if out is not None:
                    out.abort()
            elif out is None or pending:
                raise ValueError("empty or incomplete audio stream")

    def _flash_audio(self, voice: str, text: str, language: str, settings: dict):
        voice_id = urllib.parse.quote(voice, safe="")
        body = {
            "text": text, "model_id": FLASH_MODEL, "language_code": language,
            "voice_settings": settings,
        }
        request = urllib.request.Request(
            f"{ELEVENLABS_API}/text-to-speech/{voice_id}/stream?output_format=pcm_{SAMPLE_RATE}",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        request.add_unredirected_header("xi-api-key", self._api_key or "")
        if self._stopped.is_set():
            return
        with _opener.open(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            self._response = response
            try:
                while not self._stopped.is_set():
                    chunk = response.read1(8192)
                    if not chunk:
                        break
                    yield chunk
            finally:
                self._response = None

    def _dialogue_audio(self, voice: str, text: str, language: str, settings: dict):
        entry = {"voice_id": voice, "text": text, "new_turn": False}
        registration = {"voices": [voice], "xi_api_key": self._api_key}
        if settings:
            registration["voice_settings"] = settings
        socket = self._socket = _open_dialogue(language)
        try:
            for frame in (
                registration,
                {"inputs": [entry]},
                {"close_socket": True},
            ):
                if self._stopped.is_set():
                    return
                socket.send(frame)
            while not self._stopped.is_set():
                message = socket.receive()
                if message.get("error"):
                    raise ConnectionError("ElevenLabs rejected the stream")
                if message.get("audio"):
                    yield base64.b64decode(message["audio"], validate=True)
                if message.get("is_final"):
                    break
        finally:
            self._socket = None
            socket.cancel()

    def _speak_system(self) -> None:
        voice = self._config.read_aloud_system_voice
        speed = reading_speed(self._config)
        rate_args = [] if speed == 1.0 else ["-r", str(round(SAY_BASE_RATE_WPM * speed))]
        for voice_args in (["-v", voice], []) if voice else ([],):
            process = subprocess.Popen(["say", *voice_args, *rate_args], stdin=subprocess.PIPE)
            self._process = process
            if self._stopped.is_set():
                process.terminate()
            _log.info(
                "Read aloud: system voice started after %.2f s (%d chars)",
                time.monotonic() - self._started_at,
                len(self._text),
            )
            process.communicate(self._text.encode("utf-8"))
            if process.returncode == 0 or self._stopped.is_set():
                return
            # Enhanced voices are a separate download; fall back to the default voice.
            _log.warning("say -v %r failed (exit %s)", voice, process.returncode)


class ReadAloud(QObject):
    """Toggle reading the current selection aloud. Lives on the Qt main thread."""

    notice = Signal(str)

    def __init__(self, hotkey: str, config: AppConfig | None = None) -> None:
        super().__init__()
        # Voice and speed come from here at each reading, so saved Settings apply at once.
        self.config = config or AppConfig()
        self._hotkey = parse_key_combo(hotkey)
        if self._hotkey is None:
            _log.warning("Read-aloud shortcut %r has no macOS key code; disabled", hotkey)
        self._monitor = None
        self._worker: _SpeechWorker | None = None
        self._copy_timer = QTimer(self)
        self._copy_timer.setInterval(COPY_POLL_MS)
        self._copy_timer.timeout.connect(self._poll_copy)
        self._pasteboard = None
        self._snapshot: list[dict] = []
        self._change_count = 0
        self._copy_posted = False
        self._late_watch = False
        self._deadline = 0.0
        self._started_at = 0.0

    def start(self) -> None:
        if self._hotkey is None:
            return
        from AppKit import NSEvent, NSEventMaskKeyDown

        # Global monitors see other apps' keys only, and only once Accessibility is granted.
        if not is_accessibility_trusted():
            request_accessibility_trust()
            self.notice.emit(
                "Allow spkup in Accessibility settings, then restart it, to read selected text aloud."
            )
        self._monitor = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
            NSEventMaskKeyDown, self._on_key_down
        )

    def shutdown(self) -> None:
        self.stop()
        if self._monitor is not None:
            from AppKit import NSEvent

            NSEvent.removeMonitor_(self._monitor)
            self._monitor = None
        if self._worker is not None:
            settings_workers().retain(self._worker)

    def _on_key_down(self, event) -> None:
        try:
            self.handle_key(event.keyCode(), event.modifierFlags(), event.isARepeat())
        except Exception:
            _log.exception("Read-aloud key handler failed")

    def handle_key(self, key_code: int, flags: int, is_repeat: bool = False) -> None:
        if is_repeat:
            return
        combo = (key_code, flags & _MODIFIER_MASK)
        if combo == self._hotkey:
            self.toggle()
        elif combo == (_VK_ESCAPE, 0):
            self.stop()

    def is_active(self) -> bool:
        return (self._copy_timer.isActive() and not self._late_watch) or (
            self._worker is not None and self._worker.isRunning()
        )

    def toggle(self) -> None:
        if self.is_active():
            self.stop()
            return
        self._started_at = time.monotonic()
        text = selected_text_via_accessibility()
        if text:
            self._speak(text)
            return
        from AppKit import NSPasteboard

        self._pasteboard = NSPasteboard.generalPasteboard()
        self._snapshot = _snapshot_pasteboard(self._pasteboard)
        self._change_count = self._pasteboard.changeCount()
        self._copy_posted = False
        self._late_watch = False
        self._deadline = time.monotonic() + MODIFIER_RELEASE_TIMEOUT_S
        self._copy_timer.start()
        self._poll_copy()

    def stop(self) -> None:
        if self._copy_timer.isActive() and not self._late_watch:
            if self._copy_posted:
                # Cmd+C is already on its way; keep watching so its copy can still be undone.
                self._late_watch = True
                self._deadline = time.monotonic() + LATE_COPY_WATCH_S
            else:
                self._finish_copy()
        if self._worker is not None:
            self._worker.stop()

    def _poll_copy(self) -> None:
        now = time.monotonic()
        pasteboard = self._pasteboard
        changed = pasteboard.changeCount() != self._change_count
        if not self._copy_posted:
            if changed:
                # Someone else (a dictation finishing) wrote before our Cmd+C: keep that instead.
                self._snapshot = _snapshot_pasteboard(pasteboard)
                self._change_count = pasteboard.changeCount()
            # Cmd+C posted while the shortcut's modifiers are down would arrive as Ctrl+Shift+Cmd+C.
            if _modifiers_held() and now < self._deadline:
                return
            _post_copy()
            self._copy_posted = True
            self._deadline = now + COPY_TIMEOUT_S
            return
        if changed:
            # The first write after our Cmd+C is the copy. Restore in this same tick, so nothing
            # written later (a dictation result) gets overwritten by the snapshot.
            from AppKit import NSPasteboardTypeString

            text = (pasteboard.stringForType_(NSPasteboardTypeString) or "").strip()
            if text or self._late_watch or now >= self._deadline:
                _restore_pasteboard(pasteboard, self._snapshot)
                late = self._late_watch
                self._finish_copy()
                if text and not late:
                    self._speak(text)
                elif not late:
                    self.notice.emit(NO_SELECTION_MESSAGE)
                return
        if now >= self._deadline:
            if self._late_watch:
                self._finish_copy()
                return
            self.notice.emit(NO_SELECTION_MESSAGE)
            self._late_watch = True
            self._deadline = now + LATE_COPY_WATCH_S

    def _finish_copy(self) -> None:
        self._copy_timer.stop()
        self._late_watch = False
        self._pasteboard = None
        self._snapshot = []

    def _speak(self, text: str) -> None:
        api_key = None
        if not self.config.read_aloud_use_system_voice:
            try:
                api_key = get_first_secret(KEYRING_SERVICE, elevenlabs_key_accounts(self.config))
            except Exception:
                if reason := key_read_warning("ElevenLabs"):
                    self.notice.emit(reason)
        self._worker = _SpeechWorker(text, api_key, self._started_at, self.config)
        self._worker.notice.connect(self.notice)
        self._worker.start()
