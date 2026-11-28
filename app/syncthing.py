"""Thin client for the local Syncthing instance's REST API.

GPMC and Syncthing run on the same host as the same user, so GPMC reads the API
key from Syncthing's config.xml and talks to its REST API on localhost. This lets
the GPMC UI pair phones and map them to accounts without the user needing direct
LAN access to the Syncthing GUI (works through the Cloudflare tunnel).
"""
from __future__ import annotations

import os
import xml.etree.ElementTree as ET

import httpx

from . import config


class SyncthingError(Exception):
    pass


def _read_gui() -> tuple[str, str]:
    """Return (api_key, gui_address) parsed from Syncthing's config.xml."""
    if not os.path.isfile(config.SYNCTHING_CONFIG):
        raise SyncthingError("Syncthing is not installed on this server.")
    try:
        root = ET.parse(config.SYNCTHING_CONFIG).getroot()
        gui = root.find("gui")
        api_key = gui.findtext("apikey") if gui is not None else None
        address = gui.findtext("address") if gui is not None else None
        if not api_key:
            raise SyncthingError("Could not read the Syncthing API key.")
        return api_key, (address or "127.0.0.1:8384")
    except SyncthingError:
        raise
    except Exception as exc:
        raise SyncthingError(f"Could not read Syncthing config: {exc}") from exc


def _client() -> httpx.Client:
    api_key, _ = _read_gui()
    return httpx.Client(base_url=config.SYNCTHING_URL,
                        headers={"X-API-Key": api_key}, timeout=15)


def installed() -> bool:
    return os.path.isfile(config.SYNCTHING_CONFIG)


def available() -> bool:
    try:
        with _client() as c:
            return c.get("/rest/system/ping").status_code == 200
    except Exception:
        return False


def my_id() -> str:
    with _client() as c:
        r = c.get("/rest/system/status"); r.raise_for_status()
        return r.json()["myID"]


def _config() -> dict:
    with _client() as c:
        r = c.get("/rest/config"); r.raise_for_status()
        return r.json()


def _connections() -> dict:
    try:
        with _client() as c:
            r = c.get("/rest/system/connections"); r.raise_for_status()
            return r.json().get("connections", {})
    except Exception:
        return {}


def _pending_devices() -> dict:
    try:
        with _client() as c:
            r = c.get("/rest/cluster/pending/devices")
            return r.json() if r.status_code == 200 else {}
    except Exception:
        return {}


def add_device(device_id: str, name: str) -> None:
    device_id = device_id.strip().upper().replace(" ", "")
    dev = {"deviceID": device_id, "name": name or device_id[:7],
           "addresses": ["dynamic"], "compression": "metadata",
           "introducer": False, "paused": False}
    with _client() as c:
        r = c.put(f"/rest/config/devices/{device_id}", json=dev)
        r.raise_for_status()


def remove_device(device_id: str) -> None:
    with _client() as c:
        # drop it from any folders first, then delete the device
        try:
            for f in c.get("/rest/config/folders").json():
                if any(d["deviceID"] == device_id for d in f.get("devices", [])):
                    f["devices"] = [d for d in f["devices"] if d["deviceID"] != device_id]
                    c.put(f"/rest/config/folders/{f['id']}", json=f)
        except Exception:
            pass
        c.delete(f"/rest/config/devices/{device_id}")


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a or "")) == os.path.normcase(os.path.normpath(b or ""))


def _ensure_marker(path: str) -> None:
    """Create the folder and Syncthing's .stfolder marker so a moved share starts cleanly."""
    os.makedirs(os.path.join(path, ".stfolder"), exist_ok=True)


def set_folder_path(folder_id: str, path: str) -> bool:
    """Point an existing share at a new folder. Returns False if there's no such share."""
    with _client() as c:
        r = c.get(f"/rest/config/folders/{folder_id}")
        if r.status_code == 404:
            return False
        r.raise_for_status()
        folder = r.json()
        if _same_path(folder.get("path", ""), path):
            return True
        _ensure_marker(path)
        folder["path"] = path
        c.put(f"/rest/config/folders/{folder_id}", json=folder).raise_for_status()
        return True


