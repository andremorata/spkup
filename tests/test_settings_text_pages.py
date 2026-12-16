import gc
import sys
import weakref
from types import SimpleNamespace
from unittest.mock import DEFAULT, Mock, patch

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, Signal
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QProgressDialog

from spkup.app import App
from spkup.config import AppConfig, load, save
from spkup.keychain import get_first_secret
from spkup.post_processing import KEYRING_SERVICE, KEYRING_USERNAME, get_openai_key, pack_openai_key
from spkup.read_aloud import AccountVoice, VoiceListWorker, _SpeechWorker, elevenlabs_key_accounts
from spkup.settings_dialog import SettingsDialog, parse_replacements
from spkup.transcription_history_window import TranscriptionHistoryWindow

_qapp: QApplication = QApplication.instance() or QApplication(sys.argv[:1])  # type: ignore[assignment]


@pytest.fixture
def dialog_factory(monkeypatch):
    monkeypatch.setattr("spkup.settings_dialog._detect_cuda", lambda: False)
    monkeypatch.setattr("spkup.settings_dialog.list_input_devices", lambda: [])
    monkeypatch.setattr("spkup.settings_dialog.is_downloaded", lambda model: False)
    monkeypatch.setattr("spkup.settings_dialog.save", lambda config: None)
    stored: set[str] = set()
    written: dict[str, str] = {}
    monkeypatch.setattr("spkup.keychain.is_macos", lambda: True)
    monkeypatch.setattr("spkup.keychain._macos_item_exists", lambda _s, user: user in stored)
    with patch("spkup.keychain.keyring") as kr:
        kr.stored = stored
        kr.set_password.side_effect = lambda _, account, value: written.update({account: value})
        kr.get_password.side_effect = lambda _, account: written.get(account, DEFAULT)
        yield lambda config: (SettingsDialog(config), kr)


@pytest.mark.parametrize("mac", [True, False])
@pytest.mark.parametrize("save_changes", [False, True], ids=["cancel", "save"])
def test_settings_close_clears_keys_and_releases_widgets(
    monkeypatch, dialog_factory, mac, save_changes
) -> None:
    monkeypatch.setattr("spkup.settings_dialog.is_macos", lambda: mac)
    monkeypatch.setattr("spkup.app.is_macos", lambda: mac)
    monkeypatch.setattr("spkup.app._set_dock_visible", lambda visible: None)
    monkeypatch.setattr("spkup.settings_dialog.uses_mlx_engine", lambda: mac)
    monkeypatch.setattr("spkup.settings_dialog.autostart_available", lambda: False)
    app = App.__new__(App)
    QObject.__init__(app)
    app._config = AppConfig(post_processing_provider="openai")
    app._settings_dialog = None
    app._transcription_history_window = Mock()
    app._update_status = (None, "Not checked yet")
    saved = []
    app._on_settings_saved = saved.append
    refs = []
    remaining = []
    # Keep real Qt connections. A Mock signal records the bound method passed
    # to disconnect, keeping a reference to the dialog under test.
    preview = _SpeechWorker("test", None, 0)
    voices = VoiceListWorker("fake")
    preview.start = voices.start = lambda: None
    voices.requestInterruption = Mock()
    monkeypatch.setattr("spkup.settings_dialog._SpeechWorker", lambda *args: preview)
    monkeypatch.setattr("spkup.settings_dialog.VoiceListWorker", lambda key: voices)

    def close_dialog(dialog):
        refs.extend(weakref.ref(w) for w in (dialog, dialog._device_combo, dialog._compute_combo))
        fields = [dialog._api_key_edit]
        if mac:
            fields.append(dialog._elevenlabs_key_edit)
        for field in fields:
            field.setText("test-key")
        if mac:
            dialog._on_test_voice()
            dialog._load_elevenlabs_voices()
        if save_changes:
            dialog._on_save()
        else:
            dialog.reject()
        remaining.extend(bool(field.text()) for field in fields)

    if not mac:
        monkeypatch.setattr(SettingsDialog, "exec", close_dialog)
    app._on_settings()
    if mac:
        close_dialog(app._settings_dialog)
    assert app._settings_dialog is None
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    gc.collect()
    assert len(saved) == int(save_changes)
    assert not any(remaining)
    assert all(ref() is None for ref in refs)
    if mac:
        assert preview._stopped.is_set()
        voices.requestInterruption.assert_called_once_with()


