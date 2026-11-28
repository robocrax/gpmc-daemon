"""Draw the GPMC icon as a macOS iconset: python mac/make_icon.py -> mac/build/gpmc.iconset/

build.sh turns the iconset into gpmc.icns with Apple's iconutil. The drawing is the
same "iris" mark the Windows build and the web UI use (windows/make_assets.py).
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "windows"))
from make_assets import draw, version  # noqa: E402

OUT = HERE / "build" / "gpmc.iconset"

if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for size in (16, 32, 128, 256, 512):
        draw(size).save(OUT / f"icon_{size}x{size}.png")
        draw(size * 2).save(OUT / f"icon_{size}x{size}@2x.png")
    print(OUT)
    print(version())
