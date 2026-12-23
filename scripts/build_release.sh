#!/usr/bin/env bash
# Build a localcua release into dist/:
#   localcua-X.Y.Z-py3-none-any.whl, localcua-X.Y.Z.tar.gz   the Python package
#   localcua-X.Y.Z-macos.dmg                                   double-click "Install localcua"
#   install.sh                                                 the one-line installer
#   SHA256SUMS                                                 checksums of all of the above
#
#   scripts/build_release.sh            build
#   scripts/build_release.sh --check    build, then install from the disk image into a temporary
#                                       folder, run it, and uninstall (your own install is untouched)
# Needs macOS (hdiutil) and Python with the `build` package (pip install build).
set -euo pipefail
cd "$(dirname "$0")/.."
CHECK=0
[[ "${1:-}" == "--check" ]] && CHECK=1
PY="${PYTHON:-python3}"
[[ -z "${PYTHON:-}" && -x .venv/bin/python ]] && PY=.venv/bin/python

VERSION="$("$PY" -c 'import re, pathlib; print(re.search(r"__version__ = \"(.+?)\"", pathlib.Path("localcua/__init__.py").read_text()).group(1))')"
echo "Building localcua $VERSION"
rm -rf dist build
"$PY" -m build --outdir dist >/dev/null
WHEEL="dist/localcua-$VERSION-py3-none-any.whl"
[[ -f "$WHEEL" ]] || { echo "Error: no wheel was built for $VERSION"; exit 1; }
sed "s/@VERSION@/$VERSION/g" release/install.sh > dist/install.sh
chmod +x dist/install.sh

STAGE_ROOT="$(mktemp -d)"
STAGE="$STAGE_ROOT/localcua $VERSION"
mkdir -p "$STAGE"
cp "$WHEEL" dist/install.sh "$STAGE/"
cp "release/Install localcua.command" "$STAGE/"
chmod +x "$STAGE/Install localcua.command"
sed "s/@VERSION@/$VERSION/g" release/README.txt > "$STAGE/README.txt"
DMG="dist/localcua-$VERSION-macos.dmg"
hdiutil create -quiet -volname "localcua $VERSION" -srcfolder "$STAGE" -ov -format UDZO "$DMG"
rm -rf "$STAGE_ROOT"

(cd dist && shasum -a 256 localcua-* install.sh > SHA256SUMS)
echo "Built:"
(cd dist && ls -lh | awk 'NR > 1 {print "  " $5 "\t" $9}')

if [[ $CHECK -eq 1 ]]; then
  echo "Checking: installing from the disk image into a temporary folder"
  T="$(mktemp -d)"
  MNT="$T/mnt"
  mkdir -p "$MNT"
  hdiutil attach -quiet -nobrowse -readonly -mountpoint "$MNT" "$DMG"
  trap 'hdiutil detach -quiet "$MNT" 2>/dev/null || true; rm -rf "$T"' EXIT
  export LOCALCUA_PREFIX="$T/share" LOCALCUA_BIN_DIR="$T/bin" LOCALCUA_APP_DIR="$T/apps"
  LOCALCUA_EXTRAS="${LOCALCUA_EXTRAS:-browser,office}" bash "$MNT/Install localcua.command" --no-brew </dev/null
  "$T/bin/localcua" --help >/dev/null
  plutil -lint "$T/apps/localcua.app/Contents/Info.plist" >/dev/null
  [[ -x "$T/apps/localcua.app/Contents/MacOS/localcua" ]]
  "$T/share/venv/bin/python" -c "import localcua, localcua.office, localcua.browser, localcua.web.app; assert localcua.__version__ == '$VERSION'"
  (cd dist && shasum -a 256 -c SHA256SUMS >/dev/null)
  bash dist/install.sh --uninstall >/dev/null
  [[ ! -e "$T/share" && ! -e "$T/apps/localcua.app" && ! -e "$T/bin/localcua" ]]
  echo "Install check passed: the disk image installs, runs and uninstalls cleanly."
fi
