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


def test_read_aloud_notice_during_startup_reaches_the_tray() -> None:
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
    app._tray.hide()