@pytest.fixture
def mac_app(monkeypatch, dialog_factory):
    monkeypatch.setattr("spkup.settings_dialog.is_macos", lambda: True)
    monkeypatch.setattr("spkup.app.is_macos", lambda: True)
    monkeypatch.setattr("spkup.app._set_dock_visible", Mock())
    monkeypatch.setattr("spkup.app.is_downloaded", lambda _: True)
    monkeypatch.setattr("spkup.app.QSystemTrayIcon.supportsMessages", lambda: False)
    monkeypatch.setattr("spkup.settings_dialog.is_autostart_enabled", lambda: False)
    app = App.__new__(App)
    QObject.__init__(app)
    app._config = AppConfig()
    app._settings_dialog = app._read_aloud = None
    app._transcription_history_window = TranscriptionHistoryWindow()
    app._transcription_history_window.finished.connect(app._sync_dock)
    app._transcription_history = Mock()
    app._transcription_history.list_entries.return_value = []
    app._transcriber = Mock()
    app._transcribing_active = False
    app._listener = Mock()
    app._listener_active = False
    app._recorder = Mock()
    app._playback_mute = Mock()
    app._update_status = (None, "Not checked yet")
    app._update_check_worker = app._update_download_worker = None
    yield app
    if app._settings_dialog:
        app._settings_dialog.reject()
    app._transcription_history_window.close()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_mac_windows_share_dock_and_keep_unsaved_text(mac_app):
    from spkup.app import _set_dock_visible

    app = mac_app
    app._show_first_run_settings()
    dialog = app._settings_dialog
    assert not dialog.isModal() and dialog._sidebar.currentRow() == 1
    dialog._api_key_edit.setText("draft")
    dialog.showMinimized()
    app._on_settings()
    assert app._settings_dialog is dialog and not dialog.isMinimized()
    assert dialog._api_key_edit.text() == "draft"
    app._show_transcription_history()
    dialog.close()
    assert not dialog._api_key_edit.text()
    assert app._settings_dialog is None
    _set_dock_visible.assert_called_with(True)
    app._transcription_history_window.close()
    _set_dock_visible.assert_called_with(False)
    app._on_settings()
    assert app._settings_dialog is not dialog
    app._settings_dialog._on_save()
    app._listener.start.assert_called_once()
    _set_dock_visible.assert_called_with(False)


def test_menu_changes_survive_save_while_transcribing(monkeypatch, mac_app):
    app = mac_app
    app._autostart_action = Mock()
    enabled = []
    for module in ("spkup.app", "spkup.settings_dialog"):
        monkeypatch.setattr(module + ".is_autostart_enabled", lambda: bool(enabled))
    monkeypatch.setattr("spkup.app.enable_autostart", lambda: enabled.append(True))
    monkeypatch.setattr("spkup.settings_dialog.autostart_available", lambda: True)
    monkeypatch.setattr("spkup.settings_dialog.disable_autostart", enabled.clear)
    monkeypatch.setattr("spkup.app.resolve_device", lambda _: 1)
    app._on_settings()
    dialog = app._settings_dialog
    mic = {"name": "New USB mic", "hostapi": "Core Audio"}
    app._on_mic_selected(mic)
    app._on_autostart_toggled(True)
    assert dialog._mic_combo.currentData() == mic
    assert dialog._autostart_checkbox.isChecked()
    worker_owner = app._transcriber
    app._transcribing_active = True
    dialog._config.model_size = "tiny"
    dialog._on_save()
    assert enabled and app._config.input_device == mic
    assert app._transcriber is worker_owner and app._transcribing_active
    worker_owner.update_config.assert_called_once_with(app._config)
    worker_owner.clear_retry_state.assert_not_called()


def test_changing_model_while_idle_clears_old_retry(mac_app):
    mac_app._on_settings()
    dialog = mac_app._settings_dialog
    dialog._config.model_size = "tiny"
    dialog._on_save()
    mac_app._transcriber.clear_retry_state.assert_called_once()


def test_quit_rejects_settings_and_retains_running_update(monkeypatch, mac_app):
    app = mac_app
    owner = Mock()
    monkeypatch.setattr("spkup.app.settings_workers", lambda: owner)
    app._update_check_worker = Mock()
    app._on_settings()
    dialog = app._settings_dialog
    dialog._elevenlabs_key_edit.setText("draft")
    app._cleanup()
    assert app._settings_dialog is None and not dialog._elevenlabs_key_edit.text()
    owner.retain.assert_called_once_with(app._update_check_worker)


def test_staged_update_closes_the_open_draft_before_quitting(monkeypatch, mac_app):
    quit_app = Mock()
    monkeypatch.setattr(QApplication, "quit", quit_app)
    monkeypatch.setattr(QMessageBox, "information", Mock())
    monkeypatch.setattr("spkup.app.launch_staged_update", Mock())
    mac_app._on_settings()
    dialog = mac_app._settings_dialog
    dialog._api_key_edit.setText("draft")
    mac_app._on_update_download_finished(Mock(), "staged")
    assert mac_app._settings_dialog is None and not dialog._api_key_edit.text()
    quit_app.assert_called_once()


def test_quit_unwinds_model_download(monkeypatch, mac_app):
    from PySide6.QtCore import QTimer

    worker = Mock()
    worker.isRunning.return_value = False
    monkeypatch.setattr("spkup.settings_dialog._ModelDownloadWorker", lambda _: worker)
    mac_app._on_settings()
    dialog = mac_app._settings_dialog
    QTimer.singleShot(0, mac_app._cleanup)
    dialog._on_download()
    assert mac_app._settings_dialog is None
    assert dialog._progress_dlg is None
    worker.download_succeeded.disconnect.assert_called_once()


