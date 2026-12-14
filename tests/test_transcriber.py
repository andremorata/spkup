from __future__ import annotations

import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

from spkup.config import AppConfig
from spkup.transcriber import (
    VOCABULARY_PROMPT_MAX_CHARS,
    Transcriber,
    _TranscriptionWorker,
    _should_fallback_to_cpu,
    vocabulary_prompt,
)

# A single QApplication is required for QObject/QThread instantiation.
_qapp: QApplication = QApplication.instance() or QApplication(sys.argv[:1])  # type: ignore[assignment]


def test_mlx_engine_transcribes_only_the_speech_chunks(monkeypatch) -> None:
    monkeypatch.setattr("spkup.transcriber.uses_mlx_engine", lambda: True)
    audio = np.arange(32000, dtype=np.float32)
    worker = _TranscriptionWorker(audio, "large-v3-turbo", "cpu", "int8", AppConfig())
    calls: list[tuple[np.ndarray, str]] = []

    def fake_transcribe(a, *, path_or_hf_repo, language, initial_prompt):
        calls.append((a, path_or_hf_repo))
        return {"text": "  olá world  "}

    fake_vad = SimpleNamespace(
        get_speech_timestamps=lambda a: [{"start": 100, "end": 200}],
        collect_chunks=lambda a, ts: ([a[100:200]], None),
    )
    with patch("spkup.transcriber.is_downloaded", return_value=True), patch(
        "spkup.transcriber.model_path", return_value=Path("/models/mlx-large-v3-turbo")
    ), patch.dict("sys.modules", {
        "mlx_whisper": SimpleNamespace(transcribe=fake_transcribe),
        "faster_whisper.vad": fake_vad,
    }):
        assert worker._run_transcription() == "olá world"

    assert len(calls) == 1
    assert calls[0][1] == str(Path("/models/mlx-large-v3-turbo"))
    assert np.array_equal(calls[0][0], audio[100:200])


def test_mlx_engine_skips_inference_when_vad_finds_no_speech(monkeypatch) -> None:
    monkeypatch.setattr("spkup.transcriber.uses_mlx_engine", lambda: True)
    worker = _TranscriptionWorker(
        np.zeros(32000, dtype=np.float32), "tiny", "cpu", "int8", AppConfig()
    )
    mlx = MagicMock()
    with patch("spkup.transcriber.is_downloaded", return_value=True), patch.dict(
        "sys.modules", {"mlx_whisper": mlx}
    ):
        assert worker._run_transcription() == ""  # real Silero VAD on silence
    mlx.transcribe.assert_not_called()


def test_should_fallback_to_cpu_for_missing_cuda_library() -> None:
    exc = RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")

    assert _should_fallback_to_cpu("cuda", exc) is True


def test_should_not_fallback_to_cpu_when_already_on_cpu() -> None:
    exc = RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")

    assert _should_fallback_to_cpu("cpu", exc) is False


def test_transcription_falls_back_to_cpu_when_cuda_runtime_missing() -> None:
    audio = np.zeros(1600, dtype=np.float32)
    worker = _TranscriptionWorker(audio, "large-v3", "cuda", "float16", AppConfig())
    model_dir = Path("C:/models/large-v3")
    created_models: list[tuple[str, str, str]] = []

    class FakeModel:
        def __init__(self, model_path: str, device: str, compute_type: str) -> None:
            created_models.append((model_path, device, compute_type))
            if device == "cuda":
                raise RuntimeError(
                    "Library cublas64_12.dll is not found or cannot be loaded"
                )

        def transcribe(self, _audio, **_kwargs):
            return [SimpleNamespace(text="fallback works")], None

    fake_module = SimpleNamespace(WhisperModel=FakeModel)

    with patch("spkup.transcriber.is_downloaded", return_value=True), patch(
        "spkup.transcriber.model_path", return_value=model_dir
    ), patch.dict("sys.modules", {"faster_whisper": fake_module}):
        assert worker._run_transcription() == "fallback works"

    assert created_models == [
        (str(model_dir), "cuda", "float16"),
        (str(model_dir), "cpu", "int8"),
    ]


