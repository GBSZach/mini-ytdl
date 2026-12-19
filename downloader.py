from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

try:
    import psutil  # type: ignore
except ImportError:  # pragma: no cover
    psutil = None

ProgressCallback = Callable[[str], None]
MetaCallback = Callable[[dict], None]


@dataclass
class QueueItem:
    url: str
    fmt: str  # "mp4" or "mp3"
    playlist: bool = False
    status: str = "Queued"
    progress: float = 0.0
    title: str = ""
    channel: str = ""
    duration: str = ""
    thumbnail: str = ""
    attempts: int = 0
    error: str = ""
    item_id: int = field(default=0)


def supports_pause() -> bool:
    if os.name != "nt":
        return True
    return psutil is not None


def build_popen_kwargs() -> dict:
    kwargs: dict = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "bufsize": 1,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        )
    else:
        kwargs["start_new_session"] = True
    return kwargs


class DownloadController:
    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.paused: bool = False
        self.stopped: bool = False

    def attach(self, proc: subprocess.Popen) -> None:
        self.proc = proc
        self.paused = False
        self.stopped = False

    def pause(self) -> tuple[bool, str]:
        if not self.proc or self.proc.poll() is not None:
            return False, "No active download to pause."
        if os.name == "nt":
            if psutil is None:
                return False, "Pause on Windows requires optional dependency 'psutil'."
            try:
                parent = psutil.Process(self.proc.pid)
                for child in [parent, *parent.children(recursive=True)]:
                    child.suspend()
                self.paused = True
                return True, "Paused download tree."
            except Exception as exc:
                return False, f"Failed to pause on Windows: {exc}"

        try:
            os.killpg(os.getpgid(self.proc.pid), signal.SIGSTOP)
            self.paused = True
            return True, "Paused download."
        except Exception as exc:
            return False, f"Failed to pause: {exc}"

    def resume(self) -> tuple[bool, str]:
        if not self.proc or self.proc.poll() is not None:
            return False, "No paused download to resume."
        if os.name == "nt":
            if psutil is None:
                return False, "Resume on Windows requires optional dependency 'psutil'."
            try:
                parent = psutil.Process(self.proc.pid)
                for child in [*parent.children(recursive=True), parent]:
                    child.resume()
                self.paused = False
                return True, "Resumed download tree."
            except Exception as exc:
                return False, f"Failed to resume on Windows: {exc}"

        try:
            os.killpg(os.getpgid(self.proc.pid), signal.SIGCONT)
            self.paused = False
            return True, "Resumed download."
        except Exception as exc:
            return False, f"Failed to resume: {exc}"

    def stop(self) -> None:
        self.stopped = True
        proc = self.proc
        if not proc or proc.poll() is not None:
            return

        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    check=False,
                )
            except Exception:
                proc.terminate()
        else:
            try:
                pgid = os.getpgid(proc.pid)
                os.killpg(pgid, signal.SIGTERM)
                proc.wait(timeout=3)
            except ProcessLookupError:
                pass
            except subprocess.TimeoutExpired:
                os.killpg(pgid, signal.SIGKILL)

        self.paused = False


def get_ytdlp_base_cmd() -> list[str]:
    if getattr(sys, "frozen", False):
        exe_name = "yt-dlp.exe" if os.name == "nt" else "yt-dlp"
        found = shutil.which(exe_name)
        if found:
            return [found]
    return [sys.executable, "-m", "yt_dlp"]


def find_ffmpeg_location(config_dir: Path) -> str | None:
    exe_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    found = shutil.which(exe_name)
    if found:
        return str(Path(found).parent)

    candidates = [
        config_dir / "bin",
        Path(sys.executable).resolve().parent,
    ]
    for folder in candidates:
        if (folder / exe_name).is_file():
            return str(folder)
    return None


def _format_duration(seconds: int | float | None) -> str:
    if not seconds:
        return "—"
    total = int(seconds)
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def fetch_metadata(url: str, timeout: int = 25) -> dict:
    cmd = [
        *get_ytdlp_base_cmd(),
        "--dump-single-json",
        "--no-download",
        "--no-warnings",
        url,
    ]
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "timeout": timeout,
        "check": False,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

    res = subprocess.run(cmd, **kwargs)
    if res.returncode != 0 or not res.stdout.strip():
        return {}

    import json

    try:
        data = json.loads(res.stdout.splitlines()[-1])
    except Exception:
        return {}

    return {
        "title": data.get("title") or url,
        "channel": data.get("uploader") or data.get("channel") or "—",
        "duration": _format_duration(data.get("duration")),
        "thumbnail": data.get("thumbnail") or "",
    }


def parse_progress_percent(line: str) -> float | None:
    match = re.search(r"\[download\]\s+(\d+(?:\.\d+)?)%", line)
    if not match:
        return None
    try:
        return min(100.0, max(0.0, float(match.group(1))))
    except ValueError:
        return None


def download_item(
    item: QueueItem,
    output_dir: Path,
    config_dir: Path,
    controller: DownloadController,
    on_line: ProgressCallback,
    on_progress: Callable[[float], None],
    on_meta: MetaCallback,
    max_attempts: int = 4,
) -> bool:
    output_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_dir = find_ffmpeg_location(config_dir)

    meta = fetch_metadata(item.url)
    if meta:
        item.title = meta.get("title", item.title)
        item.channel = meta.get("channel", item.channel)
        item.duration = meta.get("duration", item.duration)
        item.thumbnail = meta.get("thumbnail", item.thumbnail)
        on_meta(meta)

    while item.attempts < max_attempts:
        if controller.stopped:
            item.status = "Stopped"
            return False

        item.attempts += 1
        item.status = "Downloading"
        item.error = ""
        on_line(f"[attempt {item.attempts}/{max_attempts}] Starting {item.fmt.upper()} download...")

        out_tmpl = (
            str(output_dir / "%(playlist_title)s/%(title)s.%(ext)s")
            if item.playlist
            else str(output_dir / "%(title)s.%(ext)s")
        )

        cmd = [*get_ytdlp_base_cmd(), "--newline", "--no-warnings"]
        if not item.playlist:
            cmd.append("--no-playlist")
        if ffmpeg_dir:
            cmd.extend(["--ffmpeg-location", ffmpeg_dir])

        if item.fmt == "mp3":
            cmd.extend(["-x", "--audio-format", "mp3", "--audio-quality", "0"])
        else:
            cmd.extend(["-f", "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b", "--merge-output-format", "mp4"])

        cmd.extend(["-o", out_tmpl, item.url])

        proc = subprocess.Popen(cmd, **build_popen_kwargs())
        controller.attach(proc)

        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = raw_line.rstrip()
            if not line:
                continue
            on_line(line)
            pct = parse_progress_percent(line)
            if pct is not None:
                item.progress = pct
                on_progress(pct)

        rc = proc.wait()
        controller.proc = None

        if controller.stopped:
            item.status = "Stopped"
            return False

        if rc == 0:
            item.progress = 100.0
            item.status = "Finished"
            on_progress(100.0)
            return True

        item.error = f"yt-dlp exited with code {rc}"
        on_line(f"[retry] {item.error}")
        if item.attempts < max_attempts:
            time.sleep(2)

    item.status = "Failed"
    return False