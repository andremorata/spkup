from __future__ import annotations

import logging
import sys
import threading
import time

import numpy as np
from PyQt6.QtCore import QObject, QThread, QTimer, pyqtSignal

from spkup.config import AppConfig
from spkup.model_manager import ModelNotFoundError, is_downloaded, model_path
from spkup.platform_support import uses_mlx_engine
from spkup.post_processing import apply_replacements, post_process
from spkup.post_processing import warm_up as warm_up_post_processing

_log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Module-level model cache
# ---------------------------------------------------------------------------
# Keyed by (model_path_str, device, compute_type).  Only one entry is
# expected at runtime (the active model), but the dict allows swapping
# models when settings change without an explicit invalidation step.
_model_cache: dict[tuple[str, str, str], object] = {}
_model_cache_lock = threading.Lock()
# Serializes model loads (and MLX inference) between the warm-up thread and workers.
_model_load_lock = threading.Lock()

# Whisper already punctuates short phrases well; the LLM round trip is not worth it there.
POST_PROCESSING_MIN_WORDS = 15


def _get_cached_model(key: tuple[str, str, str]) -> object | None:
    with _model_cache_lock:
        return _model_cache.get(key)


def _set_cached_model(key: tuple[str, str, str], model: object) -> None:
    with _model_cache_lock:
        _model_cache[key] = model


def unload_cached_model() -> None:
    """Remove all cached model instances so RAM can be reclaimed."""
    with _model_cache_lock:
        _model_cache.clear()
    # mlx-whisper keeps its own single-model holder; only touch it if it was loaded.
    mlx_transcribe = sys.modules.get("mlx_whisper.transcribe")
    if mlx_transcribe is not None:
        mlx_transcribe.ModelHolder.model = None
        mlx_transcribe.ModelHolder.model_path = None
        import mlx.core as mx

        mx.clear_cache()
    _log.info("Whisper model unloaded from cache")


def warm_up(config: AppConfig) -> None:
    """Load the Whisper model, the VAD and the local LLM while the user speaks.

    Blocking; call it from a plain background thread. Never touches Qt.
    """
    started = time.monotonic()
    try:
        if is_downloaded(config.model_size):
            if uses_mlx_engine():
                _load_mlx_model(str(model_path(config.model_size)))
                from faster_whisper.vad import get_vad_model

                get_vad_model()
            else:
                _load_faster_whisper(config)
    except Exception as exc:  # the real transcription reports errors
        _log.warning("Whisper warm-up failed: %s", exc)
    if config.post_processing_enabled:
        warm_up_post_processing(config)
    _log.info("Warm-up finished in %.2f s", time.monotonic() - started)


def _load_mlx_model(model_path_str: str) -> None:
    import mlx_whisper
    from mlx_whisper.transcribe import ModelHolder

    with _model_load_lock:
        if ModelHolder.model is not None and ModelHolder.model_path == model_path_str:
            return
        # A dummy pass, not just a load: MLX ties lazily built arrays to the stream of
        # the thread that made them while that thread lives, so the worker thread could
        # not use them. Running the model once materializes them.
        mlx_whisper.transcribe(
            np.zeros(16000, dtype=np.float32), path_or_hf_repo=model_path_str, language="en"
        )


def _load_faster_whisper(config: AppConfig) -> None:
    mp = str(model_path(config.model_size))
    key = (mp, config.device, config.compute_type)
    with _model_load_lock:
        # Any cached device counts: after a CUDA failure the worker caches the CPU fallback.
        if any(cached_key[0] == mp for cached_key in _model_cache):
            return
        from faster_whisper import WhisperModel

        _set_cached_model(
            key, WhisperModel(mp, device=config.device, compute_type=config.compute_type)
        )


def _should_fallback_to_cpu(device: str, exc: Exception) -> bool:
    if device == "cpu":
        return False

    message = str(exc).lower()
    if "out of memory" in message:
        return True

    runtime_markers = (
        "cublas",
        "cudnn",
        "cudart",
        "cuda driver",
        "cuda runtime",
        "cannot be loaded",
        "failed to load",
    )
    return any(marker in message for marker in runtime_markers)


# NOTE: faster-whisper sends the prompt twice (initial_prompt + hotwords) inside a 448-token
# window. Capping the characters keeps room for the decoded text.
VOCABULARY_PROMPT_MAX_CHARS = 300


def vocabulary_prompt(vocabulary: list[str]) -> str | None:
    terms: list[str] = []
    for term in (term.strip() for term in vocabulary):
        if not term:
            continue
        if len(", ".join([*terms, term])) > VOCABULARY_PROMPT_MAX_CHARS:
            # Settings warns the user once on save; logging here would repeat per dictation.
            _log.debug(
                "Vocabulary prompt capped at %d characters; extra terms ignored",
                VOCABULARY_PROMPT_MAX_CHARS,
            )
            break
        terms.append(term)
    return ", ".join(terms) or None


