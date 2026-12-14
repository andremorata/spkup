# spkup — Contributor & Agent Guide

> This file is the source of truth for humans and AI agents working in this repo.
> `CLAUDE.md` imports it via `@AGENTS.md`; `.github/copilot-instructions.md` is a symlink
> to it. Edit this file only.

## What spkup is

Push-to-talk speech-to-text desktop app. Hold a global hotkey (or use the Windows
tray icon or macOS dictation menu), speak, release — the transcription lands in the clipboard.
Inference runs locally with [faster-whisper](https://github.com/SYSTRAN/faster-whisper);
no cloud, no API key.

- Single-process Python 3.12 app built on PySide6 (tray, overlay, settings, clipboard).
- Audio via `sounddevice` (PortAudio); hotkey via `pynput`; audio stays in memory as numpy arrays.
- **Windows 11 x64** is the GPU-accelerated production baseline (NVIDIA CUDA/cuDNN bundled).
- **macOS ARM64 / Apple Silicon** is CPU-oriented and additive — it must never regress the Windows baseline.

Architecture, threading model, and module responsibilities live in `docs/architecture.md`.
Read it before any structural change.

## Layout

```
src/spkup/        # application code (see docs/architecture.md for the module map)
spkup/            # repo-root import shim so `python -m spkup` resolves the local checkout
tests/            # pytest suite (mirrors src module names)
scripts/          # dev tools that regenerate bundled assets (make_icons.py, make_sounds.py)
docs/             # architecture, testing, observability, packaging-release
spkup.spec        # PyInstaller spec — Windows
spkup-macos.spec  # PyInstaller spec — macOS ARM64
run.bat           # Windows launch helper
```

## Build / run / test

```bash
# dev install
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev,build]"                  # Windows: pip install -r requirements.txt

# run
python -m spkup

# test (Qt code needs the offscreen platform)
QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m pytest tests/ -q
```

Build and install the packaged app locally: `scripts/build-macos.sh` or
`scripts/build-windows.ps1`. Package and release: see `docs/packaging-release.md`. The version contract is single-source:
`__version__` in `src/spkup/__init__.py` drives the `vX.Y.Z` git tag and the
`spkup-X.Y.Z-{windows-x64,macos-arm64}.zip` artifact names. A notarized macOS ZIP is
`spkup-X.Y.Z-macos-arm64-notarized.zip`, a name that 0.7.1 and earlier skip on purpose. Don't introduce a second version source.

## Threading rules (critical — get this wrong and the app crashes)

- **Never** call a `QWidget` / `QApplication` method from a non-Qt thread.
- `pynput` callbacks run on a background thread → cross to the main thread with
  `QMetaObject.invokeMethod(..., Qt.ConnectionType.QueuedConnection)`.
- `QThread` workers (transcription, model download, update check/download) return results
  **only** via `Signal`.

## Testing rules

- Write tests alongside the change, not after. A change isn't done until its tests pass.
- Pure logic (`config`, `hotkey` parsing, `recorder` lifecycle, `platform_support`,
  history, update selection, packaging validation) → unit tests.
- Qt painting, real audio I/O, and CUDA inference are verified manually — see
  `docs/testing.md` for the unit-vs-manual split and the per-module manual checklist.
- Exempt from new tests: docs, comments, renames, formatting, config-only tweaks.

### Running a frozen app (read before you run one)

A frozen test app froze the maintainer's 128 GB Mac twice on 2026-12-14. These rules are mandatory:

- Never swap the entry point of a frozen app for a script that does not call
  `multiprocessing.freeze_support()` first. Without it the app starts itself over and over.
  `tests/test_frozen_entrypoints.py` checks the two allowed entry points.
- Run a frozen app only through `scripts/run_limited.py`, which caps time, processes and memory
  and kills the whole process tree.
- The timeout of your tool does not end the process. It may keep running in the background.
- If the machine freezes or restarts during a test, that test is the suspect until proven
  otherwise. Do not repeat it without the maintainer's approval. Running out of memory leaves no
  `.panic` file, so finding none proves nothing.

Details and commands: `docs/testing.md`, "Frozen app smoke test".

## Keep docs in sync

When you change code, update the doc that owns that concern in the same session:

| Changed | Update |
| --- | --- |
| Config schema (`AppConfig`) | `docs/architecture.md` §Configuration |
| New module / threading boundary | `docs/architecture.md` (module map, threading model) |
| New architectural decision | `docs/architecture.md` §Architectural Decisions (or `docs/adr/` if substantial) |
| Platform path / artifact / capability | `docs/architecture.md`, `docs/testing.md`, `docs/packaging-release.md` |
| Logging behavior | `docs/observability.md` |
| User-facing behavior or setup | `README.md` and `CHANGELOG.md` |

## Confirm before

- Adding a dependency (`pyproject.toml` / `requirements.txt`).
- Changing the `AppConfig` schema or defaults.
- Touching threading boundaries or signal wiring in `app.py`.
- Changing the release version contract or platform support matrix.
- Deleting or rewriting a file with existing content.

## How work is tracked

GitHub Issues for tasks and bugs; a one-line entry in `CHANGELOG.md` per user-visible
change; `docs/adr/` for durable design decisions worth explaining later. Git history is
the record of how things were built — don't reconstruct it in tracking files.
