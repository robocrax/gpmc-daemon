"""Self-update from GitHub releases.

GPMC checks the latest release of ``config.UPDATE_REPO`` every few hours. How a new
version gets installed depends on how GPMC was installed:

  windows   GPMC-Setup.exe     download the new installer and run it silently; it asks
                               GPMC to quit, upgrades it and starts it again.
  portable  GPMC-portable.zip  the dashboard links to the new zip.
  mac       GPMC-mac.dmg       the dashboard links to the new disk image.
  source    a git checkout     the dashboard says to git pull.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import httpx

from . import config, db

API_URL = config.UPDATE_URL
RELEASES_URL = f"https://github.com/{config.UPDATE_REPO}/releases/latest"
CHECK_EVERY = 3600              # seconds between automatic checks (GitHub allows 60 an hour)
LOOP_EVERY = 300                # how often the background loop wakes up

WINDOWS_ASSET = "GPMC-Setup.exe"
ASSETS = {"windows": WINDOWS_ASSET, "portable": "GPMC-portable.zip", "mac": "GPMC-mac.dmg"}
BUSY_PHASES = ("downloading", "installing", "restarting")
# Remembered across the restart an update causes, so the new version can record it.
PENDING_KEY = "update_pending"

# Called with the new version string the first time a check finds it (the tray uses
# this to show a notification).
listeners: list[Callable[[str], None]] = []

_lock = threading.Lock()
_state: dict = {
    "release": None,       # the GitHub release JSON from the last good check
    "checked_at": 0.0,
    "error": "",
    "phase": "idle",       # idle | checking | downloading | installing | restarting | failed
    "message": "",
    "progress": 0.0,       # download progress, 0..1
    "announced": "",       # last version passed to listeners
    "failed_version": "",  # an install of this version failed since start: don't auto-retry it
}
_started = False


class UpdateError(Exception):
    pass


# ---------------------------------------------------------------- helpers
def _ver(text: str) -> tuple[int, ...]:
    m = re.match(r"^\s*v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", text or "")
    return tuple(int(x or 0) for x in m.groups()) if m else (0,)


def is_newer(candidate: str, current: str) -> bool:
    return _ver(candidate) > _ver(current)


def _set(**fields) -> None:
    with _lock:
        _state.update(fields)


def _client(timeout: float = 20) -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(timeout, read=120),
        follow_redirects=True,
        proxy=config.HTTP_PROXY or None,
        headers={"User-Agent": f"gpmc/{config.VERSION}"},
    )


def _asset(release: Optional[dict], name: str) -> Optional[dict]:
    for a in (release or {}).get("assets", []):
        if a.get("name") == name:
            return a
    return None


def _setting_on(key: str, default: str) -> bool:
    return db.get_setting(key, default) == "true"


# ---------------------------------------------------------------- install kind
def _exe_dir() -> Path:
    return Path(sys.executable).resolve().parent


def install_kind() -> str:
    forced = os.getenv("GPMC_INSTALL", "").strip().lower()
    if forced:
        return forced
    if getattr(sys, "frozen", False):
        if sys.platform == "darwin":
            return "mac"
        if os.name == "nt":
            return "windows" if any(_exe_dir().glob("unins*.exe")) else "portable"
    return "source"


KIND_LABELS = {
    "windows": "Windows app",
    "portable": "Windows portable",
    "mac": "Mac app",
    "source": "Source checkout",
}


def _install_support(kind: str) -> tuple[bool, str]:
    """(can GPMC install updates by itself here?, what to do otherwise)."""
    if kind == "windows":
        return True, ""
    if kind == "portable":
        return False, "Download GPMC-portable.zip and replace this folder with it."
    if kind == "mac":
        return False, "Download GPMC-mac.dmg, quit GPMC, and drag the new GPMC into Applications."
    return False, "git pull && pip install -r requirements.txt, then restart GPMC."


# ---------------------------------------------------------------- status / check
def status() -> dict:
    with _lock:
        st = dict(_state)
    rel = st["release"] or {}
    latest = (rel.get("tag_name") or "").lstrip("v")
    available = bool(latest) and is_newer(latest, config.VERSION)
    kind = install_kind()
    can, how = _install_support(kind)
    asset = _asset(rel, ASSETS.get(kind, ""))
    if available and kind in ASSETS and not asset:
        can, how = False, "This version is still being built. Try again in a few minutes."

    failed = db.get_setting("update_failed", "")
    return {
        "current": config.VERSION,
        "latest": latest,
        "available": available,
        "notes_url": rel.get("html_url") or RELEASES_URL,
        "download_url": (asset or {}).get("browser_download_url", ""),
        "published_at": rel.get("published_at", ""),
        "checked_at": st["checked_at"],
        "error": st["error"],
        "phase": st["phase"],
        "message": st["message"],
        "progress": round(st["progress"], 3),
        "kind": kind,
        "kind_label": KIND_LABELS.get(kind, kind),
        "self_install": _install_support(kind)[0],
        "can_install": available and can,
        "how": how,
        "auto_check": _setting_on("update_check", "true"),
        "auto_install": _setting_on("auto_update", "false"),
        "last_update": json.loads(db.get_setting("last_update", "") or "null"),
        "update_failed": json.loads(failed) if failed else None,
    }


def check() -> dict:
    """Ask GitHub for the latest release. Never raises; errors land in status()."""
    with _lock:
        busy = _state["phase"] in BUSY_PHASES or _state["phase"] == "checking"
        if not busy:
            _state["phase"] = "checking"
    if busy:
        return status()
    try:
        with _client() as c:
            r = c.get(API_URL, headers={"Accept": "application/vnd.github+json"})
            if r.status_code == 404:
                raise UpdateError("no releases have been published yet")
            if r.status_code == 403 and r.headers.get("x-ratelimit-remaining") == "0":
                raise UpdateError("GitHub's rate limit was hit; GPMC will try again later")
            r.raise_for_status()
            release = r.json()
        _set(release=release, error="")
    except Exception as exc:
        _set(error=f"Couldn't check for updates: {exc}")
    finally:
        with _lock:
            _state["checked_at"] = time.time()
            if _state["phase"] == "checking":
                _state["phase"] = "idle"

    st = status()
    if st["available"] and st["latest"] != _state["announced"]:
        _set(announced=st["latest"])
        for fn in list(listeners):
            try:
                fn(st["latest"])
            except Exception:
                pass
    return st


# ---------------------------------------------------------------- install
def install() -> bool:
    """Start installing the latest release in the background. False if it can't start."""
    st = status()
    if not st["can_install"]:
        return False
    with _lock:
        if _state["phase"] in BUSY_PHASES:
            return False
        release = _state["release"]
        _state.update(phase="downloading", message="Starting the update…", progress=0.0, error="")
    threading.Thread(target=_install, args=(release, st["kind"]), name="update", daemon=True).start()
    return True


