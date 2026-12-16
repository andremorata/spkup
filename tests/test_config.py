import json

from spkup.config import AppConfig, default_config, load, save


def test_load_defaults(tmp_path, monkeypatch):
    """When no config file exists, load() creates it with defaults and returns defaults."""
    cfg_dir = tmp_path / "spkup"
    cfg_path = cfg_dir / "config.json"
    monkeypatch.setattr("spkup.config.CONFIG_DIR", cfg_dir)
    monkeypatch.setattr("spkup.config.CONFIG_PATH", cfg_path)

    result = load()

    assert result == default_config()
    assert result.mute_playback_while_recording is False
    assert result.check_updates_on_startup is True
    assert cfg_path.exists()


def test_round_trip(tmp_path, monkeypatch):
    """save() then load() returns an identical config."""
    cfg_dir = tmp_path / "spkup"
    cfg_path = cfg_dir / "config.json"
    monkeypatch.setattr("spkup.config.CONFIG_DIR", cfg_dir)
    monkeypatch.setattr("spkup.config.CONFIG_PATH", cfg_path)

    cfg = AppConfig(
        hotkey="f9",
        max_recording_seconds=30,
        mute_playback_while_recording=True,
        check_updates_on_startup=False,
        read_aloud_language="fr",
        read_aloud_stability=0.0,
    )
    save(cfg)
    loaded = load()

    assert loaded == cfg


def test_unknown_keys_ignored(tmp_path, monkeypatch):
    """Extra keys are ignored and missing keys fall back to dataclass defaults."""
    cfg_dir = tmp_path / "spkup"
    cfg_dir.mkdir(parents=True)
    cfg_path = cfg_dir / "config.json"
    monkeypatch.setattr("spkup.config.CONFIG_DIR", cfg_dir)
    monkeypatch.setattr("spkup.config.CONFIG_PATH", cfg_path)

    data = {"hotkey": "f9", "bogus_key": 42}
    cfg_path.write_text(json.dumps(data), encoding="utf-8")

    result = load()

    assert result.hotkey == "f9"
    assert result.model_size == default_config().model_size  # default preserved
    assert result.mute_playback_while_recording is False
    assert result.check_updates_on_startup is True


def test_save_creates_directory(tmp_path, monkeypatch):
    """save() creates the config directory if it doesn't exist."""
    cfg_dir = tmp_path / "nested" / "dir"
    cfg_path = cfg_dir / "config.json"
    monkeypatch.setattr("spkup.config.CONFIG_DIR", cfg_dir)
    monkeypatch.setattr("spkup.config.CONFIG_PATH", cfg_path)

    save(AppConfig())

    assert cfg_path.exists()


def test_default_transcription_timeout_seconds() -> None:
    """AppConfig() has transcription_timeout_seconds == 300 by default."""
    assert AppConfig().transcription_timeout_seconds == 300


def test_load_returns_default_timeout_when_key_missing(tmp_path, monkeypatch) -> None:
    """load() returns 300 when the config file does not contain the key."""
    cfg_dir = tmp_path / "spkup"
    cfg_dir.mkdir(parents=True)
    cfg_path = cfg_dir / "config.json"
    monkeypatch.setattr("spkup.config.CONFIG_DIR", cfg_dir)
    monkeypatch.setattr("spkup.config.CONFIG_PATH", cfg_path)

    data = {"hotkey": "f9", "model_size": "base"}
    cfg_path.write_text(json.dumps(data), encoding="utf-8")

    result = load()

    assert result.transcription_timeout_seconds == 300


def test_input_device_defaults_to_none() -> None:
    """AppConfig() has input_device == None (system default) by default."""
    assert AppConfig().input_device is None


def test_input_device_round_trips(tmp_path, monkeypatch) -> None:
    """A stored input_device spec survives save() → load()."""
    cfg_dir = tmp_path / "spkup"
    cfg_path = cfg_dir / "config.json"
    monkeypatch.setattr("spkup.config.CONFIG_DIR", cfg_dir)
    monkeypatch.setattr("spkup.config.CONFIG_PATH", cfg_path)

    spec = {"name": "USB Headset Mic", "hostapi": "Windows WASAPI"}
    cfg = AppConfig(input_device=spec)
    save(cfg)
    loaded = load()

    assert loaded.input_device == spec


def test_load_missing_input_device_falls_back_to_none(tmp_path, monkeypatch) -> None:
    """Older config.json files without input_device load cleanly as None."""
    cfg_dir = tmp_path / "spkup"
    cfg_dir.mkdir(parents=True)
    cfg_path = cfg_dir / "config.json"
    monkeypatch.setattr("spkup.config.CONFIG_DIR", cfg_dir)
    monkeypatch.setattr("spkup.config.CONFIG_PATH", cfg_path)

    cfg_path.write_text(json.dumps({"hotkey": "f9"}), encoding="utf-8")

    result = load()

    assert result.input_device is None


def test_check_updates_on_startup_defaults_to_true() -> None:
    assert AppConfig().check_updates_on_startup is True


def test_default_config_uses_platform_safe_device(monkeypatch) -> None:
    monkeypatch.setattr("spkup.platform_support.sys.platform", "darwin")

    cfg = default_config()

    assert cfg.device == "cpu"
    assert cfg.compute_type == "int8"


