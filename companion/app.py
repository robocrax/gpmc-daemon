"""The GPMC companion: GPMC running in the background on your own computer.

It runs the GPMC web app on this computer only (127.0.0.1), with a tray icon
(Windows) or menu-bar icon (macOS), and opens the dashboard in your browser.
It also runs a private copy of Syncthing when one is available, and offers
Google's sign-in in its own window so connecting an account needs no
developer tools.

Your photos never leave your devices except to go to Google: phone ->
this computer (Syncthing) -> Google Photos (gpmc).

    python -m companion               start (or, if already running, open the dashboard)
    python -m companion --background  start without opening the browser (used at sign-in)
    python -m companion --signin      just the sign-in window (the companion runs this itself)
    python -m companion --quit        ask a running companion to exit (used by the installer)

Right-click the tray icon -> Photos location to choose where each account's photos land.

Data lives in (override with GPMC_DATA_DIR):
    Windows  %LOCALAPPDATA%\\GPMC
    macOS    ~/Library/Application Support/GPMC
    Linux    ~/.local/share/gpmc
with config/ (accounts, settings), photos/ (one folder per account),
syncthing/ (Syncthing's config and database) and logs/.
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

APP = "GPMC"
FROZEN = getattr(sys, "frozen", False)
IS_WIN, IS_MAC = sys.platform == "win32", sys.platform == "darwin"
REPO = Path(__file__).resolve().parent.parent
EXE_DIR = Path(sys.executable).parent if FROZEN else REPO


def _data_root() -> Path:
    if os.environ.get("GPMC_DATA_DIR"):
        return Path(os.environ["GPMC_DATA_DIR"])
    if IS_WIN:
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / APP
    if IS_MAC:
        return Path.home() / "Library" / "Application Support" / APP
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "gpmc"


ROOT = _data_root()
STATE_FILE = ROOT / "companion.json"
QUIET = bool(os.environ.get("GPMC_QUIET"))  # tests: no browser, no notifications
# GPMC opens as "GPMC Sync" on the website, which shows this computer's dashboard in place.
# Set GPMC_SITE_URL to "" to open the dashboard straight from 127.0.0.1 instead.
SITE_URL = os.environ.get("GPMC_SITE_URL", "https://googlephotos.robocrax.com/")

log = logging.getLogger("gpmc.companion")


# ---------------------------------------------------------------- commands
def _python(console: bool) -> str:
    """The Python to run: python.exe for piped child processes, pythonw.exe for background ones."""
    exe = Path(sys.executable)
    if IS_WIN:
        want = "python.exe" if console else "pythonw.exe"
        if (exe.parent / want).is_file():
            return str(exe.parent / want)
    return str(exe)


def self_command(*args: str, console: bool = False) -> list[str]:
    if FROZEN:
        return [sys.executable, *args]
    return [_python(console), str(REPO / "companion" / "__main__.py"), *args]


# ---------------------------------------------------------------- setup
def _setup_logging() -> None:
    logs = ROOT / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(logs / "gpmc.log", maxBytes=2_000_000,
                                                   backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # pythonw / a windowed build has no console: give stray prints somewhere to go.
    if sys.stdout is None or sys.stderr is None:
        stream = open(logs / "console.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or stream
        sys.stderr = sys.stderr or stream


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _pick_port(preferred: int) -> int:
    if preferred and _port_free(preferred):
        return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _site_or_local(local_url: str) -> str:
    """GPMC Sync on the website (it finds this companion and shows its dashboard), or the
    local dashboard when the website can't be reached, e.g. offline."""
    if not SITE_URL:
        return local_url
    port = local_url.rstrip("/").rsplit(":", 1)[-1]
    try:
        import httpx
        httpx.head(SITE_URL, timeout=4, follow_redirects=True).raise_for_status()
    except Exception:
        log.info("website unreachable; opening the dashboard locally")
        return local_url
    sep = "&" if "?" in SITE_URL else "?"
    return f"{SITE_URL}{sep}companion={port}"


def _running_url() -> str | None:
    """The dashboard URL of a companion that is already running, if any."""
    port = _load_state().get("port")
    if not port:
        return None
    try:
        import httpx
        r = httpx.get(f"http://127.0.0.1:{port}/api/session", timeout=2)
        if r.status_code == 200 and r.json().get("companion"):
            return f"http://127.0.0.1:{port}"
    except Exception:
        pass
    return None


