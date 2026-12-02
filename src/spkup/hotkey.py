from __future__ import annotations

import logging
import time

from threading import Lock

from PyQt6.QtCore import QMetaObject, QObject, Qt, pyqtSignal, pyqtSlot
from pynput import keyboard

from spkup.platform_support import is_macos

_log = logging.getLogger(__name__)


VALID_MODIFIERS = {"ctrl", "shift", "alt"}

# macOS ANSI virtual key codes for letters and digits. On macOS, holding Option
# or Control rewrites the produced character (⌥P → "π", ⌃P → a control char),
# so a character-based trigger match never fires. The physical key code is
# stable regardless of modifiers, so we match letter/digit triggers by vk there.
# Positions are shared across US/ABNT and most Latin layouts for a–z and 0–9.
_MACOS_ANSI_VK: dict[str, int] = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8,
    "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17,
    "o": 31, "u": 32, "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45,
    "m": 46,
    "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26,
    "8": 28, "0": 29,
}
# macOS virtual key codes of the keys that cancel / finish a dictation.
_MACOS_ESC_VK, _MACOS_RETURN_VK = 53, 36
# kCGEventTapDisabledByTimeout / kCGEventTapDisabledByUserInput: macOS switched the tap off.
_MACOS_TAP_DISABLED_EVENTS = (0xFFFFFFFE, 0xFFFFFFFF)

MODIFIER_ALIASES = {
    "ctrl": "ctrl",
    "ctrl_l": "ctrl",
    "ctrl_r": "ctrl",
    "shift": "shift",
    "shift_l": "shift",
    "shift_r": "shift",
    "alt": "alt",
    "alt_l": "alt",
    "alt_r": "alt",
    "alt_gr": "alt",
}


def parse_hotkey(hotkey_str: str) -> tuple[set[str], str]:
    stripped_hotkey = hotkey_str.strip()
    if not stripped_hotkey:
        raise ValueError("Hotkey must not be empty.")

    tokens = [token.strip().lower() for token in stripped_hotkey.split("+")]
    if any(not token for token in tokens):
        raise ValueError("Hotkey contains an empty token.")

    if len(tokens) == 1:
        trigger = tokens[0]
        if trigger in VALID_MODIFIERS:
            raise ValueError("Hotkey is missing a trigger key.")
        return set(), trigger

    modifier_tokens = tokens[:-1]
    trigger = tokens[-1]

    if trigger in VALID_MODIFIERS:
        raise ValueError("Hotkey is missing a trigger key.")

    unknown_modifiers = [token for token in modifier_tokens if token not in VALID_MODIFIERS]
    if unknown_modifiers:
        raise ValueError(f"Unknown modifier: {unknown_modifiers[0]}")

    return set(modifier_tokens), trigger


