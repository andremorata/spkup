"""App-level tests for the faster dictation flow: warm-up, cancel, paste, stage."""
from __future__ import annotations

import sys
from unittest.mock import MagicMock, patch

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication

from spkup.app import App
from spkup.config import AppConfig
from spkup.overlay import OverlayState

_qapp: QApplication = QApplication.instance() or QApplication(sys.argv[:1])  # type: ignore[assignment]


def _make_stub_app(**config) -> App:
    app = QObject.__new__(App)
    QObject.__init__(app)
    app._config = AppConfig(**config)
    app._listener = MagicMock()
    app._paste_target = None
    app._recording_stopped_at = 0.0
    app._recording_active = False
    app._recording_start_pending = False
    app._transcribing_active = False
    app._start_trigger_suppression_until = 0.0
    app._timeout_was_cuda_retry = False
    app._last_recording_duration = 3.0
    app._recording_deadline_monotonic = None
    app._transcriber = MagicMock()
    app._recorder = MagicMock()
    app._overlay = MagicMock()
    app._tray = MagicMock()
    app._playback_mute = MagicMock()
    app._playback_mute.restore_pending = False
    app._transcription_history = MagicMock()
    app._transcription_history_window = MagicMock()
    app._retry_action = MagicMock()
    return app


def test_recording_start_warms_models_and_captures_dictation_keys() -> None:
    app = _make_stub_app()
    with patch("spkup.app.play_cue"):
        app._on_recording_started()

    app._transcriber.warm_up.assert_called_once()
    app._overlay.place_near.assert_called_once()
    assert app._listener.dictating is True
    app._recorder.start.assert_called_once()


def test_cancel_discards_the_recording_without_transcribing() -> None:
    app = _make_stub_app()
    app._recording_active = True

    app._cancel_recording("esc")

    app._recorder.stop.assert_called_once_with(discard=True)
    app._listener.end_dictation.assert_called_once()
    app._overlay.show_state.assert_called_with(OverlayState.HIDDEN)
    assert app._recording_active is False
    assert app._is_start_trigger_suppressed()


def test_cancel_is_ignored_when_idle() -> None:
    app = _make_stub_app()
    app._cancel_recording("esc")
    app._recorder.stop.assert_not_called()


def _finish_with_paste(app: App, **patches):
    """Finish a dictation with auto-paste allowed; returns the scheduled paste callback."""
    with patch("spkup.app.copy_to_clipboard") as clip, patch("spkup.app.play_cue"), patch(
        "spkup.app.is_macos", return_value=True
    ), patch("spkup.app.is_accessibility_trusted", return_value=True), patch(
        "spkup.app.QTimer.singleShot"
    ) as later:
        app._on_transcription_finished("hello")
    clip.assert_called_once_with("hello")
    delay, callback = later.call_args.args
    assert delay == 0  # no reactivation needed
    return callback


def test_finished_dictation_is_pasted_once_keys_are_released() -> None:
    app = _make_stub_app()
    app._transcribing_active = True
    paste_step = _finish_with_paste(app)
    app._overlay.show_state.assert_not_called()  # outcome not known yet

    held = iter([True, False])
    with patch("spkup.app.modifier_keys_held", lambda: next(held)), patch(
        "spkup.app.paste_clipboard"
    ) as paste, patch("spkup.app.QTimer.singleShot") as later:
        paste_step()  # Ctrl / Shift of the hotkey still down: wait
        paste.assert_not_called()
        later.call_args.args[1]()  # retry after release

    paste.assert_called_once()
    app._overlay.show_state.assert_called_once_with(OverlayState.PASTED)


def test_paste_is_skipped_when_modifiers_stay_held() -> None:
    app = _make_stub_app()
    paste_step = _finish_with_paste(app)
    app._paste_deadline = 0.0  # wait already expired

    with patch("spkup.app.modifier_keys_held", return_value=True), patch(
        "spkup.app.paste_clipboard"
    ) as paste:
        paste_step()

    paste.assert_not_called()
    app._overlay.show_state.assert_called_once_with(OverlayState.DONE)


def test_failed_paste_reports_copied_not_pasted() -> None:
    app = _make_stub_app()
    paste_step = _finish_with_paste(app)

    with patch("spkup.app.paste_clipboard", side_effect=RuntimeError("no tap")):
        paste_step()

    app._overlay.show_state.assert_called_once_with(OverlayState.DONE)


def test_untrusted_dictation_stays_copied_and_asks_for_permission() -> None:
    app = _make_stub_app()
    with patch("spkup.app.copy_to_clipboard"), patch("spkup.app.play_cue"), patch(
        "spkup.app.is_macos", return_value=True
    ), patch("spkup.app.request_accessibility_trust") as ask:
        app._on_transcription_finished("hello")

    ask.assert_called_once()
    app._overlay.show_state.assert_called_with(OverlayState.DONE)


def test_auto_paste_off_only_copies() -> None:
    app = _make_stub_app(auto_paste=False)
    with patch("spkup.app.copy_to_clipboard"), patch("spkup.app.play_cue"), patch(
        "spkup.app.is_macos", return_value=True
    ), patch("spkup.app.is_accessibility_trusted", return_value=True), patch(
        "spkup.app.QTimer.singleShot"
    ) as later:
        app._on_transcription_finished("hello")

    later.assert_not_called()
    app._overlay.show_state.assert_called_with(OverlayState.DONE)


def test_post_processing_stage_shows_polishing_only_while_transcribing() -> None:
    app = _make_stub_app()
    app._on_post_processing_started()
    app._overlay.show_state.assert_not_called()

    app._transcribing_active = True
    app._on_post_processing_started()
    app._overlay.show_state.assert_called_once_with(OverlayState.POLISHING)