class _TranscriptionWorker(QThread):
    """Transcribes a float32 audio array in a background thread.

    Uses mlx-whisper on Apple Silicon and faster-whisper everywhere else.
    """

    finished = pyqtSignal(str)
    error = pyqtSignal(str)
    post_processing_started = pyqtSignal()
    post_processing_failed = pyqtSignal(str)

    def __init__(
        self,
        audio: np.ndarray,
        model_size: str,
        device: str,
        compute_type: str,
        config: AppConfig,
    ) -> None:
        super().__init__()
        self._audio = audio
        self._model_size = model_size
        self._device = device
        self._compute_type = compute_type
        self._config = config
        self._prompt = vocabulary_prompt(config.vocabulary)

    def run(self) -> None:
        try:
            text = self._run_transcription()
            # A cancelled job must not send the dictation to the LLM.
            if (
                text
                and self._config.post_processing_enabled
                and not self.isInterruptionRequested()
            ):
                words = len(text.split())
                if words < POST_PROCESSING_MIN_WORDS:
                    _log.info("Post-processing skipped: %d words", words)
                else:
                    self.post_processing_started.emit()
                    text = post_process(
                        text, self._config, self.post_processing_failed.emit
                    )
            self.finished.emit(apply_replacements(text, self._config.replacements))
        except Exception as exc:
            _log.error("Transcription error: %s", exc)
            self.error.emit(str(exc))

    def _run_transcription(self) -> str:
        if not is_downloaded(self._model_size):
            raise ModelNotFoundError(
                f"Model '{self._model_size}' is not downloaded. "
                "Open Settings to download it."
            )

        if uses_mlx_engine():
            return self._transcribe_mlx(str(model_path(self._model_size)))

        from faster_whisper import WhisperModel

        mp = str(model_path(self._model_size))
        cache_key = (mp, self._device, self._compute_type)

        cached = _get_cached_model(cache_key)
        if cached is not None:
            _log.debug("Reusing cached Whisper model")
            return self._transcribe_with(cached)

        try:
            return self._load_and_transcribe(
                WhisperModel,
                mp,
                cache_key=cache_key,
                device=self._device,
                compute_type=self._compute_type,
            )
        except Exception as exc:
            if _should_fallback_to_cpu(self._device, exc):
                _log.warning(
                    "CUDA transcription failed; falling back to CPU/int8: %s",
                    exc,
                )
                cpu_key = (mp, "cpu", "int8")
                return self._load_and_transcribe(
                    WhisperModel,
                    mp,
                    cache_key=cpu_key,
                    device="cpu",
                    compute_type="int8",
                )
            raise

    def _load_and_transcribe(
        self,
        model_cls,
        model_path_str: str,
        *,
        cache_key: tuple[str, str, str],
        device: str,
        compute_type: str,
    ) -> str:
        audio_duration_s = len(self._audio) / 16000.0
        _log.info(
            "Transcription starting: %.1f s audio, device=%s, model=%s",
            audio_duration_s,
            device,
            self._model_size,
        )

        _log.debug("Loading model...")
        model_load_started = time.monotonic()
        with _model_load_lock:
            model = _get_cached_model(cache_key)  # the warm-up may have loaded it
            if model is None:
                model = model_cls(model_path_str, device=device, compute_type=compute_type)
                _set_cached_model(cache_key, model)
        _log.info("Model loaded in %.1f s", time.monotonic() - model_load_started)
        return self._transcribe_with(model)

    def _transcribe_mlx(self, model_path_str: str) -> str:
        import mlx_whisper
        from faster_whisper.vad import collect_chunks, get_speech_timestamps

        _log.info(
            "Transcription starting: %.1f s audio, engine=mlx, model=%s",
            len(self._audio) / 16000.0,
            self._model_size,
        )
        started = time.monotonic()
        # mlx-whisper has no VAD. Reuse faster-whisper's Silero VAD, as vad_filter=True
        # does on the other path, so silence is dropped instead of hallucinated into text.
        chunks, _ = collect_chunks(self._audio, get_speech_timestamps(self._audio))
        speech = np.concatenate(chunks) if chunks else np.array([], dtype=np.float32)
        if speech.size == 0:
            _log.info("VAD found no speech")
            return ""
        with _model_load_lock:  # waits for a warm-up that is still loading the model
            result = mlx_whisper.transcribe(
                speech,
                path_or_hf_repo=model_path_str,
                language=None,
                initial_prompt=self._prompt,
            )
        text = str(result["text"]).strip()
        _log.info("Inference completed in %.2f s", time.monotonic() - started)
        return text

    def _transcribe_with(self, model) -> str:
        _log.debug("Inference starting...")
        inference_started = time.monotonic()
        segments, _ = model.transcribe(
            self._audio,
            language=None,
            vad_filter=True,
            beam_size=5,
            initial_prompt=self._prompt,
            hotwords=self._prompt,
        )
        text = " ".join(seg.text for seg in segments).strip()
        _log.info(
            "Inference completed in %.1f s",
            time.monotonic() - inference_started,
        )
        return text