def test_download_releases_progress_dialog_without_waiting(monkeypatch, dialog_factory):
    dialog, _ = dialog_factory(AppConfig())
    worker = Mock()
    worker.isRunning.return_value = False
    monkeypatch.setattr("spkup.settings_dialog._ModelDownloadWorker", lambda size: worker)
    monkeypatch.setattr(QProgressDialog, "exec", lambda progress: progress.reject())
    dialog._on_download()
    worker.wait.assert_not_called()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not dialog.findChildren(QProgressDialog)
    dialog.dispose()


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
    assert "The text leaves this device." in dialog._privacy_note.text()
    assert "https://pmr.dev/spkup/privacidade.html" in dialog._privacy_note.text()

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

    kr.set_password.assert_called_once_with(
        KEYRING_SERVICE, "openai-api-key-v2", pack_openai_key("https://example.test/v1", "sk-new")
    )
    assert saved[0].post_processing_enabled is True
    assert saved[0].post_processing_provider == "openai"
    assert saved[0].post_processing_base_url == "https://example.test/v1"
    assert saved[0].post_processing_model == "custom-model"
    assert "sk-new" not in repr(saved[0])


def test_blank_api_key_keeps_stored_key(dialog_factory) -> None:
    dialog, kr = dialog_factory(AppConfig(
        post_processing_provider="openai",
        post_processing_approved_url="http://localhost:11434/v1",
    ))
    kr.stored.add(KEYRING_USERNAME)
    dialog._post_processing_toggle.setChecked(True)
    dialog._llm_model_edit.setText("gpt-4.1-mini")
    saved: list[AppConfig] = []
    dialog.settings_saved.connect(saved.append)

    dialog._on_save()

    kr.set_password.assert_not_called()
    kr.get_password.assert_not_called()
    assert saved and saved[0].post_processing_enabled is True


def test_changed_azure_url_requires_explicit_confirmation_to_reuse_legacy_key(dialog_factory) -> None:
    original = "https://foundry.example.test/openai/v1"
    updated = "https://foundry.example.test/other/v1"
    dialog, kr = dialog_factory(AppConfig(
        post_processing_provider="openai", post_processing_enabled=True,
        post_processing_base_url=original, post_processing_approved_url=original,
    ))
    kr.stored.add(KEYRING_USERNAME)
    kr.get_password.return_value = "foundry-key"
    saved = []
    dialog.settings_saved.connect(saved.append)
    dialog._base_url_edit.setText(updated)

    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as ask:
        dialog._on_save()
    assert original in ask.call_args.args[2] and updated in ask.call_args.args[2]
    kr.get_password.assert_not_called()
    kr.set_password.assert_not_called()
    assert saved == []

    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
        dialog._on_save()
    assert [call.args[1] for call in kr.get_password.call_args_list] == [
        KEYRING_USERNAME, "openai-api-key-v2",
    ]
    kr.set_password.assert_called_once_with(
        KEYRING_SERVICE, "openai-api-key-v2", pack_openai_key(updated, "foundry-key")
    )
    kr.delete_password.assert_not_called()
    assert saved[0].post_processing_approved_url == original
    assert saved[0].post_processing_base_url == updated


def test_cosmetic_azure_url_change_keeps_key_without_a_prompt(dialog_factory) -> None:
    original = "https://foundry.example.test/openai/v1"
    dialog, kr = dialog_factory(AppConfig(
        post_processing_provider="openai", post_processing_enabled=True,
        post_processing_base_url=original, post_processing_approved_url=original,
    ))
    kr.stored.add(KEYRING_USERNAME)
    dialog._base_url_edit.setText("HTTPS://FOUNDRY.EXAMPLE.TEST:443/openai/v1/")

    with patch.object(QMessageBox, "question") as question:
        dialog._on_save()

    question.assert_not_called()
    kr.get_password.assert_not_called()
    kr.set_password.assert_not_called()
    assert dialog.result() == dialog.DialogCode.Accepted


@pytest.mark.parametrize("mac", (False, True))
def test_replacing_key_only_keeps_legacy_url_when_accounts_are_separate(
    monkeypatch, dialog_factory, mac
) -> None:
    monkeypatch.setattr("spkup.keychain.is_macos", lambda: mac)
    monkeypatch.setattr("spkup.settings_dialog.is_macos", lambda: mac)
    original = "https://foundry.example.test/openai/v1"
    updated = "https://other.example.test/v1"
    dialog, kr = dialog_factory(AppConfig(
        post_processing_provider="openai", post_processing_enabled=True,
        post_processing_base_url=original, post_processing_approved_url=original,
    ))
    kr.stored.add(KEYRING_USERNAME)
    kr.get_password.return_value = "old-key"
    dialog._base_url_edit.setText(updated)
    dialog._api_key_edit.setText("new-key")
    dialog._on_save()

    target = "openai-api-key-v2" if mac else KEYRING_USERNAME
    kr.set_password.assert_called_once_with(
        KEYRING_SERVICE, target, pack_openai_key(updated, "new-key")
    )
    saved = dialog._config
    assert get_openai_key(saved, updated) == "new-key"
    assert get_openai_key(saved, original) == ("old-key" if mac else None)
    reopened, _ = dialog_factory(saved)
    reopened._base_url_edit.setText(original)
    assert ("Stored" in reopened._api_key_edit.placeholderText()) == mac


