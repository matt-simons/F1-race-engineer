#!/usr/bin/env bash
# One-off setup on Linux (Bazzite, Fedora, SteamOS...): makes a private Python
# environment in .venv, installs the Piper voice and downloads a voice model.
# Nothing is installed system-wide, so it's safe on immutable systems.
set -euo pipefail
cd "$(dirname "$0")/.."

python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m f1engineer download-voice
.venv/bin/python -m f1engineer say "Radio check. Loud and clear."

# Optional: the in-game overlay needs Node.js (on Bazzite: brew install node).
if command -v npm >/dev/null 2>&1; then
    (cd overlay && npm install)
    OVERLAY=" (add --overlay for the in-game overlay)"
else
    OVERLAY=""
    echo "Node.js not found: skipping the overlay. Install it (brew install node) and re-run to add it."
fi
echo
echo "Done. Start the engineer with: ./engineer.sh${OVERLAY}"