class Transcriber(QObject):
    """Facade that accepts audio arrays and emits transcribed text.

    Busy-guards concurrent transcription requests — if a worker is already
    running, subsequent calls to ``transcribe()`` are silently discarded.
    """

    transcription_finished = pyqtSignal(str)
    transcription_error = pyqtSignal(str)
    post_processing_started = pyqtSignal()
    post_processing_failed = pyqtSignal(str)

    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self._config = config
        self._worker: _TranscriptionWorker | None = None
        self._active_job_id: int | None = None
        self._next_job_id = 0
        self._detached_workers: set[_TranscriptionWorker] = set()
        self._last_audio: np.ndarray | None = None
        self._last_params: dict[str, str] | None = None

        self._idle_unload_timer = QTimer(self)
        self._idle_unload_timer.setSingleShot(True)
        self._idle_unload_timer.timeout.connect(self._on_idle_unload_timeout)

    def update_config(self, config: AppConfig) -> None:
        """Apply updated settings without rebuilding the transcriber.

        Refreshes the idle-unload timer interval immediately. If the timer
        is currently running it is restarted with the new interval.
        """
        self._config = config
        running = self._idle_unload_timer.isActive()
        self._idle_unload_timer.stop()
        if running and config.model_idle_unload_minutes > 0:
            self._idle_unload_timer.start(config.model_idle_unload_minutes * 60_000)

    def _restart_idle_timer(self) -> None:
        self._idle_unload_timer.stop()
        minutes = self._config.model_idle_unload_minutes
        if minutes > 0:
            self._idle_unload_timer.start(minutes * 60_000)

    def _on_idle_unload_timeout(self) -> None:
        unload_cached_model()

    def warm_up(self) -> None:
        """Start loading the models in the background; call when recording starts."""
        self._restart_idle_timer()  # no idle unload while the user is speaking
        threading.Thread(target=warm_up, args=(self._config,), daemon=True).start()

    @property
    def has_pending_retry(self) -> bool:
        return self._last_audio is not None

    def transcribe(self, audio: np.ndarray) -> None:
        """Start transcription; no-op if a transcription is already running."""
        if self._worker is not None:
            if self._worker.isRunning():
                return
            self.cleanup_worker()

        model_size = self._config.model_size
        device = self._config.device
        compute_type = self._config.compute_type

        self._idle_unload_timer.stop()
        self._last_audio = audio
        self._last_params = {
            "model_size": model_size,
            "device": device,
            "compute_type": compute_type,
        }
        self._start_worker(audio, model_size, device, compute_type)

    def cancel_active(self) -> bool:
        """Discard the active job so any late result is ignored by the facade.

        This is a discard-only contract for the current worker. Callers own any
        user-facing cancel state transition and can start a replacement job
        later; late success or error signals from the discarded worker are
        ignored.
        """
        worker = self._worker
        if worker is None:
            return False

        if not worker.isRunning():
            self.cleanup_worker()
            return False

        job_id = self._active_job_id
        if job_id is None:
            return False

        _log.info("Discarding active transcription job %s", job_id)
        self._detach_worker(worker)
        self._worker = None
        self._active_job_id = None
        return True

    def retry_last(self, *, force_cpu: bool = False) -> bool:
        if self._last_audio is None or self._last_params is None:
            return False

        if self._worker is not None:
            if self._worker.isRunning():
                return False
            self.cleanup_worker()

        try:
            model_size = self._last_params["model_size"]
            device = self._last_params["device"]
            compute_type = self._last_params["compute_type"]
        except KeyError:
            _log.warning("Cannot retry transcription: retained params are incomplete")
            return False

        if force_cpu:
            device = "cpu"
            compute_type = "int8"

        self._start_worker(self._last_audio, model_size, device, compute_type)
        return True

    def clear_retry_state(self) -> None:
        """Forget the last audio/params so manual retry is no longer offered.

        Used after a user-initiated cancel so the retained buffer for the
        canceled job does not power a later "Retry last transcription" action.
        Does not touch the active worker — pair with ``cancel_active()`` when
        aborting an in-flight job.
        """
        self._last_audio = None
        self._last_params = None

    def cleanup_worker(self) -> None:
        worker = self._worker
        if worker is not None:
            self._disconnect_worker_signals(worker)
            self._stop_worker(worker)
            if self._worker is worker:
                self._worker = None
            if self._active_job_id == getattr(worker, "_job_id", None):
                self._active_job_id = None

        detached_workers = tuple(self._detached_workers)
        self._detached_workers.clear()
        for detached_worker in detached_workers:
            self._disconnect_worker_signals(detached_worker)
            self._disconnect_worker_cleanup(detached_worker)
            self._stop_worker(detached_worker)

    def _start_worker(
        self,
        audio: np.ndarray,
        model_size: str,
        device: str,
        compute_type: str,
    ) -> None:
        self._next_job_id += 1
        job_id = self._next_job_id
        worker = _TranscriptionWorker(
            audio, model_size, device, compute_type, self._config
        )
        worker._job_id = job_id
        worker._finished_slot = lambda text, job_id=job_id: self._on_worker_finished(
            job_id, text
        )
        worker._error_slot = lambda message, job_id=job_id: self._on_worker_error(
            job_id, message
        )
        worker._post_processing_started_slot = (
            lambda job_id=job_id: self._on_worker_post_processing_started(job_id)
        )
        worker._post_processing_failed_slot = (
            lambda reason, job_id=job_id: self._on_worker_post_processing_failed(
                job_id, reason
            )
        )
        self._worker = worker
        self._active_job_id = job_id
        worker.finished.connect(worker._finished_slot)
        worker.error.connect(worker._error_slot)
        worker.post_processing_started.connect(worker._post_processing_started_slot)
        worker.post_processing_failed.connect(worker._post_processing_failed_slot)
        worker.start()

    def _disconnect_worker_signals(self, worker: _TranscriptionWorker) -> None:
        for signal, slot in (
            (worker.finished, getattr(worker, "_finished_slot", None)),
            (worker.error, getattr(worker, "_error_slot", None)),
            (
                worker.post_processing_started,
                getattr(worker, "_post_processing_started_slot", None),
            ),
            (
                worker.post_processing_failed,
                getattr(worker, "_post_processing_failed_slot", None),
            ),
        ):
            if slot is None:
                continue
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass

    def _disconnect_worker_cleanup(self, worker: _TranscriptionWorker) -> None:
        cleanup_slot = getattr(worker, "_cleanup_slot", None)
        if cleanup_slot is None:
            return

        for signal in (worker.finished, worker.error):
            try:
                signal.disconnect(cleanup_slot)
            except (TypeError, RuntimeError):
                pass

    def _detach_worker(self, worker: _TranscriptionWorker) -> None:
        worker.requestInterruption()
        self._disconnect_worker_signals(worker)

        cleanup_slot = getattr(worker, "_cleanup_slot", None)
        if cleanup_slot is None:
            cleanup_slot = (
                lambda *_args, worker=worker: self._cleanup_detached_worker(worker)
            )
            worker._cleanup_slot = cleanup_slot
            worker.finished.connect(cleanup_slot)
            worker.error.connect(cleanup_slot)

        self._detached_workers.add(worker)

    def _cleanup_detached_worker(self, worker: _TranscriptionWorker) -> None:
        if worker not in self._detached_workers:
            return

        self._detached_workers.discard(worker)
        self._disconnect_worker_cleanup(worker)
        worker.wait(2000)
        worker.deleteLater()

    def _stop_worker(self, worker: _TranscriptionWorker) -> None:
        if worker.isRunning():
            _log.warning("Terminating transcription worker thread")
            worker.terminate()
            if not worker.wait(2000):
                _log.warning("Timed out waiting for transcription worker shutdown")
        else:
            worker.wait(2000)

        worker.deleteLater()

    def _on_worker_finished(self, job_id: int, text: str) -> None:
        if job_id != self._active_job_id:
            _log.info("Ignoring completed transcription from inactive job %s", job_id)
            return

        self._active_job_id = None
        self._last_audio = None
        self._last_params = None
        self.cleanup_worker()
        self._restart_idle_timer()
        self.transcription_finished.emit(text)

    def _on_worker_post_processing_started(self, job_id: int) -> None:
        if job_id == self._active_job_id:
            self.post_processing_started.emit()

    def _on_worker_post_processing_failed(self, job_id: int, reason: str) -> None:
        if job_id == self._active_job_id:
            self.post_processing_failed.emit(reason)

    def _on_worker_error(self, job_id: int, message: str) -> None:
        if job_id != self._active_job_id:
            _log.info("Ignoring transcription error from inactive job %s", job_id)
            return

        self._active_job_id = None
        self.cleanup_worker()
        self._restart_idle_timer()
        self.transcription_error.emit(message)