@pytest.mark.parametrize("mac", (False, True))
def test_failed_autostart_then_cancel_keeps_keys(monkeypatch, dialog_factory, mac) -> None:
    monkeypatch.setattr("spkup.keychain.is_macos", lambda: mac)
    monkeypatch.setattr("spkup.settings_dialog.is_macos", lambda: mac)
    monkeypatch.setattr("spkup.settings_dialog.autostart_available", lambda: True)
    monkeypatch.setattr("spkup.settings_dialog.is_autostart_enabled", lambda: False)
    dialog, kr = dialog_factory(AppConfig(post_processing_provider="openai"))
    dialog._base_url_edit.setText("https://other.example.test/v1")
    dialog._api_key_edit.setText("new-key")
    if mac:
        dialog._elevenlabs_key_edit.setText("new-voice-key")
    dialog._autostart_checkbox.setChecked(True)
    with (
        patch("spkup.settings_dialog.enable_autostart", side_effect=OSError("denied")),
        patch.object(QMessageBox, "warning") as warn,
    ):
        dialog._on_save()
    assert warn.call_args.args[1] == "Start on login not changed"
    dialog.reject()
    kr.set_password.assert_not_called()


def test_failed_config_write_keeps_settings_open_for_retry(dialog_factory) -> None:
    old = "https://foundry.example.test/openai/v1"
    new = "https://other.example.test/v1"
    config = AppConfig(
        post_processing_provider="openai", post_processing_base_url=old, post_processing_key_url=old,
    )
    save(config)
    dialog, _ = dialog_factory(config)
    saved = []
    dialog.settings_saved.connect(saved.append)
    dialog._base_url_edit.setText(new)
    dialog._api_key_edit.setText("replacement")
    with (
        patch("spkup.settings_dialog.save", side_effect=OSError("disk full")),
        patch.object(QMessageBox, "warning") as warn,
    ):
        dialog._on_save()
    assert not saved and dialog.result() != dialog.DialogCode.Accepted
    assert "Save again" in warn.call_args.args[2]
    assert dialog._api_key_edit.text() == "replacement"
    assert load().post_processing_base_url == old
    assert get_openai_key(load(), old) is None
    with patch("spkup.settings_dialog.save", save):
        dialog._on_save()
    assert saved and get_openai_key(load(), new) == "replacement"


def test_unreadable_keys_can_be_deleted_without_claiming_they_are_usable(read_aloud_dialog) -> None:
    endpoint = "https://foundry.example.test/openai/v1"
    config = AppConfig(
        post_processing_provider="openai", post_processing_base_url=endpoint,
        post_processing_approved_url=endpoint,
    )
    _, kr, _, _ = read_aloud_dialog(config)
    kr.stored.update({KEYRING_USERNAME, "elevenlabs-api-key"})
    kr.get_password.side_effect = RuntimeError("denied")
    with pytest.raises(RuntimeError):
        get_openai_key(config, endpoint)
    with pytest.raises(RuntimeError):
        get_first_secret(KEYRING_SERVICE, elevenlabs_key_accounts(config))
    kr.get_password.reset_mock()
    dialog, _, _, _ = read_aloud_dialog(config)
    assert "Stored" not in dialog._api_key_edit.placeholderText()
    assert "Stored" not in dialog._elevenlabs_key_edit.placeholderText()
    assert dialog._delete_openai_key_btn.isEnabled()
    assert dialog._delete_elevenlabs_key_btn.isEnabled()
    kr.get_password.assert_not_called()


def test_delete_key_requires_confirmation_and_retires_both_accounts(dialog_factory) -> None:
    endpoint = "https://foundry.example.test/openai/v1"
    dialog, kr = dialog_factory(AppConfig(
        post_processing_provider="openai", post_processing_enabled=True,
        post_processing_base_url=endpoint, post_processing_approved_url=endpoint,
    ))
    kr.stored.update({KEYRING_USERNAME, "openai-api-key-v2"})
    dialog._update_provider_widgets()

    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
        dialog._delete_openai_key_btn.click()
    kr.delete_password.assert_not_called()

    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
        dialog._delete_openai_key_btn.click()
    assert [call.args for call in kr.delete_password.call_args_list] == [
        (KEYRING_SERVICE, "openai-api-key-v2"), (KEYRING_SERVICE, KEYRING_USERNAME),
    ]
    assert not dialog._delete_openai_key_btn.isEnabled()
    assert load().retired_key_accounts == [KEYRING_USERNAME, "openai-api-key-v2"]


def test_mac_key_delete_warns_about_remaining_legacy_item(dialog_factory) -> None:
    dialog, kr = dialog_factory(AppConfig(post_processing_provider="openai"))
    kr.stored.add(KEYRING_USERNAME)
    kr.delete_password.side_effect = [None, RuntimeError("legacy account ACL")]
    dialog._update_provider_widgets()

    with (
        patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
        patch.object(QMessageBox, "warning") as warn,
    ):
        dialog._delete_openai_key_btn.click()
    title, message = warn.call_args.args[1:]
    assert title == "Keychain entry remains"
    assert "Keychain Access" in message and "openai-api-key" in message and "spkup" in message
    assert "The key was erased" in message
    kr.set_password.assert_called_once_with(KEYRING_SERVICE, KEYRING_USERNAME, "spkup:removed")
    assert load().retired_key_accounts == [KEYRING_USERNAME, "openai-api-key-v2"]


