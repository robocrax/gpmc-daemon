"""Run the companion's sign-in window and turn its token into an account.

Only the companion offers this: it sets GPMC_SIGNIN_CMD (a JSON list, the
command that opens the window) because only it runs on the computer the user
is sitting at. A plain server never sets it, so it never pops a window up on a
machine nobody is looking at.

One sign-in runs at a time. The browser starts it, then polls its state:

    waiting -> connecting -> done | error
    waiting -> cancelled
"""
from __future__ import annotations

import json
import logging
import secrets
import subprocess
import sys
import threading
import time
from typing import Callable

from . import config

log = logging.getLogger("gpmc.signin")

_lock = threading.Lock()
_jobs: dict[str, dict] = {}
_current: dict = {}  # {"id": ..., "proc": Popen}
_KEEP_SEC = 10 * 60


def command() -> list[str]:
    raw = config.SIGNIN_CMD
    if not raw:
        return []
    try:
        cmd = json.loads(raw)
    except ValueError:
        return []
    return [str(c) for c in cmd] if isinstance(cmd, list) and cmd else []


def available() -> bool:
    return bool(command())


def _prune() -> None:
    now = time.time()
    for jid in [j for j, v in _jobs.items() if v["state"] not in ("waiting", "connecting")
                and now - v["updated"] > _KEEP_SEC]:
        _jobs.pop(jid, None)


def _set(jid: str, **kw) -> None:
    with _lock:
        if jid in _jobs:
            _jobs[jid].update(kw, updated=time.time())


def get(jid: str) -> dict | None:
    with _lock:
        job = _jobs.get(jid)
        return {k: v for k, v in job.items() if k != "updated"} if job else None


def running() -> str | None:
    with _lock:
        jid = _current.get("id")
        if jid and _jobs.get(jid, {}).get("state") in ("waiting", "connecting"):
            return jid
    return None


def start(connect: Callable[[str], dict]) -> str:
    """Open the window. `connect(oauth_token)` makes the account and returns the API result."""
    cmd = command()
    if not cmd:
        raise RuntimeError("The sign-in window is only available in the GPMC companion app.")
    with _lock:
        _prune()
        jid = secrets.token_urlsafe(9)
        _jobs[jid] = {"id": jid, "state": "waiting", "result": None, "error": "", "updated": time.time()}
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                creationflags=flags)
        _current.update(id=jid, proc=proc)
    threading.Thread(target=_wait, args=(jid, proc, connect), name="signin", daemon=True).start()
    return jid


def cancel(jid: str) -> bool:
    with _lock:
        if _current.get("id") != jid:
            return False
        proc = _current.get("proc")
        state = _jobs.get(jid, {}).get("state")
    if state == "waiting" and proc and proc.poll() is None:
        proc.terminate()
        return True
    return False


def _wait(jid: str, proc: subprocess.Popen, connect: Callable[[str], dict]) -> None:
    reply: dict = {}
    try:
        for line in proc.stdout:
            line = line.strip()
            if line.startswith("{"):
                try:
                    reply = json.loads(line)
                except ValueError:
                    pass
        proc.wait()
    except Exception as exc:  # pragma: no cover
        log.warning("sign-in window failed: %s", exc)

    token = reply.get("oauth_token", "")
    if not token:
        if reply.get("error"):
            _set(jid, state="error", error=reply["error"])
        else:
            _set(jid, state="cancelled")
        return
    _set(jid, state="connecting")
    try:
        _set(jid, state="done", result=connect(token))
    except Exception as exc:
        detail = getattr(exc, "detail", None) or str(exc)
        _set(jid, state="error", error=str(detail))
