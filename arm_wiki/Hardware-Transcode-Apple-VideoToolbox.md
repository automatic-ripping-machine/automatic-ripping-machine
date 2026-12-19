# Apple VideoToolbox Hardware Transcoding

On macOS, ARM supports hardware-accelerated H.264 and H.265/HEVC transcoding via Apple's **VideoToolbox** framework through both **HandBrakeCLI** and **FFmpeg**.

---

## Native `arm64` Requirement on Apple Silicon

On Apple Silicon Macs (`M1` / `M2` / `M3` / `M4` and later), **avoid running under Rosetta 2** (`x86_64` translation):

- Install native `arm64` Homebrew (`/opt/homebrew`), native `arm64` Python, and native `arm64` `HandBrakeCLI` / `ffmpeg` / `MakeMKV`.
- Running `HandBrakeCLI`, `ffmpeg`, or `makemkvcon` under Rosetta 2 can degrade performance or cause hardware encoder detection issues.
- You can verify your toolchain and architecture with:

```bash
uname -m                  # Should print arm64 on Apple Silicon
file "$(which HandBrakeCLI)"
file "$(which ffmpeg)"
arm doctor
```

`arm doctor` also inspects `/Applications/MakeMKV.app/Contents/MacOS/makemkvcon` with `lipo -archs` and warns if it is running as `x86_64` under Rosetta 2 on an `arm64` host.

---

## Verifying VideoToolbox Support

### HandBrakeCLI

Check which VideoToolbox encoders are compiled into your `HandBrakeCLI` binary:

```bash
HandBrakeCLI --help | grep -A20 "Select video encoder"
```

When VideoToolbox is available, the encoder list includes:

- `vt_h264`
- `vt_h265`
- `vt_h265_10bit`

You can also list all built-in HandBrake presets available on your system with:

```bash
HandBrakeCLI -z
```

### FFmpeg

If you use FFmpeg (see [FFmpeg Alternative Transcoder](ffmpeg.md)), verify VideoToolbox encoders with:

```bash
ffmpeg -encoders | grep videotoolbox
```

Expected encoders include:

- `h264_videotoolbox`
- `hevc_videotoolbox`

---

## Configuring `arm.yaml` Presets

ARM uses three preset keys in `arm.yaml` to select HandBrake presets by disc type:

| Key | Disc Type | Default Set by `arm init` on macOS |
|---|---|---|
| `HB_PRESET_DVD` | DVD | `H.265 Apple VideoToolbox 1080p` |
| `HB_PRESET_BD` | Blu-ray (1080p) | `H.265 Apple VideoToolbox 1080p` |
| `HB_PRESET_UHD` | 4K / UHD Blu-ray (2160p) | `H.265 Apple VideoToolbox 2160p 4K` |

When `arm init` runs on macOS, it writes those VideoToolbox presets into `~/Library/Application Support/ARM/arm.yaml`. For UHD Blu-rays, if `HB_PRESET_UHD` is unset or empty, ARM falls back to `HB_PRESET_BD`.

You can update presets at any time via the CLI or by editing `arm.yaml`:

```bash
arm config set HB_PRESET_DVD "H.265 Apple VideoToolbox 1080p"
arm config set HB_PRESET_BD "H.265 Apple VideoToolbox 1080p"
arm config set HB_PRESET_UHD "H.265 Apple VideoToolbox 2160p 4K"
```

---

## Checking Status in ARM

- **CLI:** Run `arm doctor` and check the `videotoolbox` row (`vt_h264`, `vt_h265`, `vt_h265_10bit`).
- **Web UI:** Open **ARM Settings → System Info** and check the **Apple VideoToolbox** indicator under **Hardware Transcoding Support**. See [System Information](Web-Settings-System-Info).