@pytest.mark.parametrize(
    "url, remote, unencrypted",
    [
        ("http://localhost:11434/v1", False, False),
        ("http://127.0.0.42:11434/v1", False, False),
        ("http://[::1]:11434/v1", False, False),
        ("http://0.0.0.0:11434/v1", False, False),
        ("http://[::]:11434/v1", False, False),
        ("https://server.example.test/v1", True, False),
        ("http://localhost.example.test/v1", True, True),
    ],
)
def test_local_cleanup_privacy_note_updates_as_base_url_changes(
    dialog_factory, url, remote, unencrypted
) -> None:
    dialog, _ = dialog_factory(AppConfig())
    dialog._base_url_edit.setText(url)

    assert dialog._privacy_note.isHidden() is not remote
    assert ("unencrypted" in dialog._privacy_note.text()) is unencrypted
    if remote:
        assert dialog._privacy_note.openExternalLinks()
        assert "https://pmr.dev/spkup/privacidade.html" in dialog._privacy_note.text()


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


def test_save_blocked_when_windows_keyring_write_fails(monkeypatch, dialog_factory) -> None:
    dialog, kr = dialog_factory(AppConfig(post_processing_provider="openai"))
    monkeypatch.setattr("spkup.keychain.is_macos", lambda: False)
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

    kr.set_password.assert_called_once_with(KEYRING_SERVICE, "elevenlabs-api-key-v2", "el-new")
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

    assert dialog._delete_openai_key_btn.isEnabled()
    assert "Stored in the system keychain" in dialog._elevenlabs_key_edit.placeholderText()
    dialog._on_save()
    kr.get_password.assert_not_called()
    kr.set_password.assert_not_called()


class _FakeVoiceListWorker(QObject):
    loaded = Signal(list)
    failed = Signal(str)
    started: list[str] = []

    def __init__(self, api_key: str) -> None:
        super().__init__()
        _FakeVoiceListWorker.started.append(api_key)

    def start(self) -> None:
        pass

    def isRunning(self) -> bool:
        return False

    def wait(self, *_a) -> bool:
        return True


class _FakeSpeechWorker(QObject):
    notice = Signal(str)
    finished = Signal()
    created: list[tuple] = []

    def __init__(self, *args) -> None:
        super().__init__()
        self.args = args
        self.running = False
        self.stopped = False
        _FakeSpeechWorker.created.append(self)

    def start(self) -> None:
        self.running = True

    def isRunning(self) -> bool:
        return self.running

    def stop(self) -> None:
        self.stopped = True

    def wait(self, *_a) -> bool:
        return True


@pytest.fixture
def read_aloud_dialog(monkeypatch, dialog_factory):
    monkeypatch.setattr("spkup.settings_dialog.is_macos", lambda *a, **k: True)
    system_lists = []
    monkeypatch.setattr(
        "spkup.settings_dialog.list_system_voices",
        lambda: system_lists.append(True) or ["Eddy (Portuguese (Brazil))", "Luciana (Enhanced)"],
    )
    monkeypatch.setattr("spkup.settings_dialog.VoiceListWorker", _FakeVoiceListWorker)
    monkeypatch.setattr("spkup.settings_dialog._SpeechWorker", _FakeSpeechWorker)
    _FakeVoiceListWorker.started = []
    _FakeSpeechWorker.created = []

    def _make(config=None):
        dialog, kr = dialog_factory(config or AppConfig())
        saved: list[AppConfig] = []
        dialog.settings_saved.connect(saved.append)
        return dialog, kr, saved, system_lists

    return _make


def test_read_aloud_page_shows_defaults_without_fetching_anything(read_aloud_dialog) -> None:
    dialog, kr, saved, system_lists = read_aloud_dialog()
    kr.stored.add("elevenlabs-api-key")

    assert dialog._elevenlabs_voice_combo.currentText() == "Fernanda"
    assert dialog._elevenlabs_voice_combo.currentData() == "KHmfNHtEjHhLK9eER20w"
    assert dialog._system_voice_combo.currentText() == "Luciana (Enhanced)"
    assert dialog._speed_combo.currentData() == 1.0
    dialog._on_save()

    kr.get_password.assert_not_called()
    assert _FakeVoiceListWorker.started == [] and system_lists == []
    assert saved[0].read_aloud_elevenlabs_voice_id == "KHmfNHtEjHhLK9eER20w"
    assert saved[0].read_aloud_speed == 1.0


