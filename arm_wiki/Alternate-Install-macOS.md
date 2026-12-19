# macOS (Native) Installation

ARM can run natively on macOS (Apple Silicon and Intel) without Docker or a virtual machine, using [Homebrew](https://brew.sh/) for native multimedia binaries, DiskArbitration for disc hotplug detection, Apple VideoToolbox for hardware-accelerated transcoding, and a user `LaunchAgent` for background operation.

## Prerequisites

- macOS on Apple Silicon (`arm64`) or Intel (`x86_64`)
  - On Apple Silicon Macs, use native `arm64` Homebrew (`/opt/homebrew`) and native `arm64` Python rather than Rosetta 2. See [Apple VideoToolbox support](Hardware-Transcode-Apple-VideoToolbox) for details.
- [Homebrew](https://brew.sh/) installed
- [uv](https://docs.astral.sh/uv/) (installed by `brew bundle`; manages an isolated native `arm64`/`x86_64` Python 3.12 runtime without hitting macOS/Homebrew PEP 668 `externally-managed-environment` restrictions)
- One or more internal or external USB optical drives (CD, DVD, or Blu-ray)

---

## Step 1: Install System Dependencies with Homebrew

Clone the repository and install all required macOS formulae using the included `Brewfile`:

```bash
git clone https://github.com/automatic-ripping-machine/automatic-ripping-machine.git
cd automatic-ripping-machine
brew bundle
```

This installs `handbrake` (`HandBrakeCLI`), `ffmpeg`, `libdvdcss`, `libdiscid`, `lsdvd`, `libcdio-paranoia` (`cd-paranoia`), `flac`, `lame`, `openjdk` (optional, for Blu-ray BD-J support in MakeMKV; if needed for system Java wrappers, run `sudo ln -sfn /opt/homebrew/opt/openjdk/libexec/openjdk.jdk /Library/Java/JavaVirtualMachines/openjdk.jdk`), and `uv` (for managing the Python 3.12 virtual environment).

Next, install **MakeMKV** manually into `/Applications/MakeMKV.app`:
- Homebrew disabled `cask "makemkv"` on 2026-09-01 due to macOS Gatekeeper checks.
- Download the latest macOS `.dmg` from [makemkv.com/download](https://www.makemkv.com/download/) and drag `MakeMKV.app` into `/Applications/`.

---

## Step 2: Install ARM Python Package

macOS does not ship a global `pip`, and Homebrew's Python enforces PEP 668 (`externally-managed-environment`) and may track newer Python releases (such as 3.14/3.15) that lack prebuilt wheels for some dependencies. `uv` automatically downloads a standalone native Python 3.12 runtime and installs ARM into a local `.venv` without touching system or Homebrew Python.

Create a Python 3.12 virtual environment and install ARM with the `macos` and `web` extras (recommended for running from a checkout or contributing):

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[macos,web]"
source .venv/bin/activate
```

You can also invoke `.venv/bin/arm ...` directly without activating the shell environment.

**Optional global CLI install:** To put `arm` directly on your `PATH` (in `~/.local/bin`) so you do not need to activate `.venv`:

```bash
uv tool install --python 3.12 --editable ".[macos,web]"
uv tool update-shell
```

- `macos` installs `pyobjc-framework-DiskArbitration` for native optical disc insertion/ejection monitoring.
- `web` installs Flask, Waitress, and supporting packages for the local Web UI.

---

## Step 3: First-Run MakeMKV & macOS System Setup

### 1. Clear MakeMKV Gatekeeper Quarantine & Configure License

macOS marks newly downloaded `.app` bundles with Gatekeeper quarantine (`com.apple.quarantine`). Before ARM invokes `makemkvcon`:

1. Open **MakeMKV** once from `/Applications/MakeMKV.app` (if macOS blocks it, open **System Settings → Privacy & Security** and click **Open Anyway**, or run `xattr -dr com.apple.quarantine /Applications/MakeMKV.app`) so macOS verifies the application.
2. Enter your MakeMKV registration key in the MakeMKV GUI (or set `MAKEMKV_PERMA_KEY` in `arm.yaml`), which stores `app_Key` in `~/Library/MakeMKV/settings.conf`.

ARM automatically locates `/Applications/MakeMKV.app/Contents/MacOS/makemkvcon` and reads `~/Library/MakeMKV/settings.conf` on macOS. See [MakeMKV](MakeMKV-Info) for additional details.

### 2. Disable macOS Auto-Open for CDs and DVDs

By default, macOS may automatically open **Music.app** or **DVD Player.app** when you insert a disc, which can interfere with exclusive drive access.

1. Open **System Settings → CDs & DVDs** (when an optical drive is attached) and set **When you insert a music CD**, **When you insert a video DVD**, and other disc types to **Ignore**.
2. Alternatively, inspect existing `com.apple.digihub` rules with:

```bash
defaults read com.apple.digihub
```

`arm doctor` checks `com.apple.digihub` and warns if auto-launch rules are still active.

### 3. Grant TCC Full Disk Access

macOS Transparency, Consent, and Control (TCC) restricts background services and terminal sessions from reading `/Volumes` and external/removable media without explicit approval.

- Open **System Settings → Privacy & Security → Full Disk Access** and grant access to:
  - Your terminal app (e.g., **Terminal.app**, **iTerm.app**) for interactive `arm rip` / `arm watch` runs.
  - The Python binary inside your virtual environment (or system Python) if running the background `LaunchAgent` (`com.arm.agent`).

---

## Step 4: Initialize ARM and Run Diagnostics

Initialize ARM's macOS directories, configuration, SQLite database, and optical drive inventory:

```bash
arm init
```

By default on macOS, `arm init` configures:
- Config directory: `~/Library/Application Support/ARM/` (`arm.yaml`, `apprise.yaml`, `arm.db`)
- Logs directory: `~/Library/Logs/ARM/`
- Media directories: `~/Movies/ARM/{raw,transcode,completed}` (prompted interactively unless `--media-dir` or `--non-interactive` is passed)
- Music directory: `~/Music/ARM`
- macOS defaults in `arm.yaml`: Apple VideoToolbox presets (`HB_PRESET_DVD`, `HB_PRESET_BD`, `HB_PRESET_UHD`), `WEBSERVER_IP: 127.0.0.1`, `AUDIO_RIPPER: native`, `AUDIO_FORMAT: flac`

Verify your environment with `arm doctor`:

```bash
arm doctor
```

`arm doctor` checks:
- External binaries (`HandBrakeCLI`, `ffmpeg`, `ffprobe`, `lsdvd`, `abcde`, `cd-paranoia`, `flac`, `drutil`, `diskutil`)
- MakeMKV binary, `app_Key` in `~/Library/MakeMKV/settings.conf`, `com.apple.quarantine`, and native `arm64` architecture on Apple Silicon
- Apple VideoToolbox encoders (`vt_h264`, `vt_h265`, `vt_h265_10bit`)
- Shared libraries (`libdvdcss`, `libdiscid`)
- TCC `/Volumes` readability and `com.apple.digihub` auto-launch rules

---

## Step 5: Rip, Watch, and Use the Web UI

### Foreground Ripping (`arm rip`)

Insert a disc and run a foreground rip with live progress:

```bash
arm rip
```

Useful options:
- `arm rip <drive>` — specify a drive ID (from `arm drives`) or device path (e.g., `/dev/disk4`) when multiple drives are attached
- `arm rip --mode manual` — prompt for manual track selection
- `arm rip --skip-transcode` — skip HandBrake transcoding after ripping
- `arm rip --no-eject` — leave the disc in the drive when finished or interrupted
- `arm rip --json` — emit the final job summary as JSON

### Hotplug Watcher (`arm watch`)

Run the DiskArbitration disc insertion watcher in the foreground:

```bash
arm watch
```

Options:
- `arm watch --with-web` — also run the Flask Web UI in a background thread
- `arm watch --poll` — fall back to periodic polling instead of native DiskArbitration events

### Local Web UI (`arm web`)

Start the standalone ARM Web UI on localhost:

```bash
arm web --open
```

By default, `arm web` binds to `127.0.0.1:8080` (`--host` and `--port` can override this).

---

## Step 6: Run Automatically in the Background (`LaunchAgent`)

To run `arm watch` automatically when you log in, install the user `LaunchAgent` (`com.arm.agent`):

```bash
arm service install
```

Include `--with-web` to also serve the Web UI from the `LaunchAgent`:

```bash
arm service install --with-web
```

This writes `~/Library/LaunchAgents/com.arm.agent.plist`, sets `PATH` to include `/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin`, logs to `~/Library/Logs/ARM/arm-agent.stdout.log` and `arm-agent.stderr.log`, and bootstraps the service with `launchctl`.

Manage the service with:

```bash
arm service status
arm service uninstall
```

---

## Troubleshooting

- **`makemkvcon` blocked by Gatekeeper or `makemkv_quarantine` warning**: Open `/Applications/MakeMKV.app` once via Finder, or inspect `xattr -p com.apple.quarantine /Applications/MakeMKV.app`.
- **`tcc_volumes` failure in `arm doctor`**: Grant **Full Disk Access** to your terminal app and/or the `LaunchAgent`'s Python binary in **System Settings → Privacy & Security → Full Disk Access**, then restart the terminal or run `arm service uninstall && arm service install`.
- **Drive busy or Music/DVD Player opens on disc insert**: Set all disc insertion actions to **Ignore** in **System Settings → CDs & DVDs**.
- **VideoToolbox encoders missing on Apple Silicon**: Confirm `which HandBrakeCLI`, `which ffmpeg`, and `which python3` (or `file .venv/bin/python` if using a `uv`-managed `.venv`) are native `arm64` binaries and not running under Rosetta 2. See [Apple VideoToolbox support](Hardware-Transcode-Apple-VideoToolbox).
