import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional


class DownloadStopped(Exception):
    pass


@dataclass
class VideoMetadata:
    title: str = "Unknown Title"
    uploader: str = "Unknown Channel"
    duration_str: str = "--:--"
    thumbnail_url: Optional[str] = None
    webpage_url: str = ""


@dataclass
class QueueItem:
    id: int
    url: str
    audio_only: bool
    playlist: bool
    output_dir: str
    status: str = "Queued"  # Queued | Downloading | Paused | Done | Stopped | Error
    progress: float = 0.0
    title: str = ""
    meta: VideoMetadata = field(default_factory=VideoMetadata)


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def format_duration(seconds: Optional[float]) -> str:
    if not seconds or seconds < 0:
        return "--:--"
    total = int(seconds)
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def fetch_metadata(url: str, playlist: bool = False, timeout: int = 25) -> VideoMetadata:
    cmd = [
        sys.executable,
        "-m",
        "yt_dlp",
        "--dump-single-json",
        "--no-download",
        "--no-warnings",
        "--no-colors",
        "--flat-playlist" if playlist else "--no-playlist",
        url,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(proc.stderr.strip() or "Metadata lookup failed")

    raw_line = proc.stdout.strip().splitlines()[-1]
    data = json.loads(raw_line)

    if "entries" in data and data["entries"]:
        first = next((e for e in data["entries"] if e), data)
        title = data.get("title") or first.get("title") or "Playlist"
        uploader = first.get("uploader") or first.get("channel") or data.get("uploader") or "Playlist"
        duration = first.get("duration")
        thumb = first.get("thumbnail")
        if not thumb and isinstance(first.get("thumbnails"), list) and first["thumbnails"]:
            thumb = first["thumbnails"][-1].get("url")
    else:
        title = data.get("title") or "Unknown Title"
        uploader = data.get("uploader") or data.get("channel") or "Unknown Channel"
        duration = data.get("duration")
        thumb = data.get("thumbnail")
        if not thumb and isinstance(data.get("thumbnails"), list) and data["thumbnails"]:
            thumb = data["thumbnails"][-1].get("url")

    return VideoMetadata(
        title=title,
        uploader=uploader,
        duration_str=format_duration(duration),
        thumbnail_url=thumb,
        webpage_url=data.get("webpage_url") or url,
    )


class DownloadController:
    """Runs yt-dlp in a subprocess so Pause/Resume (POSIX) and Stop work reliably."""

    def __init__(
        self,
        log_callback: Callable[[str], None],
        progress_callback: Callable[[float, str], None],
    ):
        self.log = log_callback
        self.progress = progress_callback

        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self._stop_requested = False
        self._paused = False

    @property
    def is_paused(self) -> bool:
        return self._paused

    def pause(self):
        with self._lock:
            if not self._proc or self._proc.poll() is not None or self._paused:
                return
            self._paused = True
            if os.name != "nt":
                try:
                    os.killpg(os.getpgid(self._proc.pid), signal.SIGSTOP)
                    self.log("[control] Paused download.")
                except ProcessLookupError:
                    pass
            else:
                self.log("[control] Pause/resume is best-effort on Windows.")

    def resume(self):
        with self._lock:
            if not self._proc or self._proc.poll() is not None or not self._paused:
                return
            self._paused = False
            if os.name != "nt":
                try:
                    os.killpg(os.getpgid(self._proc.pid), signal.SIGCONT)
                    self.log("[control] Resumed download.")
                except ProcessLookupError:
                    pass

    def stop(self):
        with self._lock:
            self._stop_requested = True
            proc = self._proc
            was_paused = self._paused
            self._paused = False

        if proc and proc.poll() is None:
            if os.name != "nt":
                try:
                    pgid = os.getpgid(proc.pid)
                    if was_paused:
                        os.killpg(pgid, signal.SIGCONT)
                    os.killpg(pgid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            else:
                proc.terminate()
            self.log("[control] Stopping download...")

    def reset_for_item(self):
        with self._lock:
            self._stop_requested = False
            self._paused = False

    def _run_once(self, item: QueueItem):
        out_dir = Path(item.output_dir).expanduser()
        out_dir.mkdir(parents=True, exist_ok=True)
        has_ffmpeg = ffmpeg_available()

        template = (
            "%(playlist_index)s - %(title)s.%(ext)s"
            if item.playlist
            else "%(title)s.%(ext)s"
        )

        cmd = [
            sys.executable,
            "-m",
            "yt_dlp",
            "--newline",
            "--no-colors",
            "--yes-playlist" if item.playlist else "--no-playlist",
            "-o",
            str(out_dir / template),
        ]

        if item.audio_only:
            cmd += ["-f", "bestaudio/best"]
            if has_ffmpeg:
                cmd += ["-x", "--audio-format", "mp3", "--audio-quality", "192K"]
        else:
            if has_ffmpeg:
                cmd += ["-f", "bestvideo+bestaudio/best", "--merge-output-format", "mp4"]
            else:
                cmd += ["-f", "best[ext=mp4]/best"]

        cmd.append(item.url)

        popen_kwargs = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "bufsize": 1,
        }
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True

        with self._lock:
            if self._stop_requested:
                raise DownloadStopped()
            self._proc = subprocess.Popen(cmd, **popen_kwargs)

        pct_re = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")
        saw_403 = False
        saw_ejs_warn = False

        try:
            assert self._proc.stdout is not None
            for raw_line in self._proc.stdout:
                line = raw_line.rstrip()
                if not line:
                    continue
                self.log(line)

                if "HTTP Error 403" in line:
                    saw_403 = True
                if "No supported JavaScript runtime" in line or "EJS" in line:
                    saw_ejs_warn = True

                match = pct_re.search(line)
                if match:
                    pct = min(max(float(match.group(1)) / 100.0, 0.0), 1.0)
                    item.progress = pct
                    self.progress(pct, line)

            rc = self._proc.wait()
            if self._stop_requested:
                raise DownloadStopped()
            if rc != 0:
                hint = ""
                if saw_403 and saw_ejs_warn:
                    hint = " (Tip: install deno or try 'Update yt-dlp' for YouTube 403/EJS issues)"
                raise RuntimeError(f"yt-dlp exited with code {rc}{hint}")

            item.progress = 1.0
            self.progress(1.0, "Finished")
        finally:
            with self._lock:
                self._proc = None
                self._paused = False

    def run_item(
        self,
        item: QueueItem,
        max_attempts: int = 4,
        retry_delay: float = 2.0,
    ):
        self.reset_for_item()
        last_exc: Optional[Exception] = None

        for attempt in range(1, max_attempts + 1):
            with self._lock:
                if self._stop_requested:
                    raise DownloadStopped()

            if attempt > 1:
                self.log(
                    f"[retry] #{item.id} attempt {attempt}/{max_attempts} in {retry_delay:.0f}s..."
                )
                self.progress(0.0, f"Retrying #{item.id} ({attempt}/{max_attempts})...")
                time.sleep(retry_delay)
                with self._lock:
                    if self._stop_requested:
                        raise DownloadStopped()

            try:
                self._run_once(item)
                return
            except DownloadStopped:
                raise
            except Exception as exc:
                last_exc = exc
                item.progress = 0.0
                self.log(f"[warn] #{item.id} attempt {attempt}/{max_attempts} failed: {exc}")

        assert last_exc is not None
        raise last_exc