def test_elevenlabs_voices_load_only_when_the_picker_opens(read_aloud_dialog) -> None:
    dialog, kr, saved, _ = read_aloud_dialog()
    kr.stored.add("elevenlabs-api-key")
    kr.get_password.return_value = "el-stored"

    dialog._elevenlabs_voice_combo.showPopup()
    dialog._elevenlabs_voice_combo.hidePopup()

    assert _FakeVoiceListWorker.started == ["el-stored"]
    dialog._voice_list_worker.loaded.emit([
        AccountVoice("v1", "Ana"), AccountVoice("v2", "Bruno", "pt", "Brazilian"),
    ])
    combo = dialog._elevenlabs_voice_combo
    # Fernanda stays selectable even when the account list lacks her.
    assert [combo.itemText(i) for i in range(combo.count())] == [
        "Bruno · Português · Brazilian", "Fernanda", "Ana",
    ]
    assert combo.currentText() == "Fernanda"

    combo.setCurrentIndex(combo.findData("v2"))
    dialog._elevenlabs_voice_combo.showPopup()  # loaded once per dialog
    dialog._elevenlabs_voice_combo.hidePopup()
    dialog._on_save()

    assert _FakeVoiceListWorker.started == ["el-stored"]
    assert saved[0].read_aloud_elevenlabs_voice_id == "v2"
    assert saved[0].read_aloud_elevenlabs_voice_name == "Bruno"


def test_typed_elevenlabs_key_lists_voices_without_the_keychain(read_aloud_dialog) -> None:
    dialog, kr, _, _ = read_aloud_dialog()
    dialog._elevenlabs_key_edit.setText("el-typed")

    dialog._load_elevenlabs_voices()

    assert _FakeVoiceListWorker.started == ["el-typed"]
    kr.get_password.assert_not_called()


def test_elevenlabs_voice_list_without_key_or_on_error_says_why(read_aloud_dialog) -> None:
    dialog, kr, _, _ = read_aloud_dialog()

    dialog._load_elevenlabs_voices()
    assert _FakeVoiceListWorker.started == []
    assert "Add an ElevenLabs API key" in dialog._voice_status.text()
    kr.get_password.assert_not_called()

    dialog._elevenlabs_key_edit.setText("bad")
    dialog._load_elevenlabs_voices()
    dialog._voice_list_worker.failed.emit("HTTP Error 401: Unauthorized")

    assert "HTTP Error 401" in dialog._voice_status.text()
    assert dialog._elevenlabs_voice_combo.currentText() == "Fernanda"
    dialog._load_elevenlabs_voices()  # a failure can be retried
    assert _FakeVoiceListWorker.started == ["bad", "bad"]


def test_system_voices_listed_on_open_and_choice_saved(read_aloud_dialog) -> None:
    dialog, _, saved, system_lists = read_aloud_dialog(
        AppConfig(read_aloud_system_voice="Removed Voice")
    )

    dialog._system_voice_combo.showPopup()
    dialog._system_voice_combo.hidePopup()
    combo = dialog._system_voice_combo

    assert system_lists == [True]
    assert [combo.itemText(i) for i in range(combo.count())] == [
        "Removed Voice", "Eddy (Portuguese (Brazil))", "Luciana (Enhanced)",
    ]
    combo.setCurrentText("Eddy (Portuguese (Brazil))")
    dialog._speed_combo.setCurrentIndex(dialog._speed_combo.findData(1.2))
    dialog._on_save()

    assert saved[0].read_aloud_system_voice == "Eddy (Portuguese (Brazil))"
    assert saved[0].read_aloud_speed == 1.2


def test_speed_options_stay_in_elevenlabs_range_and_keep_unknown_value(read_aloud_dialog) -> None:
    dialog, _, saved, _ = read_aloud_dialog(AppConfig(read_aloud_speed=0.95))
    combo = dialog._speed_combo
    assert "macOS" in dialog._model_label.text()
    dialog._elevenlabs_key_edit.setText("fake")

    assert [combo.itemData(i) for i in range(combo.count())] == [0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 0.95]
    assert combo.currentData() == 0.95 and "Flash" in dialog._model_label.text()
    dialog._on_save()
    assert saved[0].read_aloud_speed == 0.95


def test_reading_language_and_stability_preview_save_reopen(read_aloud_dialog):
    dialog, _, saved, _ = read_aloud_dialog()
    dialog._elevenlabs_key_edit.setText("fake")
    assert "v4 Turbo" in dialog._model_label.text()
    assert dialog._stability_combo.currentData() is None
    dialog._language_combo.setCurrentIndex(dialog._language_combo.findData("es"))
    dialog._stability_combo.setCurrentIndex(dialog._stability_combo.findData(0.0))
    dialog._test_voice_btn.click()
    worker = _FakeSpeechWorker.created[-1]
    text, key, _, config = worker.args
    assert text.startswith("¡Hola!") and key == "fake"
    assert config.read_aloud_language == "es" and config.read_aloud_stability == 0.0
    worker.running = False
    worker.finished.emit()
    dialog._on_save()
    reopened, _, _, _ = read_aloud_dialog(saved[0])
    assert reopened._language_combo.currentData() == "es"
    assert reopened._stability_combo.currentData() == 0.0
    reopened._system_voice_only.setChecked(True)
    assert not reopened._language_combo.isEnabled() and not reopened._stability_combo.isEnabled()
    assert "macOS" in reopened._model_label.text()


