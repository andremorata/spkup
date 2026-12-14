"""Frozen dictation accepts 16 kHz arrays only.

faster_whisper.audio imports av even for array transcription and Silero VAD.
Satisfy that import without a decoder. Tests exercise the real package imports.
"""
import os
import sys
from types import ModuleType

sys.modules["av"] = ModuleType("av", "File decoding is unavailable in spkup")
# The Windows bundle carries the default PortAudio build only.
os.environ.pop("SD_ENABLE_ASIO", None)