def _install(release: dict, kind: str) -> None:
    version = (release.get("tag_name") or "").lstrip("v")
    try:
        if kind != "windows":
            raise UpdateError(_install_support(kind)[1])
        _install_windows(release, version)
    except Exception as exc:
        _set(phase="failed", message=f"The update to {version} didn't install: {exc}",
             failed_version=version)
        db.add_history(None, f"Update to {version} failed: {exc}", "error")


def _download(url: str, dest: Path, digest: str = "") -> None:
    """Stream a file to disk, checking it against GitHub's sha256 digest when given."""
    tmp = dest.with_name(dest.name + ".part")
    h = hashlib.sha256()
    with _client() as c, c.stream("GET", url) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length") or 0)
        done = 0
        with open(tmp, "wb") as fh:
            for chunk in r.iter_bytes(1 << 16):
                fh.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if total:
                    _set(progress=min(1.0, done / total))
    if digest.startswith("sha256:") and h.hexdigest() != digest.split(":", 1)[1].lower():
        tmp.unlink(missing_ok=True)
        raise UpdateError("the download was corrupted (checksum mismatch)")
    os.replace(tmp, dest)


def _autostart_on() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
            return bool(winreg.QueryValueEx(k, "GPMC")[0])
    except OSError:
        return False


def _install_windows(release: dict, version: str) -> None:
    asset = _asset(release, WINDOWS_ASSET)
    if not asset:
        raise UpdateError(f"this release has no {WINDOWS_ASSET} yet")
    folder = Path(config.CONFIG_DIR).parent / "updates"
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("GPMC-Setup-*.exe"):
        try:
            old.unlink()
        except OSError:
            pass
    setup = folder / f"GPMC-Setup-{version}.exe"
    _set(phase="downloading", message=f"Downloading GPMC {version}…")
    _download(asset["browser_download_url"], setup, asset.get("digest") or "")

    _set(phase="installing", message=f"Installing GPMC {version}. GPMC will close and reopen by itself…",
         progress=1.0)
    args = [str(setup), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-",
            "/relaunch=1", f"/LOG={folder / 'install.log'}"]
    if os.getenv("GPMC_NO_AUTOSTART") or not _autostart_on():
        args.append("/MERGETASKS=!autostart")  # don't turn sign-in start back on
    db.set_setting(PENDING_KEY, json.dumps({"from": config.VERSION, "to": version,
                                            "at": datetime.now().isoformat(timespec="seconds")}))
    db.add_history(None, f"Updating GPMC {config.VERSION} → {version}", "info")
    if os.getenv("GPMC_UPDATE_DRY_RUN"):  # tests: stop before running the installer
        _set(phase="restarting", message=f"(dry run) would run {' '.join(args)}")
        return
    # Detach the installer so it outlives GPMC, which it asks to quit (GPMC.exe --quit).
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen(args, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, close_fds=True)
    except OSError:
        subprocess.Popen(args, creationflags=flags, close_fds=True)
    _set(phase="restarting", message=f"Installing GPMC {version}. GPMC will close and reopen by itself…")