def _configure() -> dict:
    """Choose ports and folders and hand them to the GPMC app through its env vars."""
    state = _load_state()
    from companion.syncthing_host import Host
    Host(None, ROOT / "syncthing", ROOT / "logs" / "syncthing.log").stop_leftover(state.get("st_port"))
    state["port"] = _pick_port(int(os.environ.get("PORT") or state.get("port") or 8580))
    state["st_port"] = _pick_port(int(state.get("st_port") or 8584))
    from companion import syncthing_host
    state["st_sync_port"] = syncthing_host.pick_sync_port(state.get("st_sync_port"))
    others = syncthing_host.other_instances()
    if others:
        log.info("Another Syncthing is already running (pid %s); GPMC runs its own copy beside it "
                 "on separate ports and leaves it alone", ", ".join(map(str, others)))
    ROOT.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")

    st_url = f"http://127.0.0.1:{state['st_port']}"
    os.environ.update({
        "HOST": "127.0.0.1",
        "PORT": str(state["port"]),
        "GPMC_COMPANION": "1",
        "GPMC_CONFIG_DIR": str(ROOT / "config"),
        "GPMC_SYNC_DIR": str(ROOT / "photos"),
        "GPMC_SYNCTHING_CONFIG": str(ROOT / "syncthing" / "config.xml"),
        "GPMC_SYNCTHING_URL": st_url,
        "GPMC_SYNCTHING_GUI_URL": st_url,
        "GPMC_SIGNIN_CMD": json.dumps(self_command("--signin", console=True)),
        "GPMC_OTHER_SYNCTHING": "1" if others else "",
    })
    return state


# ---------------------------------------------------------------- Syncthing
def _syncthing_exe() -> Path | None:
    name = "syncthing.exe" if IS_WIN else "syncthing"
    candidates = []
    if os.environ.get("GPMC_SYNCTHING_EXE") == "none":  # tests: no Syncthing
        return None
    if os.environ.get("GPMC_SYNCTHING_EXE"):
        candidates.append(Path(os.environ["GPMC_SYNCTHING_EXE"]))
    candidates += [EXE_DIR / "syncthing" / name,
                   EXE_DIR.parent / "Resources" / "syncthing" / name,  # inside GPMC.app on a Mac
                   ROOT / "bin" / name]
    for p in candidates:
        if p.is_file():
            return p
    if FROZEN:  # the installed app only runs the copy it ships with
        return None
    found = shutil.which("syncthing")
    return Path(found) if found else None


def _kill_with_us(proc: subprocess.Popen):
    """Windows: tie the child to a job object that closes (killing it) when we exit, even on a crash."""
    if not IS_WIN:
        return None
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
                    ("c", ctypes.c_size_t), ("d", ctypes.c_size_t), ("e", wintypes.DWORD),
                    ("f", ctypes.c_size_t), ("g", wintypes.DWORD), ("h", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("Io", ctypes.c_uint64 * 6), ("i", ctypes.c_size_t),
                    ("j", ctypes.c_size_t), ("k", ctypes.c_size_t), ("l", ctypes.c_size_t)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = k32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = Extended()
    info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
    k32.AssignProcessToJobObject(job, int(proc._handle))
    return job  # keep a reference for the life of the process


def _start_syncthing(state: dict):
    """Start the private Syncthing. Returns (Host or None, job handle)."""
    from companion.syncthing_host import Host
    exe = _syncthing_exe()
    if not exe:
        log.warning("Syncthing not found; Device Sync stays off until it's installed")
        return None, None
    host = Host(exe, ROOT / "syncthing", ROOT / "logs" / "syncthing.log")
    jobs = []
    try:
        host.start(state["st_port"], state["st_sync_port"], f"GPMC on {socket.gethostname()}",
                   keep_alive=lambda proc: jobs.append(_kill_with_us(proc)))
    except Exception as exc:
        log.error("Syncthing couldn't start: %s", exc)
        return None, None
    return host, jobs


# ---------------------------------------------------------------- start at sign-in
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
MAC_AGENT = Path.home() / "Library" / "LaunchAgents" / "com.robocrax.gpmc.plist"
XDG_AUTOSTART = Path.home() / ".config" / "autostart" / "gpmc.desktop"


def autostart_enabled() -> bool:
    if IS_WIN:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                return bool(winreg.QueryValueEx(k, APP)[0])
        except OSError:
            return False
    return (MAC_AGENT if IS_MAC else XDG_AUTOSTART).is_file()


def set_autostart(on: bool) -> None:
    cmd = self_command("--background")
    if IS_WIN:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, subprocess.list2cmdline(cmd))
            else:
                try:
                    winreg.DeleteValue(k, APP)
                except OSError:
                    pass
        return
    target = MAC_AGENT if IS_MAC else XDG_AUTOSTART
    if not on:
        target.unlink(missing_ok=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    if IS_MAC:
        import plistlib
        target.write_bytes(plistlib.dumps({"Label": "com.robocrax.gpmc", "ProgramArguments": cmd,
                                           "RunAtLoad": True, "ProcessType": "Interactive"}))
    else:
        target.write_text("[Desktop Entry]\nType=Application\nName=GPMC\n"
                          f"Exec={' '.join(cmd)}\nX-GNOME-Autostart-enabled=true\n", encoding="utf-8")


# ---------------------------------------------------------------- tray
def _icon_image():
    from PIL import Image, ImageDraw
    ico = Path(getattr(sys, "_MEIPASS", EXE_DIR)) / "gpmc.ico"
    if ico.is_file():
        try:
            return Image.open(ico)
        except Exception:
            pass
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(232, 165, 74, 255))
    d.ellipse((18, 18, 46, 46), outline=(255, 255, 255, 255), width=6)
    d.rectangle((32, 29, 46, 35), fill=(255, 255, 255, 255))
    return img


