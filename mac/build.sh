#!/usr/bin/env bash
# Builds the GPMC companion for macOS (Apple silicon).
#
#   bash mac/build.sh                 (on a Mac, from the repo root or anywhere)
#
# Output in dist/:
#   GPMC.app          the menu-bar app, with Syncthing inside (Contents/Resources/syncthing)
#   GPMC-mac.dmg      disk image: drag GPMC to Applications
#
# Environment:
#   PYTHON              Python to use (default: python3)
#   SYNCTHING_VERSION   Syncthing release to bundle (default below)
#   SKIP_PIP=1          don't install Python packages
#
# The app is ad-hoc signed, not notarised: the first time, macOS asks you to allow it in
# System Settings > Privacy & Security ("Open Anyway").
set -euo pipefail

PYTHON="${PYTHON:-python3}"
SYNCTHING_VERSION="${SYNCTHING_VERSION:-v2.1.7}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

step() { printf '\033[36m==> %s\033[0m\n' "$*"; }

if [ "${SKIP_PIP:-}" != "1" ]; then
  step "Installing Python packages"
  "$PYTHON" -m pip install --disable-pip-version-check -q -r requirements.txt -r companion/requirements.txt -r mac/requirements.txt
fi

step "Drawing the icon"
OUT=$("$PYTHON" mac/make_icon.py)
VERSION=$(printf '%s\n' "$OUT" | tail -n 1)
iconutil -c icns mac/build/gpmc.iconset -o mac/build/gpmc.icns
echo "    version $VERSION"

step "Fetching Syncthing $SYNCTHING_VERSION"
DL="mac/build/syncthing-$SYNCTHING_VERSION"
ZIP="syncthing-macos-universal-$SYNCTHING_VERSION.zip"
BASE="https://github.com/syncthing/syncthing/releases/download/$SYNCTHING_VERSION"
mkdir -p "$DL"
[ -f "$DL/$ZIP" ] || curl -fsSL -o "$DL/$ZIP" "$BASE/$ZIP"
curl -fsSL -o "$DL/sha256sum.txt.asc" "$BASE/sha256sum.txt.asc"
WANT=$(grep -E "[[:space:]]\*?$ZIP\$" "$DL/sha256sum.txt.asc" | head -n 1 | awk '{print $1}')
GOT=$(shasum -a 256 "$DL/$ZIP" | awk '{print $1}')
[ -n "$WANT" ] || { echo "No checksum listed for $ZIP"; exit 1; }
[ "$WANT" = "$GOT" ] || { echo "Syncthing checksum mismatch: expected $WANT, got $GOT"; exit 1; }
echo "    checksum ok"
rm -rf "$DL/unzipped" && mkdir -p "$DL/unzipped"
unzip -q "$DL/$ZIP" -d "$DL/unzipped"
ST_DIR=$(find "$DL/unzipped" -mindepth 1 -maxdepth 1 -type d | head -n 1)

step "Building GPMC.app with PyInstaller"
rm -rf dist/GPMC dist/GPMC.app
"$PYTHON" -m PyInstaller --noconfirm --clean --log-level WARN \
  --distpath dist --workpath mac/build/pyinstaller mac/gpmc.spec

step "Adding Syncthing and licences"
APP="dist/GPMC.app"
RES="$APP/Contents/Resources"
mkdir -p "$RES/syncthing" "$RES/licenses"
cp "$ST_DIR/syncthing" "$RES/syncthing/syncthing"
chmod +x "$RES/syncthing/syncthing"
cp "$ST_DIR/LICENSE.txt" "$RES/licenses/syncthing-LICENSE.txt"
cp windows/THIRD-PARTY-NOTICES.txt "$RES/licenses/"
"$PYTHON" - "$RES/licenses" <<'PY'
import importlib.metadata as md, shutil, sys
dest = sys.argv[1]
for dist in ("gpmc", "pystray", "pywebview", "pyobjc-core", "fastapi", "uvicorn", "pillow", "pillow_heif"):
    try:
        files = md.distribution(dist).files or []
    except md.PackageNotFoundError:
        continue
    for f in files:
        if f.name.upper().startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE")):
            shutil.copy(f.locate(), f"{dest}/{dist}-{f.name}")
PY

step "Signing (ad hoc)"
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP" && echo "    signature ok"

step "Smoke test: the app starts, answers, and quits"
SMOKE="$(mktemp -d)"
GPMC_DATA_DIR="$SMOKE" GPMC_QUIET=1 PORT=18680 "$APP/Contents/MacOS/GPMC" --background &
PID=$!
ok=""
for _ in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:18680/api/session 2>/dev/null | grep -q '"companion":true'; then ok=1; break; fi
  sleep 1
done
curl -fsS http://127.0.0.1:18680/api/syncthing/status | head -c 300 || true; echo
GPMC_DATA_DIR="$SMOKE" "$APP/Contents/MacOS/GPMC" --quit || true
sleep 2
kill "$PID" 2>/dev/null || true
[ -n "$ok" ] || { echo "The app didn't answer"; cat "$SMOKE/logs/gpmc.log" 2>/dev/null | tail -40; exit 1; }
echo "    app answered on 127.0.0.1:18680"

step "Making GPMC-mac.dmg"
STAGE="mac/build/dmg"
rm -rf "$STAGE" dist/GPMC-mac.dmg && mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
hdiutil create -quiet -volname "GPMC" -srcfolder "$STAGE" -ov -format UDZO dist/GPMC-mac.dmg

step "Done: GPMC $VERSION"
ls -lh dist/GPMC-mac.dmg
