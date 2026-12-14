from contextlib import nullcontext

import pytest


@pytest.fixture(autouse=True)
def _faster_whisper_engine(monkeypatch):
    """Run the faster-whisper path by default, even on Apple Silicon hosts.

    MLX tests opt in by patching ``uses_mlx_engine`` back to True.
    """
    monkeypatch.setattr("spkup.transcriber.uses_mlx_engine", lambda: False)
    monkeypatch.setattr("spkup.model_manager.uses_mlx_engine", lambda: False)


@pytest.fixture(autouse=True)
def _no_real_desktop_side_effects(monkeypatch):
    """Never post a real Cmd+V, prompt for permissions or read another app's caret."""
    import spkup.app

    monkeypatch.setattr(spkup.app, "is_accessibility_trusted", lambda: False)
    monkeypatch.setattr(spkup.app, "request_accessibility_trust", lambda: False)
    monkeypatch.setattr(spkup.app, "paste_clipboard", lambda: None)
    monkeypatch.setattr(spkup.app, "modifier_keys_held", lambda: False)
    monkeypatch.setattr(spkup.app, "frontmost_app", lambda: None)
    monkeypatch.setattr(spkup.app, "focused_text_rect", lambda _app: None)
    monkeypatch.setattr(spkup.app, "reactivate_if_needed", lambda _app: False)


@pytest.fixture(autouse=True)
def _temporary_config(monkeypatch, tmp_path):
    monkeypatch.setattr("spkup.config.CONFIG_DIR", tmp_path)
    monkeypatch.setattr("spkup.config.CONFIG_PATH", tmp_path / "config.json")


@pytest.fixture(autouse=True)
def _no_real_keychain(monkeypatch):
    """Never read or write the developer's real keychain; it can block on an access prompt."""
    import keyring

    monkeypatch.setattr(keyring, "get_password", lambda *_args: None)
    monkeypatch.setattr(keyring, "set_password", lambda *_args: None)
    monkeypatch.setattr(keyring, "delete_password", lambda *_args: None)

    import spkup.keychain

    monkeypatch.setattr(spkup.keychain, "_cache", {})
    monkeypatch.setattr(spkup.keychain, "_read_warnings", set())
    monkeypatch.setattr(spkup.keychain, "_unreadable", set())
    monkeypatch.setattr(spkup.keychain, "_keychain_access", nullcontext)
    monkeypatch.setattr(spkup.keychain, "_macos_item_exists", lambda *_args: False)
    monkeypatch.setattr(
        spkup.keychain, "_macos_set_password", lambda *args: spkup.keychain.keyring.set_password(*args)
    )
