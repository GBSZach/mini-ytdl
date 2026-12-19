import io
import json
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
    DownloadStopped,
    QueueItem,
    VideoMetadata,
    fetch_metadata,
    ffmpeg_available,
)

BG_COLOR = "#142838"
SURFACE_COLOR = "#1B3448"
SURFACE_ALT = "#22415A"
ACCENT = "#8FF586"
ACCENT_HOVER = "#74E06B"
ACCENT_TEXT = "#0A1922"
DISABLED_BG = "#233B4E"
DISABLED_TEXT = "#6A879C"
TEXT_MAIN = "#EAF4FA"
TEXT_MUTED = "#9CB6C9"
DANGER = "#FF7B7B"

CONFIG_PATH = Path.home() / ".config" / "mini-ytdl" / "settings.json"

ctk.set_appearance_mode("Dark")

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:
    HAS_PIL = False


def load_settings() -> dict:
    defaults = {
        "output_dir": str(Path.home() / "Downloads"),
        "format": "MP4",
        "playlist": False,
        "geometry": "920x740",
    }
    try:
        if CONFIG_PATH.exists():
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            defaults.update({k: v for k, v in data.items() if k in defaults})
    except Exception:
        pass
    return defaults


def save_settings(data: dict):
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


def pick_output_folder(parent, initial_dir: str) -> str | None:
    start = str(Path(initial_dir).expanduser())

    if shutil.which("zenity"):
        res = subprocess.run(
            ["zenity", "--file-selection", "--directory", f"--filename={start}/"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()

    if shutil.which("kdialog"):
        res = subprocess.run(
            ["kdialog", "--getexistingdirectory", start],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()

    chosen = filedialog.askdirectory(parent=parent, initialdir=start)
    return chosen or None


def open_in_file_manager(folder: str):
    target = str(Path(folder).expanduser())
    Path(target).mkdir(parents=True, exist_ok=True)
    for cmd in (["ski", target], ["xdg-open", target]):
        if shutil.which(cmd[0]):
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return


class MiniYTDLApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.settings = load_settings()

        self.title("Mini YT-DL")
        self.geometry(self.settings["geometry"])
        self.minsize(780, 640)
        self.configure(fg_color=BG_COLOR)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._state_lock = threading.Lock()
        self.items: list[QueueItem] = []
        self._next_id = 1
        self._active_item: QueueItem | None = None
        self._queue_running = False
        self._updating_ytdlp = False
        self._ui_events: queue.Queue = queue.Queue()
        self._thumb_image: ctk.CTkImage | None = None

        self.controller = DownloadController(
            log_callback=lambda msg: self._ui_events.put(("log", msg)),
            progress_callback=self._on_worker_progress,
        )

        self._build_ui()
        self._poll_events()

        if not ffmpeg_available():
            self._append_log("[warn] FFmpeg not found. MP3 & 1080p+ merging will fall back.")
        if not shutil.which("deno"):
            self._append_log("[info] Optional: install 'deno' for YouTube EJS JS challenge support.")

    def _on_close(self):
        save_settings(
            {
                "output_dir": self.folder_entry.get().strip() or str(Path.home() / "Downloads"),
                "format": self.format_var.get(),
                "playlist": bool(self.playlist_var.get()),
                "geometry": self.geometry(),
            }
        )
        self.controller.stop()
        self.destroy()

    def _set_btn_enabled(
        self,
        btn: ctk.CTkButton,
        enabled: bool,
        active_fg: str = ACCENT,
        active_hover: str = ACCENT_HOVER,
        active_text: str = ACCENT_TEXT,
    ):
        if enabled:
            btn.configure(
                state="normal",
                fg_color=active_fg,
                hover_color=active_hover,
                text_color=active_text,
            )
        else:
            btn.configure(state="disabled", fg_color=DISABLED_BG, text_color=DISABLED_TEXT)

    def _build_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(5, weight=1)  # Queue
        self.grid_rowconfigure(7, weight=1)  # Console

        # Header + Update yt-dlp
        header_row = ctk.CTkFrame(self, fg_color="transparent")
        header_row.grid(row=0, column=0, padx=20, pady=(14, 6), sticky="ew")
        ctk.CTkLabel(
            header_row,
            text="Mini YouTube Downloader",
            font=("", 22, "bold"),
            text_color=TEXT_MAIN,
        ).pack(side="left")

        self.update_btn = ctk.CTkButton(
            header_row,
            text="Update yt-dlp",
            width=125,
            height=30,
            fg_color=SURFACE_COLOR,
            hover_color=SURFACE_ALT,
            text_color=ACCENT,
            font=("", 12, "bold"),
            command=self.update_ytdlp,
        )
        self.update_btn.pack(side="right")

        # URL + Format + Playlist + Add
        top_card = ctk.CTkFrame(self, fg_color=SURFACE_COLOR, corner_radius=12)
        top_card.grid(row=1, column=0, padx=20, pady=4, sticky="ew")
        top_card.grid_columnconfigure(0, weight=1)

        self.url_entry = ctk.CTkEntry(
            top_card,
            placeholder_text="Paste YouTube URL and press Enter or click Add...",
            height=38,
            fg_color=BG_COLOR,
            border_color=SURFACE_ALT,
            text_color=TEXT_MAIN,
        )
        self.url_entry.grid(row=0, column=0, padx=(12, 8), pady=10, sticky="ew")
        self.url_entry.bind("<Return>", lambda _e: self.add_to_queue())

        self.format_var = ctk.StringVar(value=self.settings["format"])
        self.format_menu = ctk.CTkSegmentedButton(
            top_card,
            values=["MP4", "MP3"],
            variable=self.format_var,
            width=140,
            height=38,
            selected_color=ACCENT,
            selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_COLOR,
            unselected_hover_color=SURFACE_ALT,
            text_color=TEXT_MAIN,
            command=self._sync_segment_text_color,
        )
        self.format_menu.grid(row=0, column=1, padx=6, pady=10)
        self.after(50, self._sync_segment_text_color)

        self.playlist_var = ctk.BooleanVar(value=self.settings["playlist"])
        self.playlist_chk = ctk.CTkCheckBox(
            top_card,
            text="Playlist",
            variable=self.playlist_var,
            checkbox_width=20,
            checkbox_height=20,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            checkmark_color=ACCENT_TEXT,
            text_color=TEXT_MAIN,
        )
        self.playlist_chk.grid(row=0, column=2, padx=8, pady=10)

        self.add_btn = ctk.CTkButton(
            top_card,
            text="Add to Queue",
            width=125,
            height=38,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=ACCENT_TEXT,
            font=("", 13, "bold"),
            command=self.add_to_queue,
        )
        self.add_btn.grid(row=0, column=3, padx=(6, 12), pady=10)

        # Output Folder row
        folder_card = ctk.CTkFrame(self, fg_color=SURFACE_COLOR, corner_radius=12)
        folder_card.grid(row=2, column=0, padx=20, pady=4, sticky="ew")
        folder_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            folder_card,
            text="Output Folder:",
            text_color=TEXT_MUTED,
            font=("", 12, "bold"),
        ).grid(row=0, column=0, padx=(12, 8), pady=10)

        self.folder_entry = ctk.CTkEntry(
            folder_card,
            height=34,
            fg_color=BG_COLOR,
            border_color=SURFACE_ALT,
            text_color=TEXT_MAIN,
        )
        self.folder_entry.insert(0, self.settings["output_dir"])
        self.folder_entry.grid(row=0, column=1, padx=6, pady=10, sticky="ew")

        self.browse_btn = ctk.CTkButton(
            folder_card,
            text="Browse",
            width=90,
            height=34,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=ACCENT_TEXT,
            font=("", 12, "bold"),
            command=self.pick_folder,
        )
        self.browse_btn.grid(row=0, column=2, padx=6, pady=10)

        self.open_folder_btn = ctk.CTkButton(
            folder_card,
            text="Open Folder",
            width=105,
            height=34,
            fg_color=BG_COLOR,
            hover_color=SURFACE_ALT,
            text_color=TEXT_MAIN,
            font=("", 12, "bold"),
            command=self.open_output_folder,
        )
        self.open_folder_btn.grid(row=0, column=3, padx=(0, 12), pady=10)

        # Now Downloading metadata card
        meta_card = ctk.CTkFrame(self, fg_color=SURFACE_COLOR, corner_radius=12)
        meta_card.grid(row=3, column=0, padx=20, pady=4, sticky="ew")
        meta_card.grid_columnconfigure(1, weight=1)

        self.thumb_label = ctk.CTkLabel(
            meta_card,
            text="No Thumb",
            width=112,
            height=64,
            fg_color=BG_COLOR,
            corner_radius=8,
            text_color=TEXT_MUTED,
            font=("", 11),
        )
        self.thumb_label.grid(row=0, column=0, padx=(12, 10), pady=8)

        meta_text = ctk.CTkFrame(meta_card, fg_color="transparent")
        meta_text.grid(row=0, column=1, padx=(0, 12), pady=8, sticky="ew")
        self.meta_title_lbl = ctk.CTkLabel(
            meta_text,
            text="Idle — waiting for queue",
            font=("", 14, "bold"),
            text_color=TEXT_MAIN,
            anchor="w",
        )
        self.meta_title_lbl.pack(fill="x")
        self.meta_sub_lbl = ctk.CTkLabel(
            meta_text,
            text="Channel: —   |   Duration: —",
            font=("", 12),
            text_color=TEXT_MUTED,
            anchor="w",
        )
        self.meta_sub_lbl.pack(fill="x", pady=(2, 0))

        # Controls + Progress
        ctrl_card = ctk.CTkFrame(self, fg_color=SURFACE_COLOR, corner_radius=12)
        ctrl_card.grid(row=4, column=0, padx=20, pady=4, sticky="ew")
        ctrl_card.grid_columnconfigure(0, weight=1)

        btn_row = ctk.CTkFrame(ctrl_card, fg_color="transparent")
        btn_row.grid(row=0, column=0, padx=12, pady=(10, 6), sticky="ew")

        self.start_btn = ctk.CTkButton(
            btn_row,
            text="Start Queue",
            width=115,
            height=34,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=ACCENT_TEXT,
            font=("", 13, "bold"),
            command=self.start_queue,
        )
        self.start_btn.pack(side="left", padx=(0, 8))

        self.pause_btn = ctk.CTkButton(
            btn_row,
            text="Pause",
            width=95,
            height=34,
            font=("", 13, "bold"),
            command=self.toggle_pause,
        )
        self.pause_btn.pack(side="left", padx=(0, 8))
        self._set_btn_enabled(self.pause_btn, False)

        self.stop_btn = ctk.CTkButton(
            btn_row,
            text="Stop",
            width=85,
            height=34,
            font=("", 13, "bold"),
            command=self.stop_download,
        )
        self.stop_btn.pack(side="left", padx=(0, 8))
        self._set_btn_enabled(
            self.stop_btn, False, active_fg=SURFACE_ALT, active_hover="#315A7A", active_text=DANGER
        )

        self.clear_done_btn = ctk.CTkButton(
            btn_row,
            text="Clear Finished",
            width=115,
            height=34,
            fg_color=BG_COLOR,
            hover_color=SURFACE_ALT,
            text_color=TEXT_MAIN,
            command=self.clear_finished,
        )
        self.clear_done_btn.pack(side="right")

        self.progress = ctk.CTkProgressBar(ctrl_card, progress_color=ACCENT, fg_color=BG_COLOR)
        self.progress.set(0.0)
        self.progress.grid(row=1, column=0, padx=12, pady=(4, 2), sticky="ew")

        self.status_label = ctk.CTkLabel(
            ctrl_card, text="Ready", text_color=TEXT_MUTED, font=("", 12), anchor="w"
        )
        self.status_label.grid(row=2, column=0, padx=12, pady=(0, 10), sticky="ew")

        # Queue section + item actions
        q_header = ctk.CTkFrame(self, fg_color="transparent")
        q_header.grid(row=5, column=0, padx=20, pady=(4, 2), sticky="ew")
        ctk.CTkLabel(
            q_header, text="Download Queue", font=("", 13, "bold"), text_color=TEXT_MAIN
        ).pack(side="left")

        self.target_id_entry = ctk.CTkEntry(
            q_header,
            placeholder_text="#ID",
            width=60,
            height=26,
            fg_color=SURFACE_COLOR,
            border_color=SURFACE_ALT,
            text_color=TEXT_MAIN,
        )
        self.target_id_entry.pack(side="right", padx=(6, 0))

        for label, cmd in (
            ("Remove", self.remove_item),
            ("Retry", self.retry_item),
            ("Move Up", self.move_item_up),
        ):
            ctk.CTkButton(
                q_header,
                text=label,
                width=74,
                height=26,
                fg_color=SURFACE_COLOR,
                hover_color=SURFACE_ALT,
                text_color=TEXT_MAIN,
                font=("", 11, "bold"),
                command=cmd,
            ).pack(side="right", padx=(6, 0))

        self.queue_box = ctk.CTkTextbox(
            self,
            height=115,
            fg_color=SURFACE_COLOR,
            text_color=TEXT_MAIN,
            corner_radius=12,
            state="disabled",
            font=("JetBrains Mono", 11),
        )
        self.queue_box.grid(row=5, column=0, padx=20, pady=(34, 4), sticky="nsew")

        # Console section
        c_header = ctk.CTkFrame(self, fg_color="transparent")
        c_header.grid(row=6, column=0, padx=20, pady=(2, 0), sticky="ew")
        ctk.CTkLabel(
            c_header, text="Console Output", font=("", 13, "bold"), text_color=TEXT_MAIN
        ).pack(side="left")
        ctk.CTkButton(
            c_header,
            text="Clear Log",
            width=80,
            height=24,
            fg_color=SURFACE_COLOR,
            hover_color=SURFACE_ALT,
            text_color=TEXT_MUTED,
            command=self.clear_log,
        ).pack(side="right")

        self.console_box = ctk.CTkTextbox(
            self,
            height=145,
            fg_color="#0D1B26",
            text_color=ACCENT,
            corner_radius=12,
            state="disabled",
            font=("JetBrains Mono", 11),
        )
        self.console_box.grid(row=7, column=0, padx=20, pady=(4, 14), sticky="nsew")

        self._render_queue()

    def _sync_segment_text_color(self, _value: str | None = None):
        buttons = getattr(self.format_menu, "_buttons_dict", {})
        current = self.format_var.get()
        for label, btn in buttons.items():
            btn.configure(text_color=ACCENT_TEXT if label == current else TEXT_MAIN)

    def pick_folder(self):
        current = self.folder_entry.get().strip() or str(Path.home() / "Downloads")
        chosen = pick_output_folder(self, current)
        if chosen:
            self.folder_entry.delete(0, "end")
            self.folder_entry.insert(0, chosen)

    def open_output_folder(self):
        folder = self.folder_entry.get().strip() or str(Path.home() / "Downloads")
        open_in_file_manager(folder)

    def add_to_queue(self):
        url = self.url_entry.get().strip()
        if not url:
            self.status_label.configure(text="Paste a URL before adding to queue.")
            return
        out_dir = self.folder_entry.get().strip() or str(Path.home() / "Downloads")
        audio_only = self.format_var.get() == "MP3"
        playlist = bool(self.playlist_var.get())

        with self._state_lock:
            duplicate = any(
                it.url == url and it.audio_only == audio_only and it.status in ("Queued", "Downloading", "Paused")
                for it in self.items
            )
            if duplicate:
                self._append_log(f"[warn] Duplicate URL+format already active in queue: {url}")
                return
            item = QueueItem(
                id=self._next_id,
                url=url,
                audio_only=audio_only,
                playlist=playlist,
                output_dir=out_dir,
            )
            self._next_id += 1
            self.items.append(item)

        self.url_entry.delete(0, "end")
        self._render_queue()
        self._append_log(
            f"[queue] Added #{item.id} ({'MP3' if audio_only else 'MP4'}{', PL' if playlist else ''}): {url}"
        )

    def _parse_target_id(self) -> int | None:
        raw = self.target_id_entry.get().strip().lstrip("#")
        if raw.isdigit():
            return int(raw)
        with self._state_lock:
            first_err = next((it.id for it in self.items if it.status in ("Error", "Stopped")), None)
            if first_err is not None:
                return first_err
            return self.items[-1].id if self.items else None

    def remove_item(self):
        target_id = self._parse_target_id()
        if target_id is None:
            return
        with self._state_lock:
            self.items = [
                it for it in self.items
                if not (it.id == target_id and it.status not in ("Downloading", "Paused"))
            ]
        self._render_queue()

    def retry_item(self):
        target_id = self._parse_target_id()
        if target_id is None:
            return
        with self._state_lock:
            for it in self.items:
                if it.id == target_id and it.status in ("Error", "Stopped", "Done"):
                    it.status = "Queued"
                    it.progress = 0.0
        self._render_queue()

    def move_item_up(self):
        target_id = self._parse_target_id()
        if target_id is None:
            return
        with self._state_lock:
            idx = next((i for i, it in enumerate(self.items) if it.id == target_id), -1)
            if idx > 0 and self.items[idx].status == "Queued":
                self.items[idx - 1], self.items[idx] = self.items[idx], self.items[idx - 1]
        self._render_queue()

    def clear_finished(self):
        with self._state_lock:
            self.items = [
                it for it in self.items if it.status in ("Queued", "Downloading", "Paused", "Stopping")
            ]
        self._render_queue()

    def clear_log(self):
        self.console_box.configure(state="normal")
        self.console_box.delete("1.0", "end")
        self.console_box.configure(state="disabled")

    def update_ytdlp(self):
        if self._updating_ytdlp:
            return
        self._updating_ytdlp = True
        self._set_btn_enabled(self.update_btn, False)
        self._append_log("[update] Upgrading yt-dlp...")

        def _run():
            try:
                cmd = (
                    ["uv", "pip", "install", "--upgrade", "yt-dlp[default]"]
                    if shutil.which("uv")
                    else [sys.executable, "-m", "pip", "install", "-U", "yt-dlp[default]"]
                )
                proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
                out = (proc.stdout + "\n" + proc.stderr).strip()
                if out:
                    self._ui_events.put(("log", out))
                self._ui_events.put(
                    ("log", "[update] Done." if proc.returncode == 0 else f"[update] Failed ({proc.returncode}).")
                )
            finally:
                self._ui_events.put(("update_done", None))

        threading.Thread(target=_run, daemon=True).start()

    def start_queue(self):
        with self._state_lock:
            if self._queue_running:
                return
            has_pending = any(it.status in ("Queued", "Paused", "Stopped", "Error") for it in self.items)

        if not has_pending:
            if self.url_entry.get().strip():
                self.add_to_queue()
            else:
                self.status_label.configure(text="Queue is empty.")
                return

        with self._state_lock:
            for it in self.items:
                if it.status in ("Stopped", "Error"):
                    it.status = "Queued"
                    it.progress = 0.0
            self._queue_running = True

        self._set_btn_enabled(self.start_btn, False)
        self._set_btn_enabled(self.pause_btn, True)
        self.pause_btn.configure(text="Pause")
        self._set_btn_enabled(
            self.stop_btn, True, active_fg=SURFACE_ALT, active_hover="#315A7A", active_text=DANGER
        )
        self._render_queue()
        threading.Thread(target=self._worker_loop, daemon=True).start()

    def toggle_pause(self):
        with self._state_lock:
            running = self._queue_running
            active = self._active_item
        if not running:
            return
        if self.controller.is_paused:
            self.controller.resume()
            self._ui_events.put(("item_status", (active, "Downloading", None)))
            self.pause_btn.configure(text="Pause")
            self.status_label.configure(text="Resumed")
        else:
            self.controller.pause()
            self._ui_events.put(("item_status", (active, "Paused", None)))
            self.pause_btn.configure(text="Resume")
            self.status_label.configure(text="Paused")

    def stop_download(self):
        with self._state_lock:
            active = self._active_item
        if active is not None:
            self._ui_events.put(("item_status", (active, "Stopping", None)))
        self.controller.stop()

    def _on_worker_progress(self, pct: float, line: str):
        with self._state_lock:
            active = self._active_item
        self._ui_events.put(("item_progress", (active, pct, line)))

    def _load_thumb_bytes(self, url: str) -> bytes | None:
        try:
            with urllib.request.urlopen(url, timeout=8) as resp:
                return resp.read()
        except Exception:
            return None

    def _worker_loop(self):
        try:
            while True:
                with self._state_lock:
                    next_item = next(
                        (it for it in self.items if it.status in ("Queued", "Paused")),
                        None,
                    )
                    if next_item is None:
                        break
                    self._active_item = next_item

                self._ui_events.put(("item_status", (next_item, "Downloading", None)))
                self._ui_events.put(("meta_loading", next_item))

                try:
                    meta = fetch_metadata(next_item.url, playlist=next_item.playlist)
                    next_item.meta = meta
                    next_item.title = meta.title
                    thumb_bytes = self._load_thumb_bytes(meta.thumbnail_url) if (HAS_PIL and meta.thumbnail_url) else None
                    self._ui_events.put(("meta_ready", (next_item, meta, thumb_bytes)))
                except Exception as exc:
                    self._ui_events.put(("log", f"[meta] Could not fetch metadata for #{next_item.id}: {exc}"))

                try:
                    self.controller.run_item(next_item, max_attempts=4, retry_delay=2.0)
                    self._ui_events.put(("item_status", (next_item, "Done", 1.0)))
                    self._ui_events.put(("log", f"[done] #{next_item.id} completed."))
                except DownloadStopped:
                    self._ui_events.put(("item_status", (next_item, "Stopped", None)))
                    self._ui_events.put(("log", f"[stopped] #{next_item.id} cancelled."))
                except Exception as exc:
                    self._ui_events.put(("item_status", (next_item, "Error", 0.0)))
                    self._ui_events.put(
                        ("log", f"[error] #{next_item.id} failed after 4 attempts: {exc}")
                    )

                with self._state_lock:
                    self._active_item = None
        finally:
            self._ui_events.put(("queue_done", None))

    def _poll_events(self):
        try:
            while True:
                kind, payload = self._ui_events.get_nowait()
                if kind == "log":
                    self._append_log(payload)
                elif kind == "meta_loading":
                    item = payload
                    self.meta_title_lbl.configure(text=f"Fetching metadata for #{item.id}...")
                    self.meta_sub_lbl.configure(text=item.url)
                elif kind == "meta_ready":
                    _item, meta, thumb_bytes = payload
                    self.meta_title_lbl.configure(text=meta.title)
                    self.meta_sub_lbl.configure(
                        text=f"Channel: {meta.uploader}   |   Duration: {meta.duration_str}"
                    )
                    if HAS_PIL and thumb_bytes:
                        try:
                            img = Image.open(io.BytesIO(thumb_bytes)).convert("RGB")
                            self._thumb_image = ctk.CTkImage(light_image=img, dark_image=img, size=(112, 64))
                            self.thumb_label.configure(image=self._thumb_image, text="")
                        except Exception:
                            self.thumb_label.configure(image=None, text="No Thumb")
                    else:
                        self.thumb_label.configure(image=None, text="No Thumb")
                elif kind == "item_progress":
                    item, pct, text = payload
                    if item is not None:
                        item.progress = pct
                    self.progress.set(max(0.0, min(pct, 1.0)))
                    self.status_label.configure(text=text)
                    self._render_queue()
                elif kind == "item_status":
                    item, status, pct = payload
                    if item is not None:
                        item.status = status
                        if pct is not None:
                            item.progress = pct
                    self._render_queue()
                elif kind == "update_done":
                    self._updating_ytdlp = False
                    self._set_btn_enabled(self.update_btn, True, active_fg=SURFACE_COLOR, active_hover=SURFACE_ALT, active_text=ACCENT)
                elif kind == "queue_done":
                    with self._state_lock:
                        self._queue_running = False
                        self._active_item = None
                    self._set_btn_enabled(self.start_btn, True)
                    self._set_btn_enabled(self.pause_btn, False)
                    self.pause_btn.configure(text="Pause")
                    self._set_btn_enabled(
                        self.stop_btn, False, active_fg=SURFACE_ALT, active_hover="#315A7A", active_text=DANGER
                    )
                    self.status_label.configure(text="Queue finished")
        except queue.Empty:
            pass
        self.after(80, self._poll_events)

    def _render_queue(self):
        with self._state_lock:
            snapshot = [
                (it.id, it.status, it.audio_only, it.playlist, it.progress, it.title or it.url)
                for it in self.items
            ]

        self.queue_box.configure(state="normal")
        self.queue_box.delete("1.0", "end")
        if not snapshot:
            self.queue_box.insert("end", "No items in queue.\n")
        else:
            for item_id, status, audio_only, playlist, progress, label in snapshot:
                fmt = "MP3" if audio_only else "MP4"
                pl = "PL" if playlist else "--"
                pct = f"{progress * 100:5.1f}%"
                self.queue_box.insert(
                    "end",
                    f"#{item_id:<3} [{status:<11}] {fmt} {pl}  {pct}  |  {label}\n",
                )
        self.queue_box.configure(state="disabled")

    def _append_log(self, msg: str):
        self.console_box.configure(state="normal")
        self.console_box.insert("end", msg + "\n")
        self.console_box.see("end")
        self.console_box.configure(state="disabled")


def main():
    app = MiniYTDLApp()
    app.mainloop()


if __name__ == "__main__":
    main()
