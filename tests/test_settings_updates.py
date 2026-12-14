import sys

from PySide6.QtWidgets import QApplication

from spkup.config import AppConfig
from spkup.settings_dialog import SettingsDialog
from spkup.update_checker import ReleaseAsset, UpdateInfo

_qapp: QApplication = QApplication.instance() or QApplication(sys.argv[:1])  # type: ignore[assignment]


def test_settings_dialog_updates_startup_check_toggle(monkeypatch) -> None:
    monkeypatch.setattr("spkup.settings_dialog._detect_cuda", lambda: False)
    monkeypatch.setattr("spkup.settings_dialog.list_input_devices", lambda: [])
    monkeypatch.setattr("spkup.settings_dialog.is_downloaded", lambda model: False)

    dialog = SettingsDialog(AppConfig(check_updates_on_startup=True))

    dialog._updates_checkbox.setChecked(False)

    assert dialog._config.check_updates_on_startup is False
    dialog.reject()


def test_settings_dialog_forces_cpu_when_cuda_unavailable(monkeypatch) -> None:
    monkeypatch.setattr("spkup.settings_dialog._detect_cuda", lambda: False)
    monkeypatch.setattr("spkup.settings_dialog.list_input_devices", lambda: [])
    monkeypatch.setattr("spkup.settings_dialog.is_downloaded", lambda model: False)

    dialog = SettingsDialog(AppConfig(device="cuda"))

    assert dialog._config.device == "cpu"
    assert dialog._device_combo.currentText() == "cpu"
    dialog.reject()


def _about_dialog(monkeypatch, can_apply: bool) -> SettingsDialog:
    monkeypatch.setattr("spkup.settings_dialog._detect_cuda", lambda: False)
    monkeypatch.setattr("spkup.settings_dialog.list_input_devices", lambda: [])
    monkeypatch.setattr("spkup.settings_dialog.is_downloaded", lambda model: False)
    monkeypatch.setattr("spkup.settings_dialog.can_auto_apply_update", lambda: can_apply)
    return SettingsDialog(AppConfig())


_UPDATE = UpdateInfo(
    version="9.9.9",
    tag_name="v9.9.9",
    release_name="spkup v9.9.9",
    html_url="https://github.com/andremorata/spkup/releases/tag/v9.9.9",
    prerelease=False,
    published_at=None,
    asset=ReleaseAsset(name="spkup-9.9.9-macos-arm64.zip", browser_download_url="https://x"),
)


def test_about_page_offers_update_and_release_notes(monkeypatch) -> None:
    dialog = _about_dialog(monkeypatch, can_apply=True)
    requested = []
    dialog.install_update_requested.connect(requested.append)

    assert dialog._install_update_btn.isEnabled() is False
    dialog.show_update_status(_UPDATE, "spkup 9.9.9 is available")
    dialog._install_update_btn.click()

    assert requested == [_UPDATE]
    assert "releases/tag/v9.9.9" in dialog._release_notes_label.text()
    dialog.reject()


def test_about_page_keeps_update_disabled_in_source_runs(monkeypatch) -> None:
    dialog = _about_dialog(monkeypatch, can_apply=False)

    dialog.show_update_status(_UPDATE, "spkup 9.9.9 is available")

    assert dialog._install_update_btn.isEnabled() is False
    dialog.reject()


def test_about_page_check_now_asks_the_app(monkeypatch) -> None:
    dialog = _about_dialog(monkeypatch, can_apply=False)
    requested = []
    dialog.check_updates_requested.connect(lambda: requested.append(True))

    dialog._check_updates_btn.click()

    assert requested == [True]
    assert dialog._update_status_label.text() == "Checking…"
    assert dialog._check_updates_btn.isEnabled() is False
    dialog.reject()
