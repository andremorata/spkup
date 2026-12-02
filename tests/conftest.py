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
