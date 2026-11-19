#!/usr/bin/env bash
# One-off setup on Linux (Bazzite, Fedora, SteamOS...): makes a private Python
# environment in .venv, installs the Piper voice and downloads a voice model.
# Nothing is installed system-wide, so it's safe on immutable systems.
#
# Piper needs onnxruntime, which only ships for Python 3.10-3.13. If the system
# Python is newer (Fedora 45 / Bazzite has 3.15), uv is used to fetch 3.12.
set -euo pipefail
cd "$(dirname "$0")/.."

supported() { "$1" -c 'import sys; sys.exit(not ((3, 10) <= sys.version_info[:2] <= (3, 13)))' 2>/dev/null; }

PY=""
for cand in python3 python3.13 python3.12 python3.11 python3.10; do
    if command -v "$cand" >/dev/null && supported "$cand"; then PY="$cand"; break; fi
done

rm -rf .venv
if [ -n "$PY" ]; then
    echo "Using $PY ($("$PY" --version))"
    "$PY" -m venv .venv
    .venv/bin/python -m pip install --upgrade pip
    .venv/bin/python -m pip install -r requirements.txt
else
    if ! command -v uv >/dev/null; then
        echo "System Python is $(python3 --version 2>&1 | cut -d' ' -f2), but Piper needs 3.10-3.13."
        echo "Installing uv (a Python manager, into ~/.local/bin) to fetch Python 3.12..."
        curl -LsSf https://astral.sh/uv/install.sh | sh
        export PATH="$HOME/.local/bin:$PATH"
    fi
    echo "System Python is too new for Piper; using Python 3.12 via uv"
    uv venv -p 3.12 .venv
    uv pip install -p .venv/bin/python -r requirements.txt
fi

.venv/bin/python -m f1engineer download-voice
.venv/bin/python -m f1engineer say "Radio check. Loud and clear."
echo
echo "Done. Start the engineer with: ./engineer.sh"
