#!/usr/bin/env bash
# Build and check dist/spkup.app. CI, nightly, release and build-macos.sh all use this.
#
# Usage:  scripts/freeze-macos.sh
# Env:    PYTHON  interpreter with ".[build]" installed (default: python)
set -euo pipefail
cd "$(dirname "$0")/.."
py="${PYTHON:-python}"

rm -rf build dist

# pip picks the MLX wheel for the macOS of the build machine. The app needs two fixed
# builds of that same version: the macOS 14 one, and the macOS 26 one that rthook_mlx.py
# loads where it can.
mlx="$("$py" -c 'from importlib.metadata import version; print(version("mlx"))')"
"$py" -m pip download --quiet --no-deps --only-binary=:all: --platform macosx_14_0_arm64 \
  --dest build/mlx-macos14 "mlx==$mlx" "mlx-metal==$mlx"
"$py" -m pip install --quiet --force-reinstall --no-deps build/mlx-macos14/*.whl
"$py" -m pip install --quiet --no-deps --only-binary=:all: --platform macosx_26_0_arm64 \
  --target build/mlx-macos26 "mlx==$mlx" "mlx-metal==$mlx"

"$py" -m PyInstaller --clean --noconfirm --log-level WARN spkup-macos.spec

grep -q arm64 <<< "$(file dist/spkup.app/Contents/MacOS/spkup)" || {
  echo "error: dist/spkup.app is not an arm64 build" >&2
  exit 1
}
if ! "$py" scripts/check_macos_minos.py dist/spkup.app; then
  if [ "${CI:-}" = true ]; then exit 1; fi
  echo "warning: this build may only run on this Mac. Homebrew's Python is built for the" >&2
  echo "warning: current macOS; use the python.org one to build for older versions." >&2
fi