def test_transcription_raises_for_non_fallback_errors() -> None:
    audio = np.zeros(1600, dtype=np.float32)
    worker = _TranscriptionWorker(audio, "large-v3", "cuda", "float16", AppConfig())

    class FakeModel:
        def __init__(self, model_path: str, device: str, compute_type: str) -> None:
            raise RuntimeError("model weights are corrupted")

    fake_module = SimpleNamespace(WhisperModel=FakeModel)

    with patch("spkup.transcriber.is_downloaded", return_value=True), patch(
        "spkup.transcriber.model_path", return_value=Path("C:/models/large-v3")
    ), patch.dict("sys.modules", {"faster_whisper": fake_module}):
        try:
            worker._run_transcription()
        except RuntimeError as exc:
            assert str(exc) == "model weights are corrupted"
        else:
            raise AssertionError("expected RuntimeError")


# ---------------------------------------------------------------------------
# Transcriber facade — retry infrastructure
# ---------------------------------------------------------------------------


def test_has_pending_retry_false_initially() -> None:
    """A fresh Transcriber has no retained audio."""
    t = Transcriber(AppConfig())
    assert t.has_pending_retry is False


def test_retry_last_returns_false_when_no_audio() -> None:
    """retry_last() returns False when no audio has been retained."""
    t = Transcriber(AppConfig())
    assert t.retry_last() is False


def test_audio_retained_after_transcribe_start() -> None:
    """Calling transcribe() stores the audio so has_pending_retry becomes True."""
    audio = np.zeros(1600, dtype=np.float32)
    t = Transcriber(AppConfig())

    with patch("spkup.transcriber._TranscriptionWorker") as MockWorker:
        mock_instance = MockWorker.return_value
        mock_instance.isRunning.return_value = False
        t.transcribe(audio)

    assert t.has_pending_retry is True
    assert t._last_audio is audio


def test_audio_cleared_on_success() -> None:
    """_on_worker_finished clears the retained audio; has_pending_retry becomes False."""
    t = Transcriber(AppConfig())
    emitted: list[str] = []
    t.transcription_finished.connect(emitted.append)
    t._last_audio = np.zeros(100, dtype=np.float32)
    t._last_params = {"model_size": "large-v3", "device": "cuda", "compute_type": "int8"}
    t._active_job_id = 1
    t._worker = None

    t._on_worker_finished(1, "hello")

    assert t.has_pending_retry is False
    assert t._last_audio is None
    assert emitted == ["hello"]


def test_audio_retained_on_error() -> None:
    """_on_worker_error does NOT clear retained audio so a retry is still possible."""
    t = Transcriber(AppConfig())
    emitted: list[str] = []
    t.transcription_error.connect(emitted.append)
    audio = np.zeros(100, dtype=np.float32)
    t._last_audio = audio
    t._last_params = {"model_size": "large-v3", "device": "cuda", "compute_type": "int8"}
    t._active_job_id = 1
    t._worker = None

    t._on_worker_error(1, "cuda timeout")

    assert t.has_pending_retry is True
    assert emitted == ["cuda timeout"]


def test_cancel_active_returns_false_without_running_worker() -> None:
    t = Transcriber(AppConfig())

    assert t.cancel_active() is False


@pytest.mark.filterwarnings("error::RuntimeWarning")
def test_replacement_finishes_before_cancelled_worker_cleanup(monkeypatch) -> None:
    started = threading.Event()
    release = threading.Event()
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda _type, exc, _tb: errors.append(exc))

    def fake_transcription(worker):
        if not started.is_set():
            started.set()
            release.wait(5)
            return "discarded"
        return "replacement"

    monkeypatch.setattr(_TranscriptionWorker, "_run_transcription", fake_transcription)
    t = Transcriber(AppConfig())
    emitted = []
    t.transcription_finished.connect(emitted.append)
    audio = np.zeros(100, dtype=np.float32)
    t.transcribe(audio)
    first = t._worker
    try:
        assert started.wait(5)
        assert t.cancel_active()
        t.transcribe(audio)
        assert t._worker.wait(5000)
    finally:
        release.set()
        assert first.wait(5000)

    # Deliver the replacement result before the queued cleanup for the old job.
    _qapp.processEvents()
    assert not errors
    assert emitted == ["replacement"]
    assert not t._detached_workers


