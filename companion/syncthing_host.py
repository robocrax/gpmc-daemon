"""The companion's own, private copy of Syncthing.

It never touches a Syncthing the user already runs:

* its own home folder (config, keys, database) under the companion's data folder;
* its own GUI/API port on 127.0.0.1;
* its own sync port: 22000 when free, otherwise the next free one, re-checked at
  every start, so a Syncthing started later on 22000 isn't blocked either;
* it is found and stopped by its home folder and API key, never by process name.

Other Syncthing processes on the computer are only *detected*, to tell the user
GPMC is running a separate copy beside theirs.
"""
from __future__ import annotations

import logging
import os
import socket
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

log = logging.getLogger("gpmc.syncthing")

IS_WIN, IS_MAC = sys.platform == "win32", sys.platform == "darwin"
SYNC_PORT = 22000
RELAYS = "dynamic+https://relays.syncthing.net/endpoint"
_NOWINDOW = subprocess.CREATE_NO_WINDOW if IS_WIN else 0


def _tcp_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("0.0.0.0", port))
            return True
        except OSError:
            return False


def _udp_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.bind(("0.0.0.0", port))
            return True
        except OSError:
            return False


def pick_sync_port(preferred: int | None) -> int:
    """The sync (TCP + QUIC/UDP) port: the saved one if still free, else 22000, else the next free."""
    for port in [p for p in (preferred, SYNC_PORT) if p] + list(range(SYNC_PORT + 1, SYNC_PORT + 200)):
        if _tcp_free(port) and _udp_free(port):
            return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("0.0.0.0", 0))
        return s.getsockname()[1]


def other_instances() -> list[int]:
    """PIDs of Syncthing processes already running (the user's own). Ours isn't started yet."""
    try:
        if IS_WIN:
            out = subprocess.run(["tasklist", "/FO", "CSV", "/NH", "/FI", "IMAGENAME eq syncthing.exe"],
                                 capture_output=True, text=True, timeout=10, creationflags=_NOWINDOW).stdout
            pids = []
            for line in out.splitlines():
                parts = [p.strip('"') for p in line.split('","')]
                if len(parts) > 1 and parts[0].lower() == "syncthing.exe" and parts[1].isdigit():
                    pids.append(int(parts[1]))
            return pids
        out = subprocess.run(["pgrep", "-x", "syncthing"], capture_output=True, text=True, timeout=10).stdout
        return [int(p) for p in out.split() if p.isdigit()]
    except Exception:
        return []


def _set(parent: ET.Element, tag: str, value: str) -> None:
    el = parent.find(tag)
    if el is None:
        el = ET.SubElement(parent, tag)
    el.text = value


def configure(exe: Path, home: Path, gui_port: int, sync_port: int, device_name: str) -> None:
    """Create Syncthing's config on first run, then pin our ports and private defaults."""
    cfg_file = home / "config.xml"
    if not cfg_file.is_file():
        home.mkdir(parents=True, exist_ok=True)
        subprocess.run([str(exe), "generate", f"--home={home}", "--no-port-probing"], check=True,
                       capture_output=True, timeout=60, creationflags=_NOWINDOW,
                       env=dict(os.environ, STNODEFAULTFOLDER="1"))
        first = True
    else:
        first = False

    tree = ET.parse(cfg_file)
    root = tree.getroot()
    gui = root.find("gui")
    _set(gui, "address", f"127.0.0.1:{gui_port}")
    gui.set("tls", "false")

    opts = root.find("options")
    for el in opts.findall("listenAddress"):
        opts.remove(el)
    for addr in (f"tcp://0.0.0.0:{sync_port}", f"quic://0.0.0.0:{sync_port}", RELAYS):
        ET.SubElement(opts, "listenAddress").text = addr
    _set(opts, "startBrowser", "false")
    _set(opts, "autoUpgradeIntervalH", "0")
    _set(opts, "urAccepted", "-1")          # no usage reporting, and no prompt about it
    _set(opts, "crashReportingEnabled", "false")

    if os.environ.get("GPMC_SYNCTHING_OFFLINE"):  # tests: stay on this computer
        for el in opts.findall("listenAddress"):
            if not el.text.startswith("tcp://"):
                opts.remove(el)
        for tag in ("globalAnnounceEnabled", "localAnnounceEnabled", "relaysEnabled", "natEnabled"):
            _set(opts, tag, "false")

    if first:
        # Name our own device so phones show "GPMC on <computer>", not the bare hostname.
        for dev in root.findall("device"):
            dev.set("name", device_name)
            break
    tree.write(cfg_file, encoding="utf-8", xml_declaration=False)


class Host:
    """Starts and stops the private Syncthing."""

    def __init__(self, exe: Path, home: Path, log_file: Path):
        self.exe, self.home, self.log_file = exe, home, log_file
        self.proc: subprocess.Popen | None = None
        self.gui_port = 0

    def stop_leftover(self, old_gui_port: int | None) -> None:
        """A copy of *our* Syncthing left running by a crash (Macs have no job objects): stop it.

        It's recognised by our own API key on the port we last used, so another
        Syncthing is never touched.
        """
        cfg = self.home / "config.xml"
        if not old_gui_port or not cfg.is_file():
            return
        try:
            import httpx
            key = ET.parse(cfg).getroot().findtext("gui/apikey")
            base = f"http://127.0.0.1:{old_gui_port}"
            r = httpx.get(f"{base}/rest/system/status", headers={"X-API-Key": key}, timeout=3)
            if r.status_code == 200:
                log.info("Stopping GPMC's own Syncthing left over from last time")
                httpx.post(f"{base}/rest/system/shutdown", headers={"X-API-Key": key}, timeout=5)
                import time
                time.sleep(3)
        except Exception:
            pass

    def start(self, gui_port: int, sync_port: int, device_name: str, keep_alive=None) -> subprocess.Popen:
        configure(self.exe, self.home, gui_port, sync_port, device_name)
        self.gui_port = gui_port
        env = dict(os.environ, STNODEFAULTFOLDER="1", STNOUPGRADE="1")
        args = [str(self.exe), "serve", f"--home={self.home}", "--no-browser", "--no-restart", "--no-upgrade",
                f"--gui-address=127.0.0.1:{gui_port}", f"--log-file={self.log_file}"]
        self.proc = subprocess.Popen(args, env=env, cwd=str(self.home), stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     creationflags=_NOWINDOW)
        if keep_alive:
            keep_alive(self.proc)
        log.info("Private Syncthing started (pid %s): GUI 127.0.0.1:%s, sync port %s",
                 self.proc.pid, gui_port, sync_port)
        return self.proc

    def stop(self) -> None:
        proc = self.proc
        if not proc or proc.poll() is not None:
            return
        try:
            import httpx
            key = ET.parse(self.home / "config.xml").getroot().findtext("gui/apikey")
            httpx.post(f"http://127.0.0.1:{self.gui_port}/rest/system/shutdown",
                       headers={"X-API-Key": key}, timeout=5)
            proc.wait(timeout=15)
        except Exception:
            proc.terminate()