def test_missing_saved_voice_and_custom_values_are_preserved(read_aloud_dialog):
    config = AppConfig(
        read_aloud_elevenlabs_voice_id="saved",
        read_aloud_elevenlabs_voice_name="Saved voice",
        read_aloud_stability=0.37,
        read_aloud_speed=2.0,
    )
    dialog, _, saved, _ = read_aloud_dialog(config)
    dialog._on_elevenlabs_voices_loaded([AccountVoice("v1", "Ana", "pt-BR")])
    assert dialog._elevenlabs_voice_combo.currentText() == "Saved voice"
    assert dialog._elevenlabs_voice_combo.count() == 3
    assert dialog._stability_combo.currentData() == 0.37
    assert dialog._speed_combo.currentData() == 1.2
    dialog._on_save()
    assert saved[0].read_aloud_elevenlabs_voice_id == "saved"
    assert saved[0].read_aloud_stability == 0.37
    assert saved[0].read_aloud_speed == 2.0


def test_test_button_reads_with_unsaved_choices_and_toggles_stop(read_aloud_dialog) -> None:
    dialog, kr, saved, _ = read_aloud_dialog()
    dialog._speed_combo.setCurrentIndex(dialog._speed_combo.findData(0.8))

    dialog._test_voice_btn.click()

    worker = _FakeSpeechWorker.created[0]
    text, api_key, _started, config = worker.args
    assert text and api_key is None and config.read_aloud_speed == 0.8
    assert dialog._test_voice_btn.text() == "Stop"
    kr.get_password.assert_not_called()  # no stored key: nothing to read

    dialog._test_voice_btn.click()
    assert worker.stopped and len(_FakeSpeechWorker.created) == 1
    worker.running = False
    worker.finished.emit()
    assert dialog._test_voice_btn.text() == "Test voice"
    assert saved == []


def test_system_voice_preview_and_save_keep_elevenlabs_key(read_aloud_dialog) -> None:
    dialog, kr, saved, _ = read_aloud_dialog()
    kr.stored.add("elevenlabs-api-key")
    dialog._system_voice_only.setChecked(True)
    dialog._test_voice_btn.click()
    dialog._on_save()

    assert saved[0].read_aloud_use_system_voice
    assert _FakeSpeechWorker.created[0].args[1] is None
    kr.get_password.assert_not_called()
    kr.delete_password.assert_not_called()


def test_delete_elevenlabs_key_clears_saved_key(read_aloud_dialog) -> None:
    dialog, kr, _, _ = read_aloud_dialog()
    kr.stored.add("elevenlabs-api-key")
    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
        dialog._delete_elevenlabs_key()

    assert [call.args[1] for call in kr.delete_password.call_args_list] == [
        "elevenlabs-api-key-v2", "elevenlabs-api-key",
    ]
    assert not dialog._delete_elevenlabs_key_btn.isEnabled()


def test_delete_stops_if_retirement_cannot_be_saved(read_aloud_dialog) -> None:
    save(AppConfig())
    dialog, kr, _, _ = read_aloud_dialog(load())
    with (
        patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
        patch.object(QMessageBox, "warning") as warn,
        patch("spkup.config.save", side_effect=OSError("disk full")),
    ):
        dialog._delete_elevenlabs_key()
    assert warn.call_args.args[1] == "Key not deleted"
    kr.delete_password.assert_not_called()
    kr.set_password.assert_not_called()


@pytest.mark.parametrize("provider", ("openai", "elevenlabs"))
def test_retry_unconfirmed_delete_until_marker_verified(monkeypatch, read_aloud_dialog, provider):
    save(AppConfig(post_processing_provider="openai"))
    _, kr, _, _ = read_aloud_dialog(load())
    kr.stored.add(f"{provider}-api-key-v2")
    kr.delete_password.side_effect = [RuntimeError("denied"), None] * 2
    button = f"_delete_{provider}_key_btn"
    with (
        patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
        patch.object(QMessageBox, "warning"),
    ):
        dialog, _, _, _ = read_aloud_dialog(load())
        with patch.object(kr, "get_password", side_effect=RuntimeError("denied")):
            getattr(dialog, button).click()
        assert getattr(dialog, button).isEnabled()
        dialog.reject()
        monkeypatch.setattr("spkup.keychain._cache", {})
        dialog, _, _, _ = read_aloud_dialog(load())
        assert getattr(dialog, button).isEnabled()
        kr.get_password.assert_not_called()
        getattr(dialog, button).click()
        assert not getattr(dialog, button).isEnabled()
        dialog.reject()
    monkeypatch.setattr("spkup.keychain._cache", {})
    kr.get_password.reset_mock()
    dialog, _, _, _ = read_aloud_dialog(load())
    assert not getattr(dialog, button).isEnabled()
    kr.get_password.assert_not_called()


