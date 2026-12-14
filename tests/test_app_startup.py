"""Building the real App must survive signals that fire during __init__."""
from __future__ import annotations

import sys
from unittest.mock import MagicMock, patch

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from spkup import app as app_module
from spkup.config import AppConfig

_qapp: QApplication = QApplication.instance() or QApplication(sys.argv[:1])  # type: ignore[assignment]


class _NoticeOnStart(QObject):
    """ReadAloud without Accessibility: start() emits a notice synchronously."""

    notice = Signal(str)

    def __init__(self, _hotkey: str, _config: AppConfig) -> None:
        super().__init__()

    def start(self) -> None:
        self.notice.emit("Read aloud needs the Accessibility permission.")

    def shutdown(self) -> None:
        pass


def test_mac_tray_handles_startup_notice_and_dictation_actions() -> None:
    shown: list[str] = []
    # Keep deferred first-run and update dialogs out of later tests' event loops.
    with patch.object(app_module.QTimer, "singleShot"), patch.object(
        app_module, "is_macos", return_value=True
    ), patch.object(
        app_module, "ReadAloud", _NoticeOnStart
    ), patch.object(app_module, "load", return_value=AppConfig()), patch.object(
        app_module, "is_downloaded", return_value=False
    ), patch.object(app_module, "is_input_monitoring_trusted", return_value=True), patch.object(
        app_module, "PlaybackMuteController", MagicMock
    ), patch.object(
        QSystemTrayIcon, "supportsMessages", return_value=True
    ), patch.object(
        QSystemTrayIcon, "showMessage", lambda _self, _title, message, *_a: shown.append(message)
    ):
        app = app_module.App()

    assert shown == ["Read aloud needs the Accessibility permission."]
    assert app._tray.contextMenu() is app._menu
    app._request_recording_start = MagicMock()
    app._request_recording_stop = MagicMock()
    for active, pending in [(False, False), (True, False), (False, True)]:
        app._recording_active = active
        app._recording_start_pending = pending
        app._menu.aboutToShow.emit()
        expected = "Stop dictation" if active or pending else "Start dictation"
        assert app._dictation_action.text() == expected
        app._dictation_action.trigger()
    app._request_recording_start.assert_called_once_with("tray")
    assert app._request_recording_stop.call_count == 2
    app._recording_start_pending = False
    app._transcribing_active = True
    app._menu.aboutToShow.emit()
    assert app._dictation_action.text() == "Cancel transcription"
    app._tray.hide()