# ---------------------------------------------------------------- after a restart
def _after_start() -> None:
    """Record how the last update went once the new version is running."""
    raw = db.get_setting(PENDING_KEY, "")
    if not raw:
        return
    db.set_setting(PENDING_KEY, "")
    try:
        info = json.loads(raw)
    except Exception:
        return
    if info.get("to") and not is_newer(info["to"], config.VERSION) and config.VERSION != info.get("from"):
        db.set_setting("last_update", json.dumps({"from": info.get("from", ""), "to": config.VERSION,
                                                  "at": datetime.now().isoformat(timespec="seconds")}))
        db.set_setting("update_failed", "")
        db.add_history(None, f"Updated to GPMC {config.VERSION}", "success")
    else:
        db.set_setting("update_failed", json.dumps({"version": info.get("to", ""),
                                                    "at": datetime.now().isoformat(timespec="seconds")}))
        db.add_history(None, f"GPMC {info.get('to', '?')} didn't install, so this is still {config.VERSION}", "error")


def _loop() -> None:
    from .gpmc_runner import any_busy

    time.sleep(int(os.getenv("GPMC_UPDATE_FIRST_CHECK", "60")))  # let the app settle first
    while True:
        try:
            if _setting_on("update_check", "true") and time.time() - _state["checked_at"] >= CHECK_EVERY:
                check()
            st = status()
            failed_before = (st["update_failed"] or {}).get("version")
            if (st["can_install"] and st["auto_install"] and st["phase"] in ("idle", "failed")
                    and st["latest"] not in (failed_before, _state["failed_version"]) and not any_busy()):
                install()
        except Exception:
            pass
        time.sleep(LOOP_EVERY)


def start() -> None:
    global _started
    if _started:
        return
    _started = True
    try:
        _after_start()
    except Exception:
        pass
    threading.Thread(target=_loop, name="update-loop", daemon=True).start()