def _safe_notify(icon, msg: str) -> None:
    try:
        icon.notify(msg, APP)
    except Exception:
        log.info("notification: %s", msg)


def _open_folder(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if IS_WIN:
        os.startfile(path)  # noqa: S606
    else:
        subprocess.Popen(["open" if IS_MAC else "xdg-open", str(path)])


def _pick_folder_mac(title: str, initial: str) -> str:
    def q(text: str) -> str:
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
    script = f"POSIX path of (choose folder with prompt {q(title)}"
    if initial and os.path.isdir(initial):
        script += f" default location (POSIX file {q(initial)})"
    script += ")"
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""   # 1 = cancelled


def pick_folder_dialog(title: str, initial: str) -> int:
    """`--pick-folder`: show the system folder picker and print {"path": ...} (empty if cancelled)."""
    path = ""
    if IS_MAC:
        path = _pick_folder_mac(title, initial)
        sys.stdout.write(json.dumps({"path": os.path.normpath(path) if path else ""}) + "\n")
        return 0
    try:
        import tkinter
        from tkinter import filedialog
        root = tkinter.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askdirectory(parent=root, title=title, initialdir=initial or None,
                                       mustexist=False) or ""
        root.destroy()
    except Exception as exc:
        sys.stdout.write(json.dumps({"path": "", "error": str(exc)}) + "\n")
        return 1
    sys.stdout.write(json.dumps({"path": os.path.normpath(path) if path else ""}) + "\n")
    return 0


def _ask_folder(title: str, initial: str) -> str:
    """Run the folder picker in its own process (Tk wants its own main thread)."""
    cmd = self_command("--pick-folder", title, initial or "", console=True)
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=30 * 60,
                             creationflags=subprocess.CREATE_NO_WINDOW if IS_WIN else 0).stdout
        for line in out.splitlines():
            if line.startswith("{"):
                return json.loads(line).get("path", "")
    except Exception as exc:
        log.warning("folder picker failed: %s", exc)
    return ""


