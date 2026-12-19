from __future__ import annotations

import io
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk

from downloader import (
    DownloadController,
    QueueItem,
    download_item,
    get_ytdlp_base_cmd,
    supports_pause,
)

try:
    from PIL import Image

    PIL_AVAILABLE = True
except ImportError:  # pragma: no cover
    Image = None
    PIL_AVAILABLE = False

BG_MAIN = "#142838"
BG_PANEL = "#1B3347"
BG_INPUT = "#0E1D29"
ACCENT = "#8FF586"
ACCENT_TEXT = "#0A1810"
TEXT_PRIMARY = "#EAF4FB"
TEXT_MUTED = "#9DB4C6"
BORDER_COLOR = "#2A4A63"


def get_config_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        return base / "mini-ytdl"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "mini-ytdl"
    xdg = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return xdg / "mini-ytdl"


def get_mono_font(size: int = 11) -> tuple[str, int]:
    if os.name == "nt":
        return ("Consolas", size)
    if sys.platform == "darwin":
        return ("Menlo", size)
    return ("DejaVu Sans Mono", size)


def pick_output_folder(initial_dir: str) -> str:
    if sys.platform.startswith("linux"):
        for tool, args in (
            ("zenity", ["--file-selection", "--directory", f"--filename={initial_dir}/"]),
            ("kdialog", ["--getexistingdirectory", initial_dir]),
        ):
            if shutil.which(tool):
                res = subprocess.run([tool, *args], capture_output=True, text=True, check=False)
                if res.returncode == 0 and res.stdout.strip():
                    return res.stdout.strip()
    selected = filedialog.askdirectory(initialdir=initial_dir or str(Path.home()))
    return selected or initial_dir


def open_folder_in_file_manager(target: str) -> None:
    path = Path(target)
    path.mkdir(parents=True, exist_ok=True)

    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]
        return
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
        return

    override = os.environ.get("MINI_YTDL_FILE_MANAGER")
    candidates = [c for c in (override, "xdg-open") if c and shutil.which(c)]
    if candidates:
        subprocess.Popen([candidates[0], str(path)])