def test_cancel_active_discards_late_success() -> None:
    t = Transcriber(AppConfig())
    emitted: list[str] = []
    t.transcription_finished.connect(emitted.append)
    t._last_audio = np.zeros(100, dtype=np.float32)
    t._last_params = {"model_size": "large-v3", "device": "cuda", "compute_type": "int8"}
    worker = MagicMock()
    worker.isRunning.return_value = True
    t._worker = worker
    t._active_job_id = 7

    assert t.cancel_active() is True
    worker.requestInterruption.assert_called_once()

    t._on_worker_finished(7, "late result")

    assert emitted == []
    assert t.has_pending_retry is True
    assert t._worker is None


def test_cancel_active_discards_late_error() -> None:
    t = Transcriber(AppConfig())
    emitted: list[str] = []
    t.transcription_error.connect(emitted.append)
    t._last_audio = np.zeros(100, dtype=np.float32)
    t._last_params = {"model_size": "large-v3", "device": "cuda", "compute_type": "int8"}
    worker = MagicMock()
    worker.isRunning.return_value = True
    t._worker = worker
    t._active_job_id = 7

    assert t.cancel_active() is True

    t._on_worker_error(7, "late error")

    assert emitted == []
    assert t.has_pending_retry is True
    assert t._worker is None


def test_retry_last_basic() -> None:
    """retry_last() returns True when audio is retained and starts a new worker."""
    audio = np.zeros(1600, dtype=np.float32)
    t = Transcriber(AppConfig())
    t._last_audio = audio
    t._last_params = {"model_size": "large-v3", "device": "cuda", "compute_type": "int8"}

    with patch.object(t, "_start_worker") as mock_start:
        result = t.retry_last()

    assert result is True
    mock_start.assert_called_once_with(audio, "large-v3", "cuda", "int8")


def test_retry_last_force_cpu() -> None:
    """retry_last(force_cpu=True) overrides device/compute_type to cpu/int8."""
    audio = np.zeros(1600, dtype=np.float32)
    t = Transcriber(AppConfig())
    t._last_audio = audio
    t._last_params = {"model_size": "large-v3", "device": "cuda", "compute_type": "float16"}

    with patch.object(t, "_start_worker") as mock_start:
        result = t.retry_last(force_cpu=True)

    assert result is True
    mock_start.assert_called_once_with(audio, "large-v3", "cpu", "int8")


def test_cleanup_worker() -> None:
    """cleanup_worker() terminates a running worker and sets _worker to None."""
    t = Transcriber(AppConfig())
    mock_worker = MagicMock()
    mock_worker.isRunning.return_value = True
    mock_worker.wait.return_value = True
    t._worker = mock_worker

    t.cleanup_worker()

    mock_worker.terminate.assert_called_once()
    assert t._worker is None


# ---------------------------------------------------------------------------
# Vocabulary, post-processing, replacements
# ---------------------------------------------------------------------------


class _RecordingModel:
    def __init__(self, text: str = "temple base") -> None:
        self.text = text
        self.kwargs: dict = {}

    def transcribe(self, _audio, **kwargs):
        self.kwargs = kwargs
        return [SimpleNamespace(text=self.text)], None


def test_vocabulary_goes_to_initial_prompt_and_hotwords() -> None:
    worker = _TranscriptionWorker(
        np.zeros(1600, dtype=np.float32),
        "tiny",
        "cpu",
        "int8",
        AppConfig(vocabulary=["Tempobase", " ", "spkup"]),
    )
    model = _RecordingModel()

    worker._transcribe_with(model)

    assert model.kwargs["initial_prompt"] == "Tempobase, spkup"
    assert model.kwargs["hotwords"] == "Tempobase, spkup"


def test_empty_vocabulary_passes_no_prompt() -> None:
    worker = _TranscriptionWorker(np.zeros(1600, dtype=np.float32), "tiny", "cpu", "int8", AppConfig())
    model = _RecordingModel()

    worker._transcribe_with(model)

    assert model.kwargs["initial_prompt"] is None
    assert model.kwargs["hotwords"] is None


