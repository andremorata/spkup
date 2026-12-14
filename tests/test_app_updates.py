import sys
from unittest.mock import MagicMock

import pytest
from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication, QMessageBox

from spkup.app import App
from spkup.config import AppConfig
from spkup.update_checker import ReleaseAsset, UpdateInfo

_qapp: QApplication = QApplication.instance() or QApplication(sys.argv[:1])  # type: ignore[assignment]


class _Signal:
    def __init__(self) -> None:
        self.connected = []

    def connect(self, callback) -> None:
        self.connected.append(callback)


class _FakeWorker:
    instances = []

    def __init__(self) -> None:
        self.update_available = _Signal()
        self.no_update = _Signal()
        self.error = _Signal()
        self.finished = _Signal()
        self.started = False
        _FakeWorker.instances.append(self)

    def isRunning(self) -> bool:
        return False

    def start(self) -> None:
        self.started = True


def _stub_app(config: AppConfig) -> App:
    app = QObject.__new__(App)
    QObject.__init__(app)
    app._listener = MagicMock()
    app._paste_target = None
    app._recording_stopped_at = 0.0
    app._config = config
    app._update_check_worker = None
    app._update_download_worker = None
    app._update_status = (None, "Not checked yet")
    app._settings_dialog = None
    app._tray = MagicMock()
    return app  # type: ignore[return-value]


def _update() -> UpdateInfo:
    return UpdateInfo(
        version="0.2.4",
        tag_name="v0.2.4",
        release_name="spkup v0.2.4",
        html_url="https://github.com/andremorata/spkup/releases/tag/v0.2.4",
        prerelease=True,
        published_at=None,
        asset=ReleaseAsset(
            name="spkup-0.2.4-windows-x64.zip",
            browser_download_url="https://example.test/spkup-0.2.4.zip",
            size=1,
        ),
    )


def test_start_update_check_respects_disabled_config(monkeypatch) -> None:
    _FakeWorker.instances = []
    monkeypatch.setattr("spkup.app.UpdateCheckWorker", _FakeWorker)
    app = _stub_app(AppConfig(check_updates_on_startup=False))

    app._start_update_check_if_enabled()

    assert _FakeWorker.instances == []


def test_start_update_check_starts_worker_when_enabled(monkeypatch) -> None:
    _FakeWorker.instances = []
    monkeypatch.setattr("spkup.app.UpdateCheckWorker", _FakeWorker)
    app = _stub_app(AppConfig(check_updates_on_startup=True))

    app._start_update_check_if_enabled()

    assert len(_FakeWorker.instances) == 1
    assert _FakeWorker.instances[0].started is True


def test_update_available_in_source_run_does_not_download(monkeypatch) -> None:
    app = _stub_app(AppConfig())
    app._download_and_apply_update = MagicMock()
    monkeypatch.setattr("spkup.app.can_auto_apply_update", lambda: False)
    monkeypatch.setattr("spkup.app.QSystemTrayIcon.supportsMessages", lambda: False)

    app._on_update_available(_update())

    app._download_and_apply_update.assert_not_called()


def test_update_available_asks_before_installing_in_packaged_app(monkeypatch) -> None:
    app = _stub_app(AppConfig())
    app._confirm_and_install_update = MagicMock()
    monkeypatch.setattr("spkup.app.can_auto_apply_update", lambda: True)
    monkeypatch.setattr("spkup.app.QSystemTrayIcon.supportsMessages", lambda: True)
    monkeypatch.setattr("spkup.app.is_macos", lambda: True)

    app._on_update_available(_update())

    app._tray.showMessage.assert_called_once()
    app._confirm_and_install_update.assert_called_once()


def test_update_available_with_settings_open_only_updates_about_page(monkeypatch) -> None:
    app = _stub_app(AppConfig())
    app._settings_dialog = MagicMock()
    app._confirm_and_install_update = MagicMock()
    monkeypatch.setattr("spkup.app.can_auto_apply_update", lambda: True)
    update = _update()

    app._on_update_available(update)

    app._settings_dialog.show_update_status.assert_called_once_with(
        update, "spkup 0.2.4 is available"
    )
    app._confirm_and_install_update.assert_not_called()
    assert app._update_status == (update, "spkup 0.2.4 is available")


@pytest.fixture
def refused(monkeypatch):
    """Version 0.2.4 was refused before. Returns the fakes for the question and the browser."""
    ask, browser = MagicMock(return_value=QMessageBox.StandardButton.Yes), MagicMock()
    monkeypatch.setattr("spkup.app.needs_manual_install", lambda version: version == "0.2.4")
    monkeypatch.setattr("spkup.app.can_auto_apply_update", lambda: True)
    monkeypatch.setattr("spkup.app.QMessageBox.question", ask)
    monkeypatch.setattr("spkup.app.QDesktopServices.openUrl", browser)
    return ask, browser


def test_refused_update_is_not_offered_again_at_startup(refused) -> None:
    ask, _browser = refused
    app = _stub_app(AppConfig())

    app._on_update_available(_update())

    ask.assert_not_called()
    app._tray.showMessage.assert_not_called()
    assert app._update_status == (_update(), "spkup 0.2.4 must be downloaded by hand")


def test_refused_update_offers_the_download_page(refused) -> None:
    ask, browser = refused
    app = _stub_app(AppConfig())
    app._download_and_apply_update = MagicMock()

    app._confirm_and_install_update(_update())

    assert _update().html_url in ask.call_args.args[2]
    assert browser.call_args.args[0].toString() == _update().html_url
    app._download_and_apply_update.assert_not_called()


def test_refusal_after_the_download_offers_the_download_page(refused) -> None:
    ask, browser = refused
    ask.return_value = QMessageBox.StandardButton.No
    app = _stub_app(AppConfig())
    app._update_status = (_update(), "Downloading")

    app._on_update_download_error("signed by someone else")

    ask.assert_called_once()
    browser.assert_not_called()
