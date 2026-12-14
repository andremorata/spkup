from __future__ import annotations

import shutil
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from spkup.platform_support import model_cache_dir as platform_model_cache_dir
from spkup.platform_support import uses_mlx_engine


# Approximate on-disk sizes for the CT2-converted Systran faster-whisper
# variants, in megabytes. Used purely for user-facing UI hints — do not
# rely on these values for correctness. Real sizes depend on the current
# Hugging Face revision and may drift by ±10-20 %.
MODEL_APPROX_SIZES_MB: dict[str, int] = {
    "tiny": 75,
    "base": 145,
    "small": 465,
    "medium": 1500,
    "large-v2": 3000,
    "large-v3": 3000,
    "large-v3-turbo": 1600,
}


def repo_id(model_size: str) -> str:
    """Return the Hugging Face repo holding *model_size* for this platform's engine."""
    if uses_mlx_engine():
        if model_size == "large-v3-turbo":
            return "mlx-community/whisper-large-v3-turbo"
        return f"mlx-community/whisper-{model_size}-mlx"
    if model_size == "large-v3-turbo":
        return "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
    return f"Systran/faster-whisper-{model_size}"


def format_model_size(model_size: str) -> str:
    """Return a human-readable approximate size like "~1.5 GB" or "~75 MB".

    Returns an empty string when the model is not in the known mapping.
    """
    mb = MODEL_APPROX_SIZES_MB.get(model_size)
    if mb is None:
        return ""
    if mb >= 1024:
        return f"~{mb / 1024:.1f} GB"
    return f"~{mb} MB"


class ModelNotFoundError(FileNotFoundError):
    """Raised when a model has not been downloaded to the local cache."""


def model_cache_dir() -> Path:
    """Return (and create if needed) the local models cache directory."""
    d = platform_model_cache_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def model_path(model_size: str) -> Path:
    """Return the expected local directory for the given model size."""
    # Earlier macOS builds stored CTranslate2 weights under the bare name; MLX
    # weights get their own directory so those are never loaded by the wrong engine.
    name = f"mlx-{model_size}" if uses_mlx_engine() else model_size
    return model_cache_dir() / name


def is_downloaded(model_size: str) -> bool:
    """Return True if the model directory exists and contains files."""
    p = model_path(model_size)
    if not p.exists() or not p.is_dir():
        return False
    return any(p.iterdir())


def delete_model(model_size: str) -> bool:
    """Remove a downloaded model from the local cache.

    Returns True if a directory was actually removed, False if the model
    was not present. Raises on real filesystem errors (e.g. the model is
    currently loaded and its files are locked on Windows).

    Refuses to act if the resolved target is not inside ``model_cache_dir``.
    """
    target = model_path(model_size)
    try:
        cache_root = model_cache_dir().resolve()
        resolved = target.resolve()
    except OSError:
        raise

    # Guard against any caller passing a model_size that resolves outside
    # the cache directory (e.g. "..", absolute path).
    try:
        resolved.relative_to(cache_root)
    except ValueError as exc:
        raise ValueError(
            f"refusing to delete path outside the model cache: {resolved}"
        ) from exc

    if not resolved.exists() or not resolved.is_dir():
        return False

    shutil.rmtree(resolved)
    return True


class _ModelDownloadWorker(QThread):
    """Downloads a Whisper model for this platform's engine in a background thread."""

    progress = Signal(int)   # 0–100
    download_succeeded = Signal()
    error = Signal(str)

    def __init__(self, model_size: str) -> None:
        super().__init__()
        self._model_size = model_size

    def run(self) -> None:
        try:
            target = model_path(self._model_size)
            target.mkdir(parents=True, exist_ok=True)
            self.progress.emit(1)

            import huggingface_hub

            # Progress bars use tqdm which writes to sys.stderr. In the
            # PyInstaller windowed build stderr can be unavailable, which
            # previously crashed downloads with
            # "'NoneType' object has no attribute 'write'". We surface
            # progress via the Qt signal instead, so disable tqdm entirely.
            try:
                huggingface_hub.utils.disable_progress_bars()
            except Exception:
                pass

            repo = repo_id(self._model_size)

            # Download file-by-file so we can report real progress to the UI.
            # snapshot_download does not expose per-file callbacks, and with
            # tqdm disabled the built-in progress bar is unavailable.
            try:
                api = huggingface_hub.HfApi()
                files = list(api.list_repo_files(repo_id=repo, token=False))
            except Exception:
                files = []

            if not files:
                # Fall back to snapshot_download if listing the repo fails.
                huggingface_hub.snapshot_download(
                    repo_id=repo,
                    local_dir=str(target),
                    token=False,
                )
                self.progress.emit(100)
                self.download_succeeded.emit()
                return

            total = len(files)
            # Reserve 0–5% for the listing step, 5–99% for file downloads.
            self.progress.emit(5)
            for idx, filename in enumerate(files, start=1):
                huggingface_hub.hf_hub_download(
                    repo_id=repo,
                    filename=filename,
                    local_dir=str(target),
                    token=False,
                )
                pct = 5 + int((idx / total) * 94)
                if pct >= 100:
                    pct = 99
                self.progress.emit(pct)

            self.progress.emit(100)
            self.download_succeeded.emit()
        except Exception as exc:
            self.error.emit(str(exc))
