# Mini YT-DL

A lightweight, open-source desktop GUI for `yt-dlp` built with Python, `uv`, and CustomTkinter.

## Features
- Queue management (`Add`, `Remove`, `Retry`, `Move Up`, `Clear Finished`, duplicate URL guard)
- MP4 video & MP3 audio modes + optional playlist toggle
- Auto-retry up to 4 attempts per item before moving on
- Pause/Resume (`SIGSTOP`/`SIGCONT` on POSIX) and Stop controls
- Live metadata preview (title, channel, duration, optional thumbnail) & console log
- Editable output folder with `zenity`/`kdialog`/Tk picker + `Open Folder` shortcut
- Persistent settings in `~/.config/mini-ytdl/settings.json`

## System Dependencies
- **Arch Linux:** `sudo pacman -S tk ffmpeg` (optional: `deno` for YouTube EJS JS challenges)

## Quick Start (`uv`)
```bash
uv sync
uv run python app.py