class MiniYTDLApp(ctk.CTk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Mini YouTube Downloader")
        self.geometry("1120x720")
        self.minsize(820, 540)
        self.configure(fg_color=BG_MAIN)

        self.config_dir = get_config_dir()
        self.settings_path = self.config_dir / "settings.json"
        self.settings = self._load_settings()

        self.items: list[QueueItem] = []
        self.next_id = 1
        self.controller = DownloadController()
        self.worker_thread: threading.Thread | None = None
        self.ui_queue: queue.Queue[tuple] = queue.Queue()
        self.thumb_image: ctk.CTkImage | None = None
        self.fmt_var = ctk.StringVar(value=self.settings.get("format", "mp4"))
        self.playlist_var = ctk.BooleanVar(value=bool(self.settings.get("playlist", False)))

        self._build_ui()
        self._apply_pause_capability()
        self.after(100, self._drain_ui_queue)

    def _load_settings(self) -> dict:
        default_dir = str(Path.home() / "Downloads")
        if not self.settings_path.is_file():
            return {"output_dir": default_dir, "format": "mp4", "playlist": False}
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
            data.setdefault("output_dir", default_dir)
            data.setdefault("format", "mp4")
            data.setdefault("playlist", False)
            return data
        except Exception:
            return {"output_dir": default_dir, "format": "mp4", "playlist": False}

    def _save_settings(self) -> None:
        try:
            self.config_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "output_dir": self.output_entry.get().strip() or str(Path.home() / "Downloads"),
                "format": self.fmt_var.get(),
                "playlist": bool(self.playlist_var.get()),
            }
            self.settings_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _build_ui(self) -> None:
        pad = {"padx": 16, "pady": 6}

        # Header
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(14, 6))
        ctk.CTkLabel(
            top,
            text="Mini YouTube Downloader",
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(side="left")
        ctk.CTkButton(
            top,
            text="Update yt-dlp",
            fg_color=BG_PANEL,
            hover_color=BORDER_COLOR,
            text_color=TEXT_PRIMARY,
            command=self._update_ytdlp,
        ).pack(side="right")

        # URL bar
        url_row = ctk.CTkFrame(self, fg_color=BG_PANEL, corner_radius=8)
        url_row.pack(fill="x", **pad)
        self.url_entry = ctk.CTkEntry(
            url_row,
            placeholder_text="Paste YouTube URL and press Enter or click Add...",
            fg_color=BG_INPUT,
            border_color=BORDER_COLOR,
            text_color=TEXT_PRIMARY,
        )
        self.url_entry.pack(side="left", fill="x", expand=True, padx=(10, 8), pady=10)
        self.url_entry.bind("<Return>", lambda _e: self._add_to_queue())

        self.fmt_seg = ctk.CTkSegmentedButton(
            url_row,
            values=["MP4", "MP3"],
            command=self._on_fmt_change,
            selected_color=ACCENT,
            selected_hover_color="#7BE372",
            unselected_color=BG_INPUT,
            text_color=TEXT_PRIMARY,
        )
        self.fmt_seg.set(self.fmt_var.get().upper())
        self.fmt_seg.pack(side="left", padx=4)

        ctk.CTkCheckBox(
            url_row,
            text="Playlist",
            variable=self.playlist_var,
            fg_color=ACCENT,
            hover_color="#7BE372",
            text_color=TEXT_PRIMARY,
            command=self._save_settings,
        ).pack(side="left", padx=8)

        ctk.CTkButton(
            url_row,
            text="Add to Queue",
            fg_color=ACCENT,
            hover_color="#7BE372",
            text_color=ACCENT_TEXT,
            font=ctk.CTkFont(weight="bold"),
            command=self._add_to_queue,
        ).pack(side="right", padx=(4, 10), pady=10)

        # Output folder bar
        dir_row = ctk.CTkFrame(self, fg_color=BG_PANEL, corner_radius=8)
        dir_row.pack(fill="x", **pad)
        ctk.CTkLabel(dir_row, text="Output Folder:", text_color=TEXT_MUTED).pack(
            side="left", padx=(10, 6), pady=10
        )
        self.output_entry = ctk.CTkEntry(
            dir_row,
            fg_color=BG_INPUT,
            border_color=BORDER_COLOR,
            text_color=TEXT_PRIMARY,
        )
        self.output_entry.insert(0, self.settings["output_dir"])
        self.output_entry.pack(side="left", fill="x", expand=True, padx=4, pady=10)

        ctk.CTkButton(
            dir_row,
            text="Browse",
            fg_color=ACCENT,
            hover_color="#7BE372",
            text_color=ACCENT_TEXT,
            width=80,
            command=self._browse_folder,
        ).pack(side="left", padx=4)
        ctk.CTkButton(
            dir_row,
            text="Open Folder",
            fg_color=BG_INPUT,
            hover_color=BORDER_COLOR,
            text_color=TEXT_PRIMARY,
            width=100,
            command=self._open_folder,
        ).pack(side="left", padx=(4, 10))

        # Metadata banner
        meta_card = ctk.CTkFrame(self, fg_color=BG_PANEL, corner_radius=8)
        meta_card.pack(fill="x", **pad)
        self.thumb_label = ctk.CTkLabel(
            meta_card,
            text="No Thumb",
            width=112,
            height=64,
            fg_color=BG_INPUT,
            corner_radius=6,
            text_color=TEXT_MUTED,
        )
        self.thumb_label.pack(side="left", padx=10, pady=10)

        meta_text = ctk.CTkFrame(meta_card, fg_color="transparent")
        meta_text.pack(side="left", fill="both", expand=True, pady=10)
        self.meta_title = ctk.CTkLabel(
            meta_text,
            text="Idle — waiting for queue",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.meta_title.pack(fill="x")
        self.meta_sub = ctk.CTkLabel(
            meta_text,
            text="Channel: —  |  Duration: —",
            text_color=TEXT_MUTED,
            anchor="w",
        )
        self.meta_sub.pack(fill="x")

        # Controls + progress
        ctrl_card = ctk.CTkFrame(self, fg_color=BG_PANEL, corner_radius=8)
        ctrl_card.pack(fill="x", **pad)
        btns = ctk.CTkFrame(ctrl_card, fg_color="transparent")
        btns.pack(fill="x", padx=10, pady=(10, 6))

        self.start_btn = ctk.CTkButton(
            btns,
            text="Start Queue",
            fg_color=ACCENT,
            hover_color="#7BE372",
            text_color=ACCENT_TEXT,
            font=ctk.CTkFont(weight="bold"),
            command=self._start_queue,
        )
        self.start_btn.pack(side="left", padx=(0, 6))

        self.pause_btn = ctk.CTkButton(
            btns,
            text="Pause",
            fg_color=BG_INPUT,
            hover_color=BORDER_COLOR,
            text_color=TEXT_PRIMARY,
            command=self._toggle_pause,
        )
        self.pause_btn.pack(side="left", padx=6)

        self.stop_btn = ctk.CTkButton(
            btns,
            text="Stop",
            fg_color=BG_INPUT,
            hover_color="#5A232B",
            text_color=TEXT_PRIMARY,
            command=self._stop_queue,
        )
        self.stop_btn.pack(side="left", padx=6)

        ctk.CTkButton(
            btns,
            text="Clear Finished",
            fg_color=BG_INPUT,
            hover_color=BORDER_COLOR,
            text_color=TEXT_PRIMARY,
            command=self._clear_finished,
        ).pack(side="right")

        self.progress_bar = ctk.CTkProgressBar(ctrl_card, progress_color=ACCENT, fg_color=BG_INPUT)
        self.progress_bar.set(0)
        self.progress_bar.pack(fill="x", padx=10, pady=(2, 4))

        self.status_label = ctk.CTkLabel(
            ctrl_card, text="Ready", text_color=TEXT_MUTED, anchor="w"
        )
        self.status_label.pack(fill="x", padx=10, pady=(0, 8))

        # Queue list
        queue_header = ctk.CTkFrame(self, fg_color="transparent")
        queue_header.pack(fill="x", padx=16, pady=(6, 0))
        ctk.CTkLabel(queue_header, text="Queue", text_color=TEXT_MUTED).pack(side="left")

        self.queue_scroll = ctk.CTkScrollableFrame(
            self, fg_color=BG_PANEL, corner_radius=8, height=165
        )
        self.queue_scroll.pack(fill="both", expand=True, padx=16, pady=(2, 6))

        # Console log
        log_header = ctk.CTkFrame(self, fg_color="transparent")
        log_header.pack(fill="x", padx=16, pady=(4, 0))
        ctk.CTkLabel(log_header, text="Console Output", text_color=TEXT_MUTED).pack(side="left")
        ctk.CTkButton(
            log_header,
            text="Clear Log",
            width=80,
            height=24,
            fg_color=BG_PANEL,
            hover_color=BORDER_COLOR,
            command=self._clear_log,
        ).pack(side="right")

        self.log_box = ctk.CTkTextbox(
            self,
            height=140,
            fg_color=BG_INPUT,
            text_color=ACCENT,
            font=ctk.CTkFont(*get_mono_font(11)),
        )
        self.log_box.pack(fill="x", padx=16, pady=(2, 14))
        self.log_box.configure(state="disabled")

        self._render_queue()

    def _apply_pause_capability(self) -> None:
        if not supports_pause():
            self.pause_btn.configure(state="disabled", text="Pause (N/A)")
            self._append_log("[info] Pause on Windows requires optional 'psutil' package.")

    def _on_fmt_change(self, value: str) -> None:
        self.fmt_var.set(value.lower())
        self._save_settings()

    def _browse_folder(self) -> None:
        current = self.output_entry.get().strip() or str(Path.home() / "Downloads")
        chosen = pick_output_folder(current)
        self.output_entry.delete(0, "end")
        self.output_entry.insert(0, chosen)
        self._save_settings()

    def _open_folder(self) -> None:
        target = self.output_entry.get().strip() or str(Path.home() / "Downloads")
        open_folder_in_file_manager(target)

    def _add_to_queue(self) -> None:
        url = self.url_entry.get().strip()
        if not url:
            self.status_label.configure(text="Paste a URL before adding to queue.")
            return
        fmt = self.fmt_var.get()
        playlist = bool(self.playlist_var.get())
        if any(
            i.url == url and i.fmt == fmt and i.status in ("Queued", "Downloading", "Paused")
            for i in self.items
        ):
            self.status_label.configure(text="Duplicate active URL + format already in queue.")
            return

        item = QueueItem(url=url, fmt=fmt, playlist=playlist, item_id=self.next_id)
        self.next_id += 1
        self.items.append(item)
        self.url_entry.delete(0, "end")
        self._append_log(f"[queue] Added #{item.item_id} ({fmt.upper()}): {url}")
        self._render_queue()

    def _move_up(self, idx: int) -> None:
        if idx <= 0:
            return
        self.items[idx - 1], self.items[idx] = self.items[idx], self.items[idx - 1]
        self._render_queue()

    def _remove_item(self, idx: int) -> None:
        if 0 <= idx < len(self.items):
            self.items.pop(idx)
            self._render_queue()

    def _retry_item(self, idx: int) -> None:
        if 0 <= idx < len(self.items):
            item = self.items[idx]
            item.attempts = 0
            item.progress = 0.0
            item.error = ""
            item.status = "Queued"
            self._render_queue()

    def _clear_finished(self) -> None:
        self.items = [i for i in self.items if i.status != "Finished"]
        self._render_queue()

    def _clear_log(self) -> None:
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    def _append_log(self, line: str) -> None:
        self.log_box.configure(state="normal")
        self.log_box.insert("end", line + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _render_queue(self) -> None:
        for child in self.queue_scroll.winfo_children():
            child.destroy()

        if not self.items:
            ctk.CTkLabel(
                self.queue_scroll, text="No items in queue.", text_color=TEXT_MUTED
            ).pack(anchor="w", padx=8, pady=8)
            return

        for idx, item in enumerate(self.items):
            row = ctk.CTkFrame(self.queue_scroll, fg_color=BG_INPUT, corner_radius=6)
            row.pack(fill="x", padx=4, pady=3)

            label = item.title or item.url
            text = (
                f"#{item.item_id}  [{item.status:<11}]  {item.fmt.upper()}  "
                f"{item.progress:5.1f}%  |  {label}"
            )
            ctk.CTkLabel(row, text=text, text_color=TEXT_PRIMARY, anchor="w").pack(
                side="left", fill="x", expand=True, padx=10, pady=6
            )

            if item.status in ("Failed", "Stopped"):
                ctk.CTkButton(
                    row,
                    text="Retry",
                    width=60,
                    height=24,
                    command=lambda i=idx: self._retry_item(i),
                ).pack(side="left", padx=2)
            if idx > 0 and item.status == "Queued":
                ctk.CTkButton(
                    row,
                    text="Up",
                    width=45,
                    height=24,
                    command=lambda i=idx: self._move_up(i),
                ).pack(side="left", padx=2)
            if item.status != "Downloading":
                ctk.CTkButton(
                    row,
                    text="Remove",
                    width=68,
                    height=24,
                    fg_color=BG_PANEL,
                    command=lambda i=idx: self._remove_item(i),
                ).pack(side="left", padx=(2, 8))

    def _start_queue(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            return
        self._save_settings()
        self.controller.stopped = False
        self.start_btn.configure(state="disabled")
        self.worker_thread = threading.Thread(target=self._run_worker, daemon=True)
        self.worker_thread.start()

    def _toggle_pause(self) -> None:
        if not self.controller.paused:
            ok, msg = self.controller.pause()
            if ok:
                self.pause_btn.configure(text="Resume", fg_color=ACCENT, text_color=ACCENT_TEXT)
                self.status_label.configure(text=msg)
            self._append_log(f"[control] {msg}")
        else:
            ok, msg = self.controller.resume()
            if ok:
                self.pause_btn.configure(text="Pause", fg_color=BG_INPUT, text_color=TEXT_PRIMARY)
                self.status_label.configure(text=msg)
            self._append_log(f"[control] {msg}")

    def _stop_queue(self) -> None:
        self.controller.stop()
        self.pause_btn.configure(text="Pause", fg_color=BG_INPUT, text_color=TEXT_PRIMARY)
        self.status_label.configure(text="Stopping...")
        self._append_log("[control] Stop requested.")

    def _update_ytdlp(self) -> None:
        def _task() -> None:
            cmd = [*get_ytdlp_base_cmd(), "-U"]
            kwargs: dict = {"capture_output": True, "text": True, "check": False}
            if os.name == "nt":
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            res = subprocess.run(cmd, **kwargs)
            msg = (res.stdout or res.stderr or "yt-dlp update finished.").strip()
            self.ui_queue.put(("log", f"[update] {msg}"))

        threading.Thread(target=_task, daemon=True).start()

    def _fetch_thumb_async(self, url: str) -> None:
        if not PIL_AVAILABLE or not url:
            return

        def _load() -> None:
            try:
                with urllib.request.urlopen(url, timeout=10) as resp:
                    raw = resp.read()
                img = Image.open(io.BytesIO(raw)).convert("RGB")
                img.thumbnail((112, 64))
                self.ui_queue.put(("thumb", img))
            except Exception:
                pass

        threading.Thread(target=_load, daemon=True).start()

    def _run_worker(self) -> None:
        out_dir = Path(self.output_entry.get().strip() or str(Path.home() / "Downloads"))

        for item in list(self.items):
            if self.controller.stopped:
                break
            if item.status not in ("Queued", "Stopped"):
                continue

            self.ui_queue.put(("meta_loading", item))
            self.ui_queue.put(("render", None))

            def on_line(line: str) -> None:
                self.ui_queue.put(("log", line))

            def on_progress(pct: float) -> None:
                self.ui_queue.put(("progress", pct))

            def on_meta(meta: dict) -> None:
                self.ui_queue.put(("meta", meta))
                if meta.get("thumbnail"):
                    self._fetch_thumb_async(meta["thumbnail"])

            download_item(
                item=item,
                output_dir=out_dir,
                config_dir=self.config_dir,
                controller=self.controller,
                on_line=on_line,
                on_progress=on_progress,
                on_meta=on_meta,
            )
            self.ui_queue.put(("render", None))

        self.ui_queue.put(("done", None))

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                kind, payload = self.ui_queue.get_nowait()
            except queue.Empty:
                break

            if kind == "log":
                self._append_log(payload)
            elif kind == "progress":
                self.progress_bar.set(payload / 100.0)
                self.status_label.configure(text=f"Downloading... {payload:.1f}%")
            elif kind == "meta_loading":
                self.meta_title.configure(text=f"Fetching metadata for #{payload.item_id}...")
                self.meta_sub.configure(text=payload.url)
                self.progress_bar.set(0)
            elif kind == "meta":
                self.meta_title.configure(text=payload.get("title") or "Unknown Title")
                self.meta_sub.configure(
                    text=f"Channel: {payload.get('channel', '—')}  |  Duration: {payload.get('duration', '—')}"
                )
            elif kind == "thumb" and PIL_AVAILABLE:
                self.thumb_image = ctk.CTkImage(light_image=payload, dark_image=payload, size=(112, 64))
                self.thumb_label.configure(image=self.thumb_image, text="")
            elif kind == "render":
                self._render_queue()
            elif kind == "done":
                self.start_btn.configure(state="normal")
                self.pause_btn.configure(text="Pause", fg_color=BG_INPUT, text_color=TEXT_PRIMARY)
                self.status_label.configure(
                    text="Stopped." if self.controller.stopped else "Queue finished."
                )

        self.after(100, self._drain_ui_queue)


def main() -> None:
    ctk.set_appearance_mode("dark")
    app = MiniYTDLApp()
    app.mainloop()


if __name__ == "__main__":
    main()