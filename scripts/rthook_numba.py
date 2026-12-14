"""PyInstaller runtime hook: a stand-in for numba, which spkup.app does not carry.

mlx_whisper.timing imports numba to compile two word-timestamp functions, which spkup never
calls. The real one tries out generated machine code on import, and the hardened runtime kills
the app for that. Without the stand-in the app would need the
com.apple.security.cs.allow-unsigned-executable-memory exception.
"""

import sys
from types import ModuleType

numba = ModuleType("numba")
numba.jit = lambda **_options: lambda function: function  # plain Python: slower, same result
sys.modules["numba"] = numba
