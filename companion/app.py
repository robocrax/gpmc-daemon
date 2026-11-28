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
import xml.etree.ElementTree as ET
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
    state["port"] = _pick_port(int(os.environ.get("PORT") or state.get("port") or 8580))
    state["st_port"] = _pick_port(int(state.get("st_port") or 8584))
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
    candidates += [EXE_DIR / "syncthing" / name, ROOT / "bin" / name]
    for p in candidates:
        if p.is_file():
            return p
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


def _start_syncthing(st_port: int):
    exe = _syncthing_exe()
    if not exe:
        log.warning("Syncthing not found; Device Sync stays off until it's installed")
        return None, None
    home = ROOT / "syncthing"
    home.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, STNODEFAULTFOLDER="1", STNOUPGRADE="1")
    args = [str(exe), "serve", f"--home={home}", "--no-browser", "--no-restart", "--no-upgrade",
            f"--gui-address=127.0.0.1:{st_port}", f"--log-file={ROOT / 'logs' / 'syncthing.log'}"]
    proc = subprocess.Popen(args, env=env, cwd=str(home), stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW if IS_WIN else 0)
    log.info("Syncthing %s started (pid %s) on port %s", exe, proc.pid, st_port)
    return proc, _kill_with_us(proc)


def _stop_syncthing(proc, st_port: int) -> None:
    if not proc or proc.poll() is not None:
        return
    try:
        import httpx
        key = ET.parse(ROOT / "syncthing" / "config.xml").getroot().findtext("gui/apikey")
        httpx.post(f"http://127.0.0.1:{st_port}/rest/system/shutdown", headers={"X-API-Key": key}, timeout=5)
        proc.wait(timeout=10)
    except Exception:
        proc.terminate()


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
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(232, 165, 74, 255))
    d.ellipse((18, 18, 46, 46), outline=(255, 255, 255, 255), width=6)
    d.rectangle((32, 29, 46, 35), fill=(255, 255, 255, 255))
    return img


def _open_folder(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if IS_WIN:
        os.startfile(path)  # noqa: S606
    else:
        subprocess.Popen(["open" if IS_MAC else "xdg-open", str(path)])


# ---------------------------------------------------------------- main
def main(argv: list[str]) -> int:
    if "--signin" in argv:
        from companion import signin
        return signin.run()

    url = _running_url()
    if url:  # already running: just show it
        if "--background" not in argv and not QUIET:
            webbrowser.open(url)
        return 0

    first_run = not STATE_FILE.exists()
    _setup_logging()
    state = _configure()
    url = f"http://127.0.0.1:{state['port']}"
    log.info("GPMC companion starting: %s (data %s)", url, ROOT)
    if first_run and FROZEN:
        set_autostart(True)

    st_proc, _job = _start_syncthing(state["st_port"])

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
            webbrowser.open(url)

    import pystray

    stopping = threading.Event()

    def quit_app(*_):
        if stopping.is_set():
            return
        stopping.set()
        log.info("Quitting")
        server.should_exit = True
        _stop_syncthing(st_proc, state["st_port"])
        tray.stop()

    menu = pystray.Menu(
        pystray.MenuItem("Open GPMC", open_ui, default=True),
        pystray.MenuItem("Open photos folder", lambda *_: _open_folder(Path(app_config.SYNC_DIR))),
        pystray.MenuItem("Start when I sign in", lambda *_: set_autostart(not autostart_enabled()),
                         checked=lambda _i: autostart_enabled()),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(f"Version {app_config.VERSION}", None, enabled=False),
        pystray.MenuItem("Quit GPMC", quit_app),
    )
    tray = pystray.Icon(APP, _icon_image(), "GPMC: photo backup", menu)

    def after_start(icon) -> None:
        icon.visible = True
        if not wait_ready():
            log.error("Web app did not answer on %s", url)
            if not QUIET:
                icon.notify(f"GPMC couldn't start. The log is in {ROOT / 'logs'}.", APP)
            return
        if "--background" not in argv or first_run:
            open_ui()
        if first_run and not QUIET:
            icon.notify("GPMC is running. Find it by the clock.", APP)

    if os.environ.get("GPMC_STOP_FILE"):  # tests: quit when this file appears
        stop_file = Path(os.environ["GPMC_STOP_FILE"])

        def watch_stop() -> None:
            while not stopping.is_set():
                if stop_file.exists():
                    quit_app()
                    return
                time.sleep(0.3)
        threading.Thread(target=watch_stop, daemon=True).start()

    tray.run(setup=after_start)  # blocks until quit_app()
    server.should_exit = True
    _stop_syncthing(st_proc, state["st_port"])
    return 0
