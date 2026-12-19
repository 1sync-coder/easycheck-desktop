#!/bin/bash
# Builds EasyCheck.app and EasyCheck-<version>.dmg on a Mac, using the live site.
# Run it from this folder:  bash build-mac.sh
# Needs Python 3.10 or newer from python.org (it includes Tk). The result runs on this
# Mac's macOS version and newer, on this Mac's kind of processor (Intel Macs' builds
# also run on Apple-chip Macs through Rosetta).
# It is NOT signed by Apple: it's for testing, and Mac users would have to allow it in
# System Settings > Privacy & Security before it opens.
set -euo pipefail
cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
"$PY" -c 'import sys, tkinter; assert sys.version_info >= (3, 10), "Python 3.10 or newer is needed"' \
  || { echo "Install Python 3.10 or newer from python.org first."; exit 1; }

# 1. A private Python environment with EasyCheck's packages.
"$PY" -m venv .venv-mac
source .venv-mac/bin/activate
python -m pip install --upgrade pip -q
grep -v '^keyboard' requirements.txt > .requirements-mac-all.txt
cat requirements-mac.txt >> .requirements-mac-all.txt
python -m pip install -q -r .requirements-mac-all.txt
rm .requirements-mac-all.txt

VERSION=$(python -c "from version import VERSION; print(VERSION)")

# 2. Settings for the live site, and the app icon.
mkdir -p build/mac
python - <<'EOF'
import json
cfg = json.load(open("service_config.json"))
cfg.update(api_url="https://api.easycheckapp.com", site_url="https://easycheckapp.com")
json.dump(cfg, open("build/mac/service_config.json", "w"), indent=2)

import tkinter
tkinter.Tk().withdraw()  # ui.logo draws with Tk-free Pillow, but ui imports Tk
import ui
ui.logo(1024).save("build/mac/icon.icns", sizes=[(16, 16), (32, 32), (64, 64), (128, 128), (256, 256), (512, 512), (1024, 1024)])
EOF

# 3. The tests, then the app.
python -m unittest discover -s tests
python -m PyInstaller --noconfirm --clean --windowed --name EasyCheck \
  --icon build/mac/icon.icns --osx-bundle-identifier com.easycheckapp.EasyCheck \
  --add-data "build/mac/service_config.json:." \
  --hidden-import pynput.keyboard._darwin --hidden-import pynput.mouse._darwin \
  --hidden-import pystray._darwin --hidden-import keyring.backends.macOS \
  easycheck.py

# 4. A menu-bar app (no Dock icon), with its version, signed for this Mac only ("ad hoc").
PLIST=dist/EasyCheck.app/Contents/Info.plist
plutil -replace LSUIElement -bool true "$PLIST"
plutil -replace CFBundleShortVersionString -string "$VERSION" "$PLIST"
plutil -replace CFBundleVersion -string "$VERSION" "$PLIST"
codesign --force --deep --sign - dist/EasyCheck.app

# 5. The disk image: the app and a shortcut to Applications to drag it onto.
rm -rf build/dmg && mkdir -p build/dmg
cp -R dist/EasyCheck.app build/dmg/
ln -s /Applications build/dmg/Applications
rm -f "dist/EasyCheck-$VERSION.dmg"
hdiutil create -volname "EasyCheck" -srcfolder build/dmg -ov -format UDZO "dist/EasyCheck-$VERSION.dmg"

echo
echo "Made dist/EasyCheck-$VERSION.dmg"
shasum -a 256 "dist/EasyCheck-$VERSION.dmg"
