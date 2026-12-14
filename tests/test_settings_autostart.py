import sys
from unittest.mock import MagicMock

import pytest
from PySide6.QtWidgets import QApplication

from spkup.config import AppConfig
from spkup.settings_dialog import SettingsDialog

_qapp: QApplication = QApplication.instance() or QApplication(sys.argv[:1])  # type: ignore[assignment]


@pytest.fixture
def autostart(monkeypatch):
    """Fake system login state shared by the dialog's autostart calls."""
    state = {"enabled": False, "available": True}
    enable = MagicMock(side_effect=lambda: state.update(enabled=True))
    disable = MagicMock(side_effect=lambda: state.update(enabled=False))
    monkeypatch.setattr("spkup.settings_dialog._detect_cuda", lambda: False)
    monkeypatch.setattr("spkup.settings_dialog.list_input_devices", lambda: [])
    monkeypatch.setattr("spkup.settings_dialog.is_downloaded", lambda model: False)
    monkeypatch.setattr("spkup.settings_dialog.save", lambda config: None)
    monkeypatch.setattr("spkup.settings_dialog.autostart_available", lambda: state["available"])
    monkeypatch.setattr("spkup.settings_dialog.is_autostart_enabled", lambda: state["enabled"])
    monkeypatch.setattr("spkup.settings_dialog.enable_autostart", enable)
    monkeypatch.setattr("spkup.settings_dialog.disable_autostart", disable)
    return state, enable, disable


def test_checkbox_reflects_system_state(autostart) -> None:
    state, _, _ = autostart
    state["enabled"] = True

    dialog = SettingsDialog(AppConfig())

    assert dialog._autostart_checkbox.isChecked() is True
    assert dialog._autostart_checkbox.isEnabled() is True
    dialog.reject()


def test_save_enables_and_disables_on_the_system(autostart) -> None:
    state, enable, disable = autostart

    dialog = SettingsDialog(AppConfig())
    dialog._autostart_checkbox.setChecked(True)
    dialog._on_save()
    assert state["enabled"] is True
    enable.assert_called_once()

    dialog = SettingsDialog(AppConfig())
    dialog._autostart_checkbox.setChecked(False)
    dialog._on_save()
    assert state["enabled"] is False
    disable.assert_called_once()


def test_save_leaves_system_alone_when_unchanged(autostart) -> None:
    _, enable, disable = autostart

    SettingsDialog(AppConfig())._on_save()

    enable.assert_not_called()
    disable.assert_not_called()


@pytest.mark.parametrize("edit_after_approval", [False, True])
def test_mac_save_respects_late_login_approval(monkeypatch, autostart, edit_after_approval):
    monkeypatch.setattr("spkup.settings_dialog.is_macos", lambda: True)
    state, enable, disable = autostart
    dialog = SettingsDialog(AppConfig())
    checkbox = dialog._autostart_checkbox
    checkbox.click()
    dialog.sync_autostart()  # The menu requested registration, still awaiting approval.
    assert not checkbox.isChecked()
    state["enabled"] = True
    if edit_after_approval:
        checkbox.click()
        checkbox.click()  # Explicitly choose off even though the old snapshot was off.

    dialog._on_save()

    assert state["enabled"] is not edit_after_approval
    enable.assert_not_called()
    assert disable.call_count == int(edit_after_approval)


def test_checkbox_disabled_when_unavailable(autostart) -> None:
    state, enable, _ = autostart
    state["available"] = False

    dialog = SettingsDialog(AppConfig())

    assert dialog._autostart_checkbox.isEnabled() is False
    dialog._on_save()
    enable.assert_not_called()