@pytest.mark.parametrize("account", ("openai-api-key", "elevenlabs-api-key"))
def test_mac_refused_deletion_is_persistent_until_verified_reentry(
    monkeypatch, read_aloud_dialog, account
) -> None:
    base_url = "https://foundry.example.test/openai/v1"
    preferred = f"{account}-v2"
    config = AppConfig(
        post_processing_provider="openai",
        post_processing_base_url=base_url,
        post_processing_approved_url=base_url,
        post_processing_key_url=base_url,
    )
    save(config)
    dialog, kr, _, _ = read_aloud_dialog(config)
    kr.stored.update({account, preferred})
    kr.get_password.return_value = "readable-but-undeletable"
    kr.delete_password.side_effect = RuntimeError("different Keychain owner")
    delete = dialog._delete_openai_key if account == KEYRING_USERNAME else dialog._delete_elevenlabs_key

    with (
        patch.object(kr, "set_password") as ignored_update,
        patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
        patch.object(QMessageBox, "warning") as warn,
    ):
        delete()
    assert preferred in warn.call_args.args[2] and "may still be stored" in warn.call_args.args[2]
    assert [call.args for call in ignored_update.call_args_list] == [
        (KEYRING_SERVICE, name, "spkup:removed") for name in (preferred, account)
    ]
    assert kr.get_password.call_count == 2
    kr.get_password.reset_mock()
    dialog.reject()
    app = SimpleNamespace(
        _config=config, _settings_dialog=None, _recorder=SimpleNamespace(set_device=lambda _: None)
    )
    with patch("spkup.app.resolve_device", return_value=None):
        from spkup.app import App
        App._on_mic_selected(app, {"name": "mic", "hostapi": "test"})

    # Reload both persisted settings and the empty secret cache of a new process.
    monkeypatch.setattr("spkup.keychain._cache", {})
    restarted = load()
    assert restarted.retired_key_accounts == [account, preferred]
    if account == KEYRING_USERNAME:
        assert get_openai_key(restarted, base_url) is None
    else:
        assert get_first_secret(KEYRING_SERVICE, elevenlabs_key_accounts(restarted)) is None
    kr.get_password.assert_not_called()

    dialog, kr, _, _ = read_aloud_dialog(restarted)
    edit = dialog._api_key_edit if account == KEYRING_USERNAME else dialog._elevenlabs_key_edit
    edit.setText("replacement")
    monkeypatch.setattr("spkup.settings_dialog.save", save)
    dialog._on_save()

    monkeypatch.setattr("spkup.keychain._cache", {})
    restarted = load()
    assert restarted.retired_key_accounts == [account]
    if account == KEYRING_USERNAME:
        assert get_openai_key(restarted, base_url) == "replacement"
    else:
        assert get_first_secret(KEYRING_SERVICE, elevenlabs_key_accounts(restarted)) == "replacement"


def test_unverified_elevenlabs_reentry_does_not_unretire_the_stored_key(
    monkeypatch, read_aloud_dialog
) -> None:
    retired = ["elevenlabs-api-key", "elevenlabs-api-key-v2"]
    dialog, kr, saved, _ = read_aloud_dialog(AppConfig(retired_key_accounts=retired))
    monkeypatch.setattr("spkup.settings_dialog.save", save)
    kr.get_password.side_effect = RuntimeError("new key cannot be read")
    dialog._elevenlabs_key_edit.setText("session-key")

    with patch.object(QMessageBox, "warning") as warn:
        dialog._on_save()

    assert saved and "this session only" in warn.call_args.args[1]
    message = warn.call_args.args[2]
    assert "Keychain Access" in message and "spkup" in message and "elevenlabs-api-key-v2" in message
    assert get_first_secret(KEYRING_SERVICE, elevenlabs_key_accounts(saved[0])) == "session-key"
    monkeypatch.setattr("spkup.keychain._cache", {})
    assert load().retired_key_accounts == retired
    assert get_first_secret(KEYRING_SERVICE, elevenlabs_key_accounts(load())) is None
    kr.stored.add("elevenlabs-api-key-v2")
    reopened, _, _, _ = read_aloud_dialog(load())
    assert reopened._delete_elevenlabs_key_btn.isEnabled()


def test_about_and_read_aloud_open_the_public_policy_links(read_aloud_dialog) -> None:
    dialog, _, _, _ = read_aloud_dialog()
    linked = [label.text() for label in dialog.findChildren(QLabel) if label.openExternalLinks()]

    assert any(
        "https://pmr.dev/spkup/privacidade.html" in label
        and "https://pmr.dev/spkup/termos.html" in label
        and "Portuguese" in label
        for label in linked
    )
    assert any("selected text is sent to ElevenLabs" in label
               and "https://pmr.dev/spkup/privacidade.html" in label for label in linked)


def test_windows_settings_keep_read_aloud_defaults(monkeypatch, dialog_factory) -> None:
    monkeypatch.setattr("spkup.settings_dialog.is_macos", lambda *a, **k: False)
    listed = []
    monkeypatch.setattr("spkup.settings_dialog.list_system_voices", lambda: listed.append(True))
    dialog, _ = dialog_factory(AppConfig())
    saved: list[AppConfig] = []
    dialog.settings_saved.connect(saved.append)

    dialog._on_save()

    assert not hasattr(dialog, "_speed_combo") and listed == []
    assert saved[0].read_aloud_system_voice == "Luciana (Enhanced)"
    assert saved[0].read_aloud_speed == 1.0
