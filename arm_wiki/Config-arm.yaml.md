# The arm.yaml config file

This is the config file for almost all changeable settings of ARM, all of these are very well documented in the file itself.  

The default location for this file is `/etc/arm/config/arm.yaml`
 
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



You can view the full sample file here  [arm.yaml](https://github.com/automatic-ripping-machine/automatic-ripping-machine/blob/main/setup/arm.yaml)

## Data DVD and Blu-ray imaging

Set `USE_REDUMPER: true` to image data-classified DVD and Blu-ray discs with [redumper](https://github.com/superg/redumper/releases). Redumper is an external Linux executable that ARM does not bundle: install a release built for a compatible architecture and C library somewhere executable on the ARM user's `PATH`, such as `/usr/local/bin/redumper`.

With redumper enabled, `DATA_RIP_PARAMETERS` is used only by the `dd` fallback. It contains dd arguments, not shell syntax, for example:

```yaml
DATA_RIP_PARAMETERS: "bs=1M conv=noerror,sync"
```

Redumper must be given the generic SCSI device that corresponds to the optical drive, not the first ready drive it can find. ARM maps `/dev/sr0` through `/sys/class/block/sr0/device/scsi_generic/`; on the host, `ls /sys/class/block/sr0/device/scsi_generic/` might show `sg3`, meaning both `/dev/sr0` and `/dev/sg3` must be visible with those same names and readable/writable by ARM. The disc must be unmounted. In Docker, for example, bind the executable read-only and pass through both device nodes:

```yaml
volumes:
  - /host/path/redumper:/usr/local/bin/redumper:ro
devices:
  - /dev/sr0:/dev/sr0
  - /dev/sg3:/dev/sg3
```

Redumper runs in `disc` mode with three retries. Its ISO is published together with the logs, hashes, state, and metadata files it writes; ARM does not independently verify those hashes. ARM falls back to dd when `USE_REDUMPER` is false, the disc was not positively flagged by udev as DVD or Blu-ray media, redumper is not on `PATH`, or no accessible matching generic SCSI device exists. CDs, unknown media, movie DVD/Blu-ray discs, and music discs keep their existing dd/video/audio handling.

If redumper exits unsuccessfully or does not produce a non-empty ISO, the job fails without re-reading the disc and its raw output directory is retained for diagnosis. This setting does not add console/game-disc detection, OmniDrive/raw-sector modes, or decryption. PS4/PS5 discs that can be read are only stored as encrypted images.