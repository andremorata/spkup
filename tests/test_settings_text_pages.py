import sys
from unittest.mock import patch

import pytest
from PyQt6.QtWidgets import QApplication, QLabel

from spkup.config import AppConfig
from spkup.post_processing import KEYRING_SERVICE, KEYRING_USERNAME
from spkup.settings_dialog import SettingsDialog, parse_replacements

_qapp: QApplication = QApplication.instance() or QApplication(sys.argv[:1])  # type: ignore[assignment]


@pytest.fixture
def dialog_factory(monkeypatch):
    monkeypatch.setattr("spkup.settings_dialog._detect_cuda", lambda: False)
    monkeypatch.setattr("spkup.settings_dialog.list_input_devices", lambda: [])
    monkeypatch.setattr("spkup.settings_dialog.is_downloaded", lambda model: False)
    monkeypatch.setattr("spkup.settings_dialog.save", lambda config: None)
    stored: set[str] = set()
    monkeypatch.setattr("spkup.keychain.is_macos", lambda: True)
    monkeypatch.setattr("spkup.keychain._macos_item_exists", lambda _s, user: user in stored)
    with patch("spkup.keychain.keyring") as kr:
        kr.stored = stored
        yield lambda config: (SettingsDialog(config), kr)


def test_parse_replacements_ignores_blank_and_malformed_lines() -> None:
    text = "temple base -> Tempobase\n\nno arrow here\n -> empty\nspeak up->spkup\n"

    assert parse_replacements(text) == {"temple base": "Tempobase", "speak up": "spkup"}


def test_text_tab_saves_vocabulary_and_replacements(dialog_factory) -> None:
    dialog, _ = dialog_factory(AppConfig())
    saved: list[AppConfig] = []
    dialog.settings_saved.connect(saved.append)

    dialog._vocabulary_edit.setPlainText("Tempobase\n\n  spkup  \n")
    dialog._replacements_edit.setPlainText("temple base -> Tempobase")
    dialog._on_save()

    assert saved[0].vocabulary == ["Tempobase", "spkup"]
    assert saved[0].replacements == {"temple base": "Tempobase"}


def test_text_tab_shows_existing_replacements(dialog_factory) -> None:
    dialog, _ = dialog_factory(AppConfig(replacements={"a b": "C"}, vocabulary=["X", "Y"]))

    assert dialog._replacements_edit.toPlainText() == "a b -> C"
    assert dialog._vocabulary_edit.toPlainText() == "X\nY"
    dialog.reject()


def test_switching_provider_sets_defaults_and_privacy_note(dialog_factory) -> None:
    dialog, _ = dialog_factory(AppConfig())

    dialog._provider_combo.setCurrentIndex(dialog._provider_combo.findData("openai"))

    assert dialog._provider_combo.currentText() == "OpenAI Compatible API"
    assert "Connection type" in {label.text() for label in dialog.findChildren(QLabel)}
    assert dialog._base_url_edit.text() == "https://api.openai.com/v1"
    assert dialog._llm_model_edit.text() == ""
    assert dialog._llm_model_edit.placeholderText() == "Model name for this service"
    assert not dialog._api_key_edit.isHidden()
    assert dialog._api_key_edit.placeholderText() == "Enter the API key for this service"
    assert not dialog._privacy_note.isHidden()
    assert dialog._privacy_note.text() == (
        "Your transcribed text is sent to the service configured in Base URL. "
        "If the service is remote, the text leaves your device."
    )

    dialog._provider_combo.setCurrentIndex(dialog._provider_combo.findData("local"))

    assert dialog._base_url_edit.text() == "http://localhost:11434/v1"
    assert dialog._llm_model_edit.text() == AppConfig().post_processing_model
    assert dialog._api_key_edit.isHidden()
    assert dialog._privacy_note.isHidden()
    dialog.reject()


