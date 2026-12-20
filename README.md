# Disc Studio

A Linux desktop app and command-line tool for converting DVD titles, DVD
folders, ISO images and video files to MKV or MP4. Choose the audio tracks,
preview dialogue and export the whole title or a chapter range.

## Install on Ubuntu 24.04

Run these commands in a terminal. The launchers use the system Python
(`/usr/bin/python3`); no virtual environment or pip install is needed.

```sh
sudo apt update
sudo apt install git software-properties-common
sudo add-apt-repository -y universe
sudo apt update
sudo apt install python3 python3-pyqt5 ffmpeg libdvdread8t64 util-linux
```

FFmpeg includes ffprobe. The app uses findmnt from util-linux to locate
mounted DVDs. On [Debian 12](https://packages.debian.org/bookworm/libdvdread8),
skip the Ubuntu repository commands and use:

```sh
sudo apt update
sudo apt install git python3 python3-pyqt5 ffmpeg libdvdread8 util-linux
```

### Optional: CSS-encrypted DVDs

For discs you are authorized to read, where permitted, install libdvdcss.
On Ubuntu, enable Multiverse first:

```sh
sudo add-apt-repository -y multiverse
sudo apt update
```

On Debian, enable the contrib component in your APT sources instead and
run `sudo apt update`. Then on either system:

```sh
sudo apt install libdvd-pkg
sudo dpkg-reconfigure libdvd-pkg
```

Follow the prompts. This step downloads and builds the library. The
diagnostic command reports libdvdcss as missing if you skip this step;
that does not prevent conversion of ordinary video files or unencrypted DVDs.

## Get the app and run it

```sh
git clone https://github.com/ateator1/dvd-rip.git
cd dvd-rip
./rip-dvd.sh doctor --json
./rip-dvd.sh devices --json
./launch-gui.sh
```

For a private repository, use an account with access. If you downloaded a
ZIP instead, open a terminal in the extracted folder and run
`chmod +x launch-gui.sh rip-dvd.sh` before launching. Run the app as your
normal user, not with sudo.

### Optional desktop shortcut and preview player

```sh
sudo apt install desktop-file-utils libgtk-3-bin xdg-user-dirs vlc
/usr/bin/python3 install-launcher.py
```

Search your application menu for **Disc Studio**. The shortcut points to
this checkout; rerun the installer after moving it. Previews open in your
default video player. Skip VLC if you already have one.

## Create a movie

1. Insert the disc, click **Refresh drives**, select the drive and click
   **Scan source**. For a backup, choose the folder containing VIDEO_TS.
   Rescan whenever you change discs or sources.
2. Check the title duration against the movie's running time. Under
   **Audio / subtitles**, tick **Keep** for at least one audio track.
   Highlighting a row only selects it for preview. Use **Preview highlighted
   audio** if several tracks have the same language.
3. **Movie file** defaults to H.264 MP4 when available, with original resolution,
   CRF 18, Veryfast encoding and AAC with the original channel count.
   For video without re-encoding, choose **Stereo playback · MKV** to keep the video
   and mix audio to stereo, or **Original-quality MKV** to preserve streams.
4. Pick a new output filename for each movie. Leave space for temporary
   DVD extraction as well as the final file. Click **Create movie**.
   Existing files are not overwritten.

## Troubleshooting

- **Create movie is disabled:** Check for a supported title with audio,
  a checked track, an available profile and audio format, and an output
  filename. A zero-second title is not the feature. Some DVDs require
  navigation that Disc Studio does not support. Changing quality will not
  enable those titles. DVD subtitle export is also unsupported.
- **Drive not accessible:** Check `./rip-dvd.sh devices --json` and
  `ls -l /dev/sr0` (substitute your device). If the drive belongs to the
  cdrom group and you lack read access, run `sudo usermod -aG cdrom "$USER"`,
  then log out and back in. Alternatively, select the mounted disc folder.
- **Missing H.264 or AAC:** Run `./rip-dvd.sh capabilities --json` to see
  which profiles your FFmpeg installation supports.

## Command line

Scan first. Replace the device, title number and audio ID below with the
values for your disc. The example validates the export without writing a
movie. Remove `--dry-run` to export.

```sh
./rip-dvd.sh scan /dev/sr0 --json
./rip-dvd.sh run --source /dev/sr0 --title 1 --audio 0x80 \
  --default-audio 0x80 --profile h264-mp4 --audio-codec aac \
  --quality 18 --preset veryfast --output "$HOME/Movie.mp4" --dry-run --json
./rip-dvd.sh run --help
```