def ensure_folder(folder_id: str, label: str, path: str, device_ids: list[str]) -> None:
    """Create the folder (receive-only) if missing, or add devices to it. Additive.

    An existing share is also pointed at ``path`` if it has drifted (e.g. the
    account's folder changed while Syncthing was down).
    """
    with _client() as c:
        r = c.get(f"/rest/config/folders/{folder_id}")
        if r.status_code == 200:
            folder = r.json()
            if not _same_path(folder.get("path", ""), path):
                _ensure_marker(path)
                folder["path"] = path
            existing = {d["deviceID"] for d in folder.get("devices", [])}
            for d in device_ids:
                if d not in existing:
                    folder.setdefault("devices", []).append({"deviceID": d})
            resp = c.put(f"/rest/config/folders/{folder_id}", json=folder)
        else:
            devices = [{"deviceID": my_id()}] + [{"deviceID": d} for d in device_ids]
            folder = {"id": folder_id, "label": label, "path": path,
                      "type": "receiveonly", "devices": devices,
                      "fsWatcherEnabled": True, "rescanIntervalS": 3600,
                      "ignorePerms": True}
            resp = c.put(f"/rest/config/folders/{folder_id}", json=folder)
        resp.raise_for_status()


def unshare(folder_id: str, device_id: str) -> None:
    with _client() as c:
        r = c.get(f"/rest/config/folders/{folder_id}")
        if r.status_code != 200:
            return
        folder = r.json()
        folder["devices"] = [d for d in folder.get("devices", []) if d["deviceID"] != device_id]
        c.put(f"/rest/config/folders/{folder_id}", json=folder).raise_for_status()


def folders() -> list[dict]:
    with _client() as c:
        r = c.get("/rest/config/folders"); r.raise_for_status()
        return r.json()


def move_shares(old_root: str, new_root: str) -> int:
    """Re-point every share inside ``old_root`` to the same place under ``new_root``."""
    from . import paths
    moved = 0
    with _client() as c:
        for f in c.get("/rest/config/folders").json():
            p = f.get("path", "")
            if not p or not paths.contains(old_root, p):
                continue
            rel = os.path.relpath(os.path.realpath(p), os.path.realpath(old_root))
            target = new_root if rel == "." else os.path.join(new_root, rel)
            if _same_path(p, target):
                continue
            _ensure_marker(target)
            f["path"] = target
            c.put(f"/rest/config/folders/{f['id']}", json=f).raise_for_status()
            moved += 1
    return moved


def pending_folders() -> list[dict]:
    """Folders phones have offered us that aren't set up yet: [{folder_id, label, device_id, time}]."""
    try:
        with _client() as c:
            r = c.get("/rest/cluster/pending/folders")
            data = r.json() if r.status_code == 200 else {}
    except Exception:
        return []
    out = []
    for fid, info in (data or {}).items():
        for dev, offer in (info.get("offeredBy") or {}).items():
            if offer.get("remoteEncrypted") or offer.get("receiveEncrypted"):
                continue  # encrypted shares can't be uploaded from
            out.append({"folder_id": fid, "label": offer.get("label") or fid,
                        "device_id": dev, "time": offer.get("time", "")})
    return out


def accept_folder(folder_id: str, label: str, path: str, device_id: str) -> None:
    """Set up an offered folder as a receive-only share at ``path`` (or add the phone to it)."""
    with _client() as c:
        r = c.get(f"/rest/config/folders/{folder_id}")
        if r.status_code == 200:
            folder = r.json()
            if not any(d["deviceID"] == device_id for d in folder.get("devices", [])):
                folder.setdefault("devices", []).append({"deviceID": device_id})
        else:
            _ensure_marker(path)
            folder = {"id": folder_id, "label": label or folder_id, "path": path,
                      "type": "receiveonly", "devices": [{"deviceID": my_id()}, {"deviceID": device_id}],
                      "fsWatcherEnabled": True, "rescanIntervalS": 3600, "ignorePerms": True}
        c.put(f"/rest/config/folders/{folder_id}", json=folder).raise_for_status()


def ignore_folder(folder_id: str, device_id: str, label: str = "") -> None:
    """Stop asking about this offer: Syncthing remembers it as ignored for that phone."""
    with _client() as c:
        r = c.get(f"/rest/config/devices/{device_id}")
        if r.status_code == 200:
            dev = r.json()
            ignored = dev.get("ignoredFolders") or []
            if not any(x.get("id") == folder_id for x in ignored):
                ignored.append({"id": folder_id, "label": label or folder_id})
                dev["ignoredFolders"] = ignored
                c.put(f"/rest/config/devices/{device_id}", json=dev).raise_for_status()
        c.delete("/rest/cluster/pending/folders", params={"folder": folder_id, "device": device_id})


def device_names() -> dict[str, str]:
    try:
        return {d["deviceID"]: d.get("name") or d["deviceID"][:7] for d in _config().get("devices", [])}
    except Exception:
        return {}


def folder_id_for(account_folder: str) -> str:
    return f"gpmc-{account_folder}"
