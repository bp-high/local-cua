#!/usr/bin/env bash
# Install localcua on an Apple-silicon Mac from a GitHub release.
#
#   curl -fsSL https://github.com/bp-high/local-cua/releases/latest/download/install.sh | bash
#
# What it does:
#   1. installs llama.cpp (the model runtime) with Homebrew, if it is missing;
#   2. finds Python 3.10+ (or installs Python 3.12 with Homebrew);
#   3. downloads this release's package, checks its SHA-256, and installs it into its own
#      Python environment in ~/.local/share/localcua;
#   4. puts a `localcua` command in ~/.local/bin and a localcua app in ~/Applications.
#
# Your settings, memory and models live in ~/.localcua and are never touched by this script.
#
# Options:
#   --version X.Y.Z   install that release instead of this script's own
#   --with-chromium   also download Playwright's Chromium for the agent's own browser
#   --no-brew         don't use Homebrew (llama.cpp and Python must already be installed)
#   --uninstall       remove the app, the command and its Python environment (keeps ~/.localcua)
set -euo pipefail

REPO="bp-high/local-cua"
VERSION="${LOCALCUA_VERSION:-@VERSION@}"          # filled in when a release is built
PREFIX="${LOCALCUA_PREFIX:-$HOME/.local/share/localcua}"
BIN_DIR="${LOCALCUA_BIN_DIR:-$HOME/.local/bin}"
APP_DIR="${LOCALCUA_APP_DIR:-$HOME/Applications}"
WHEEL="${LOCALCUA_WHEEL:-}"                        # a local package instead of the release's (testing)
EXTRAS="${LOCALCUA_EXTRAS:-}"
WITH_CHROMIUM=0
USE_BREW=1
UNINSTALL=0

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
step() { printf '\033[1;34m==>\033[0m \033[1m%s\033[0m\n' "$*"; }
note() { printf '    %s\n' "$*"; }
fail() { printf '\033[1;31mError:\033[0m %s\n' "$*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --version) VERSION="${2:?--version needs a value, e.g. 0.2.0}"; shift 2 ;;
    --version=*) VERSION="${1#*=}"; shift ;;
    --with-chromium) WITH_CHROMIUM=1; shift ;;
    --no-brew) USE_BREW=0; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) sed -n '2,22p' "$0" 2>/dev/null | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) fail "unknown option: $1 (see --help)" ;;
  esac
done
VERSION="${VERSION#v}"

if [[ $UNINSTALL -eq 1 ]]; then
  step "Removing localcua"
  rm -rf "$PREFIX" "$APP_DIR/localcua.app"
  [[ -L "$BIN_DIR/localcua" ]] && rm -f "$BIN_DIR/localcua"
  note "Removed the app, the localcua command and its Python environment."
  note "Your settings, memory, chats and models are still in ~/.localcua. Delete that folder to remove them too."
  exit 0
fi

# -- this Mac ----------------------------------------------------------------------------
[[ "$(uname -s)" == "Darwin" ]] || fail "localcua runs on macOS."
ARCH="$(uname -m)"
if [[ "$ARCH" != "arm64" ]]; then
  note "This is an Intel Mac: local models need Apple silicon, so you'll need a model server on another"
  note "machine (Settings > External server base URL). Installing anyway."
fi
MACOS="$(sw_vers -productVersion)"
[[ "${MACOS%%.*}" -ge 13 ]] || fail "localcua needs macOS 13 (Ventura) or newer; this Mac has $MACOS."

if [[ -n "$WHEEL" ]]; then                                  # a package next to this script (the DMG)
  VERSION="$(basename "$WHEEL" | sed -E 's/^localcua-([^-]+)-.*/\1/')"
elif [[ "$VERSION" == "@VERSION@" ]]; then                  # run from a checkout: use the latest release
  VERSION="$(curl -fsSL "https://api.github.com/repos/$REPO/releases/latest" \
    | grep -m1 '"tag_name"' | sed -E 's/.*"v?([^"]+)".*/\1/')" || true
  [[ -n "$VERSION" ]] || fail "couldn't find the latest release of $REPO."
fi
bold "Installing localcua $VERSION"

# -- llama.cpp and Python ----------------------------------------------------------------
if [[ $USE_BREW -eq 1 ]] && ! command -v brew >/dev/null 2>&1; then
  for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [[ -x "$b" ]] && eval "$("$b" shellenv)" && break; done
