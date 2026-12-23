#!/usr/bin/env bash
# Install localcua on a Mac: llama.cpp (Metal) via Homebrew, then a Python venv.
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ "$(uname)" != "Darwin" ]]; then
  echo "Note: this is not macOS. localcua will install, but drives a simulated screen."
fi

if [[ "$(uname)" == "Darwin" ]]; then
  if ! command -v brew >/dev/null 2>&1; then
    echo "Homebrew is needed for llama.cpp. Install it from https://brew.sh and re-run this script."
    exit 1
  fi
  if ! command -v llama-server >/dev/null 2>&1; then
    echo "Installing llama.cpp (llama-server with Metal)..."
    brew install llama.cpp
  fi
fi

PY=""
for candidate in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$candidate" >/dev/null 2>&1 &&
     "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
    PY="$candidate"
    break
  fi
done
if [[ -z "$PY" ]]; then
  echo "Python 3.10 or newer is needed: brew install python@3.12"
  exit 1
fi

"$PY" -m venv .venv
.venv/bin/python -m pip install --upgrade pip >/dev/null
if [[ "$(uname)" == "Darwin" && "$(uname -m)" == "arm64" ]]; then
  .venv/bin/python -m pip install -e ".[window,mlx,browser,office]"   # MLX builds need Apple Silicon
elif [[ "$(uname)" == "Darwin" ]]; then
  .venv/bin/python -m pip install -e ".[window,browser,office]"
else
  .venv/bin/python -m pip install -e ".[browser,office]"
fi

cat <<'EOF'

localcua is installed.

  source .venv/bin/activate
  localcua setup            # pick and download a model in the terminal (or use the app)
  localcua app --window     # open the app in its own window

Optional: python -m playwright install chromium   # a separate browser app for the agent
(without it, the agent's browser is your installed Chrome, with its own profile)

The first time the agent acts, macOS asks for Screen Recording and Accessibility
permission for the app that runs localcua (Terminal, iTerm, or Python).
EOF