def test_mlx_engine_receives_vocabulary_prompt(monkeypatch) -> None:
    monkeypatch.setattr("spkup.transcriber.uses_mlx_engine", lambda: True)
    audio = np.ones(32000, dtype=np.float32)
    worker = _TranscriptionWorker(audio, "tiny", "cpu", "int8", AppConfig(vocabulary=["Diagnet"]))
    mlx = MagicMock()
    mlx.transcribe.return_value = {"text": "x"}
    fake_vad = SimpleNamespace(
        get_speech_timestamps=lambda a: [{"start": 0, "end": 10}],
        collect_chunks=lambda a, ts: ([a[:10]], None),
    )
    with patch("spkup.transcriber.is_downloaded", return_value=True), patch.dict(
        "sys.modules", {"mlx_whisper": mlx, "faster_whisper.vad": fake_vad}
    ):
        worker._run_transcription()

    assert mlx.transcribe.call_args.kwargs["initial_prompt"] == "Diagnet"


def _run_worker_with(config: AppConfig, raw: str) -> list[str]:
    worker = _TranscriptionWorker(np.zeros(1600, dtype=np.float32), "tiny", "cpu", "int8", config)
    emitted: list[str] = []
    worker.result_ready.connect(emitted.append)
    with patch.object(worker, "_run_transcription", return_value=raw):
        worker.run()
    return emitted


def test_worker_applies_llm_then_replacements(monkeypatch) -> None:
    monkeypatch.setattr("spkup.transcriber.POST_PROCESSING_MIN_WORDS", 0)
    config = AppConfig(
        post_processing_enabled=True,
        replacements={"tempo base": "Tempobase"},
    )
    with patch("spkup.transcriber.post_process", return_value="Tempo base, ok.") as pp:
        emitted = _run_worker_with(config, "tempo bass ok")

    assert pp.call_args.args[:2] == ("tempo bass ok", config)
    assert emitted == ["Tempobase, ok."]


def test_worker_skips_llm_when_disabled_but_still_replaces() -> None:
    config = AppConfig(replacements={"speak up": "spkup"})
    with patch("spkup.transcriber.post_process") as pp:
        emitted = _run_worker_with(config, "open speak up")

    pp.assert_not_called()
    assert emitted == ["open spkup"]


def test_worker_skips_llm_for_empty_transcription() -> None:
    with patch("spkup.transcriber.post_process") as pp:
        emitted = _run_worker_with(AppConfig(post_processing_enabled=True), "")

    pp.assert_not_called()
    assert emitted == [""]


def test_start_worker_passes_current_config() -> None:
    config = AppConfig(vocabulary=["spkup"])
    t = Transcriber(AppConfig())
    t.update_config(config)

    with patch("spkup.transcriber._TranscriptionWorker") as MockWorker:
        t.transcribe(np.zeros(1600, dtype=np.float32))

    assert MockWorker.call_args.args[4] is config


def test_vocabulary_prompt_caps_length_on_whole_terms() -> None:
    terms = [f"Term{i:03d}" for i in range(200)]

    prompt = vocabulary_prompt(terms)

    assert prompt is not None
    assert len(prompt) <= VOCABULARY_PROMPT_MAX_CHARS
    assert prompt.split(", ") == terms[: len(prompt.split(", "))]


def test_cancelled_worker_does_not_call_llm() -> None:
    config = AppConfig(post_processing_enabled=True)
    with (
        patch("spkup.transcriber.post_process") as pp,
        patch.object(_TranscriptionWorker, "isInterruptionRequested", return_value=True),
    ):
        emitted = _run_worker_with(config, "secret dictation")

    pp.assert_not_called()
    assert emitted == ["secret dictation"]


def test_worker_reports_post_processing_failure(monkeypatch) -> None:
    monkeypatch.setattr("spkup.transcriber.POST_PROCESSING_MIN_WORDS", 0)
    config = AppConfig(post_processing_enabled=True)
    worker = _TranscriptionWorker(np.zeros(1600, dtype=np.float32), "tiny", "cpu", "int8", config)
    failures: list[str] = []
    emitted: list[str] = []
    worker.post_processing_failed.connect(failures.append)
    worker.result_ready.connect(emitted.append)

    def fail(text, _config, on_error):
        on_error("HTTP 400: Unsupported parameter: 'reasoning_effort'")
        return text

    with (
        patch.object(worker, "_run_transcription", return_value="raw"),
        patch("spkup.transcriber.post_process", side_effect=fail),
    ):
        worker.run()

    assert failures == ["HTTP 400: Unsupported parameter: 'reasoning_effort'"]
    assert emitted == ["raw"]