class HotkeyListener(QObject):
    recording_started = pyqtSignal()
    recording_stopped = pyqtSignal()
    cancel_requested = pyqtSignal()
    finish_requested = pyqtSignal()
    _TAP_THRESHOLD = 0.3

    def __init__(self, hotkey_str: str, *, capture_dictation_keys: bool = False):
        super().__init__()
        # Esc / Return cancel / finish while `dictating`, and are swallowed so they do not
        # also reach the focused app. Swallowing needs an active event tap, which macOS
        # only grants with Accessibility, so callers pass whether it is granted.
        self.captures_dictation_keys = capture_dictation_keys and is_macos()
        self.dictating = False
        self._event_tap = None
        modifiers, trigger = parse_hotkey(hotkey_str)
        self._modifiers = modifiers
        self._trigger = trigger
        # On macOS, match a letter/digit trigger by physical key code so that
        # Option/Control character composition does not break the hotkey.
        self._trigger_vk = _MACOS_ANSI_VK.get(trigger) if is_macos() else None
        self._pressed_keys: set[str] = set()
        self._is_active = False
        self._toggle_mode = False
        self._press_time: float = 0.0
        self._listener: keyboard.Listener | None = None
        self._state_lock = Lock()

    def start(self) -> None:
        with self._state_lock:
            if self._listener is not None:
                return

            self._pressed_keys.clear()
            self._is_active = False
            self._toggle_mode = False
            self._press_time = 0.0
            options = {}
            if self.captures_dictation_keys:
                options["darwin_intercept"] = self._intercept_dictation_keys
            self._listener = keyboard.Listener(
                on_press=self._on_press,
                on_release=self._on_release,
                **options,
            )
            if self.captures_dictation_keys:
                self._keep_event_tap(self._listener)
            self._listener.start()

    def stop(self) -> None:
        with self._state_lock:
            listener = self._listener
            self._listener = None
            self._pressed_keys.clear()
            self._is_active = False
            self._toggle_mode = False
            self._press_time = 0.0

        if listener is not None:
            listener.stop()

    def end_dictation(self) -> None:
        """Stop capturing Esc / Return and forget a toggle that another trigger ended."""
        self.dictating = False
        with self._state_lock:
            self._is_active = False
            self._toggle_mode = False

    def _on_press(self, key: keyboard.Key | keyboard.KeyCode | None) -> None:
        key_name = self._normalize_key(key)
        if key_name is None:
            return

        should_emit_started = False
        should_emit_stopped = False
        with self._state_lock:
            self._pressed_keys.add(key_name)
            required_keys = self._modifiers | {self._trigger}

            if self._is_active and self._toggle_mode and required_keys.issubset(self._pressed_keys):
                self._is_active = False
                self._toggle_mode = False
                should_emit_stopped = True
            elif not self._is_active and required_keys.issubset(self._pressed_keys):
                self._is_active = True
                self._toggle_mode = False
                self._press_time = time.monotonic()
                should_emit_started = True

        if should_emit_started:
            QMetaObject.invokeMethod(
                self,
                "_emit_started",
                Qt.ConnectionType.QueuedConnection,
            )
        if should_emit_stopped:
            QMetaObject.invokeMethod(
                self,
                "_emit_stopped",
                Qt.ConnectionType.QueuedConnection,
            )

    def _on_release(self, key: keyboard.Key | keyboard.KeyCode | None) -> None:
        key_name = self._normalize_key(key)
        if key_name is None:
            return

        should_emit_stopped = False
        with self._state_lock:
            if key_name == self._trigger and self._is_active and not self._toggle_mode:
                elapsed = time.monotonic() - self._press_time
                if elapsed < self._TAP_THRESHOLD:
                    self._toggle_mode = True
                else:
                    self._is_active = False
                    should_emit_stopped = True

            self._pressed_keys.discard(key_name)

        if should_emit_stopped:
            QMetaObject.invokeMethod(
                self,
                "_emit_stopped",
                Qt.ConnectionType.QueuedConnection,
            )

    def _keep_event_tap(self, listener) -> None:
        """Remember the tap pynput creates, so it can be switched back on."""
        # shortcut: wraps pynput's private _create_event_tap (1.8); if a pynput upgrade drops
        # it, the tap is simply not re-enabled after a timeout. Upgrade if pynput exposes it.
        create = getattr(listener, "_create_event_tap", None)
        if create is None:
            return

        def create_and_keep():
            self._event_tap = create()
            return self._event_tap

        listener._create_event_tap = create_and_keep

    def _intercept_dictation_keys(self, event_type, event):
        """pynput darwin_intercept hook; runs on the event-tap thread."""
        if event_type in _MACOS_TAP_DISABLED_EVENTS:
            # An active tap that answers late is switched off by macOS, and pynput never
            # turns it back on: the hotkey would die silently.
            if self._event_tap is not None:
                from Quartz import CGEventTapEnable

                CGEventTapEnable(self._event_tap, True)
            _log.warning("macOS disabled the hotkey event tap (%#x); re-enabled", event_type)
            return event
        if not self.dictating:
            return event
        from Quartz import (
            CGEventGetIntegerValueField,
            kCGEventKeyDown,
            kCGEventKeyUp,
            kCGKeyboardEventKeycode,
        )

        if event_type not in (kCGEventKeyDown, kCGEventKeyUp):
            return event
        code = CGEventGetIntegerValueField(event, kCGKeyboardEventKeycode)
        slot = {_MACOS_ESC_VK: "_emit_cancel", _MACOS_RETURN_VK: "_emit_finish"}.get(code)
        if slot is None:
            return event
        if event_type == kCGEventKeyDown:
            QMetaObject.invokeMethod(self, slot, Qt.ConnectionType.QueuedConnection)
        return None

    @pyqtSlot()
    def _emit_cancel(self) -> None:
        self.cancel_requested.emit()

    @pyqtSlot()
    def _emit_finish(self) -> None:
        self.finish_requested.emit()

    @pyqtSlot()
    def _emit_started(self) -> None:
        self.recording_started.emit()

    @pyqtSlot()
    def _emit_stopped(self) -> None:
        self.recording_stopped.emit()

    def _normalize_key(self, key: keyboard.Key | keyboard.KeyCode | None) -> str | None:
        if key is None:
            return None

        # macOS: resolve the trigger by physical key code first, so a held
        # Option/Control modifier (which rewrites the character) still matches.
        if self._trigger_vk is not None:
            vk = getattr(key, "vk", None)
            if vk is not None and vk == self._trigger_vk:
                return self._trigger

        if isinstance(key, keyboard.KeyCode) and key.char:
            return key.char.lower()

        key_name = getattr(key, "name", None)
        if key_name is None:
            return None

        normalized_name = key_name.lower()
        return MODIFIER_ALIASES.get(normalized_name, normalized_name)
