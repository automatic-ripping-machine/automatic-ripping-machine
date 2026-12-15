# The arm.yaml config file

This is the config file for almost all changeable settings of ARM, all of these are very well documented in the file itself.  

The default location for this file is `/etc/arm/config/arm.yaml` on Linux/Docker, or `~/Library/Application Support/ARM/arm.yaml` on native macOS.
 
However for clarity they are listed here.

They include 

  - UDF disc check
  - Contacting [OMdb](http://www.omdbapi.com/)/auto identify movies or series
  - HandBrake Settings (profile, arguments, and file extention)
  - MakeMKV settings (rip method, arguments)
  - A manual wait time (useful for overriding the OMdb identify or disc mode)
  - Enable or disable ripping of the same disc
  - Media directory settings (identified, unidentified, raw disc files locations)
  - All of the logging level settings and directory
  - The ARM web-server ip and port
  - Emby notification/server details (allowing emby refresh after rips)
  - Notification settings (Pushbullet, IFTTT, Pushover)
  - The location of your [apprise.yaml](https://github.com/automatic-ripping-machine/automatic-ripping-machine/wiki/apprise.yaml) (allows notifications to Discord, Slack, Telegram, Kodi, and lots of others)

## Additional Optional Keys

The following optional keys are supported in `arm.yaml` (primarily used for UHD Blu-rays and native macOS workflows):

| Key | Allowed Values / Type | Default | Description |
|---|---|---|---|
| `HB_PRESET_UHD` | HandBrake preset name (string) | Unset (falls back to `HB_PRESET_BD`); `H.265 Apple VideoToolbox 2160p 4K` via `arm init` on macOS | HandBrake preset profile used for 4K/UHD Blu-ray discs. When unset or empty, ARM uses `HB_PRESET_BD`. |
| `AUDIO_RIPPER` | `auto` \| `native` \| `abcde` | `abcde` (`native` via `arm init` on macOS) | Selects the audio CD ripper backend. `auto` uses ARM's native Python ripper (`cd-paranoia` + encoder + `mutagen`) on macOS and `abcde` on Linux. |
| `AUDIO_FORMAT` | `flac` \| `mp3` \| `alac` \| `aac` | `flac` (when using `native` audio ripper) | Output format encoded and tagged by the `native` audio CD ripper (`alac` and `aac` write `.m4a` files). |
| `DATA_RIP_METHOD` | `dd` \| `hdiutil` | `dd` | Data disc ISO rip method on macOS. `dd` reads raw device blocks; `hdiutil` creates a hybrid ISO/Joliet/UDF image from the mounted disc using `hdiutil makehybrid`. |

You can view the full sample file here  [arm.yaml](https://github.com/automatic-ripping-machine/automatic-ripping-machine/blob/main/setup/arm.yaml)