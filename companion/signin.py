"""The easy sign-in window.

Opens Google's own sign-in page (accounts.google.com/EmbeddedSetup) in a small
window. When the user has signed in and tapped "I agree", Google sets an
`oauth_token` cookie; this window reads it straight from its own cookie store,
closes, and prints one JSON line on stdout for the companion to pick up:

    {"oauth_token": "..."}     signed in
    {"cancelled": true}        the user closed the window
    {"error": "..."}           something went wrong

The window is private: it keeps no cookies or history after it closes, so the
next sign-in starts clean and can use a different Google account. Nothing is
sent anywhere except to Google; the token goes back to the companion over the
pipe and the companion exchanges it with Google directly.

    python -m companion --signin
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time

SIGNIN_URL = os.environ.get("GPMC_SIGNIN_URL", "https://accounts.google.com/EmbeddedSetup")
COOKIE = "oauth_token"
TIMEOUT_SEC = 15 * 60


def _emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def _find_token(window) -> str:
    try:
        jar = window.get_cookies() or []
    except Exception:
        return ""
    for cookie in jar:
        morsel = cookie.get(COOKIE) if hasattr(cookie, "get") else None
        if morsel is not None and morsel.value:
            return morsel.value
    return ""


def run(title: str = "Sign in to Google · GPMC") -> int:
    try:
        import webview
    except Exception as exc:  # pragma: no cover - packaging problem
        _emit({"error": f"The sign-in window isn't available on this computer ({exc})."})
        return 3

    window = webview.create_window(title, SIGNIN_URL, width=480, height=760, min_size=(380, 560),
                                   text_select=True)
    found: dict[str, str] = {}
    closed = threading.Event()
    window.events.closed += closed.set

    def watch() -> None:
        end = time.time() + TIMEOUT_SEC
        while not closed.is_set() and time.time() < end:
            token = _find_token(window)
            if token:
                found["token"] = token
                window.destroy()
                return
            closed.wait(0.5)
        if not closed.is_set():
            found["timeout"] = "1"
            window.destroy()

    try:
        webview.start(watch, private_mode=True)
    except Exception as exc:
        _emit({"error": f"The sign-in window couldn't open: {exc}"})
        return 3

    if found.get("token"):
        _emit({COOKIE: found["token"]})
        return 0
    if found.get("timeout"):
        _emit({"error": "The sign-in window timed out. Open it again when you're ready."})
        return 4
    _emit({"cancelled": True})
    return 2


if __name__ == "__main__":
    sys.exit(run())
