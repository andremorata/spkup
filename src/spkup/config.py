import dataclasses
import json
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from spkup.platform_support import (
    default_compute_type,
    default_device,
    default_model_size,
    user_config_dir,
)

_log = logging.getLogger(__name__)


@dataclasses.dataclass
class AppConfig:
    hotkey: str = "ctrl+shift+space"
    model_size: str = "large-v3"
    device: str = "cuda"
    compute_type: str = "int8"
    overlay_position: str = "bottom-center"
    max_recording_seconds: int = 120
    transcription_timeout_seconds: int = 300
    mute_playback_while_recording: bool = False
    model_idle_unload_minutes: int = 0
    input_device: dict | None = None
    check_updates_on_startup: bool = True
    vocabulary: list[str] = dataclasses.field(default_factory=list)
    replacements: dict[str, str] = dataclasses.field(default_factory=dict)
    post_processing_enabled: bool = False
    post_processing_provider: str = "local"
    post_processing_base_url: str = "http://localhost:11434/v1"
    post_processing_approved_url: str = ""
    post_processing_key_url: str = ""
    post_processing_model: str = "gemma4:e4b"
    post_processing_instructions: str = ""
    # "" sends nothing (model default); gemma4 and other thinking models are ~5x faster with "none".
    post_processing_reasoning_effort: str = "none"
    # macOS: paste the dictation into the focused app (needs Accessibility).
    auto_paste: bool = True
    read_aloud_hotkey: str = "ctrl+shift+r"
    read_aloud_elevenlabs_voice_id: str = "KHmfNHtEjHhLK9eER20w"  # Fernanda, pt-BR
    # Shown in Settings so the voice list is fetched only when the user opens the picker.
    read_aloud_elevenlabs_voice_name: str = "Fernanda"
    read_aloud_system_voice: str = "Luciana (Enhanced)"
    read_aloud_use_system_voice: bool = False
    # 1.0 sends no speed, as before; ElevenLabs accepts 0.7 to 1.2.
    read_aloud_speed: float = 1.0
    read_aloud_language: str = "pt"
    read_aloud_stability: float | None = None
    retired_key_accounts: list[str] = dataclasses.field(default_factory=list)
    pending_key_deletions: list[str] = dataclasses.field(default_factory=list)


CONFIG_DIR = user_config_dir()
CONFIG_PATH = CONFIG_DIR / "config.json"


def default_config() -> AppConfig:
    return AppConfig(
        model_size=default_model_size(),
        device=default_device(),
        compute_type=default_compute_type(),
    )


def load() -> AppConfig:
    if not CONFIG_PATH.exists():
        config = default_config()
        save(config)
        return config

    raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    valid_keys = {field.name for field in dataclasses.fields(AppConfig)}
    filtered = {key: value for key, value in raw.items() if key in valid_keys}
    values = dataclasses.asdict(default_config())
    values.update(filtered)
    config = AppConfig(**values)
    if "post_processing_approved_url" not in raw:
        # Migrate once, even if the old connection was local and approved no URL.
        if config.post_processing_provider == "openai":
            config.post_processing_approved_url = config.post_processing_base_url
        try:
            save(config)
        except OSError:
            _log.warning("Could not persist the approval for the legacy AI Cleanup key")
    return config


def save(config: AppConfig) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)

    temp_path = None
    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=CONFIG_DIR,
            delete=False,
        ) as temp_file:
            temp_file.write(json.dumps(dataclasses.asdict(config), indent=2) + "\n")
            temp_path = Path(temp_file.name)

        os.replace(temp_path, CONFIG_PATH)
    finally:
        if temp_path is not None and temp_path.exists():
            temp_path.unlink()


def retire_key_accounts(
    current: AppConfig, accounts: tuple[str, ...], *, cleared: tuple[str, ...] = ()
) -> None:
    """Keep removal retryable across crashes and independent of draft settings."""
    config = load()
    for account in accounts:
        if account not in config.retired_key_accounts:
            config.retired_key_accounts.append(account)
    config.pending_key_deletions = [
        name for name in config.pending_key_deletions if name not in accounts
    ] + [name for name in accounts if name not in cleared]
    save(config)
    current.retired_key_accounts[:] = config.retired_key_accounts
    current.pending_key_deletions[:] = config.pending_key_deletions
