"""Account lifecycle: connect (easy login), list, configure, sync, remove."""
from __future__ import annotations

import os
import re

import httpx
from fastapi import APIRouter, Depends, HTTPException

from .. import config, db, paths, runtime, scheduler, security, google_auth, shares, signin, syncthing
from ..google_auth import AuthError
from ..gpmc_runner import is_busy, scan_media
from ..models import AccountUpdate, ConnectRaw, ConnectToken, ConnectWindow
from ..syncthing import SyncthingError
from .media import media_item

router = APIRouter(prefix="/api")


def _slug(text: str) -> str:
    text = re.sub(r"[^a-zA-Z0-9_-]+", "_", text.strip().lower()).strip("_")
    return text or "account"


def _unique_folder(base: str) -> str:
    """A folder name no other account uses, whose default path no custom folder covers."""
    accounts = db.list_accounts()
    taken = {a["folder"] for a in accounts}
    custom = [paths.account_path(a) for a in accounts if paths.is_custom(a)]

    def free(name: str) -> bool:
        where = os.path.join(str(config.SYNC_DIR), name)
        return name not in taken and not any(paths.overlaps(where, c) for c in custom)

    if free(base):
        return base
    i = 2
    while not free(f"{base}-{i}"):
        i += 1
    return f"{base}-{i}"


def _persist(res: dict, label: str) -> dict:
    email = res["email"]
    existing = db.get_account_by_email(email)
    if existing:
        db.update_auth(existing["id"], res["auth_data"], res["android_id"], email)
        if label:
            db.update_account(existing["id"], {"label": label})
        action, aid, folder = "updated", existing["id"], existing["folder"]
        path = paths.account_path(existing)
    else:
        folder = _unique_folder(_slug(email.split("@")[0]))
        root = paths.root_for_new()
        path = os.path.join(root, folder)
        os.makedirs(path, exist_ok=True)
        aid = db.create_account(email, folder, res["auth_data"], res["android_id"], label)
        if not paths.same(root, paths.default_root()):
            db.set_path(aid, path)
        action = "created"
    db.set_setting("setup_done", "true")
    db.add_history(aid, f"Account {action}: {email}", "success")
    return {"status": "ok", "action": action, "account_id": aid, "email": email,
            "folder": folder, "path": path}


@router.post("/connect/token")
def connect_token(payload: ConnectToken, auth=Depends(security.require)):
    try:
        res = google_auth.connect_with_oauth_token(payload.oauth_token, config.HTTP_PROXY)
    except AuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return _persist(res, payload.label.strip())


@router.get("/connect/window")
def window_available(auth=Depends(security.require)):
    return {"available": signin.available(), "running": signin.running()}


@router.post("/connect/window")
def window_start(payload: ConnectWindow, auth=Depends(security.require)):
    """Open the companion's Google sign-in window; poll GET /connect/window/{id}."""
    if not signin.available():
        raise HTTPException(status_code=404, detail="The sign-in window is only available in the GPMC companion app.")
    if signin.running():
        raise HTTPException(status_code=409, detail="A sign-in window is already open. Finish or close it first.")
    label = payload.label.strip()

    def connect(token: str) -> dict:
        try:
            res = google_auth.connect_with_oauth_token(token, config.HTTP_PROXY)
        except AuthError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return _persist(res, label)

    try:
        return {"id": signin.start(connect)}
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Couldn't open the sign-in window: {exc}")


@router.get("/connect/window/{job_id}")
def window_state(job_id: str, auth=Depends(security.require)):
    job = signin.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Unknown sign-in")
    return job


@router.delete("/connect/window/{job_id}")
def window_cancel(job_id: str, auth=Depends(security.require)):
    return {"cancelled": signin.cancel(job_id)}


@router.post("/connect/raw")
def connect_raw(payload: ConnectRaw, auth=Depends(security.require)):
    try:
        res = google_auth.connect_with_raw_auth(payload.auth_data, config.HTTP_PROXY)
    except AuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return _persist(res, payload.label.strip())


def _preview(folder_abs: str, recursive: bool, limit: int = 8) -> list[dict]:
    files, _ = scan_media(folder_abs, recursive)
    return [media_item(folder_abs, f) for f in files[:limit]]


def _account_view(acc: dict) -> dict:
    aid = acc["id"]
    folder_abs = paths.account_path(acc)
    snap = runtime.snapshot(aid)
    view = {k: acc[k] for k in acc if k != "auth_data"}
    view["auth_data"] = "connected"
    view["path"] = folder_abs
    view["default_path"] = paths.default_path(acc)
    view["custom_path"] = paths.is_custom(acc)
    view["share_accept"] = acc.get("share_accept") or "auto"
    view["runtime"] = snap
    view["preview"] = _preview(folder_abs, bool(acc.get("recursive", 1)))
    return view


