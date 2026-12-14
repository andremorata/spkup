"""Entry point of spkup-smoke.app: checks the frozen libraries without a window or a prompt.

SPKUP_SMOKE_BUILD=1 makes spkup-macos.spec build it in place of spkup.app. Run it only through
scripts/run_limited.py; docs/testing.md has the commands.

multiprocessing reopens the app's own executable for its helpers, so this file keeps two rules,
and tests/test_frozen_entrypoints.py enforces them: freeze_support() runs before anything else,
and nothing but definitions sits at module level.
"""

import os
import sys

LIMITED_RUN = "SPKUP_LIMITED_RUN"  # set by run_limited.py
ALREADY_RUNNING = "SPKUP_SMOKE_RUNNING"


def check_imports() -> object:
    import spkup.app  # noqa: F401
    import spkup.read_aloud  # noqa: F401
    from PyQt6.QtCore import QT_VERSION_STR

    return QT_VERSION_STR


def check_ctypes_callback() -> object:
    import ctypes

    compare = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(lambda a, b: 0)
    ctypes.CDLL(None).qsort((ctypes.c_int * 2)(2, 1), 2, 4, compare)
    return "called"


def check_objc_block() -> object:
    from Foundation import NSArray

    numbers = NSArray.arrayWithArray_([3, 1, 2])
    result = list(numbers.sortedArrayUsingComparator_(lambda a, b: (a > b) - (a < b)))
    assert result == [1, 2, 3], result
    return result


def check_audio_output_callback() -> object:
    import time

    import sounddevice

    calls = []

    def silence(out, frames, _time, _status) -> None:
        out[:] = 0
        calls.append(frames)

    with sounddevice.OutputStream(samplerate=48000, channels=1, callback=silence):
        time.sleep(0.4)
    assert calls
    return f"{len(calls)} callbacks"


def check_applescript() -> object:
    from Foundation import NSAppleScript

    result, error = NSAppleScript.alloc().initWithSource_("return 1 + 1").executeAndReturnError_(None)
    assert error is None and result.int32Value() == 2, error
    return 2


def check_https() -> object:
    from spkup.update_checker import fetch_available_update

    return fetch_available_update(current_version="0.0.1").version


def check_transcription() -> object:
    import wave

    import mlx.core
    import mlx_whisper
    import numpy as np
    from faster_whisper.vad import collect_chunks, get_speech_timestamps

    audio_path, model_path = sys.argv[1:3]
    with wave.open(audio_path) as file:  # 16 kHz mono, 16 bits
        samples = np.frombuffer(file.readframes(file.getnframes()), np.int16)
    audio = samples.astype(np.float32) / 32768
    speech = np.concatenate(collect_chunks(audio, get_speech_timestamps(audio))[0])
    text = mlx_whisper.transcribe(speech, path_or_hf_repo=model_path)["text"].strip()
    assert text
    return f"{text!r} with {mlx.core.__file__.split('Contents/')[-1]}"


def main() -> int:
    if LIMITED_RUN not in os.environ:
        print("error: run this through scripts/run_limited.py", file=sys.stderr)
        return 2
    if ALREADY_RUNNING in os.environ:
        print(f"error: started from inside itself with {sys.argv[1:]}", file=sys.stderr)
        return 3
    os.environ[ALREADY_RUNNING] = "1"

    from spkup.__main__ import _use_bundled_ca_certificates

    _use_bundled_ca_certificates()
    failed = 0
    for check in (
        check_imports, check_ctypes_callback, check_objc_block, check_audio_output_callback,
        check_applescript, check_https, check_transcription,
    ):
        try:
            print("PASS", check.__name__, check(), flush=True)
        except Exception as exc:
            failed += 1
            print("FAIL", check.__name__, repr(exc), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    sys.exit(main())
