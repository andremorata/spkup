"""spkup package metadata."""

import os

__version__ = "0.10.0"

# The Hub reads these flags at import, including when loaded by an inference engine.
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
