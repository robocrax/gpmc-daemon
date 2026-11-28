# GPMC Daemon

**Full-quality Google Photos backup that stays on your own devices.** Your phone's
camera roll syncs to your computer, and GPMC uploads it to Google Photos in
original quality, automatically. Built on the reverse-engineered mobile API via
[gpmc](https://github.com/xob0t/gpmc), so uploads aren't compressed the way the
official Library API forces.

> **Where GPMC is going.** GPMC is becoming a web app at
> **[googlephotos.robocrax.com](https://googlephotos.robocrax.com)** plus a small
> companion app that runs in the background on your PC or Mac. The web app is
> only the dashboard: the companion signs you in to Google, runs Syncthing and
> does the uploads on your computer. **Your photos never pass through RoboCrax:**
> they go from your phone to your computer and from there straight to Google.
> The companion has a Windows installer; the Mac version runs from source for now.

![Dashboard](docs/dashboard.png)

---

## Why

Google Photos stopped offering free unlimited storage, and third-party apps that
use the official API can only touch photos *they* created — and they get
downscaled. GPMC uses the same API the Android app does, so **you** back up
**your own** photos at **full resolution**, on hardware you control.

```text
  📱 your phone  ──Syncthing──▶  💻 your computer  ──gpmc──▶  ☁️ Google Photos
   camera roll                   GPMC companion              original quality

  🌐 googlephotos.robocrax.com: the dashboard, talking to your companion locally
```

## Features

- **One-click-ish login** — sign in to Google once, paste a single cookie value, and GPMC builds the upload credential for you. No `adb`, no mitmproxy, no rooted phone. Scan a QR to do the sign-in from your phone.
- **Multiple accounts** — back up the whole family; each account is an independent lane with its own folder and schedule.
- **Your folders** — point each account at any folder on your computer (`D:\Phone photos`, a NAS share); its Syncthing share moves with it.
- **Live dashboard** — real photo thumbnails of what's queued, per-file upload progress, countdown to the next run.
- **Private by design** — no GPMC service and no account to create. Photos go device → Google only.
- **Phone camera auto-upload** — pairs with Syncthing so new photos flow in by themselves.
- **Sensible defaults** — skips files already in your account (hash check), optional delete-after-upload to reclaim space, per-folder albums, storage-saver or original quality, retries, and webhook/heartbeat notifications.

---

## Quick start

**Explainer:** https://googlephotos.robocrax.com

**The companion (recommended).**

- **Windows 10 / 11:** download **GPMC-Setup.exe** from the
  [latest release](https://github.com/robocrax/gpmc-daemon/releases/latest) and
  run it. It installs for your user only (no admin prompt) and includes Syncthing.
  Windows may warn that the installer is from an unknown publisher, because it
  isn't code-signed yet.
- **Mac, or from source** (Python 3.11+):

  ```bash
  git clone https://github.com/robocrax/gpmc-daemon && cd gpmc-daemon
  pip install -r requirements.txt -r companion/requirements.txt
  python -m companion
  ```

  From source, the companion uses [Syncthing](https://syncthing.net/downloads/)
  if it's installed.
- **Mac app (Apple silicon), in testing:** `bash mac/build.sh` on a Mac makes
  `dist/GPMC.app` and `dist/GPMC-mac.dmg`, with Syncthing inside. GitHub Actions
  builds the same DMG on each change (the **Mac companion** workflow) and adds it to
  `v*` releases. It's ad-hoc signed, not notarised, so the first time macOS asks you
  to allow it in **System Settings → Privacy & Security → Open Anyway**. It lives in
  the menu bar; click its icon for the same options as the Windows tray.

The companion puts an icon by the clock (menu bar on a Mac), opens the dashboard
in your browser, and keeps backing up in the background. It listens on this
computer only (`127.0.0.1`). **Right-click the icon** for:

- **Photos location:** pick where each account's photos land, and the folder new
  accounts use. Without a choice, each account gets its own folder under
  `%LOCALAPPDATA%\GPMC\photos` (the recommended place: it isn't synced to
  OneDrive, so photos aren't uploaded twice). The account's phone shares move
  with it.
- **Open photos folder**, **Start when I sign in**, and **Quit GPMC**.

**GPMC Sync on the website.** With the companion running, open
[googlephotos.robocrax.com](https://googlephotos.robocrax.com) and choose
**Already installed? Open GPMC Sync**: the page shows your own GPMC dashboard in
place of the explainer, and remembers to do so next time. The dashboard still
runs on your computer; the site only frames it. Only that site may look for the
companion or frame it (`GPMC_SITE_ORIGINS`). Your browser may ask once whether
the site may connect to devices on your computer.

**Already use Syncthing?** The companion leaves yours alone. It runs its own
copy beside it, with its own settings folder and ports (its sync port moves off
22000 if yours is using it), and only ever stops its own copy. Pair your phones
with GPMC's copy: its ID is in **Device sync**.

Data lives in `%LOCALAPPDATA%\GPMC` on Windows,
`~/Library/Application Support/GPMC` on a Mac, or `GPMC_DATA_DIR`. The sign-in
window uses Microsoft Edge WebView2, which Windows 10 and 11 already have.

**Updates.** From 2.3.0, GPMC checks GitHub for a new release every 6 hours. A copy
installed with `GPMC-Setup.exe` downloads the new installer, checks its checksum,
closes, upgrades and reopens by itself, between backups. Turn that off in
**Settings → Updates**. The Mac app and the portable zip show a download link
instead. Copies older than 2.3.0 can't update themselves: install the new version
once, and the website shows a reminder when it finds an older GPMC.

**Build the Windows installer yourself:** `powershell -ExecutionPolicy Bypass -File
windows\build.ps1` (needs Python and [Inno Setup 6](https://jrsoftware.org/isinfo.php)).
It downloads the official Syncthing release, checks its checksum, and writes
`dist\GPMC-Setup.exe` and `dist\GPMC-portable.zip`. Pushing a `v*` tag does the
same on GitHub Actions and publishes a release.

**Just the server.** To run GPMC without the companion (for example on a machine
you reach over the network):

```bash
pip install -r requirements.txt
python run.py           # http://localhost:8080
```

Data goes in `./data` unless you set `GPMC_CONFIG_DIR` / `GPMC_SYNC_DIR`.

---

## Connect a Google account

**With the companion:** click **Connect**, then **Sign in with Google**. A window
opens on Google's own sign-in page. Sign in and tap **I agree**, and the window
closes by itself: the companion picks up the sign-in token from that window and
turns it into the account's upload key. Your password goes only to Google. The
window keeps nothing afterwards, so the next sign-in can use a different account.

**Without the companion** (plain `python run.py`, or **Sign in another way** in
the dialog), follow the three steps:

1. **Open Google sign-in** (there's a button, and a QR to open it on your phone).
   Sign in and tap **I agree**. The page may hang on a spinner — that's fine.
2. **Copy the sign-in token:** open your browser's DevTools → **Application**
   (or **Storage**) → **Cookies** → `accounts.google.com`, and copy the value of
   the **`oauth_token`** cookie.
3. **Paste it** into GPMC. It exchanges the token for a long-lived upload
   credential and verifies it — done.

> The token is single-use and expires in seconds, so paste it promptly. GPMC
> stores only the resulting credential, never your Google password. Already have
> an `auth_data` string (e.g. from gotohp or ReVanced)? Use **"Paste a captured
> credential instead"** in the dialog.

---

## Phone camera auto-upload (Syncthing)

This is the hands-off part: your phone's new photos land in the account's folder
on your computer on their own, and GPMC uploads them.

**On your computer:** the companion brings its own Syncthing. Without the
companion, install [Syncthing](https://syncthing.net/downloads/) and start it.

1. Open GPMC's **Device sync** (phone icon) to pair a phone, or use the Syncthing
   GUI (`http://127.0.0.1:8384` when you start it yourself).

**On your phone:**

2. Install a Syncthing client — Android: **Syncthing** or **Syncthing-Fork**;
   iOS: **[Synctrain](https://apps.apple.com/us/app/synctrain/id6553985316)** (free; its photo backup feeds the shared folder).
3. Pair the devices: in the Syncthing GUI, **Actions → Show ID** shows a QR code —
   scan it from the phone app to add your computer as a remote device. Accept the
   pairing back on the computer.
4. On the phone, add your **camera / DCIM** folder and set its **folder type to
   "Send Only"** (your phone is the source of truth — nothing ever gets deleted
   from it). Share it with your computer.
5. Back in the Syncthing GUI, **accept** the shared folder and set:
   - **Folder path:** the account's folder, shown under **Folder** in its GPMC settings.
   - **Folder type: "Receive Only".**

That's it. New photos sync to your computer and GPMC uploads them on the next cycle.
(**Device Sync** in the GPMC UI does steps 3–5 for you: link the phone to an
account there and GPMC creates the share at the account's folder.)

**When a phone shares a folder with GPMC** (step 4), you don't need the Syncthing
GUI. Each account's settings have **New shares from this account's phones**:

- **Accept them by themselves** (the default): a phone that already backs up to
  the account gets each new folder accepted straight away, receive-only, into its
  own subfolder of the account's folder (for example `Pixel 8 - Camera`).
- **Ask me first:** the share waits as a card on the GPMC dashboard. Choose the
  account it backs up to and, if you like, a different folder inside that
  account's folder, then **Accept** or **Ignore**. Ignored shares stay ignored.

Shares from a phone GPMC doesn't know yet always ask, so you choose its account.

> **About "delete after upload":** GPMC can delete each file from your computer
> once it's safely in Google Photos (on by default) to save space. Because the
> computer's folder is **Receive Only**, those deletions stay local — Syncthing
> will **not** remove anything from your phone, and won't re-download the deleted
> files. The Syncthing folder will show a growing "Local Additions" count; that's
> cosmetic. Prefer a spotless Syncthing UI? Turn off **Delete after upload** in
> the account's settings (your computer keeps the originals).

---

## Choosing each account's folder

Every account starts with its own folder under `GPMC_SYNC_DIR` (for example
`./data/sync/mum`). To keep its photos somewhere else, open the account's menu →
**Settings** and change **Folder** to a full path on your computer, such as
`D:\Phone photos` on Windows, `~/Pictures/Phone` on a Mac, or a NAS share.

- GPMC creates the folder if it's missing and checks it can write there.
- The Syncthing share GPMC manages for that account (Device Sync) is moved to the
  new folder too, so the phone carries on sending to the right place.
- Whatever is already in the new folder gets backed up, and deleted from it
  afterwards if **Delete after upload** is on. Files still waiting in the old
  folder stay there; move them across if you want them backed up.
- A folder can't be a whole drive, your home folder, GPMC's own data folder, or
  overlap another account's folder. **Use default** puts it back.
- Removing an account never deletes a folder you picked.

---

## Configuration

Per-account options (folder, albums, quality, threads, delete-after, pause,
heartbeat) live in the UI. Global options (backup interval, theme, UI password, webhook)
are in **Settings**. Everything can be seeded from environment variables:

| Variable | Default | Description |
| --- | --- | --- |
| `PORT` | `8080` | Web UI / API port |
| `HOST` | `0.0.0.0` | Bind address |
| `SYNC_INTERVAL_MINUTES` | `5` | How often to scan & upload |
| `UI_PASSWORD` | *(unset)* | Sets an initial password lock for the UI |
| `ALLOW_REVEAL_AUTH` | `false` | Allow copying an account's raw `auth_data` from the UI |
| `GPMC_PROXY` | *(unset)* | Outbound proxy `http://user:pass@host:port` |
| `GPMC_CONFIG_DIR` | `/config`, else `./data/config` | Database, credentials, caches |
| `GPMC_SYNC_DIR` | `/sync`, else `./data/sync` | Default media root: one subfolder per account (each account's folder can be changed in the UI) |
| `GPMC_HOME` | `<config>/gpmc_home` | gpmc's dedup cache (keep persistent) |
| `GPMC_UPDATE_CHECK` | `true` | Look for new releases every 6 hours (also in Settings) |
| `GPMC_AUTO_UPDATE` | `true` | Install new releases by itself where it can (Windows installer copies) |

---

## How it works

- A background **folder watcher** keeps each account's queue preview live.
- A **scheduler** runs an upload cycle per account on your interval (and on demand).
- Each cycle calls `gpmc` in-process with a progress callback, so the dashboard
  shows real per-file progress. Files already in your account are skipped by hash.
- Credentials and settings live in a small SQLite database under `GPMC_CONFIG_DIR`.

## Troubleshooting

- **"Needs attention" / auth errors:** the account's credential was revoked or is
  stale. Open the account menu → **Reconnect** and redo the sign-in.
- **Nothing uploads:** check the file landed in the right folder and isn't a
  Syncthing temp file (`.syncthing.*`, `~syncthing~*`). Hit **Back up now**.
- **Logs:** per-account **Activity** tab in the UI, or the terminal running `python run.py`.

## Credits & disclaimer

Upload engine: [xob0t/gpmc](https://github.com/xob0t/gpmc). GUI inspiration and
the login flow: [xob0t/gotohp](https://github.com/xob0t/gotohp).

This is an **unofficial** tool that uses a reverse-engineered API with **your own**
Google account. It isn't affiliated with or endorsed by Google. Use it on accounts
you own.