def _change_path(acc: dict, raw: str, delete_after: bool) -> dict | None:
    """Move an account to a new folder and point its Syncthing share there too.

    Files already waiting in the old folder stay put; the caller is told how many.
    Returns None when the folder didn't change.
    """
    current = paths.account_path(acc)
    others = [a for a in db.list_accounts() if a["id"] != acc["id"]]
    try:
        new = paths.validate(raw, acc, others, must_write=delete_after)
    except paths.PathError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if paths.same(new, current):
        return None
    if is_busy(acc["id"]):
        raise HTTPException(status_code=409, detail="A backup is running for this account. "
                                                    "Change the folder when it finishes.")

    left_behind = len(scan_media(current, bool(acc.get("recursive", 1)))[0])
    warning, share_moved = "", False
    if syncthing.installed():
        if not syncthing.available():
            warning = ("Syncthing isn't running, so its share still points at the old folder. "
                       "Open Device Sync and link the phone again once Syncthing is back.")
        else:
            try:
                share_moved = syncthing.move_shares(current, new) > 0
            except (httpx.HTTPError, SyncthingError) as exc:
                raise HTTPException(status_code=502, detail="Syncthing wouldn't move the share, so "
                                                            f"nothing was changed: {exc}")

    db.set_path(acc["id"], "" if paths.same(new, paths.default_path(acc)) else new)
    db.add_history(acc["id"], f"Folder changed to {new}", "info")
    return {"path": new, "left_behind": left_behind, "old_path": current,
            "share_moved": share_moved, "warning": warning}


@router.get("/accounts")
def list_accounts(auth=Depends(security.require)):
    return [_account_view(a) for a in db.list_accounts()]


@router.get("/accounts/{account_id}")
def get_account(account_id: int, auth=Depends(security.require)):
    acc = db.get_account(account_id)
    if not acc:
        raise HTTPException(status_code=404, detail="Account not found")
    return _account_view(acc)


@router.put("/accounts/{account_id}")
def update_account(account_id: int, payload: AccountUpdate, auth=Depends(security.require)):
    acc = db.get_account(account_id)
    if not acc:
        raise HTTPException(status_code=404, detail="Account not found")
    moved = None
    if payload.path is not None:
        moved = _change_path(acc, payload.path, payload.delete_after)
    values = payload.model_dump(exclude={"path"})
    if values.get("share_accept") is None:
        values.pop("share_accept", None)
    db.update_account(account_id, values)
    if values.get("share_accept") == "auto" or moved:
        shares.accept_soon()  # shares already waiting for this account go in now
    return {"status": "ok", "path_change": moved}


@router.post("/accounts/{account_id}/pause")
def toggle_pause(account_id: int, auth=Depends(security.require)):
    acc = db.get_account(account_id)
    if not acc:
        raise HTTPException(status_code=404, detail="Account not found")
    new_state = 0 if acc.get("enabled", 1) else 1
    db.update_account(account_id, {"enabled": bool(new_state)})
    runtime.update(account_id, status="disabled" if not new_state else "pending")
    return {"status": "ok", "enabled": bool(new_state)}


@router.post("/accounts/{account_id}/sync")
def sync_now(account_id: int, auth=Depends(security.require)):
    acc = db.get_account(account_id)
    if not acc:
        raise HTTPException(status_code=404, detail="Account not found")
    started = scheduler.trigger(account_id)
    return {"status": "ok" if started else "busy"}


@router.get("/accounts/{account_id}/logs")
def account_logs(account_id: int, auth=Depends(security.require)):
    return {"live": runtime.logs(account_id), "history": db.list_history(account_id, 100)}


@router.get("/accounts/{account_id}/reveal")
def reveal_auth(account_id: int, auth=Depends(security.require)):
    if db.get_setting("allow_reveal_auth", "false") != "true":
        raise HTTPException(status_code=403, detail="Revealing auth_data is disabled in Settings")
    acc = db.get_account(account_id)
    if not acc:
        raise HTTPException(status_code=404, detail="Account not found")
    return {"auth_data": acc["auth_data"]}


@router.put("/accounts/reorder")
def reorder(order: list[int], auth=Depends(security.require)):
    db.set_priority(order)
    return {"status": "ok"}


@router.delete("/accounts/{account_id}")
def delete_account(account_id: int, delete_folder: bool = False, auth=Depends(security.require)):
    acc = db.get_account(account_id)
    if not acc:
        raise HTTPException(status_code=404, detail="Account not found")
    # Only GPMC's own default folder is ever deleted; a folder the user picked is theirs.
    if delete_folder and not paths.is_custom(acc):
        import shutil
        shutil.rmtree(paths.default_path(acc), ignore_errors=True)
    db.delete_account(account_id)
    runtime.forget(account_id)
    return {"status": "ok"}