fi
if command -v llama-server >/dev/null 2>&1; then
  step "llama.cpp is installed"
elif [[ $USE_BREW -eq 1 ]]; then
  command -v brew >/dev/null 2>&1 || fail "Homebrew is needed to install llama.cpp. Install it from https://brew.sh, then run this again."
  step "Installing llama.cpp with Homebrew"
  brew install llama.cpp
else
  note "llama.cpp isn't installed. localcua can still use an external model server (Settings)."
fi

PY=""
for cand in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$cand" >/dev/null 2>&1 &&
     "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
    PY="$(command -v "$cand")"; break
  fi
done
if [[ -z "$PY" ]]; then
  [[ $USE_BREW -eq 1 ]] && command -v brew >/dev/null 2>&1 || fail "Python 3.10 or newer is needed (brew install python@3.12)."
  step "Installing Python 3.12 with Homebrew"
  brew install python@3.12
  PY="$(brew --prefix python@3.12)/bin/python3.12"
fi
step "Using $("$PY" --version 2>&1)"

# -- the package ---------------------------------------------------------------------------
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
if [[ -n "$WHEEL" ]]; then
  [[ -f "$WHEEL" ]] || fail "no package at $WHEEL"
  PKG="$WHEEL"
else
  NAME="localcua-$VERSION-py3-none-any.whl"
  BASE="https://github.com/$REPO/releases/download/v$VERSION"
  step "Downloading localcua $VERSION"
  curl -fL --retry 3 --progress-bar -o "$TMP/$NAME" "$BASE/$NAME" || fail "couldn't download $BASE/$NAME"
  curl -fsSL --retry 3 -o "$TMP/SHA256SUMS" "$BASE/SHA256SUMS" || fail "couldn't download the checksums"
  (cd "$TMP" && grep " $NAME\$" SHA256SUMS | shasum -a 256 -c - >/dev/null) \
    || fail "the download doesn't match its published checksum; try again later."
  note "Checksum verified."
  PKG="$TMP/$NAME"
fi
if [[ -z "$EXTRAS" ]]; then
  EXTRAS="window,browser,office"
  [[ "$ARCH" == "arm64" ]] && EXTRAS="window,mlx,browser,office"
fi

step "Installing into $PREFIX (this takes a minute)"
rm -rf "$PREFIX/venv"
mkdir -p "$PREFIX"
"$PY" -m venv "$PREFIX/venv"
"$PREFIX/venv/bin/python" -m pip install --quiet --upgrade pip
"$PREFIX/venv/bin/python" -m pip install --quiet "$PKG[$EXTRAS]"
if [[ $WITH_CHROMIUM -eq 1 ]]; then
  step "Downloading Chromium for the agent's browser"
  "$PREFIX/venv/bin/python" -m playwright install chromium
fi

# -- the command and the app ----------------------------------------------------------------
mkdir -p "$BIN_DIR"
ln -sf "$PREFIX/venv/bin/localcua" "$BIN_DIR/localcua"
step "Added the localcua command to $BIN_DIR"

APP="$APP_DIR/localcua.app"
INSTALLED="$("$PREFIX/venv/bin/python" -c 'import localcua; print(localcua.__version__)')"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cat > "$APP/Contents/MacOS/localcua" <<EOF
#!/bin/bash
# Opens localcua in its own window. Made by the localcua installer.
exec "$PREFIX/venv/bin/localcua" app --window
EOF
chmod +x "$APP/Contents/MacOS/localcua"
cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>localcua</string>
  <key>CFBundleDisplayName</key><string>localcua</string>
  <key>CFBundleIdentifier</key><string>io.github.bp-high.localcua</string>
  <key>CFBundleExecutable</key><string>localcua</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$INSTALLED</string>
  <key>CFBundleVersion</key><string>$INSTALLED</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
EOF
step "Added the localcua app to $APP_DIR"

echo
bold "localcua $INSTALLED is installed."
echo
echo "  Open it:   the localcua app in $APP_DIR (or Spotlight: localcua)"
echo "             or run:  localcua app --window"
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) echo
     echo "  To use the localcua command in new terminals, add this to ~/.zshrc:"
     echo "    export PATH=\"$BIN_DIR:\$PATH\"" ;;
esac
echo
echo "  First steps: pick a model on the Model tab (\"Best fit\"), then grant Screen Recording and"
echo "  Accessibility on the Permissions tab, and ask for a task in Chat."
echo
echo "  Update: run the install command again.  Remove: add --uninstall."
