"""Folders that phones offer to share with GPMC's Syncthing.

When a phone shares its camera folder, Syncthing holds it as a *pending* offer
until someone says where it should go. GPMC decides per account:

* the phone already sends to an account (it shares another folder inside that
  account's folder, or was linked to it in Device Sync), or there is only one
  account, and that account is set to "accept automatically" (the default): the
  folder is accepted straight away, receive-only, into a subfolder of the
  account's folder;
* otherwise the offer waits in the dashboard, which asks which account it is for
  and where to put it.
"""
from __future__ import annotations

import logging
import os
import re
import threading

import httpx

from . import db, paths, syncthing

log = logging.getLogger("gpmc.shares")
_CHECK_SEC = 10
_lock = threading.Lock()
_started = False


def _slug(text: str) -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", text or "").strip(" .")
    return re.sub(r"\s+", " ", text)[:60] or "Phone"


def account_for_device(device_id: str, folders: list[dict] | None = None) -> dict | None:
    """The account this phone already sends to, judged by where its shares live."""
    try:
        folders = folders if folders is not None else syncthing.folders()
    except Exception:
        return None
    accounts = db.list_accounts()
    for f in folders:
        if not any(d["deviceID"] == device_id for d in f.get("devices", [])):
            continue
        for acc in accounts:
            if f.get("path") and paths.contains(paths.account_path(acc), f["path"]):
                return acc
    # Not linked to an account yet: with only one account, there's no choice to make.
    return accounts[0] if len(accounts) == 1 else None


def suggested_path(acc: dict, label: str, device_name: str, folders: list[dict] | None = None) -> str:
    """Where an offered folder goes in ``acc``: its own subfolder, or the account folder itself
    when the account doesn't look into subfolders."""
    root = paths.account_path(acc)
    if not acc.get("recursive", 1):
        return root
    try:
        used = {os.path.normcase(os.path.realpath(f.get("path", ""))) for f in
                (folders if folders is not None else syncthing.folders())}
    except Exception:
        used = set()
    base = _slug(f"{device_name} - {label}" if device_name and device_name not in label else label)
    candidate, n = os.path.join(root, base), 2
    while os.path.normcase(os.path.realpath(candidate)) in used:
        candidate, n = os.path.join(root, f"{base} ({n})"), n + 1
    return candidate


def check_target(acc: dict, raw: str) -> str:
    """A folder the user typed for an offer: it must sit inside the account's folder."""
    root = paths.account_path(acc)
    p = paths.clean(raw)
    if not p:
        raise paths.PathError("Choose a folder for this share.")
    if not os.path.isabs(p):
        p = os.path.join(root, p)
    p = os.path.normpath(p)
    if not paths.contains(root, p):
        raise paths.PathError(f"Put it inside the account's folder ({root}) so GPMC uploads what arrives.")
    if not paths.same(p, root) and not acc.get("recursive", 1):
        raise paths.PathError("This account doesn't look in subfolders. Use its folder itself, "
                              "or turn on subfolders in its settings.")
    if os.path.exists(p) and not os.path.isdir(p):
        raise paths.PathError("That path is a file, not a folder.")
    return p


def accept(acc: dict, offer: dict, path: str, how: str) -> str:
    syncthing.accept_folder(offer["folder_id"], offer.get("label", ""), path, offer["device_id"])
    who = offer.get("device_name") or offer["device_id"][:7]
    db.add_history(acc["id"], f"Accepted \"{offer.get('label') or offer['folder_id']}\" from {who} "
                              f"into {path} ({how})", "success")
    log.info("accepted share %s from %s into %s (%s)", offer["folder_id"], offer["device_id"][:7], path, how)
    return path


def offers() -> list[dict]:
    """Pending offers for the dashboard, each with the account and folder GPMC suggests."""
    if not syncthing.available():
        return []
    try:
        folders = syncthing.folders()
    except Exception:
        folders = []
    names = syncthing.device_names()
    out = []
    for o in syncthing.pending_folders():
        o["device_name"] = names.get(o["device_id"], o["device_id"][:7])
        acc = account_for_device(o["device_id"], folders)
        o["account_id"] = acc["id"] if acc else None
        o["path"] = suggested_path(acc, o["label"], o["device_name"], folders) if acc else ""
        out.append(o)
    return out


def auto_accept_once() -> int:
    """Accept every offer whose phone belongs to an account set to accept automatically."""
    if not _lock.acquire(blocking=False):
        return 0
    done = 0
    try:
        if not syncthing.installed() or not syncthing.available():
            return 0
        pending = syncthing.pending_folders()
        if not pending:
            return 0
        folders = syncthing.folders()
        names = syncthing.device_names()
        for o in pending:
            acc = account_for_device(o["device_id"], folders)
            if not acc or (acc.get("share_accept") or "auto") != "auto":
                continue
            o["device_name"] = names.get(o["device_id"], "")
            try:
                accept(acc, o, suggested_path(acc, o["label"], o["device_name"], folders), "automatically")
                folders = syncthing.folders()
                done += 1
            except (httpx.HTTPError, syncthing.SyncthingError, OSError) as exc:
                log.warning("couldn't accept share %s: %s", o["folder_id"], exc)
    except Exception as exc:  # never let the loop die
        log.warning("share check failed: %s", exc)
    finally:
        _lock.release()
    return done


def accept_soon() -> None:
    """Accept waiting offers now (after a phone was linked or an account switched to automatic)."""
    threading.Thread(target=auto_accept_once, name="shares-now", daemon=True).start()


def start() -> None:
    global _started
    if _started:
        return
    _started = True
    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(_CHECK_SEC):
            auto_accept_once()

    threading.Thread(target=loop, name="shares", daemon=True).start()