class PhotoLocations:
    """Tray actions for where each account's photos land (calls into the app in-process)."""

    def __init__(self, notify):
        self.notify = notify
        self.busy = threading.Lock()

    @staticmethod
    def _name(acc: dict) -> str:
        return acc.get("label") or acc["email"]

    def items(self):
        import pystray
        from app import db, paths
        accounts = db.list_accounts()
        out = []
        if not accounts:
            out.append(pystray.MenuItem("Connect a Google account first", None, enabled=False))
        for acc in accounts:
            where = paths.account_path(acc)
            mark = "" if paths.is_custom(acc) else " (recommended)"
            out.append(pystray.MenuItem(f"{self._name(acc)}: {where}{mark}",
                                        self._account_action(acc["id"])))
        out.append(pystray.Menu.SEPARATOR)
        root = db.get_setting("photos_root", "")
        out.append(pystray.MenuItem(f"New accounts: {root or paths.default_root()}"
                                    f"{'' if root else ' (recommended)'}", self._choose_root))
        if root:
            out.append(pystray.MenuItem("New accounts: use the recommended folder", self._reset_root))
        if any(paths.is_custom(a) for a in accounts):
            out.append(pystray.MenuItem("Move every account back to its recommended folder", self._reset_all))
        return out

    def _account_action(self, account_id: int):
        return lambda *_: threading.Thread(target=self._choose_account, args=(account_id,), daemon=True).start()

    def _choose_account(self, account_id: int) -> None:
        from app import db, paths
        acc = db.get_account(account_id)
        if not acc or not self.busy.acquire(blocking=False):
            return
        try:
            chosen = _ask_folder(f"Where should {self._name(acc)}'s photos go?", paths.account_path(acc))
            if chosen:
                self._apply(acc, chosen)
        finally:
            self.busy.release()

    def _apply(self, acc: dict, path: str) -> None:
        from app.routes.accounts import _change_path
        try:
            moved = _change_path(acc, path, bool(acc.get("delete_after")))
        except Exception as exc:
            self.notify(f"Couldn't use that folder: {getattr(exc, 'detail', None) or exc}")
            return
        if moved is None:
            return
        msg = f"{self._name(acc)}'s photos now go to {moved['path']}."
        if moved.get("left_behind"):
            msg += f" {moved['left_behind']} file(s) are still waiting in the old folder."
        if moved.get("warning"):
            msg += " " + moved["warning"]
        self.notify(msg)

    def _choose_root(self, *_):
        threading.Thread(target=self._choose_root_now, daemon=True).start()

    def _choose_root_now(self) -> None:
        from app import db, paths
        if not self.busy.acquire(blocking=False):
            return
        try:
            chosen = _ask_folder("Where should new accounts keep their photos?",
                                 db.get_setting("photos_root", "") or paths.default_root())
            if not chosen:
                return
            try:
                root = paths.validate_root(chosen)
            except paths.PathError as exc:
                self.notify(f"Couldn't use that folder: {exc}")
                return
            db.set_setting("photos_root", "" if paths.same(root, paths.default_root()) else root)
            self.notify(f"New accounts will keep their photos in {root}.")
        finally:
            self.busy.release()

    def _reset_root(self, *_):
        from app import db
        db.set_setting("photos_root", "")
        self.notify("New accounts will use the recommended folder.")

    def _reset_all(self, *_):
        def run():
            from app import db, paths
            for acc in db.list_accounts():
                if paths.is_custom(acc):
                    self._apply(acc, paths.default_path(acc))
        threading.Thread(target=run, daemon=True).start()


# ---------------------------------------------------------------- main
QUIT_FLAG = ROOT / "quit.flag"


def request_quit(timeout: float = 20) -> int:
    """`--quit` (used by the installer): ask a running companion to exit and wait for it."""
    if not _running_url():
        return 0
    QUIT_FLAG.parent.mkdir(parents=True, exist_ok=True)
    QUIT_FLAG.write_text("quit", encoding="utf-8")
    end = time.time() + timeout
    while time.time() < end and _running_url():
        time.sleep(0.3)
    time.sleep(1)  # let it release its files
    return 0