def test_api_key_written_to_keyring_and_never_to_config(dialog_factory) -> None:
    dialog, kr = dialog_factory(AppConfig(post_processing_provider="openai"))
    saved: list[AppConfig] = []
    dialog.settings_saved.connect(saved.append)

    dialog._post_processing_toggle.setChecked(True)
    dialog._base_url_edit.setText("https://example.test/v1")
    dialog._llm_model_edit.setText("custom-model")
    dialog._api_key_edit.setText("sk-new")
    dialog._on_save()

    kr.set_password.assert_called_once_with(KEYRING_SERVICE, KEYRING_USERNAME, "sk-new")
    assert saved[0].post_processing_enabled is True
    assert saved[0].post_processing_provider == "openai"
    assert saved[0].post_processing_base_url == "https://example.test/v1"
    assert saved[0].post_processing_model == "custom-model"
    assert "sk-new" not in repr(saved[0])


def test_blank_api_key_keeps_stored_key(dialog_factory) -> None:
    dialog, kr = dialog_factory(AppConfig(post_processing_provider="openai"))
    kr.stored.add(KEYRING_USERNAME)
    dialog._post_processing_toggle.setChecked(True)
    dialog._llm_model_edit.setText("gpt-4.1-mini")
    saved: list[AppConfig] = []
    dialog.settings_saved.connect(saved.append)

    dialog._on_save()

    kr.set_password.assert_not_called()
    kr.get_password.assert_not_called()
    assert saved and saved[0].post_processing_enabled is True


def test_keyring_read_failure_does_not_break_dialog(monkeypatch) -> None:
    monkeypatch.setattr("spkup.settings_dialog._detect_cuda", lambda: False)
    monkeypatch.setattr("spkup.settings_dialog.list_input_devices", lambda: [])
    monkeypatch.setattr("spkup.settings_dialog.is_downloaded", lambda model: False)
    monkeypatch.setattr("spkup.keychain.is_macos", lambda: True)

    def broken(*_args):
        raise RuntimeError("no backend")

    monkeypatch.setattr("spkup.keychain._macos_item_exists", broken)
    dialog = SettingsDialog(AppConfig(post_processing_provider="openai"))

    assert dialog._api_key_edit.placeholderText()
    dialog.reject()


def test_switching_provider_keeps_custom_local_url(dialog_factory) -> None:
    dialog, _ = dialog_factory(AppConfig())
    dialog._base_url_edit.setText("http://localhost:1234/v1")
    dialog._llm_model_edit.setText("qwen3")

    dialog._provider_combo.setCurrentIndex(dialog._provider_combo.findData("openai"))
    dialog._llm_model_edit.setText("some-openai-model")
    dialog._provider_combo.setCurrentIndex(dialog._provider_combo.findData("local"))

    assert dialog._base_url_edit.text() == "http://localhost:1234/v1"
    assert dialog._llm_model_edit.text() == "qwen3"
    dialog._provider_combo.setCurrentIndex(dialog._provider_combo.findData("openai"))
    assert dialog._llm_model_edit.text() == "some-openai-model"
    dialog.reject()


def test_save_blocked_when_post_processing_has_no_model(dialog_factory) -> None:
    dialog, _ = dialog_factory(AppConfig(post_processing_provider="openai"))
    saved: list[AppConfig] = []
    dialog.settings_saved.connect(saved.append)
    dialog._post_processing_toggle.setChecked(True)
    dialog._llm_model_edit.setText("")

    with patch("spkup.settings_dialog.QMessageBox") as box:
        dialog._on_save()

    box.warning.assert_called_once()
    assert saved == []
    dialog.reject()


def test_save_blocked_when_compatible_api_has_no_key(dialog_factory) -> None:
    dialog, _ = dialog_factory(AppConfig(post_processing_provider="openai"))
    saved: list[AppConfig] = []
    dialog.settings_saved.connect(saved.append)
    dialog._post_processing_toggle.setChecked(True)
    dialog._llm_model_edit.setText("custom-model")

    with patch("spkup.settings_dialog.QMessageBox") as box:
        dialog._on_save()

    box.warning.assert_called_once_with(
        dialog,
        "API key missing",
        "Enter the API key for the configured service, or turn post-processing off.",
    )
    assert saved == []
    dialog.reject()


