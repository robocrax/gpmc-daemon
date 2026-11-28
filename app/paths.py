"""Where each account's photos live on disk.

Every account has a stable folder name (``accounts.folder``) that names its Syncthing
share and its default location, ``<GPMC_SYNC_DIR>/<folder>``. The user can point an
account at any other folder instead (``accounts.path``); empty means the default.
"""
from __future__ import annotations

import os

from . import config


class PathError(ValueError):
    """A folder the user picked can't be used. The message is shown in the UI."""


def default_root() -> str:
    """The recommended home for account folders (GPMC_SYNC_DIR)."""
    return str(config.SYNC_DIR)


def default_path(acc: dict) -> str:
    return os.path.join(str(config.SYNC_DIR), acc["folder"])


def account_path(acc: dict) -> str:
    return (acc.get("path") or "").strip() or default_path(acc)


def is_custom(acc: dict) -> bool:
    return bool((acc.get("path") or "").strip())


def _norm(p: str) -> str:
    return os.path.normcase(os.path.realpath(p))


def same(a: str, b: str) -> bool:
    return _norm(a) == _norm(b)


def contains(parent: str, child: str) -> bool:
    """True when ``child`` is ``parent`` or somewhere inside it."""
    np_, nc = _norm(parent), _norm(child)
    try:
        return os.path.commonpath([np_, nc]) == np_
    except ValueError:  # different drives on Windows
        return False


def overlaps(a: str, b: str) -> bool:
    return contains(a, b) or contains(b, a)


def real_home() -> str:
    """The user's real home folder (config.py repoints $HOME at gpmc's cache)."""
    if os.name == "nt":
        return os.environ.get("USERPROFILE", "")
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_dir
    except Exception:
        return ""


def clean(raw: str) -> str:
    """Tidy a typed or pasted path: trim spaces and quotes, expand a leading ~."""
    p = (raw or "").strip().strip('"').strip("'").strip()
    if p == "~" or p.startswith(("~/", "~\\")):
        home = real_home()
        if home:
            p = home + p[1:]
    return p


def _check_basic(p: str) -> tuple[str, str]:
    if not os.path.isabs(p) or (os.name == "nt" and not os.path.splitdrive(p)[0]):
        example = "D:\\Phone photos" if os.name == "nt" else "/mnt/photos/mum"
        raise PathError(f"Enter a full path, for example {example}.")
    p = os.path.normpath(p)
    real = os.path.realpath(p)
    if os.path.dirname(real) == real:
        raise PathError("Pick a folder, not a whole drive.")
    home = real_home()
    if home and same(real, home):
        raise PathError("Pick a folder inside your home folder, not the home folder itself.")
    if overlaps(real, str(config.CONFIG_DIR)):
        raise PathError("That folder holds GPMC's own data. Pick a different one.")
    return p, real


def _make(p: str) -> None:
    if os.path.exists(p) and not os.path.isdir(p):
        raise PathError("That path is a file, not a folder.")
    try:
        os.makedirs(p, exist_ok=True)
    except OSError as exc:
        raise PathError(f"GPMC couldn't create that folder: {exc.strerror or exc}.") from exc


def validate_root(raw: str) -> str:
    """Check a folder chosen to hold new accounts' folders (one subfolder per account)."""
    p, _real = _check_basic(clean(raw) or default_root())
    _make(p)
    return p


def root_for_new() -> str:
    """Where a new account's folder goes: the chosen folder, or the recommended one."""
    from . import db
    return (db.get_setting("photos_root", "") or "").strip() or default_root()


def validate(raw: str, acc: dict, others: list[dict], must_write: bool = True) -> str:
    """Check a folder the user picked for ``acc`` and create it if it's missing.

    Returns the normalised absolute path, or raises PathError. An empty value means
    the account's default folder.
    """
    p = clean(raw)
    if not p:
        p = default_path(acc)
    if not os.path.isabs(p) or (os.name == "nt" and not os.path.splitdrive(p)[0]):
        example = "D:\\Phone photos" if os.name == "nt" else "/mnt/photos/mum"
        raise PathError(f"Enter a full path, for example {example}.")
    p = os.path.normpath(p)
    real = os.path.realpath(p)

    if os.path.dirname(real) == real:
        raise PathError("Pick a folder, not a whole drive.")
    home = real_home()
    if home and same(real, home):
        raise PathError("Pick a folder inside your home folder, not the home folder itself.")
    if overlaps(real, str(config.CONFIG_DIR)):
        raise PathError("That folder holds GPMC's own data. Pick a different one.")
    if contains(real, str(config.SYNC_DIR)):
        raise PathError(f"That folder holds every account's default folder ({config.SYNC_DIR}). "
                        "Pick one folder for this account.")
    for other in others:
        if overlaps(real, account_path(other)):
            who = other.get("label") or other.get("email") or "another account"
            raise PathError(f"That folder overlaps the one used by {who} ({account_path(other)}). "
                            "Each account needs its own folder.")

    if os.path.exists(p) and not os.path.isdir(p):
        raise PathError("That path is a file, not a folder.")
    try:
        os.makedirs(p, exist_ok=True)
    except OSError as exc:
        raise PathError(f"GPMC couldn't create that folder: {exc.strerror or exc}.") from exc
    if must_write:
        probe = os.path.join(p, ".gpmc-write-test")
        try:
            with open(probe, "w", encoding="utf-8") as fh:
                fh.write("ok")
            os.remove(probe)
        except OSError as exc:
            raise PathError("GPMC can't write to that folder, and it needs to so it can remove photos "
                            f"after upload ({exc.strerror or exc}). Check the folder's permissions, "
                            "or turn off Delete after upload.") from exc
    return p