def main(argv: list[str]) -> int:
    if "--signin" in argv:
        from companion import signin
        return signin.run()
    if "--pick-folder" in argv:
        rest = argv[argv.index("--pick-folder") + 1:]
        return pick_folder_dialog(rest[0] if rest else "Choose a folder", rest[1] if len(rest) > 1 else "")
    if "--quit" in argv:
        return request_quit()

    url = _running_url()
    if url:  # already running: just show it
        if "--background" not in argv and not QUIET:
            webbrowser.open(_site_or_local(url))
        return 0

    first_run = not STATE_FILE.exists()
    _setup_logging()
    QUIT_FLAG.unlink(missing_ok=True)
    state = _configure()
    from app import config as _cfg
    # Started as a newer version than last time: an update just finished.
    updated = bool(state.get("version")) and state.get("version") != _cfg.VERSION
    if state.get("version") != _cfg.VERSION:
        state["version"] = _cfg.VERSION
        STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
    url = f"http://127.0.0.1:{state['port']}"
    log.info("GPMC companion starting: %s (data %s)", url, ROOT)
    # A portable copy turns on start-at-sign-in the first time; the installer asks instead.
    installed = any(EXE_DIR.glob("unins*.exe"))
    if first_run and FROZEN and not installed and not os.environ.get("GPMC_NO_AUTOSTART"):
        set_autostart(True)

    st_host, _jobs = _start_syncthing(state)

    # gpmc registers a SIGINT handler at import time, which only works on the main
    # thread, so import the app here before the server thread starts.
    import uvicorn
    from app.main import app as web_app
    from app import config as app_config

    server = uvicorn.Server(uvicorn.Config(web_app, host="127.0.0.1", port=state["port"],
                                           log_config=None, access_log=False))
    threading.Thread(target=server.run, name="web", daemon=True).start()

    def wait_ready(timeout: float = 30) -> bool:
        import httpx
        end = time.time() + timeout
        while time.time() < end:
            try:
                if httpx.get(url + "/api/health", timeout=2).status_code == 200:
                    return True
            except Exception:
                pass
            time.sleep(0.25)
        return False

    def open_ui(*_):
        if not QUIET:
            webbrowser.open(_site_or_local(url))

    def open_local(*_):
        if not QUIET:
            webbrowser.open(url)

    import pystray

    stopping = threading.Event()

    def notify(msg: str) -> None:
        log.info("tray: %s", msg)
        if not QUIET:
            try:
                tray.notify(msg, APP)
            except Exception:
                pass
        try:
            tray.update_menu()
        except Exception:
            pass

    def quit_app(*_):
        if stopping.is_set():
            return
        stopping.set()
        log.info("Quitting")
        server.should_exit = True
        if st_host:
            st_host.stop()
        tray.stop()

    locations = PhotoLocations(notify)

    from app import updater

    def update_ready(version: str) -> None:
        if updater.status()["self_install"]:
            notify(f"GPMC {version} is ready. Right-click GPMC and choose Update to install it.")
        else:
            notify(f"GPMC {version} is available. Right-click GPMC and choose Download.")

    updater.listeners.append(update_ready)

    def update_label(_item=None) -> str:
        st = updater.status()
        return f"Update to {st['latest']}" if st["self_install"] else f"Download GPMC {st['latest']}"

    def update_visible(_item=None) -> bool:
        return updater.status()["available"]

    def do_update(*_):
        st = updater.status()
        if st["can_install"]:
            if updater.install():
                notify(f"Updating to GPMC {st['latest']}. GPMC will close and reopen by itself.")
        elif not QUIET:
            webbrowser.open(st["download_url"] or st["notes_url"])

    def menu_items():
        return (
            pystray.MenuItem("Open GPMC", open_ui, default=True),
            pystray.MenuItem("Open GPMC on this computer only", open_local),
            pystray.MenuItem("Photos location", pystray.Menu(locations.items)),
            pystray.MenuItem("Open photos folder", lambda *_: _open_folder(Path(app_config.SYNC_DIR))),
            pystray.MenuItem("Start when I sign in", lambda *_: set_autostart(not autostart_enabled()),
                             checked=lambda _i: autostart_enabled()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(update_label, do_update, visible=update_visible),
            pystray.MenuItem(f"Version {app_config.VERSION}", None, enabled=False),
            pystray.MenuItem("Quit GPMC", quit_app),
        )

    tray = pystray.Icon(APP, _icon_image(), "GPMC: photo backup", pystray.Menu(menu_items))

    def after_start(icon) -> None:
        icon.visible = True
        if not wait_ready():
            log.error("Web app did not answer on %s", url)
            if not QUIET:
                _safe_notify(icon, f"GPMC couldn't start. The log is in {ROOT / 'logs'}.")
            return
        if "--background" not in argv or first_run:
            open_ui()
        if updated and not QUIET:
            _safe_notify(icon, f"GPMC updated to {app_config.VERSION}.")
        if first_run and not QUIET:
            _safe_notify(icon, "GPMC is running. Click its icon in the menu bar for options." if IS_MAC
                         else "GPMC is running. Right-click its icon by the clock for options.")

    def housekeeping() -> None:
        stop_files = [QUIT_FLAG] + ([Path(os.environ["GPMC_STOP_FILE"])] if os.environ.get("GPMC_STOP_FILE") else [])
        tick = 0
        while not stopping.is_set():
            if any(f.exists() for f in stop_files):
                QUIT_FLAG.unlink(missing_ok=True)
                quit_app()
                return
            tick += 1
            if tick % 50 == 0:  # every ~15 s: pick up accounts added in the dashboard
                try:
                    tray.update_menu()
                except Exception:
                    pass
            time.sleep(0.3)

    threading.Thread(target=housekeeping, name="housekeeping", daemon=True).start()
    tray.run(setup=after_start)  # blocks until quit_app()
    server.should_exit = True
    if st_host:
        st_host.stop()
    return 0