def test_facade_relays_post_processing_failure_only_for_active_job() -> None:
    t = Transcriber(AppConfig())
    relayed: list[str] = []
    t.post_processing_failed.connect(relayed.append)
    t._active_job_id = 3

    t._on_worker_post_processing_failed(2, "stale")
    t._on_worker_post_processing_failed(3, "model not found")

    assert relayed == ["model not found"]


def test_worker_skips_llm_for_short_dictation_but_still_replaces() -> None:
    config = AppConfig(post_processing_enabled=True, replacements={"speak up": "spkup"})
    with patch("spkup.transcriber.post_process") as pp:
        emitted = _run_worker_with(config, "open speak up now")

    pp.assert_not_called()
    assert emitted == ["open spkup now"]


def test_worker_announces_llm_stage_only_when_it_runs() -> None:
    long_text = " ".join(["word"] * 15)
    config = AppConfig(post_processing_enabled=True)
    worker = _TranscriptionWorker(np.zeros(1600, dtype=np.float32), "tiny", "cpu", "int8", config)
    stages: list[bool] = []
    worker.post_processing_started.connect(lambda: stages.append(True))
    with patch.object(worker, "_run_transcription", return_value=long_text), patch(
        "spkup.transcriber.post_process", return_value=long_text
    ) as pp:
        worker.run()

    pp.assert_called_once()
    assert stages == [True]


def test_warm_up_loads_whisper_vad_and_llm(monkeypatch) -> None:
    from spkup import transcriber

    monkeypatch.setattr("spkup.transcriber.uses_mlx_engine", lambda: True)
    loaded: list[str] = []
    monkeypatch.setattr(transcriber, "_load_mlx_model", loaded.append)
    llm = MagicMock()
    monkeypatch.setattr(transcriber, "warm_up_post_processing", llm)
    vad = SimpleNamespace(get_vad_model=MagicMock())
    config = AppConfig(model_size="medium", post_processing_enabled=True)
    with patch("spkup.transcriber.is_downloaded", return_value=True), patch(
        "spkup.transcriber.model_path", return_value=Path("/models/medium")
    ), patch.dict("sys.modules", {"faster_whisper.vad": vad}):
        transcriber.warm_up(config)

    assert loaded == [str(Path("/models/medium"))]
    vad.get_vad_model.assert_called_once()
    llm.assert_called_once_with(config)


def test_warm_up_never_raises_when_loading_fails(monkeypatch) -> None:
    from spkup import transcriber

    monkeypatch.setattr(
        transcriber, "_load_faster_whisper", MagicMock(side_effect=RuntimeError("boom"))
    )
    with patch("spkup.transcriber.is_downloaded", return_value=True):
        transcriber.warm_up(AppConfig(post_processing_enabled=False))


def test_faster_whisper_warm_up_fills_the_cache_the_worker_reads() -> None:
    from spkup import transcriber

    transcriber.unload_cached_model()
    created: list[str] = []

    class FakeModel:
        def __init__(self, path, device, compute_type) -> None:
            created.append(device)

        def transcribe(self, _audio, **_kwargs):
            return [SimpleNamespace(text="warm")], None

    config = AppConfig(model_size="large-v3", device="cpu", compute_type="int8")
    with patch("spkup.transcriber.is_downloaded", return_value=True), patch(
        "spkup.transcriber.model_path", return_value=Path("/models/large-v3")
    ), patch.dict("sys.modules", {"faster_whisper": SimpleNamespace(WhisperModel=FakeModel)}):
        transcriber.warm_up(config)
        worker = _TranscriptionWorker(
            np.zeros(1600, dtype=np.float32), "large-v3", "cpu", "int8", config
        )
        assert worker._run_transcription() == "warm"

    assert created == ["cpu"]  # loaded once, by the warm-up
    transcriber.unload_cached_model()
