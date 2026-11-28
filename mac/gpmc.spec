# PyInstaller spec for the GPMC companion on macOS: GPMC.app (menu-bar app, no Dock icon).
# Run through mac/build.sh, which generates mac/build/gpmc.icns first.
import os
import re

from PyInstaller.utils.hooks import collect_all, collect_submodules

HERE = os.path.abspath(SPECPATH)
ROOT = os.path.dirname(HERE)
BUILD = os.path.join(HERE, "build")
VERSION = re.search(r'^VERSION\s*=\s*"([^"]+)"', open(os.path.join(ROOT, "app", "config.py")).read(), re.M).group(1)

datas = [(os.path.join(ROOT, "app", "web"), os.path.join("app", "web"))]
binaries = []
hiddenimports = collect_submodules("app") + collect_submodules("companion") + collect_submodules("uvicorn")
# gpmc + HEIC support; pywebview (sign-in window, WKWebView through PyObjC); pystray's AppKit backend.
for pkg in ("gpmc", "pillow_heif", "webview"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h
hiddenimports += ["pystray._darwin", "AppKit", "Foundation", "WebKit", "objc"]

a = Analysis(
    [os.path.join(ROOT, "companion", "__main__.py")],
    pathex=[ROOT],
    datas=datas,
    binaries=binaries,
    hiddenimports=hiddenimports,
    excludes=["pytest", "tkinter", "webview.platforms.winforms", "webview.platforms.edgechromium",
              "webview.platforms.mshtml", "webview.platforms.gtk", "webview.platforms.qt",
              "webview.platforms.android", "clr", "clr_loader", "pythonnet"],
    # pystray is LGPL: ship it as plain .py files so it can be swapped out.
    module_collection_mode={"pystray": "py"},
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="GPMC",
    console=False,
    argv_emulation=False,
    upx=False,
)

coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="GPMC")

app = BUNDLE(
    coll,
    name="GPMC.app",
    icon=os.path.join(BUILD, "gpmc.icns"),
    bundle_identifier="com.robocrax.gpmc",
    version=VERSION,
    info_plist={
        "CFBundleName": "GPMC",
        "CFBundleDisplayName": "GPMC",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": VERSION,
        "NSHumanReadableCopyright": "Made by RoboCrax. Open source: github.com/robocrax/gpmc-daemon",
        "LSUIElement": True,              # lives in the menu bar, no Dock icon
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
        "NSAppleEventsUsageDescription": "GPMC shows the folder picker when you choose where photos go.",
    },
)