def test_save_blocked_when_keyring_write_fails(dialog_factory) -> None:
    dialog, kr = dialog_factory(AppConfig(post_processing_provider="openai"))
    saved: list[AppConfig] = []
    dialog.settings_saved.connect(saved.append)
    dialog._llm_model_edit.setText("some-openai-model")
    dialog._api_key_edit.setText("sk-new")
    kr.set_password.side_effect = RuntimeError("locked")

    with patch("spkup.settings_dialog.QMessageBox") as box:
        dialog._on_save()

    box.warning.assert_called_once()
    assert saved == []
    dialog.reject()


def test_save_warns_once_when_vocabulary_is_capped(dialog_factory) -> None:
    dialog, _ = dialog_factory(AppConfig())
    saved: list[AppConfig] = []
    dialog.settings_saved.connect(saved.append)
    dialog._vocabulary_edit.setPlainText("\n".join(f"Term{i:03d}" for i in range(100)))

    with patch("spkup.settings_dialog.QMessageBox") as box:
        dialog._on_save()

    box.information.assert_called_once()
    assert len(saved[0].vocabulary) == 100


def test_reasoning_effort_saved_and_defaulted_per_provider(dialog_factory) -> None:
    dialog, _ = dialog_factory(AppConfig())
    saved: list[AppConfig] = []
    dialog.settings_saved.connect(saved.append)
    assert dialog._effort_combo.currentData() == "none"

    dialog._provider_combo.setCurrentIndex(dialog._provider_combo.findData("openai"))
    assert dialog._effort_combo.currentData() == ""

    dialog._provider_combo.setCurrentIndex(dialog._provider_combo.findData("local"))
    dialog._effort_combo.setCurrentIndex(dialog._effort_combo.findData("low"))
    dialog._on_save()

    assert saved[0].post_processing_reasoning_effort == "low"


def test_elevenlabs_key_written_to_keyring_and_never_to_config(monkeypatch, dialog_factory) -> None:
    monkeypatch.setattr("spkup.settings_dialog.is_macos", lambda *a, **k: True)
    dialog, kr = dialog_factory(AppConfig())
    saved: list[AppConfig] = []
    dialog.settings_saved.connect(saved.append)

    dialog._elevenlabs_key_edit.setText("el-new")
    dialog._read_aloud_hotkey_edit.hotkey_changed.emit("ctrl+alt+r")
    dialog._on_save()

    kr.set_password.assert_called_once_with(KEYRING_SERVICE, "elevenlabs-api-key", "el-new")
    assert saved[0].read_aloud_hotkey == "ctrl+alt+r"
    assert "el-new" not in repr(saved[0])


def test_read_aloud_shortcut_equal_to_dictation_shortcut_blocks_save(
    monkeypatch, dialog_factory
) -> None:
    monkeypatch.setattr("spkup.settings_dialog.is_macos", lambda *a, **k: True)
    warnings = []
    monkeypatch.setattr(
        "spkup.settings_dialog.QMessageBox.warning", lambda *a: warnings.append(a[1])
    )
    dialog, _ = dialog_factory(AppConfig(hotkey="ctrl+shift+space"))
    saved: list[AppConfig] = []
    dialog.settings_saved.connect(saved.append)

    dialog._read_aloud_hotkey_edit.hotkey_changed.emit("shift+ctrl+space")
    dialog._on_save()

    assert saved == [] and warnings == ["Shortcut already in use"]


def test_opening_settings_never_reads_a_secret(monkeypatch, dialog_factory) -> None:
    monkeypatch.setattr("spkup.settings_dialog.is_macos", lambda *a, **k: True)
    dialog, kr = dialog_factory(AppConfig(post_processing_provider="openai"))
    kr.stored.update({KEYRING_USERNAME, "elevenlabs-api-key"})
    dialog.reject()

    dialog, kr = dialog_factory(AppConfig(post_processing_provider="openai"))

    assert "Stored in the system keychain" in dialog._api_key_edit.placeholderText()
    assert "Stored in the system keychain" in dialog._elevenlabs_key_edit.placeholderText()
    dialog._on_save()
    kr.get_password.assert_not_called()
    kr.set_password.assert_not_called()