def test_load_missing_device_uses_platform_default(tmp_path, monkeypatch) -> None:
    cfg_dir = tmp_path / "spkup"
    cfg_dir.mkdir(parents=True)
    cfg_path = cfg_dir / "config.json"
    monkeypatch.setattr("spkup.config.CONFIG_DIR", cfg_dir)
    monkeypatch.setattr("spkup.config.CONFIG_PATH", cfg_path)
    monkeypatch.setattr("spkup.platform_support.sys.platform", "darwin")

    cfg_path.write_text(json.dumps({"hotkey": "f9"}), encoding="utf-8")

    result = load()

    assert result.device == "cpu"
    assert result.compute_type == "int8"


def test_load_missing_update_check_falls_back_to_enabled(tmp_path, monkeypatch) -> None:
    cfg_dir = tmp_path / "spkup"
    cfg_dir.mkdir(parents=True)
    cfg_path = cfg_dir / "config.json"
    monkeypatch.setattr("spkup.config.CONFIG_DIR", cfg_dir)
    monkeypatch.setattr("spkup.config.CONFIG_PATH", cfg_path)

    cfg_path.write_text(json.dumps({"hotkey": "f9"}), encoding="utf-8")

    result = load()

    assert result.check_updates_on_startup is True


def test_text_processing_defaults_keep_todays_behavior() -> None:
    cfg = AppConfig()

    assert cfg.vocabulary == []
    assert cfg.replacements == {}
    assert cfg.post_processing_enabled is False
    assert cfg.post_processing_provider == "local"
    assert cfg.post_processing_base_url == "http://localhost:11434/v1"
    assert cfg.post_processing_instructions == ""


def test_load_old_config_without_text_processing_fields(tmp_path, monkeypatch) -> None:
    cfg_dir = tmp_path / "spkup"
    cfg_dir.mkdir(parents=True)
    cfg_path = cfg_dir / "config.json"
    monkeypatch.setattr("spkup.config.CONFIG_DIR", cfg_dir)
    monkeypatch.setattr("spkup.config.CONFIG_PATH", cfg_path)
    cfg_path.write_text(json.dumps({"hotkey": "f9", "model_size": "base"}), encoding="utf-8")

    result = load()

    assert result.hotkey == "f9"
    assert result.vocabulary == []
    assert result.replacements == {}
    assert result.post_processing_enabled is False


def test_text_processing_fields_round_trip(tmp_path, monkeypatch) -> None:
    cfg_dir = tmp_path / "spkup"
    monkeypatch.setattr("spkup.config.CONFIG_DIR", cfg_dir)
    monkeypatch.setattr("spkup.config.CONFIG_PATH", cfg_dir / "config.json")
    cfg = AppConfig(
        vocabulary=["Tempobase"],
        replacements={"speak up": "spkup"},
        post_processing_enabled=True,
        post_processing_provider="openai",
    )

    save(cfg)

    assert load() == cfg
    assert "api_key" not in (cfg_dir / "config.json").read_text(encoding="utf-8")


def test_mutable_defaults_are_not_shared() -> None:
    a, b = AppConfig(), AppConfig()
    a.vocabulary.append("x")

    assert b.vocabulary == []


def test_load_old_config_without_read_aloud_voice_fields(tmp_path, monkeypatch) -> None:
    cfg_dir = tmp_path / "spkup"
    cfg_dir.mkdir()
    cfg_path = cfg_dir / "config.json"
    cfg_path.write_text(json.dumps({"hotkey": "f9", "read_aloud_hotkey": "ctrl+alt+r"}))
    monkeypatch.setattr("spkup.config.CONFIG_DIR", cfg_dir)
    monkeypatch.setattr("spkup.config.CONFIG_PATH", cfg_path)

    loaded = load()

    assert loaded.read_aloud_elevenlabs_voice_id == "KHmfNHtEjHhLK9eER20w"
    assert loaded.read_aloud_elevenlabs_voice_name == "Fernanda"
    assert loaded.read_aloud_system_voice == "Luciana (Enhanced)"
    assert loaded.read_aloud_use_system_voice is False
    assert loaded.read_aloud_speed == 1.0
    assert loaded.read_aloud_language == "pt"
    assert loaded.read_aloud_stability is None


def test_migrates_saved_azure_base_url_without_keychain_access(tmp_path, monkeypatch):
    from unittest.mock import Mock

    path = tmp_path / "config.json"
    endpoint = "https://foundry.example.test/openai/v1"
    path.write_text(json.dumps({
        "post_processing_provider": "openai",
        "post_processing_base_url": endpoint,
    }))
    get = Mock(side_effect=AssertionError("accessed Keychain during migration"))
    monkeypatch.setattr("spkup.keychain.keyring.get_password", get)

    assert load().post_processing_approved_url == endpoint
    saved = json.loads(path.read_text())
    assert saved["post_processing_approved_url"] == endpoint
    saved["post_processing_base_url"] = "https://other.example.test/v1"
    path.write_text(json.dumps(saved))
    assert load().post_processing_approved_url == endpoint
    get.assert_not_called()


def test_migrating_local_connection_never_approves_a_later_manual_url(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"post_processing_provider": "local"}))
    load()
    raw = json.loads(path.read_text())
    raw.update(post_processing_provider="openai", post_processing_base_url="https://other.test/v1")
    path.write_text(json.dumps(raw))
    assert load().post_processing_approved_url == ""
