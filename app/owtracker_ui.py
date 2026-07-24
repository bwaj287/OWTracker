from __future__ import annotations

import ctypes
import json
import os
import queue
import threading
import time
import tkinter as tk
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import messagebox, ttk
from ctypes import wintypes

from PIL import Image, ImageDraw, ImageOps, ImageTk

from database import (
    add_debug_mark,
    all_tracked_player_histories,
    clear_debug_marks,
    delete_debug_mark,
    delete_match,
    debug_mark_count,
    latest_matches,
    latest_opening_scans,
    merge_player_names,
    match_players,
    opening_scan_players,
    player_history,
    player_name_merge_plan,
    player_recent_matches,
    set_player_note,
    update_match_player_name,
    update_match_player_hero,
    update_match_result,
    update_opening_scan_player_name,
)
from hero_recognition import load_hero_manifest
from marked_ocr_repair import repair_all_debug_marks
from opening_scan import process_opening_scan
from scoreboard_ocr import ocr_engine, ocr_runtime_info
from owtracker_hotkey import (
    USER32,
    ForegroundWindow,
    format_window,
    get_foreground_window,
    looks_like_overwatch,
    save_monitor_capture,
)
from process_screenshot import process_and_store_screenshot
from screenshot_archive import resolve_screenshot_path


KERNEL32 = ctypes.windll.kernel32
WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
VK_MINUS = 0xBD
VK_EQUALS = 0xBB
VK_W = 0x57
VK_L = 0x4C
VK_D = 0x44
DEBOUNCE_SECONDS = 0.65
EQUALS_SEQUENCE_SECONDS = 0.8
EQUALS_RESULT_KEYS = {
    VK_W: "W",
    VK_L: "L",
    VK_D: "D",
}

BASE_DIR = Path(__file__).resolve().parents[1]
BALL_ICON_PATH = BASE_DIR / "data" / "official_heroes" / "portraits" / "wrecking-ball.png"
UI_ASSET_DIR = BASE_DIR / "assets" / "ui"
PERFORMANCE_LOG_PATH = BASE_DIR / "data" / "performance_log.jsonl"
HERO_STICKER_SLUGS = ("wrecking-ball", "tracer", "reinhardt", "juno", "kiriko")

COLORS = {
    "bg": "#050b13",
    "panel": "#0d1724",
    "panel_2": "#132033",
    "panel_3": "#1a3048",
    "panel_4": "#29445f",
    "line": "#34506b",
    "text": "#f5f8fc",
    "muted": "#9cb4cc",
    "muted_2": "#d2e4f6",
    "blue": "#00a8e8",
    "blue_dark": "#086b9d",
    "orange": "#f99e1a",
    "orange_dark": "#965c10",
    "red": "#e55645",
    "green": "#31c27c",
}

BUTTON_STYLES = {
    "primary": {
        "bg": COLORS["orange"],
        "hover": "#ffb343",
        "pressed": COLORS["orange_dark"],
        "fg": "#06111c",
        "border": "#ffc46b",
    },
    "scan": {
        "bg": COLORS["blue"],
        "hover": "#2fc6ff",
        "pressed": COLORS["blue_dark"],
        "fg": "#06111c",
        "border": "#7bdcff",
    },
    "success": {
        "bg": COLORS["green"],
        "hover": "#4fdc98",
        "pressed": "#1e8a59",
        "fg": "#06110c",
        "border": "#7ff0ba",
    },
    "danger": {
        "bg": COLORS["red"],
        "hover": "#ff725f",
        "pressed": "#9e3329",
        "fg": "#ffffff",
        "border": "#ff9588",
    },
    "warning": {
        "bg": COLORS["orange_dark"],
        "hover": COLORS["orange"],
        "pressed": "#6f4309",
        "fg": "#ffffff",
        "border": "#c98022",
    },
    "selected": {
        "bg": COLORS["blue_dark"],
        "hover": COLORS["blue"],
        "pressed": "#064f76",
        "fg": "#ffffff",
        "border": COLORS["blue"],
    },
    "secondary": {
        "bg": COLORS["panel_3"],
        "hover": "#254563",
        "pressed": COLORS["blue_dark"],
        "fg": COLORS["text"],
        "border": COLORS["line"],
    },
    "ghost": {
        "bg": COLORS["panel_4"],
        "hover": "#365774",
        "pressed": COLORS["panel_3"],
        "fg": COLORS["muted_2"],
        "border": "#456582",
    },
}

TEAM_LABELS = {
    "blue": "blue",
    "red": "red",
    "blue/red": "blue/red",
    "unknown": "unknown",
}

TOTAL_SCOPE_LABELS = {
    "day": "Daily",
    "24h": "24H",
    "week": "Week",
    "month": "Month",
    "total": "Total",
}

PLAYER_NOTE_LABELS = {
    "thrower": ("\u9001", "\u9001"),
    "toxic": ("\u81ed", "\u5634\u81ed"),
    "smurf": ("\u70b8", "\u70b8"),
    "bad": ("\u83dc", "\u83dc\u903c"),
}

WATCH_KDA_THRESHOLD = 3.0
WATCH_WIN_RATE_THRESHOLD = 50.0
WATCH_LABEL = "\u4f4e?"

PLAYER_COLUMNS = (
    ("note", "Mark", 0.04, 48),
    ("team", "Side", 0.055, 62),
    ("player", "Player", 0.132, 126),
    ("hero", "Hero", 0.125, 118),
    ("matches", "Seen", 0.075, 78),
    ("total_wr", "Total WR", 0.075, 76),
    ("teammate_wld", "Team WDL", 0.09, 92),
    ("teammate_wr", "Team WR", 0.075, 78),
    ("opponent_wld", "Opp WDL", 0.09, 92),
    ("opponent_wr", "Opp WR", 0.075, 78),
    ("avg_kad", "Avg K/A/D", 0.105, 104),
    ("kda", "KDA", 0.045, 56),
    ("kd", "K/D", 0.045, 54),
    ("match_kad", "Match K/A/D", 0.09, 110),
)

PLAYER_COLUMN_ANCHORS = {
    "note": "center",
    "team": "center",
    "matches": "center",
    "total_wr": "center",
    "teammate_wld": "center",
    "teammate_wr": "center",
    "opponent_wld": "center",
    "opponent_wr": "center",
    "avg_kad": "center",
    "kda": "center",
    "kd": "center",
    "match_kad": "center",
}



class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


KeyboardProc = ctypes.WINFUNCTYPE(wintypes.LPARAM, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

USER32.SetWindowsHookExW.argtypes = [ctypes.c_int, KeyboardProc, wintypes.HINSTANCE, wintypes.DWORD]
USER32.SetWindowsHookExW.restype = ctypes.c_void_p
USER32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
USER32.CallNextHookEx.restype = wintypes.LPARAM
USER32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
USER32.UnhookWindowsHookEx.restype = wintypes.BOOL
KERNEL32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
KERNEL32.GetModuleHandleW.restype = wintypes.HMODULE


class OWTrackerUI:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.hotkey_events: queue.Queue[object] = queue.Queue()
        self.capture_jobs: queue.Queue[dict[str, object]] = queue.Queue()
        self.capture_processor_lock = threading.Lock()
        self.capture_processor_running = False
        self.keyboard_hook = None
        self.keyboard_proc = None
        self.last_hotkey_at: dict[int, float] = {}
        self.pending_equals_token = 0
        self.pending_equals_until = 0.0
        self.suppressed_result_suffix_vk: int | None = None
        self.has_player_rows = False
        self.view_mode = "match"
        self.match_rows: list[dict[str, object]] = []
        self.match_index = 0
        self.current_match_id: int | None = None
        self.result_buttons: dict[str | None, tk.Button] = {}
        self.result_button_colors: dict[str | None, str] = {}
        self.result_label_var = tk.StringVar(value="BLUE RESULT")
        self.total_scope = "total"
        self.total_scope_buttons: dict[str, tk.Button] = {}
        self.player_row_sort_values: dict[str, dict[str, object]] = {}
        self.player_row_players: dict[str, dict[str, object]] = {}
        self.selected_player_name: str | None = None
        self.selected_player_context: dict[str, object] | None = None
        self.sort_column: str | None = None
        self.sort_descending = True
        self.auto_history_sort_active = False
        self.current_screenshot_path: str | None = None
        self.current_debug_context_type = "screenshot"
        self.current_debug_context_id: int | None = None
        self.preview_photo: ImageTk.PhotoImage | None = None
        self.preview_resize_job: str | None = None
        self.player_screenshot_matches: list[dict[str, object]] = []
        self.player_screenshot_index = 0
        self.player_screenshot_player_name: str | None = None
        self.recent_match_items: list[dict[str, object]] = []
        self.recent_scan_items: list[dict[str, object]] = []
        self.main_pane: tk.PanedWindow | None = None
        self.hero_options: list[dict[str, str]] = []
        self.hero_deck_photos: dict[str, ImageTk.PhotoImage] = {}
        self.hero_deck_items: dict[int, str] = {}
        self.selected_hero_slug: str | None = None
        self.drag_hero_slug: str | None = None
        self.drag_start_xy: tuple[int, int] | None = None
        self.drag_feedback: tk.Toplevel | None = None

        self.root.title("OWTracker")
        self.root.geometry("1410x1120")
        self.root.minsize(1000, 760)
        self.root.configure(bg=COLORS["bg"])
        self.app_icon_photo = self.load_ball_photo((48, 48))
        self.header_icon_photo = self.load_ball_photo((62, 62))
        self.header_banner_photo = self.load_ui_asset_photo("ow_header_banner.png")
        self.header_strip_photo = self.load_ui_asset_photo("ow_hero_sticker_strip.png")
        self.empty_preview_photo = self.load_ui_asset_photo("ow_empty_preview.png", (520, 330))
        self.review_backplate_photo = self.load_ui_asset_photo("ow_review_backplate.png", (470, 80))
        self.hero_strip_photo = self.load_hero_strip_photo((440, 52))
        self.load_hero_options()
        if self.app_icon_photo is not None:
            self.root.iconphoto(True, self.app_icon_photo)

        self.status_var = tk.StringVar(
            value="Ready. - scans lobby; = records; =w/=l/=d records with blue result."
        )
        self.foreground_var = tk.StringVar(value="Foreground: unknown")
        self.last_action_var = tk.StringVar(value="Last action: none")
        self.performance_var = tk.StringVar(value="Last - perf: waiting for scan")
        self.ocr_queue_var = tk.StringVar(value="OCR queue: idle")
        self.mark_status_var = tk.StringVar(value="Debug marks: 0")
        self.mark_badge_var = tk.StringVar(value="0")
        self.match_title_var = tk.StringVar(value="Loading latest match...")
        self.match_meta_var = tk.StringVar(value="Matches: loading...")
        self.preview_title_var = tk.StringVar(value="Screenshot check")
        self.review_summary_var = tk.StringVar(value="Select a match or capture to review.")
        self.preview_path_var = tk.StringVar(value="No screenshot selected.")
        self.player_screenshot_nav_var = tk.StringVar(value="Click a player row in Daily/24H/Week/Month/Total to preview their matches.")
        self.player_hint_var = tk.StringVar(
            value="blue = teammate, red = opponent. Teammate and opponent win rates are tracked separately."
        )
        self.player_detail_title_var = tk.StringVar(value="PLAYER HISTORY")
        self.player_detail_summary_var = tk.StringVar(value="Click a player row to see their previous matches.")
        self.player_note_var = tk.StringVar(value="Mark: none")
        self.player_note_buttons: dict[str | None, tk.Button] = {}

        self.build_layout()
        self.root.bind("<Configure>", self.resize_panels)
        self.install_keyboard_hook()
        self.refresh_data()
        self.show_latest_match()
        self.poll_hotkeys()
        self.poll_worker_events()
        self.poll_mark_status()
        self.update_foreground_label()

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def load_ui_asset_photo(
        self,
        filename: str,
        size: tuple[int, int] | None = None,
        *,
        fit: bool = False,
    ) -> ImageTk.PhotoImage | None:
        path = UI_ASSET_DIR / filename
        if not path.exists():
            return None
        try:
            image = Image.open(path).convert("RGBA")
            if size is not None:
                if fit:
                    image = ImageOps.fit(image, size, Image.Resampling.LANCZOS)
                else:
                    image = ImageOps.contain(image, size, Image.Resampling.LANCZOS)
            return ImageTk.PhotoImage(image)
        except Exception:
            return None

    def load_ball_photo(self, size: tuple[int, int]) -> ImageTk.PhotoImage | None:
        if not BALL_ICON_PATH.exists():
            return None
        try:
            portrait_size = max(18, min(size) - 10)
            image = Image.open(BALL_ICON_PATH).convert("RGBA")
            image = ImageOps.fit(image, (portrait_size, portrait_size), Image.Resampling.LANCZOS)
            canvas = Image.new("RGBA", size, (0, 0, 0, 0))
            draw = ImageDraw.Draw(canvas)
            shadow_box = (4, 5, size[0] - 3, size[1] - 2)
            badge_box = (2, 1, size[0] - 5, size[1] - 6)
            draw.ellipse(shadow_box, fill=(0, 0, 0, 90))
            draw.ellipse(badge_box, fill=(13, 24, 37, 255), outline=(249, 158, 26, 235), width=2)
            draw.arc(badge_box, 210, 322, fill=(0, 168, 232, 245), width=3)
            draw.arc(badge_box, 35, 126, fill=(245, 248, 252, 180), width=2)
            mask = Image.new("L", image.size, 0)
            ImageDraw.Draw(mask).ellipse((0, 0, image.width - 1, image.height - 1), fill=255)
            x = (size[0] - image.width) // 2
            y = (size[1] - image.height) // 2 - 1
            canvas.paste(image, (x, y), mask)
            return ImageTk.PhotoImage(canvas)
        except Exception:
            return None

    def load_hero_strip_photo(self, size: tuple[int, int]) -> ImageTk.PhotoImage | None:
        portraits_dir = BASE_DIR / "data" / "official_heroes" / "portraits"
        try:
            canvas = Image.new("RGBA", size, (0, 0, 0, 0))
            draw = ImageDraw.Draw(canvas)
            draw.rounded_rectangle(
                (0, 0, size[0] - 1, size[1] - 1),
                radius=18,
                fill=(9, 18, 29, 210),
                outline=(49, 70, 93, 220),
                width=1,
            )
            draw.polygon(
                [(size[0] - 170, 0), (size[0], 0), (size[0], size[1]), (size[0] - 112, size[1])],
                fill=(0, 168, 232, 26),
            )
            draw.line((16, size[1] - 6, size[0] - 16, size[1] - 6), fill=(249, 158, 26, 150), width=2)

            portrait_size = max(30, min(40, size[1] - 14))
            gap = 7
            x = 12
            for slug in HERO_STICKER_SLUGS:
                path = portraits_dir / f"{slug}.png"
                if not path.exists():
                    continue
                portrait = Image.open(path).convert("RGBA")
                portrait = ImageOps.fit(portrait, (portrait_size, portrait_size), Image.Resampling.LANCZOS)
                tile = Image.new("RGBA", (portrait_size + 8, portrait_size + 8), (0, 0, 0, 0))
                tile_draw = ImageDraw.Draw(tile)
                tile_draw.ellipse((0, 0, tile.width - 1, tile.height - 1), fill=(14, 25, 38, 245), outline=(199, 218, 238, 135), width=1)
                tile_draw.arc((1, 1, tile.width - 2, tile.height - 2), 210, 330, fill=(249, 158, 26, 190), width=2)
                mask = Image.new("L", portrait.size, 0)
                ImageDraw.Draw(mask).ellipse((0, 0, portrait_size - 1, portrait_size - 1), fill=255)
                tile.paste(portrait, (4, 4), mask)
                canvas.alpha_composite(tile, (x, (size[1] - tile.height) // 2))
                x += tile.width + gap

            draw.text((x + 7, 12), "review deck", fill=(199, 216, 235, 225))
            draw.text((x + 7, 29), "scan / record / verify", fill=(151, 171, 194, 195))
            return ImageTk.PhotoImage(canvas)
        except Exception:
            return None

    def load_hero_options(self) -> None:
        heroes = load_hero_manifest()
        portraits_dir = BASE_DIR / "data" / "official_heroes" / "portraits"
        self.hero_options = []
        for hero in heroes.values():
            portrait_path = portraits_dir / f"{hero.slug}.png"
            if not portrait_path.exists():
                continue
            self.hero_options.append(
                {
                    "slug": hero.slug,
                    "name": hero.name,
                    "role": hero.role,
                    "portrait_path": str(portrait_path),
                }
            )

    def make_hero_deck_photo(self, slug: str, size: int = 42) -> ImageTk.PhotoImage | None:
        hero = next((option for option in self.hero_options if option["slug"] == slug), None)
        if hero is None:
            return None
        try:
            portrait = Image.open(hero["portrait_path"]).convert("RGBA")
            portrait = ImageOps.fit(portrait, (size, size), Image.Resampling.LANCZOS)
            canvas = Image.new("RGBA", (size + 8, size + 8), (0, 0, 0, 0))
            draw = ImageDraw.Draw(canvas)
            draw.ellipse((1, 2, size + 6, size + 7), fill=(0, 0, 0, 115))
            draw.ellipse((0, 0, size + 5, size + 5), fill=(12, 23, 36, 255), outline=(199, 218, 238, 150), width=1)
            draw.arc((1, 1, size + 4, size + 4), 210, 332, fill=(249, 158, 26, 210), width=2)
            mask = Image.new("L", portrait.size, 0)
            ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
            canvas.paste(portrait, (3, 3), mask)
            return ImageTk.PhotoImage(canvas)
        except Exception:
            return None

    def build_hero_deck(self, parent: tk.Widget) -> None:
        deck_frame = tk.Frame(parent, bg=COLORS["panel_2"], highlightbackground=COLORS["line"], highlightthickness=1)
        deck_frame.pack(fill="x", padx=12, pady=(0, 8))
        header = tk.Frame(deck_frame, bg=COLORS["panel_2"])
        header.pack(fill="x", padx=9, pady=(6, 0))
        tk.Label(
            header,
            text="HERO DECK",
            bg=COLORS["panel_2"],
            fg=COLORS["orange"],
            font=("Bahnschrift SemiBold", 9),
            anchor="w",
        ).pack(side="left")
        self.hero_deck_hint_var = tk.StringVar(value="drag a hero onto a Match row to fix misses")
        tk.Label(
            header,
            textvariable=self.hero_deck_hint_var,
            bg=COLORS["panel_2"],
            fg=COLORS["muted"],
            font=("Segoe UI", 8),
            anchor="e",
        ).pack(side="right")

        canvas_frame = tk.Frame(deck_frame, bg=COLORS["panel_2"])
        canvas_frame.pack(fill="x", padx=8, pady=(3, 6))
        self.hero_deck_canvas = tk.Canvas(
            canvas_frame,
            height=86,
            bg="#0b1724",
            bd=0,
            highlightthickness=0,
            cursor="hand2",
        )
        self.hero_deck_canvas.pack(fill="x", expand=True)
        scrollbar = ttk.Scrollbar(
            canvas_frame,
            orient="horizontal",
            command=self.hero_deck_canvas.xview,
            style="OW.Horizontal.TScrollbar",
        )
        scrollbar.pack(fill="x", pady=(2, 0))
        self.hero_deck_canvas.configure(xscrollcommand=scrollbar.set)
        self.hero_deck_canvas.bind("<Configure>", self.handle_hero_deck_configure)
        self.hero_deck_canvas.bind("<MouseWheel>", self.handle_hero_deck_mousewheel)
        self.hero_deck_canvas.bind("<ButtonPress-1>", self.start_hero_drag)
        self.hero_deck_canvas.bind("<B1-Motion>", self.move_hero_drag)
        self.hero_deck_canvas.bind("<ButtonRelease-1>", self.finish_hero_drag)
        self.draw_hero_deck()

    def draw_hero_deck(self) -> None:
        canvas = getattr(self, "hero_deck_canvas", None)
        if canvas is None:
            return

        canvas.delete("all")
        self.hero_deck_items.clear()
        self.hero_deck_photos.clear()
        if not self.hero_options:
            canvas.create_text(
                12,
                34,
                text="No hero portraits found.",
                anchor="w",
                fill=COLORS["muted"],
                font=("Segoe UI", 9),
            )
            return

        x = 10
        tile_width = 82
        for hero in self.hero_options:
            slug = hero["slug"]
            photo = self.make_hero_deck_photo(slug, 46)
            if photo is None:
                continue
            self.hero_deck_photos[slug] = photo
            selected = slug == self.selected_hero_slug
            outline = COLORS["orange"] if selected else "#31465d"
            fill = "#14263a" if selected else "#0d1a29"
            rect_id = canvas.create_rectangle(
                x,
                6,
                x + tile_width - 5,
                78,
                fill=fill,
                outline=outline,
                width=2 if selected else 1,
            )
            image_id = canvas.create_image(x + 38, 34, image=photo)
            display_name = hero["name"]
            if len(display_name) > 10:
                display_name = display_name[:9] + "..."
            text_id = canvas.create_text(
                x + 38,
                70,
                text=display_name,
                fill=COLORS["muted_2"],
                font=("Segoe UI Semibold", 8),
            )
            for item_id in (rect_id, image_id, text_id):
                self.hero_deck_items[item_id] = slug
            x += tile_width

        canvas.configure(scrollregion=(0, 0, max(x + 4, canvas.winfo_width()), 86))

    def handle_hero_deck_configure(self, _event: tk.Event) -> None:
        self.draw_hero_deck()

    def handle_hero_deck_mousewheel(self, event: tk.Event) -> str:
        canvas = getattr(self, "hero_deck_canvas", None)
        if canvas is None:
            return "break"
        direction = -1 if event.delta > 0 else 1
        canvas.xview_scroll(direction * 5, "units")
        return "break"

    def hero_slug_from_deck_event(self, event: tk.Event) -> str | None:
        canvas = getattr(self, "hero_deck_canvas", None)
        if canvas is None:
            return None
        x = canvas.canvasx(event.x)
        y = canvas.canvasy(event.y)
        items = canvas.find_overlapping(x - 2, y - 2, x + 2, y + 2)
        for item_id in reversed(items):
            slug = self.hero_deck_items.get(item_id)
            if slug:
                return slug
        closest = canvas.find_closest(x, y)
        if closest:
            item_id = int(closest[0])
            return self.hero_deck_items.get(item_id)
        return None

    def hero_option(self, slug: str) -> dict[str, str] | None:
        return next((hero for hero in self.hero_options if hero["slug"] == slug), None)

    def start_hero_drag(self, event: tk.Event) -> None:
        slug = self.hero_slug_from_deck_event(event)
        if slug is None:
            return
        self.selected_hero_slug = slug
        self.drag_hero_slug = slug
        self.drag_start_xy = (event.x_root, event.y_root)
        self.draw_hero_deck()
        hero = self.hero_option(slug)
        if hero:
            self.hero_deck_hint_var.set(f"selected {hero['name']} | drag onto a Match row")

    def move_hero_drag(self, event: tk.Event) -> None:
        if not self.drag_hero_slug:
            return
        if self.drag_feedback is None:
            self.show_hero_drag_feedback(event)
        else:
            self.drag_feedback.geometry(f"+{event.x_root + 14}+{event.y_root + 14}")

    def show_hero_drag_feedback(self, event: tk.Event) -> None:
        if not self.drag_hero_slug:
            return
        hero = self.hero_option(self.drag_hero_slug)
        if hero is None:
            return
        feedback = tk.Toplevel(self.root)
        feedback.overrideredirect(True)
        feedback.attributes("-topmost", True)
        feedback.attributes("-alpha", 0.90)
        frame = tk.Frame(feedback, bg=COLORS["panel_3"], highlightbackground=COLORS["orange"], highlightthickness=1)
        frame.pack()
        photo = self.hero_deck_photos.get(self.drag_hero_slug) or self.make_hero_deck_photo(self.drag_hero_slug, 36)
        if photo is not None:
            label = tk.Label(frame, image=photo, bg=COLORS["panel_3"])
            label.image = photo
            label.pack(side="left", padx=(5, 3), pady=4)
        tk.Label(
            frame,
            text=hero["name"],
            bg=COLORS["panel_3"],
            fg=COLORS["text"],
            font=("Bahnschrift SemiBold", 10),
        ).pack(side="left", padx=(2, 8), pady=6)
        feedback.geometry(f"+{event.x_root + 14}+{event.y_root + 14}")
        self.drag_feedback = feedback

    def finish_hero_drag(self, event: tk.Event) -> None:
        slug = self.drag_hero_slug
        self.drag_hero_slug = None
        self.drag_start_xy = None
        if self.drag_feedback is not None:
            try:
                self.drag_feedback.destroy()
            except tk.TclError:
                pass
            self.drag_feedback = None
        if slug is None:
            return
        self.apply_dragged_hero_to_player(event, slug)

    def apply_dragged_hero_to_player(self, event: tk.Event, slug: str) -> None:
        hero = self.hero_option(slug)
        if hero is None:
            return
        if self.view_mode != "match" or self.current_match_id is None:
            self.hero_deck_hint_var.set(f"{hero['name']} selected | open Latest/Previous match before applying")
            self.log(f"Hero drag skipped: {hero['name']} can only be applied to a concrete match view.")
            return

        tree_x = event.x_root - self.player_tree.winfo_rootx()
        tree_y = event.y_root - self.player_tree.winfo_rooty()
        if tree_x < 0 or tree_y < 0 or tree_x > self.player_tree.winfo_width() or tree_y > self.player_tree.winfo_height():
            self.hero_deck_hint_var.set(f"{hero['name']} selected | drop on a player row")
            return

        item_id = self.player_tree.identify_row(tree_y)
        if not item_id:
            self.hero_deck_hint_var.set(f"{hero['name']} selected | drop on a player row")
            return
        player = self.player_row_players.get(item_id)
        if not player:
            return
        team = str(player.get("team") or "").strip().lower()
        try:
            slot_index = int(player.get("slot_index") or 0)
        except (TypeError, ValueError):
            slot_index = 0
        if team not in ("blue", "red") or slot_index <= 0:
            self.log("Hero drag skipped: selected row has no match slot.")
            return

        match_id = int(self.current_match_id)
        old_hero = str(player.get("match_hero_name") or player.get("hero_name") or "").strip() or "None"
        update_match_player_hero(
            match_id=match_id,
            team=team,
            slot_index=slot_index,
            hero_slug=hero["slug"],
            hero_name=hero["name"],
            hero_confidence=1.0,
        )
        player_name = str(player.get("player_name") or f"{team} {slot_index}")
        mark_note = (
            "Manual hero correction from hero deck: "
            f"match #{match_id} {team}{slot_index} {player_name} {old_hero} -> {hero['name']}."
        )
        if self.current_screenshot_path:
            mark_id = add_debug_mark(
                context_type="match",
                context_id=match_id,
                screenshot_path=self.current_screenshot_path,
                note=mark_note,
            )
            self.log(f"Debug mark #{mark_id} saved for manual hero correction.")
            self.refresh_mark_status()
        self.log(f"Hero fixed: match #{match_id} {team}{slot_index} {player_name} -> {hero['name']}.")
        self.status_var.set(f"Hero fixed: {player_name} -> {hero['name']}")
        self.hero_deck_hint_var.set(f"applied {hero['name']} to {player_name}")
        self.refresh_data()
        self.show_match_by_id(match_id)

    def crop_screenshot_for_preview(self, image: Image.Image) -> Image.Image:
        width, height = image.size
        if width / max(1, height) < 1.55:
            return image

        left = int(width * 0.20)
        right = int(width * 0.80)
        if right - left < 500:
            return image
        return image.crop((left, 0, right, height))

    @staticmethod
    def format_timestamp_minute(value: object) -> str:
        text = str(value or "").strip()
        if not text:
            return "-"
        try:
            parsed = datetime.fromisoformat(text)
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone()
            return parsed.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            return text.replace("T", " ")[:16]

    def total_scope_start(self, scope: str) -> str | None:
        now = datetime.now().astimezone()
        if scope == "day":
            return now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        if scope == "24h":
            return (now - timedelta(hours=24)).isoformat()
        if scope == "week":
            start = now - timedelta(days=now.weekday())
            return start.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        if scope == "month":
            return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
        return None

    def button_variant_for_text(self, text: str) -> str:
        normalized = text.strip().lower()
        if normalized == "w":
            return "success"
        if normalized == "l":
            return "danger"
        if "mark wrong" in normalized:
            return "warning"
        if "delete" in normalized:
            return "danger"
        if "clear" in normalized:
            return "ghost"
        if "auto ocr" in normalized or normalized == "latest":
            return "selected"
        if "open full" in normalized or "prev" in normalized or "next" in normalized:
            return "secondary"
        if normalized in {"daily", "24h", "week", "month", "total", "d"}:
            return "secondary"
        return "secondary"

    def style_button(self, button: tk.Button, variant: str = "secondary") -> None:
        style = BUTTON_STYLES.get(variant, BUTTON_STYLES["secondary"])
        current_state = str(button.cget("state"))
        button.configure(
            bg=style["bg"],
            fg=style["fg"],
            activebackground=style["pressed"],
            activeforeground="#ffffff",
            disabledforeground=COLORS["muted"],
            relief="flat",
            overrelief="flat",
            bd=0,
            borderwidth=0,
            highlightthickness=1,
            highlightbackground=style["border"],
            highlightcolor=style["hover"],
            padx=10,
            pady=5,
            cursor="hand2" if current_state != "disabled" else "arrow",
        )
        current_font = str(button.cget("font") or "")
        if not current_font or current_font == "TkDefaultFont":
            button.configure(font=("Bahnschrift SemiBold", 10))

        def is_disabled() -> bool:
            return str(button.cget("state")) == "disabled"

        def on_enter(_event: tk.Event) -> None:
            if is_disabled():
                return
            button._ow_return_bg = button.cget("bg")  # type: ignore[attr-defined]
            button._ow_return_highlight = button.cget("highlightbackground")  # type: ignore[attr-defined]
            button._ow_return_relief = button.cget("relief")  # type: ignore[attr-defined]
            button.configure(bg=style["hover"], highlightbackground=style["hover"])

        def on_leave(_event: tk.Event) -> None:
            return_bg = getattr(button, "_ow_return_bg", style["bg"])
            return_highlight = getattr(button, "_ow_return_highlight", style["border"])
            return_relief = getattr(button, "_ow_return_relief", "flat")
            button.configure(bg=return_bg, highlightbackground=return_highlight, relief=return_relief)

        def on_press(_event: tk.Event) -> None:
            if is_disabled():
                return
            button.configure(bg=style["pressed"], relief="sunken")

        def on_release(_event: tk.Event) -> None:
            if is_disabled():
                return
            return_relief = getattr(button, "_ow_return_relief", "flat")
            button.configure(bg=style["hover"], relief=return_relief)

        button.bind("<Enter>", on_enter, add="+")
        button.bind("<Leave>", on_leave, add="+")
        button.bind("<ButtonPress-1>", on_press, add="+")
        button.bind("<ButtonRelease-1>", on_release, add="+")

    def polish_buttons(self, parent: tk.Widget | None = None) -> None:
        root = parent or self.root
        for child in root.winfo_children():
            if isinstance(child, tk.Button):
                self.style_button(child, self.button_variant_for_text(str(child.cget("text"))))
            self.polish_buttons(child)

    def build_result_controls(self, parent: tk.Widget) -> None:
        self.result_row = tk.Frame(parent, bg=COLORS["panel_2"], highlightbackground=COLORS["line"], highlightthickness=1)
        self.result_row.pack(fill="x", padx=12, pady=(0, 10))

        self.result_label = tk.Label(
            self.result_row,
            textvariable=self.result_label_var,
            bg=COLORS["panel_2"],
            fg=COLORS["muted_2"],
            font=("Bahnschrift SemiBold", 11),
        )
        self.result_label.pack(side="left", padx=(12, 10), pady=10)

        for text, value, color in [
            ("W", "W", COLORS["green"]),
            ("D", "D", COLORS["panel_4"]),
            ("L", "L", COLORS["red"]),
            ("Clear", None, COLORS["panel_4"]),
        ]:
            button = tk.Button(
                self.result_row,
                text=text,
                command=lambda selected=value: self.save_current_match_result(selected),
                bg=color,
                fg=COLORS["text"],
                activebackground=color,
                activeforeground="#ffffff",
                relief="flat",
                width=9 if value is not None else 9,
                font=("Bahnschrift SemiBold", 10),
                borderwidth=0,
                highlightthickness=0,
            )
            button.pack(side="left", padx=4, pady=8)
            self.result_buttons[value] = button
            self.result_button_colors[value] = color

        tk.Label(
            self.result_row,
            text="blue = you",
            bg=COLORS["panel_2"],
            fg=COLORS["muted"],
            font=("Segoe UI", 9),
        ).pack(side="right", padx=(8, 12))

    def build_layout(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(
            "Treeview",
            rowheight=34,
            font=("Bahnschrift", 11),
            background="#0a1522",
            foreground="#eef6ff",
            fieldbackground="#0a1420",
            borderwidth=0,
            relief="flat",
        )
        style.configure(
            "Treeview.Heading",
            font=("Bahnschrift SemiBold", 10),
            background="#263c54",
            foreground=COLORS["text"],
            bordercolor=COLORS["line"],
            lightcolor=COLORS["line"],
            darkcolor=COLORS["bg"],
            padding=(8, 9),
            relief="flat",
        )
        style.map(
            "Treeview",
            background=[("selected", "#0d6fa8")],
            foreground=[("selected", "#ffffff")],
        )
        style.map(
            "Treeview.Heading",
            background=[("active", COLORS["blue_dark"])],
            foreground=[("active", "#ffffff")],
        )
        for scrollbar_style, width in (
            ("OW.Vertical.TScrollbar", 12),
            ("OW.Horizontal.TScrollbar", 12),
        ):
            style.configure(
                scrollbar_style,
                gripcount=0,
                background=COLORS["panel_4"],
                darkcolor=COLORS["panel_4"],
                lightcolor=COLORS["panel_4"],
                troughcolor=COLORS["bg"],
                bordercolor=COLORS["bg"],
                arrowcolor=COLORS["muted_2"],
                relief="flat",
                width=width,
            )
            style.map(
                scrollbar_style,
                background=[("active", COLORS["blue_dark"])],
                arrowcolor=[("active", "#ffffff")],
            )

        header_bg = "#07111c"
        header = tk.Frame(self.root, bg=header_bg, height=112, highlightbackground=COLORS["orange"], highlightthickness=0)
        header.pack(fill="x")
        header.pack_propagate(False)
        if self.header_banner_photo is not None:
            tk.Label(header, image=self.header_banner_photo, bg=header_bg, bd=0, anchor="nw").place(
                x=0,
                y=0,
                relwidth=1,
                relheight=1,
            )

        title_group = tk.Frame(header, bg=header_bg)
        title_group.pack(side="left", padx=22, pady=14)

        if self.header_icon_photo is not None:
            icon_label = tk.Label(title_group, image=self.header_icon_photo, bg=header_bg)
            icon_label.pack(side="left", padx=(0, 12))

        title_text_group = tk.Frame(title_group, bg=header_bg)
        title_text_group.pack(side="left")

        title = tk.Label(
            title_text_group,
            text="OWTracker",
            bg=header_bg,
            fg=COLORS["text"],
            font=("Bahnschrift SemiBold", 24),
            anchor="w",
        )
        title.pack(anchor="w")

        subtitle = tk.Label(
            title_text_group,
            text="Capture review station | blue teammates, red opponents",
            bg=header_bg,
            fg=COLORS["muted"],
            font=("Segoe UI", 10),
            anchor="w",
        )
        subtitle.pack(anchor="w", pady=(2, 0))

        hotkey_group = tk.Frame(header, bg=header_bg)
        hotkey_group.pack(side="right", padx=22)
        for label, text, color in [
            ("-", "SCAN LOBBY", COLORS["blue"]),
            ("= / =W / =D / =L", "RECORD SCOREBOARD", COLORS["orange"]),
        ]:
            chip = tk.Frame(
                hotkey_group,
                bg=color,
                highlightbackground=color,
                highlightthickness=1,
                bd=0,
            )
            chip.pack(side="left", padx=5)
            key_badge = tk.Label(
                chip,
                text=f" {label} ",
                bg="#07111c",
                fg=color,
                font=("Bahnschrift SemiBold", 10),
                padx=8,
                pady=6,
            )
            key_badge.pack(side="left")
            action_badge = tk.Label(
                chip,
                text=f" {text} ",
                bg=color,
                fg="#07111c",
                font=("Bahnschrift SemiBold", 10),
                padx=8,
                pady=6,
            )
            action_badge.pack(side="left")

        if self.header_strip_photo is not None:
            sticker_strip = tk.Label(header, image=self.header_strip_photo, bg=header_bg, bd=0)
            sticker_strip.pack(side="right", padx=(0, 8), pady=18)

        body = tk.PanedWindow(
            self.root,
            orient="horizontal",
            bg=COLORS["bg"],
            bd=0,
            sashwidth=9,
            sashrelief="flat",
            showhandle=True,
            opaqueresize=True,
        )
        body.pack(fill="both", expand=True, padx=14, pady=12)
        self.main_pane = body

        left = tk.Frame(body, bg=COLORS["bg"])

        right = tk.Frame(body, bg=COLORS["bg"], width=500)
        right.pack_propagate(False)
        self.right_panel = right
        body.add(left, minsize=500)
        body.add(right, minsize=430)
        self.root.after(160, self.set_initial_pane_position)

        match_panel = tk.Frame(left, bg=COLORS["panel"], highlightbackground=COLORS["line"], highlightthickness=1)
        match_panel.pack(fill="x", pady=(0, 8))

        tk.Label(
            match_panel,
            textvariable=self.match_title_var,
            bg=COLORS["panel"],
            fg=COLORS["text"],
            anchor="w",
            font=("Bahnschrift SemiBold", 13),
        ).pack(fill="x", padx=12, pady=(9, 5))

        nav_row = tk.Frame(match_panel, bg=COLORS["panel"])
        nav_row.pack(fill="x", padx=10, pady=(0, 6))

        for scope, text in (("day", "Daily"), ("24h", "24H"), ("week", "Week"), ("month", "Month"), ("total", "Total")):
            button = tk.Button(
                nav_row,
                text=text,
                command=lambda selected_scope=scope: self.show_total_view(selected_scope),
                bg=COLORS["panel_3"],
                fg=COLORS["text"],
                activebackground=COLORS["blue_dark"],
                activeforeground="#ffffff",
                relief="flat",
                width=8,
            )
            button.pack(side="left", padx=2)
            self.total_scope_buttons[scope] = button

        self.latest_button = tk.Button(
            nav_row,
            text="Latest",
            command=self.show_latest_match,
            bg=COLORS["blue_dark"],
            fg=COLORS["text"],
            activebackground=COLORS["blue"],
            activeforeground="#ffffff",
            relief="flat",
            width=9,
        )
        self.latest_button.pack(side="left", padx=2)

        self.previous_button = tk.Button(
            nav_row,
            text="Previous",
            command=self.show_previous_match,
            bg=COLORS["panel_3"],
            fg=COLORS["text"],
            activebackground=COLORS["blue_dark"],
            activeforeground="#ffffff",
            relief="flat",
            width=9,
        )
        self.previous_button.pack(side="left", padx=2)

        self.next_button = tk.Button(
            nav_row,
            text="Next",
            command=self.show_next_match,
            bg=COLORS["panel_3"],
            fg=COLORS["text"],
            activebackground=COLORS["blue_dark"],
            activeforeground="#ffffff",
            relief="flat",
            width=9,
        )
        self.next_button.pack(side="left", padx=2)

        self.delete_match_button = tk.Button(
            nav_row,
            text="Delete",
            command=self.delete_current_match,
            bg=COLORS["red"],
            fg=COLORS["text"],
            activebackground="#ff725f",
            activeforeground="#ffffff",
            relief="flat",
            state="disabled",
            width=8,
        )
        self.delete_match_button.pack(side="left", padx=(8, 2))

        tk.Label(
            nav_row,
            textvariable=self.match_meta_var,
            bg=COLORS["panel"],
            fg=COLORS["muted_2"],
            font=("Bahnschrift SemiBold", 10),
            anchor="e",
        ).pack(side="right", padx=(8, 2))

        hint = tk.Label(
            left,
            textvariable=self.player_hint_var,
            bg=COLORS["bg"],
            fg=COLORS["muted"],
            anchor="w",
            justify="left",
            font=("Segoe UI", 10),
        )
        hint.pack(fill="x", pady=(0, 6))

        table_header = tk.Frame(left, bg=COLORS["bg"])
        table_header.pack(fill="x", pady=(0, 4))
        tk.Label(
            table_header,
            text="DETECTED PLAYERS",
            bg=COLORS["bg"],
            fg=COLORS["orange"],
            font=("Bahnschrift SemiBold", 11),
            anchor="w",
        ).pack(side="left")
        tk.Label(
            table_header,
            text="Sort columns by clicking headers. Blue is your team.",
            bg=COLORS["bg"],
            fg=COLORS["muted"],
            font=("Segoe UI", 9),
            anchor="e",
        ).pack(side="right")

        tree_shell = tk.Frame(left, bg=COLORS["line"], highlightbackground="#0f2a40", highlightthickness=1)
        tree_shell.pack(fill="both", expand=True)
        tk.Frame(tree_shell, bg=COLORS["blue"], height=2).pack(fill="x")
        tree_frame = tk.Frame(tree_shell, bg=COLORS["bg"])
        tree_frame.pack(fill="both", expand=True)

        self.player_tree = ttk.Treeview(
            tree_frame,
            columns=tuple(column for column, *_ in PLAYER_COLUMNS),
            show="headings",
            height=12,
            selectmode="extended",
        )
        for column, title_text, _weight, min_width in PLAYER_COLUMNS:
            self.player_tree.heading(
                column,
                text=title_text,
                command=lambda selected=column: self.sort_player_tree(selected),
            )
            self.player_tree.column(
                column,
                width=min_width,
                minwidth=min_width,
                anchor=PLAYER_COLUMN_ANCHORS.get(column, "w"),
                stretch=True,
            )
        self.player_tree.tag_configure("placeholder", foreground="#8090a6", background="#0a1420")
        self.player_tree.tag_configure("odd", background="#091624")
        self.player_tree.tag_configure("even", background="#0f2032")
        self.player_tree.tag_configure("blue", foreground="#b8e7ff")
        self.player_tree.tag_configure("red", foreground="#ffc1b8")
        self.player_tree.tag_configure("missing_hero", foreground="#ffd58a", background="#261b0b")
        self.player_tree.tag_configure("watch_signal", background="#221b0d")
        self.player_tree.bind("<Configure>", self.resize_player_columns)
        self.player_tree.bind("<ButtonRelease-1>", self.handle_player_row_click)
        self.player_tree.bind("<<TreeviewSelect>>", self.handle_player_selection_change)

        scrollbar_y = ttk.Scrollbar(
            tree_frame,
            orient="vertical",
            command=self.player_tree.yview,
            style="OW.Vertical.TScrollbar",
        )
        scrollbar_x = ttk.Scrollbar(
            tree_frame,
            orient="horizontal",
            command=self.player_tree.xview,
            style="OW.Horizontal.TScrollbar",
        )
        self.player_tree.configure(yscrollcommand=scrollbar_y.set, xscrollcommand=scrollbar_x.set)
        tree_frame.grid_rowconfigure(0, weight=1)
        tree_frame.grid_columnconfigure(0, weight=1)
        self.player_tree.grid(row=0, column=0, sticky="nsew")
        scrollbar_y.grid(row=0, column=1, sticky="ns")
        scrollbar_x.grid(row=1, column=0, sticky="ew")

        self.player_detail_frame = tk.Frame(
            left,
            bg=COLORS["panel"],
            highlightbackground=COLORS["line"],
            highlightthickness=1,
        )
        self.player_detail_frame.pack(fill="x", pady=(8, 0))
        player_detail_header = tk.Frame(self.player_detail_frame, bg=COLORS["panel"])
        player_detail_header.pack(fill="x", padx=10, pady=(7, 0))
        tk.Label(
            player_detail_header,
            textvariable=self.player_detail_title_var,
            bg=COLORS["panel"],
            fg=COLORS["orange"],
            font=("Bahnschrift SemiBold", 10),
            anchor="w",
        ).pack(side="left")
        note_controls = tk.Frame(player_detail_header, bg=COLORS["panel"])
        note_controls.pack(side="right")
        for note_kind, (_short_label, label) in PLAYER_NOTE_LABELS.items():
            button = tk.Button(
                note_controls,
                text=label,
                command=lambda selected=note_kind: self.save_selected_player_note(selected),
                bg=COLORS["panel_3"],
                fg=COLORS["text"],
                activebackground=COLORS["blue_dark"],
                activeforeground="#ffffff",
                relief="flat",
                font=("Microsoft YaHei UI", 9),
                width=5,
                state="disabled",
            )
            button.pack(side="left", padx=2)
            self.player_note_buttons[note_kind] = button
        clear_note_button = tk.Button(
            note_controls,
            text="清除",
            command=lambda: self.save_selected_player_note(None),
            bg=COLORS["panel_4"],
            fg=COLORS["muted_2"],
            activebackground=COLORS["blue_dark"],
            activeforeground="#ffffff",
            relief="flat",
            font=("Microsoft YaHei UI", 9),
            width=5,
            state="disabled",
        )
        clear_note_button.pack(side="left", padx=(6, 0))
        self.player_note_buttons[None] = clear_note_button
        self.merge_player_button = tk.Button(
            note_controls,
            text="Merge",
            command=self.prompt_merge_selected_player,
            bg=COLORS["blue_dark"],
            fg=COLORS["text"],
            activebackground=COLORS["blue"],
            activeforeground="#ffffff",
            relief="flat",
            font=("Bahnschrift SemiBold", 9),
            width=7,
            state="disabled",
        )
        self.merge_player_button.pack(side="left", padx=(8, 0))
        tk.Label(
            self.player_detail_frame,
            textvariable=self.player_note_var,
            bg=COLORS["panel"],
            fg=COLORS["orange"],
            font=("Segoe UI", 9),
            anchor="w",
            justify="left",
        ).pack(fill="x", padx=10, pady=(3, 0))
        tk.Label(
            self.player_detail_frame,
            textvariable=self.player_detail_summary_var,
            bg=COLORS["panel"],
            fg=COLORS["muted_2"],
            font=("Segoe UI", 9),
            anchor="w",
            justify="left",
            wraplength=900,
        ).pack(fill="x", padx=10, pady=(3, 6))
        self.player_detail_text = tk.Text(
            self.player_detail_frame,
            height=4,
            bg="#0f1823",
            fg="#d6e2f0",
            insertbackground="#d6e2f0",
            relief="flat",
            font=("Consolas", 9),
            wrap="none",
        )
        self.player_detail_text.pack(fill="x", padx=10, pady=(0, 8))
        self.player_detail_text.insert("end", "Click any detected player after a - scan to expand their history here.\n")
        self.player_detail_text.configure(state="disabled")

        log_frame = tk.Frame(left, bg=COLORS["bg"])
        log_frame.pack(fill="x", pady=(8, 0))
        tk.Label(
            log_frame,
            text="EVENT LOG",
            bg=COLORS["bg"],
            fg=COLORS["muted"],
            font=("Bahnschrift SemiBold", 9),
            anchor="w",
        ).pack(anchor="w")
        self.message = tk.Text(
            log_frame,
            height=2,
            bg="#0f1823",
            fg="#d6e2f0",
            insertbackground="#d6e2f0",
            relief="flat",
            font=("Consolas", 10),
        )
        self.message.pack(fill="x", pady=(3, 0))
        self.message.insert("end", "Waiting for -/=...\n")
        self.message.configure(state="disabled")

        review_card = tk.Frame(right, bg=COLORS["panel"], highlightbackground=COLORS["orange"], highlightthickness=2)
        review_card.pack(fill="both", expand=True, pady=(0, 12))
        tk.Frame(review_card, bg=COLORS["orange"], height=4).pack(fill="x")

        if self.review_backplate_photo is not None:
            tk.Label(review_card, image=self.review_backplate_photo, bg=COLORS["panel"], bd=0).pack(
                fill="x",
                padx=12,
                pady=(10, 6),
            )

        preview_label = tk.Label(
            review_card,
            textvariable=self.preview_title_var,
            bg=COLORS["panel"],
            fg=COLORS["text"],
            font=("Bahnschrift SemiBold", 15),
            anchor="w",
        )
        preview_label.pack(fill="x", padx=12, pady=(10, 4))

        tk.Label(
            review_card,
            textvariable=self.review_summary_var,
            bg=COLORS["panel"],
            fg=COLORS["muted"],
            font=("Segoe UI", 10),
            anchor="w",
            justify="left",
        ).pack(fill="x", padx=12, pady=(0, 6))

        self.build_hero_deck(review_card)

        self.build_result_controls(review_card)

        player_shot_nav = tk.Frame(review_card, bg=COLORS["panel_2"], highlightbackground=COLORS["line"], highlightthickness=1)
        player_shot_nav.pack(fill="x", padx=12, pady=(0, 8))
        tk.Label(
            player_shot_nav,
            textvariable=self.player_screenshot_nav_var,
            bg=COLORS["panel_2"],
            fg=COLORS["muted_2"],
            font=("Segoe UI", 9),
            anchor="w",
        ).pack(side="left", fill="x", expand=True, padx=10, pady=6)
        self.player_shot_previous_button = tk.Button(
            player_shot_nav,
            text="Prev shot",
            command=self.show_previous_player_screenshot,
            bg=COLORS["panel_3"],
            fg=COLORS["text"],
            activebackground=COLORS["blue_dark"],
            activeforeground="#ffffff",
            relief="flat",
            state="disabled",
            width=10,
        )
        self.player_shot_previous_button.pack(side="left", padx=(4, 2), pady=4)
        self.player_shot_next_button = tk.Button(
            player_shot_nav,
            text="Next shot",
            command=self.show_next_player_screenshot,
            bg=COLORS["panel_3"],
            fg=COLORS["text"],
            activebackground=COLORS["blue_dark"],
            activeforeground="#ffffff",
            relief="flat",
            state="disabled",
            width=10,
        )
        self.player_shot_next_button.pack(side="left", padx=(2, 6), pady=4)

        self.preview_image_label = tk.Label(
            review_card,
            text="No screenshot selected",
            bg="#07111c",
            fg=COLORS["muted"],
            relief="flat",
            cursor="hand2",
            height=18,
            wraplength=500,
            justify="center",
        )
        self.preview_image_label.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        self.preview_image_label.bind("<Button-1>", self.open_current_screenshot)

        tk.Label(
            review_card,
            textvariable=self.preview_path_var,
            bg=COLORS["panel"],
            fg=COLORS["muted"],
            font=("Segoe UI", 9),
            anchor="w",
            wraplength=500,
            justify="left",
        ).pack(fill="x", padx=12)

        preview_actions = tk.Frame(review_card, bg=COLORS["panel"])
        preview_actions.pack(fill="x", padx=12, pady=(8, 0))

        self.open_preview_button = tk.Button(
            preview_actions,
            text="Open full size",
            command=self.open_large_preview_window,
            bg=COLORS["panel_3"],
            fg=COLORS["text"],
            activebackground=COLORS["blue_dark"],
            activeforeground="#ffffff",
            relief="flat",
            state="disabled",
        )
        self.open_preview_button.pack(side="left", fill="x", expand=True, padx=(0, 4))

        mark_button_frame = tk.Frame(preview_actions, bg=COLORS["panel"])
        mark_button_frame.pack(side="left", fill="x", expand=True, padx=(4, 0))

        self.mark_debug_button = tk.Button(
            mark_button_frame,
            text="Mark wrong",
            command=self.mark_current_screenshot,
            bg=COLORS["orange_dark"],
            fg=COLORS["text"],
            activebackground=COLORS["orange"],
            activeforeground="#ffffff",
            relief="flat",
            state="disabled",
        )
        self.mark_debug_button.pack(fill="x")
        self.mark_badge_label = tk.Label(
            mark_button_frame,
            textvariable=self.mark_badge_var,
            bg=COLORS["red"],
            fg="#ffffff",
            font=("Bahnschrift SemiBold", 8),
            width=3,
            relief="flat",
        )
        self.mark_badge_label.place(relx=1.0, rely=0.0, x=-3, y=-7, anchor="ne")

        self.clear_marks_button = tk.Button(
            preview_actions,
            text="Clear marks",
            command=self.clear_debug_marks_from_ui,
            bg=COLORS["panel_4"],
            fg=COLORS["text"],
            activebackground=COLORS["blue_dark"],
            activeforeground="#ffffff",
            relief="flat",
        )
        self.clear_marks_button.pack(side="left", fill="x", expand=True, padx=(8, 0))

        self.auto_ocr_marks_button = tk.Button(
            review_card,
            text="Auto OCR selected names",
            command=self.run_marked_name_repair,
            bg=COLORS["blue_dark"],
            fg=COLORS["text"],
            activebackground=COLORS["blue"],
            activeforeground="#ffffff",
            relief="flat",
        )
        self.auto_ocr_marks_button.pack(fill="x", padx=12, pady=(8, 0))

        tk.Label(
            review_card,
            text="In-game: press Mark wrong only. Out of game: press Auto OCR marked names for slow repair.",
            bg=COLORS["panel"],
            fg=COLORS["muted"],
            font=("Segoe UI", 9),
            anchor="w",
            wraplength=520,
            justify="left",
        ).pack(fill="x", padx=12, pady=(8, 0))

        recent_card = tk.Frame(right, bg=COLORS["panel"], highlightbackground=COLORS["line"], highlightthickness=1)
        recent_card.pack(fill="x")

        recent_label = tk.Label(
            recent_card,
            text="Recent activity",
            bg=COLORS["panel"],
            fg=COLORS["text"],
            font=("Bahnschrift SemiBold", 13),
            anchor="w",
        )
        recent_label.pack(fill="x", padx=10, pady=(8, 0))

        recent_grid = tk.Frame(recent_card, bg=COLORS["panel"])
        recent_grid.pack(fill="x", padx=10, pady=(6, 10))
        recent_grid.columnconfigure(0, weight=1, uniform="recent")
        recent_grid.columnconfigure(1, weight=1, uniform="recent")

        match_recent_col = tk.Frame(recent_grid, bg=COLORS["panel"])
        match_recent_col.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        scan_recent_col = tk.Frame(recent_grid, bg=COLORS["panel"])
        scan_recent_col.grid(row=0, column=1, sticky="nsew", padx=(5, 0))

        tk.Label(
            match_recent_col,
            text="Matches",
            bg=COLORS["panel"],
            fg=COLORS["orange"],
            font=("Bahnschrift SemiBold", 10),
            anchor="w",
        ).pack(fill="x")
        self.recent_match_list = tk.Listbox(
            match_recent_col,
            bg="#081321",
            fg="#e7f2ff",
            selectbackground="#0d6fa8",
            selectforeground="#ffffff",
            relief="flat",
            font=("Bahnschrift", 10),
            height=7,
            activestyle="none",
            highlightthickness=1,
            highlightbackground=COLORS["line"],
        )
        self.recent_match_list.pack(fill="x", pady=(4, 0))
        self.recent_match_list.bind("<<ListboxSelect>>", self.handle_recent_match_select)

        tk.Label(
            scan_recent_col,
            text="Scans",
            bg=COLORS["panel"],
            fg=COLORS["blue"],
            font=("Bahnschrift SemiBold", 10),
            anchor="w",
        ).pack(fill="x")
        self.recent_scan_list = tk.Listbox(
            scan_recent_col,
            bg="#081321",
            fg="#e7f2ff",
            selectbackground="#0d6fa8",
            selectforeground="#ffffff",
            relief="flat",
            font=("Bahnschrift", 10),
            height=7,
            activestyle="none",
            highlightthickness=1,
            highlightbackground=COLORS["line"],
        )
        self.recent_scan_list.pack(fill="x", pady=(4, 0))
        self.recent_scan_list.bind("<<ListboxSelect>>", self.handle_recent_scan_select)

        footer = tk.Frame(self.root, bg=COLORS["panel"], height=108)
        footer.pack(fill="x", side="bottom")
        footer.pack_propagate(False)

        tk.Label(footer, textvariable=self.status_var, bg=COLORS["panel"], fg=COLORS["text"], anchor="w").pack(
            fill="x", padx=18, pady=(10, 0)
        )
        tk.Label(footer, textvariable=self.foreground_var, bg=COLORS["panel"], fg=COLORS["muted"], anchor="w").pack(
            fill="x", padx=18
        )
        tk.Label(footer, textvariable=self.last_action_var, bg=COLORS["panel"], fg=COLORS["muted"], anchor="w").pack(
            fill="x", padx=18
        )
        tk.Label(footer, textvariable=self.performance_var, bg=COLORS["panel"], fg=COLORS["muted"], anchor="w").pack(
            fill="x", padx=18
        )
        tk.Label(footer, textvariable=self.ocr_queue_var, bg=COLORS["panel"], fg=COLORS["blue"], anchor="w").pack(
            fill="x", padx=18
        )
        tk.Label(footer, textvariable=self.mark_status_var, bg=COLORS["panel"], fg=COLORS["muted"], anchor="w").pack(
            fill="x", padx=18
        )
        self.polish_buttons()

    def install_keyboard_hook(self) -> None:
        def callback(n_code: int, w_param: int, l_param: int) -> int:
            if n_code == 0 and w_param in (WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP):
                event = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                is_key_down = w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)
                is_key_up = w_param in (WM_KEYUP, WM_SYSKEYUP)
                window = get_foreground_window()
                if looks_like_overwatch(window):
                    if event.vkCode == self.suppressed_result_suffix_vk and is_key_up:
                        self.suppressed_result_suffix_vk = None
                        return 1

                    if event.vkCode == VK_MINUS:
                        if is_key_down:
                            now = time.monotonic()
                            last_at = self.last_hotkey_at.get(event.vkCode, 0.0)
                            if now - last_at >= DEBOUNCE_SECONDS:
                                self.last_hotkey_at[event.vkCode] = now
                                self.hotkey_events.put(("minus", now))
                        return 1

                    if event.vkCode == VK_EQUALS:
                        if is_key_down:
                            now = time.monotonic()
                            last_at = self.last_hotkey_at.get(event.vkCode, 0.0)
                            if now - last_at >= DEBOUNCE_SECONDS:
                                self.last_hotkey_at[event.vkCode] = now
                                self.pending_equals_token += 1
                                self.pending_equals_until = now + EQUALS_SEQUENCE_SECONDS
                                self.hotkey_events.put(("equals_pending", self.pending_equals_token))
                        return 1

                    if event.vkCode in EQUALS_RESULT_KEYS:
                        now = time.monotonic()
                        if self.pending_equals_until and now <= self.pending_equals_until:
                            if is_key_down:
                                result = EQUALS_RESULT_KEYS[event.vkCode]
                                self.pending_equals_until = 0.0
                                self.suppressed_result_suffix_vk = event.vkCode
                                self.hotkey_events.put(("equals_result", self.pending_equals_token, result))
                            return 1

            return USER32.CallNextHookEx(self.keyboard_hook, n_code, w_param, l_param)

        self.keyboard_proc = KeyboardProc(callback)
        module_handle = KERNEL32.GetModuleHandleW(None)
        self.keyboard_hook = USER32.SetWindowsHookExW(WH_KEYBOARD_LL, self.keyboard_proc, module_handle, 0)
        if not self.keyboard_hook:
            raise RuntimeError("Could not install the -/= keyboard hook.")

    def uninstall_keyboard_hook(self) -> None:
        if self.keyboard_hook:
            USER32.UnhookWindowsHookEx(self.keyboard_hook)
            self.keyboard_hook = None

    def poll_hotkeys(self) -> None:
        while True:
            try:
                hotkey_event = self.hotkey_events.get_nowait()
            except queue.Empty:
                break
            self.handle_hotkey_event(hotkey_event)
        self.root.after(40, self.poll_hotkeys)

    def start_ocr_warmup(self) -> None:
        thread = threading.Thread(target=self.ocr_warmup_worker, daemon=True)
        thread.start()

    def ocr_warmup_worker(self) -> None:
        started_at = time.monotonic()
        try:
            ocr_engine()
            elapsed = time.monotonic() - started_at
            self.events.put(("ocr_warmed", (elapsed, ocr_runtime_info())))
        except Exception as exc:
            self.events.put(("ocr_warm_error", str(exc)))

    def handle_hotkey_event(self, hotkey_event: object) -> None:
        if isinstance(hotkey_event, tuple):
            event_type = hotkey_event[0]
            if event_type == "minus":
                triggered_at = float(hotkey_event[1])
                self.handle_hotkey("-", preset_result=None, triggered_at=triggered_at)
                return
            if event_type == "equals_pending":
                token = int(hotkey_event[1])
                delay_ms = int(EQUALS_SEQUENCE_SECONDS * 1000)
                self.root.after(delay_ms, lambda token=token: self.finish_pending_equals(token))
                self.status_var.set("= received. Press W/L/D now to save result, or wait to record without result.")
                self.last_action_var.set("Last action: = waiting for optional W/L/D")
                return
            if event_type == "equals_result":
                result = str(hotkey_event[2])
                self.handle_hotkey(f"={result.lower()}", preset_result=result)
                return

        self.handle_hotkey(str(hotkey_event), preset_result=None)

    def finish_pending_equals(self, token: int) -> None:
        if token != self.pending_equals_token or not self.pending_equals_until:
            return
        if time.monotonic() < self.pending_equals_until:
            return
        self.pending_equals_until = 0.0
        self.handle_hotkey("=", preset_result=None)

    def handle_hotkey(
        self,
        key_name: str,
        preset_result: str | None = None,
        triggered_at: float | None = None,
    ) -> None:
        window = get_foreground_window()
        if not looks_like_overwatch(window):
            self.log(f"Ignored {key_name}; active window is {format_window(window)}")
            self.last_action_var.set(f"Last action: ignored {key_name}")
            return

        result_label = f" with blue result {preset_result}" if preset_result else ""
        self.status_var.set(f"{key_name} received from Overwatch. Capturing{result_label}...")
        self.last_action_var.set(f"Last action: {key_name} capture started{result_label}")
        thread = threading.Thread(
            target=self.capture_worker,
            args=(key_name, window, preset_result, triggered_at or time.monotonic()),
            daemon=True,
        )
        thread.start()

    def capture_worker(
        self,
        key_name: str,
        window: ForegroundWindow,
        preset_result: str | None,
        triggered_at: float,
    ) -> None:
        try:
            worker_started_at = time.monotonic()
            worker_started_cpu = time.process_time()
            capture_started_at = time.monotonic()
            capture_started_cpu = time.process_time()
            screenshot_path = save_monitor_capture(window.hwnd)
            capture_finished_at = time.monotonic()
            capture_finished_cpu = time.process_time()
            job = {
                "key_name": key_name,
                "preset_result": preset_result,
                "triggered_at": triggered_at,
                "worker_started_at": worker_started_at,
                "worker_started_cpu": worker_started_cpu,
                "capture_started_at": capture_started_at,
                "capture_started_cpu": capture_started_cpu,
                "capture_finished_at": capture_finished_at,
                "capture_finished_cpu": capture_finished_cpu,
                "screenshot_path": screenshot_path,
            }
            self.capture_jobs.put(job)
            queue_depth = self.capture_jobs.qsize()
            self.events.put(("capture_queued", (key_name, screenshot_path, queue_depth)))
            self.ensure_capture_processor()
        except Exception as exc:
            self.events.put(("error", f"{key_name} failed: {exc}"))

    def ensure_capture_processor(self) -> None:
        with self.capture_processor_lock:
            if self.capture_processor_running:
                return
            self.capture_processor_running = True
        thread = threading.Thread(target=self.capture_processor_worker, daemon=True)
        thread.start()

    def capture_processor_worker(self) -> None:
        while True:
            try:
                job = self.capture_jobs.get(timeout=0.10)
            except queue.Empty:
                with self.capture_processor_lock:
                    if self.capture_jobs.empty():
                        self.capture_processor_running = False
                        self.events.put(("capture_queue_idle", None))
                        return
                continue

            try:
                self.process_capture_job(job)
            finally:
                self.capture_jobs.task_done()
                remaining = self.capture_jobs.qsize()
                self.events.put(("capture_queue_progress", remaining))

    def process_capture_job(self, job: dict[str, object]) -> None:
        key_name = str(job["key_name"])
        preset_result = job.get("preset_result")
        preset_result_text = str(preset_result) if preset_result else None
        screenshot_path = Path(job["screenshot_path"])
        triggered_at = float(job["triggered_at"])
        worker_started_at = float(job["worker_started_at"])
        worker_started_cpu = float(job["worker_started_cpu"])
        capture_started_at = float(job["capture_started_at"])
        capture_started_cpu = float(job["capture_started_cpu"])
        capture_finished_at = float(job["capture_finished_at"])
        capture_finished_cpu = float(job["capture_finished_cpu"])

        try:
            self.events.put(("capture_processing", (key_name, screenshot_path, self.capture_jobs.qsize())))
            if key_name.startswith("="):
                result = process_and_store_screenshot(screenshot_path)
                if preset_result_text and result.match_id is not None:
                    update_match_result(result.match_id, preset_result_text)
                self.events.put(("f10_done", (result, preset_result_text)))
                return

            scan_started_at = time.monotonic()
            scan_started_cpu = time.process_time()
            result = process_opening_scan(screenshot_path)
            scan_finished_at = time.monotonic()
            scan_finished_cpu = time.process_time()
            perf = {
                "event": "scan_hotkey",
                "key": key_name,
                "scan_id": result.scan_id,
                "scan_status": result.scan_status,
                "game_mode": result.game_mode,
                "players": len(result.players),
                "screenshot_path": str(screenshot_path),
                "recorded_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "hotkey_to_worker_ms": self.round_ms(worker_started_at - triggered_at),
                "hotkey_to_screenshot_ms": self.round_ms(capture_finished_at - triggered_at),
                "queue_wait_ms": self.round_ms(scan_started_at - capture_finished_at),
                "screenshot": self.perf_step(
                    capture_started_at,
                    capture_finished_at,
                    capture_started_cpu,
                    capture_finished_cpu,
                ),
                "scan": self.perf_step(
                    scan_started_at,
                    scan_finished_at,
                    scan_started_cpu,
                    scan_finished_cpu,
                ),
                "total_worker": self.perf_step(
                    worker_started_at,
                    scan_finished_at,
                    worker_started_cpu,
                    scan_finished_cpu,
                ),
            }
            self.write_performance_log(perf)
            self.events.put(("f9_done", (result, perf)))
        except Exception as exc:
            self.events.put(("error", f"{key_name} OCR failed for {screenshot_path.name}: {exc}"))

    @staticmethod
    def round_ms(seconds: float) -> int:
        return int(round(max(0.0, seconds) * 1000))

    @staticmethod
    def perf_step(
        start_wall: float,
        end_wall: float,
        start_cpu: float,
        end_cpu: float,
    ) -> dict[str, float | int]:
        wall_seconds = max(0.0, end_wall - start_wall)
        cpu_seconds = max(0.0, end_cpu - start_cpu)
        cpu_count = max(1, os.cpu_count() or 1)
        avg_cpu_total = (cpu_seconds / wall_seconds / cpu_count * 100.0) if wall_seconds else 0.0
        return {
            "wall_ms": int(round(wall_seconds * 1000)),
            "cpu_ms": int(round(cpu_seconds * 1000)),
            "avg_cpu_total_percent": round(avg_cpu_total, 1),
        }

    def format_performance_line(self, perf: dict[str, object]) -> str:
        screenshot = perf.get("screenshot", {})
        scan = perf.get("scan", {})
        total = perf.get("total_worker", {})
        if not isinstance(screenshot, dict) or not isinstance(scan, dict) or not isinstance(total, dict):
            return "Last - perf: unavailable"
        queue_wait_ms = int(perf.get("queue_wait_ms", 0) or 0)
        queue_note = f", queue {queue_wait_ms}ms" if queue_wait_ms > 50 else ""
        return (
            f"Last - perf scan #{perf.get('scan_id')}: "
            f"press->shot {perf.get('hotkey_to_screenshot_ms')}ms "
            f"(shot {screenshot.get('wall_ms')}ms, CPU {screenshot.get('cpu_ms')}ms/"
            f"{screenshot.get('avg_cpu_total_percent')}%); "
            f"scan {scan.get('wall_ms')}ms{queue_note}, CPU {scan.get('cpu_ms')}ms/"
            f"{scan.get('avg_cpu_total_percent')}%; "
            f"total {total.get('wall_ms')}ms, CPU {total.get('cpu_ms')}ms/"
            f"{total.get('avg_cpu_total_percent')}%"
        )

    def write_performance_log(self, perf: dict[str, object]) -> None:
        try:
            PERFORMANCE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with PERFORMANCE_LOG_PATH.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(perf, ensure_ascii=True) + "\n")
        except Exception as exc:
            self.events.put(("error", f"Could not write performance log: {exc}"))

    def poll_worker_events(self) -> None:
        while True:
            try:
                event_name, payload = self.events.get_nowait()
            except queue.Empty:
                break

            if event_name == "capture_queued":
                key_name, screenshot_path, queue_depth = payload if isinstance(payload, tuple) else ("?", "", 0)
                queue_text = "processing now" if int(queue_depth or 0) <= 1 else f"queue {queue_depth}"
                self.log(f"{key_name} screenshot saved: {Path(str(screenshot_path)).name} | OCR {queue_text}")
                self.last_action_var.set(f"Last action: {key_name} screenshot queued for OCR")
                waiting = max(0, int(queue_depth or 0))
                self.ocr_queue_var.set(f"OCR queue: waiting {waiting} screenshot(s)")
            elif event_name == "capture_processing":
                key_name, screenshot_path, remaining = payload if isinstance(payload, tuple) else ("?", "", 0)
                self.ocr_queue_var.set(
                    f"OCR queue: processing {key_name} {Path(str(screenshot_path)).name} | waiting {int(remaining or 0)}"
                )
            elif event_name == "capture_queue_progress":
                remaining = int(payload or 0)
                if remaining:
                    self.ocr_queue_var.set(f"OCR queue: processing next | waiting {remaining}")
                else:
                    self.ocr_queue_var.set("OCR queue: finishing current screenshot")
            elif event_name == "capture_queue_idle":
                self.ocr_queue_var.set("OCR queue: idle")
            elif event_name == "f10_done":
                result, preset_result = payload if isinstance(payload, tuple) else (payload, None)
                preset_note = f" result {preset_result}" if preset_result else ""
                self.last_action_var.set(f"Last action: ={preset_note} saved {Path(result.screenshot_path).name}")
                if result.stored:
                    self.status_var.set(f"= stored match #{result.match_id}: {result.game_mode}{preset_note}")
                    self.log(
                        f"= stored match #{result.match_id}: {result.game_mode}, "
                        f"{result.players_read} players, confidence {result.mode_confidence:.3f}{preset_note}"
                    )
                    self.refresh_data()
                    self.show_latest_match()
                elif result.duplicate_match_id:
                    self.status_var.set(
                        f"= duplicate ignored: already match #{result.duplicate_match_id}{preset_note}."
                    )
                    self.log(f"= duplicate ignored: {result.ocr_message}{preset_note}")
                    self.refresh_data()
                    self.show_match_by_id(result.duplicate_match_id)
                else:
                    self.status_var.set("= screenshot ignored: no valid scoreboard detected.")
                    self.log(f"= not stored: {result.ocr_message}")
                    self.set_current_screenshot(
                        result.screenshot_path,
                        context_type="screenshot",
                        context_id=None,
                        label="ignored scoreboard screenshot",
                    )
                self.raise_window()
            elif event_name == "f9_done":
                result, perf = payload if isinstance(payload, tuple) else (payload, None)
                self.status_var.set(f"- scan #{result.scan_id}: {result.scan_status}")
                self.last_action_var.set(f"Last action: - saved {Path(result.screenshot_path).name}")
                if perf:
                    perf_line = self.format_performance_line(perf)
                    self.performance_var.set(perf_line)
                    self.log(perf_line)
                if getattr(result, "scan_message", ""):
                    self.log(f"- scan #{result.scan_id}: {result.scan_message}")
                self.show_opening_result(result)
                self.refresh_data()
            elif event_name == "error":
                self.status_var.set(str(payload))
                self.log(str(payload))
            elif event_name == "ocr_warmed":
                if isinstance(payload, tuple):
                    elapsed, runtime_info = payload
                else:
                    elapsed, runtime_info = payload, ""
                suffix = f" | {runtime_info}" if runtime_info else ""
                self.log(f"OCR warmup ready in {float(elapsed):.1f}s. First - scan should be faster now.{suffix}")
            elif event_name == "ocr_warm_error":
                self.log(f"OCR warmup skipped: {payload}")
            elif event_name == "marked_ocr_done":
                self.handle_marked_ocr_done(payload)

        self.root.after(120, self.poll_worker_events)

    def show_opening_result(self, result) -> None:
        self.clear_auto_history_sort()
        self.set_current_screenshot(
            result.screenshot_path,
            context_type="scan",
            context_id=int(result.scan_id),
            label=f"scan #{result.scan_id}",
        )
        self.review_summary_var.set(
            f"{result.game_mode} | {len(result.players)} players | opening scan history preview"
        )
        if not result.players:
            self.show_empty_players(f"- scan #{result.scan_id} did not read players. Try opening the scoreboard and press - again.")
            self.log(f"- scan #{result.scan_id}: {result.scan_message}")
            self.view_mode = "scan"
            self.current_match_id = None
            self.match_title_var.set(f"- lobby scan #{result.scan_id} | {result.game_mode} | no readable players")
            self.update_match_controls()
            return

        self.show_player_rows(result.players, f"- scan #{result.scan_id}", view_mode="scan")
        self.current_match_id = None
        self.match_title_var.set(f"- lobby scan #{result.scan_id} | {result.game_mode} | {len(result.players)} players")
        self.update_match_controls()

    def show_player_rows(self, players: list[object], source: str, *, view_mode: str) -> None:
        self.clear_player_tree()
        self.selected_player_name = None
        self.selected_player_context = None
        self.update_player_note_controls(None)
        self.view_mode = view_mode
        for index, player in enumerate(players):
            player_dict = dict(player) if isinstance(player, dict) else {}
            team = str(self.player_value(player, "team", "unknown") or "unknown")
            tag = team if team in ("blue", "red") else ""
            stripe = "even" if index % 2 == 0 else "odd"
            missing_hero = view_mode == "match" and not self.player_value(player, "match_hero_name")
            watch_signal = bool(self.player_watch_signal(player))
            item_id = self.player_tree.insert(
                "",
                "end",
                values=self.format_player_values(player),
                tags=tuple(
                    item_tag
                    for item_tag in (
                        stripe,
                        tag,
                        "missing_hero" if missing_hero else "",
                        "watch_signal" if watch_signal else "",
                    )
                    if item_tag
                ),
            )
            self.player_row_sort_values[item_id] = self.player_sort_values(player)
            self.player_row_players[item_id] = player_dict
        self.has_player_rows = bool(players)
        if self.sort_column:
            self.apply_player_sort()
        self.player_hint_var.set(
            f"{source}: {len(players)} players. Total WR combines teammate + opponent games; Opponent WR uses the red player's opposite result."
        )

    def show_empty_players(self, message: str) -> None:
        self.clear_player_tree()
        self.player_tree.insert(
            "",
            "end",
            values=tuple(message if column == "player" else "" for column, *_ in PLAYER_COLUMNS),
            tags=("placeholder",),
        )
        self.has_player_rows = False
        self.selected_player_name = None
        self.selected_player_context = None
        self.update_player_note_controls(None)
        self.player_hint_var.set("blue = teammate, red = opponent. Press - in Overwatch to query the current lobby.")

    def clear_player_screenshot_browser(self) -> None:
        self.player_screenshot_matches = []
        self.player_screenshot_index = 0
        self.player_screenshot_player_name = None
        self.update_player_screenshot_nav()

    def update_player_screenshot_nav(self) -> None:
        count = len(self.player_screenshot_matches)
        has_buttons = hasattr(self, "player_shot_previous_button") and hasattr(self, "player_shot_next_button")
        if count <= 0:
            self.player_screenshot_nav_var.set("Click a match/history player row to preview their stored screenshots.")
            if has_buttons:
                self.player_shot_previous_button.configure(state="disabled")
                self.player_shot_next_button.configure(state="disabled")
            return

        player_name = self.player_screenshot_player_name or "player"
        self.player_screenshot_nav_var.set(
            f"{player_name} screenshots {self.player_screenshot_index + 1}/{count}"
        )
        if has_buttons:
            self.player_shot_previous_button.configure(
                state="normal" if self.player_screenshot_index < count - 1 else "disabled"
            )
            self.player_shot_next_button.configure(
                state="normal" if self.player_screenshot_index > 0 else "disabled"
            )

    def load_player_screenshot_browser(self, player_name: str, *, focus_match_id: int | None = None) -> None:
        captured_since = self.total_scope_start(self.total_scope) if self.view_mode == "history" else None
        rows = [
            row
            for row in player_recent_matches(player_name, limit=80, captured_since=captured_since)
            if row.get("screenshot_path")
        ]
        self.player_screenshot_matches = rows
        self.player_screenshot_index = 0
        self.player_screenshot_player_name = player_name
        if not rows:
            self.preview_title_var.set(f"Player screenshots | {player_name}")
            self.review_summary_var.set("No stored match screenshot found for this player in the current view.")
            self.current_screenshot_path = None
            self.current_debug_context_type = "screenshot"
            self.current_debug_context_id = None
            self.preview_photo = None
            self.preview_path_var.set("No screenshot selected.")
            if self.empty_preview_photo is not None:
                self.preview_image_label.configure(image=self.empty_preview_photo, text="")
            else:
                self.preview_image_label.configure(image="", text="No screenshot selected for this player")
            self.mark_debug_button.configure(state="disabled")
            self.open_preview_button.configure(state="disabled")
            self.update_player_screenshot_nav()
            return
        target_index = 0
        if focus_match_id is not None:
            for index, row in enumerate(rows):
                try:
                    row_match_id = int(row.get("match_id") or 0)
                except (TypeError, ValueError):
                    row_match_id = 0
                if row_match_id == focus_match_id:
                    target_index = index
                    break
        self.show_player_screenshot_at(target_index)

    def show_player_screenshot_at(self, index: int) -> None:
        if not self.player_screenshot_matches:
            self.update_player_screenshot_nav()
            return

        self.player_screenshot_index = max(0, min(index, len(self.player_screenshot_matches) - 1))
        row = self.player_screenshot_matches[self.player_screenshot_index]
        player_name = self.player_screenshot_player_name or str(row.get("player_name") or "player")
        match_id = int(row.get("match_id") or 0)
        captured_at = self.format_timestamp_minute(row.get("captured_at"))
        result = row.get("player_result") or "?"
        hero = row.get("hero_name") or "-"
        kad = self.format_match_kad(row)
        self.set_current_screenshot(
            str(row.get("screenshot_path") or ""),
            context_type="match",
            context_id=match_id if match_id else None,
            label=f"{player_name} {self.player_screenshot_index + 1}/{len(self.player_screenshot_matches)}",
            reset_player_browser=False,
        )
        self.preview_title_var.set(f"Player screenshots | {player_name}")
        self.review_summary_var.set(
            f"{self.player_screenshot_index + 1}/{len(self.player_screenshot_matches)} | "
            f"match #{match_id} | {captured_at} | {row.get('game_mode')} | "
            f"{row.get('team')} result {result} | {hero} | K/A/D {kad}"
        )
        self.update_player_screenshot_nav()

    def show_previous_player_screenshot(self) -> None:
        self.show_player_screenshot_at(self.player_screenshot_index + 1)

    def show_next_player_screenshot(self) -> None:
        self.show_player_screenshot_at(self.player_screenshot_index - 1)

    def set_current_screenshot(
        self,
        screenshot_path: str | Path | None,
        *,
        context_type: str,
        context_id: int | None,
        label: str,
        reset_player_browser: bool = True,
    ) -> None:
        if reset_player_browser:
            self.clear_player_screenshot_browser()
        self.current_screenshot_path = str(screenshot_path) if screenshot_path else None
        self.current_debug_context_type = context_type
        self.current_debug_context_id = context_id
        self.preview_title_var.set(f"Screenshot check | {label}")
        if context_type == "screenshot":
            self.review_summary_var.set("Screenshot was captured but not stored as a match.")
        self.update_screenshot_preview()

    def clear_current_screenshot(self, label: str = "Screenshot check") -> None:
        self.clear_player_screenshot_browser()
        self.current_screenshot_path = None
        self.current_debug_context_type = "screenshot"
        self.current_debug_context_id = None
        self.preview_photo = None
        self.preview_title_var.set(label)
        self.review_summary_var.set("Select a match or capture to review.")
        self.preview_path_var.set("No screenshot selected.")
        if self.empty_preview_photo is not None:
            self.preview_image_label.configure(image=self.empty_preview_photo, text="")
        else:
            self.preview_image_label.configure(image="", text="No screenshot selected")
        self.mark_debug_button.configure(state="disabled")
        self.open_preview_button.configure(state="disabled")

    def update_screenshot_preview(self) -> None:
        if not self.current_screenshot_path:
            self.clear_current_screenshot()
            return

        original_path = Path(self.current_screenshot_path)
        path = resolve_screenshot_path(original_path) or original_path
        restored_label = " (restored from archive)" if path != original_path and path.exists() else ""
        self.preview_path_var.set(f"{original_path.name}{restored_label}")
        if not path.exists():
            self.preview_photo = None
            self.preview_image_label.configure(image="", text="Screenshot file is missing, and no archive copy was found.")
            self.mark_debug_button.configure(state="disabled")
            self.open_preview_button.configure(state="disabled")
            return

        try:
            image = Image.open(path).convert("RGB")
            image = self.crop_screenshot_for_preview(image)
            panel_width = max(320, self.right_panel.winfo_width() - 14)
            window_height = max(620, self.root.winfo_height())
            preview_height = min(600, max(380, int(window_height * 0.54)))
            preview = ImageOps.contain(image, (panel_width, preview_height), Image.Resampling.LANCZOS)
            self.preview_photo = ImageTk.PhotoImage(preview)
            self.preview_image_label.configure(image=self.preview_photo, text="")
            self.mark_debug_button.configure(state="normal")
            self.open_preview_button.configure(state="normal")
        except Exception as exc:
            self.preview_photo = None
            self.preview_image_label.configure(image="", text=f"Preview failed:\n{exc}")
            self.mark_debug_button.configure(state="normal")
            self.open_preview_button.configure(state="normal")

    def open_current_screenshot(self, _event: tk.Event | None = None) -> None:
        if not self.current_screenshot_path:
            return
        path = resolve_screenshot_path(self.current_screenshot_path) or Path(self.current_screenshot_path)
        if path.exists():
            os.startfile(path)

    def open_large_preview_window(self) -> None:
        if not self.current_screenshot_path:
            return
        path = resolve_screenshot_path(self.current_screenshot_path) or Path(self.current_screenshot_path)
        if not path.exists():
            return

        viewer = tk.Toplevel(self.root)
        viewer.title(f"Screenshot review - {path.name}")
        viewer.configure(bg="#0b0f14")
        viewer.geometry("1180x720")
        viewer.minsize(760, 480)

        image_label = tk.Label(viewer, bg="#0b0f14")
        image_label.pack(fill="both", expand=True, padx=10, pady=10)

        info = tk.Label(
            viewer,
            text=str(path),
            bg="#161b22",
            fg="#d6e2f0",
            anchor="w",
            font=("Segoe UI", 9),
        )
        info.pack(fill="x")

        original = Image.open(path).convert("RGB")
        photo_holder: dict[str, ImageTk.PhotoImage] = {}

        def redraw(_event: tk.Event | None = None) -> None:
            width = max(200, viewer.winfo_width() - 26)
            height = max(200, viewer.winfo_height() - 58)
            preview = ImageOps.contain(original, (width, height), Image.Resampling.LANCZOS)
            photo_holder["image"] = ImageTk.PhotoImage(preview)
            image_label.configure(image=photo_holder["image"])

        viewer.bind("<Configure>", redraw)
        viewer.after(80, redraw)

    def mark_current_screenshot(self) -> None:
        if not self.current_screenshot_path:
            return

        note = "Marked from UI: needs OCR/hero/result review."
        selected_context = self.selected_player_context or {}
        selected_team = str(selected_context.get("team") or "").strip().lower()
        try:
            selected_slot = int(selected_context.get("slot_index") or 0)
        except (TypeError, ValueError):
            selected_slot = 0
        selected_name = str(selected_context.get("player_name") or self.selected_player_name or "").strip()
        if (
            self.current_debug_context_type in ("match", "scan")
            and selected_team in ("blue", "red")
            and selected_slot > 0
            and selected_name
        ):
            note = (
                "Marked name OCR from UI: "
                f"name_slot={selected_team}{selected_slot} player={selected_name}"
            )

        mark_id = add_debug_mark(
            context_type=self.current_debug_context_type,
            context_id=self.current_debug_context_id,
            screenshot_path=self.current_screenshot_path,
            note=note,
        )
        context = self.current_debug_context_type
        if self.current_debug_context_id is not None:
            context = f"{context} #{self.current_debug_context_id}"
        self.status_var.set(f"Debug mark #{mark_id} saved for {context}.")
        self.log(f"Debug mark #{mark_id}: {context} | {self.current_screenshot_path}")
        self.refresh_mark_status()

    def run_marked_name_repair(self) -> None:
        if debug_mark_count() <= 0:
            self.status_var.set("No debug marks to OCR-repair.")
            self.log("Auto OCR skipped: no marked screenshots.")
            return
        if hasattr(self, "auto_ocr_marks_button"):
            self.auto_ocr_marks_button.configure(state="disabled", text="Auto OCR running...")
        self.status_var.set("Running slow OCR repair for marked names...")
        self.log("Auto OCR marked names started. This is intentionally slow; run it out of game.")
        thread = threading.Thread(target=self.marked_name_repair_worker, daemon=True)
        thread.start()

    def marked_name_repair_worker(self) -> None:
        try:
            report = repair_all_debug_marks()
            self.events.put(("marked_ocr_done", report))
        except Exception as exc:
            self.events.put(("error", f"Auto OCR marked names failed: {exc}"))

    def handle_marked_ocr_done(self, report: object) -> None:
        if hasattr(self, "auto_ocr_marks_button"):
            self.auto_ocr_marks_button.configure(state="normal", text="Auto OCR selected names")
        checked = int(getattr(report, "checked_marks", 0) or 0)
        updated = int(getattr(report, "updated_names", 0) or 0)
        cleared = int(getattr(report, "cleared_marks", 0) or 0)
        unresolved = list(getattr(report, "unresolved", []) or [])
        suggestions = list(getattr(report, "suggestions", []) or [])
        self.status_var.set(
            f"Auto OCR done: {updated} name fix(es), {cleared} mark(s) cleared, "
            f"{len(suggestions)} choice(s), {len(unresolved)} unresolved."
        )
        self.log(
            f"Auto OCR done: checked {checked}, fixed {updated} name(s), cleared {cleared} mark(s), "
            f"choices {len(suggestions)}, unresolved {len(unresolved)}."
        )
        updates = list(getattr(report, "updates", []) or [])
        for update in updates[:8]:
            self.log(
                "Auto OCR fixed "
                f"{getattr(update, 'context_type', '?')} #{getattr(update, 'context_id', '?')} "
                f"{getattr(update, 'team', '?')}{getattr(update, 'slot_index', '?')}: "
                f"{getattr(update, 'old_name', '')} -> {getattr(update, 'new_name', '')}"
            )
        for message in unresolved[:6]:
            self.log(f"Auto OCR unresolved: {message}")
        for suggestion in suggestions[:6]:
            self.log(
                "Auto OCR choice "
                f"{getattr(suggestion, 'context_type', '?')} #{getattr(suggestion, 'context_id', '?')} "
                f"{getattr(suggestion, 'team', '?')}{getattr(suggestion, 'slot_index', '?')}: "
                f"{getattr(suggestion, 'stored_name', '')}"
            )
        if suggestions:
            self.status_var.set(f"Auto OCR found {len(suggestions)} high-confidence choice(s). Pick one to apply.")
            self.show_ocr_suggestion_dialog(suggestions)
        elif unresolved and not updated:
            self.status_var.set(
                "Auto OCR could not safely fix these marks. Click a player row, Mark wrong, then retry."
            )
        self.refresh_mark_status()
        self.refresh_data()
        if self.current_match_id is not None:
            self.show_match_by_id(int(self.current_match_id))

    def show_ocr_suggestion_dialog(self, suggestions: list[object]) -> None:
        dialog = tk.Toplevel(self.root)
        dialog.title("Auto OCR choices")
        dialog.configure(bg=COLORS["panel"])
        dialog.geometry("720x520")
        dialog.minsize(560, 360)
        dialog.transient(self.root)

        header = tk.Frame(dialog, bg=COLORS["panel"])
        header.pack(fill="x", padx=16, pady=(14, 8))
        tk.Label(
            header,
            text="Auto OCR found high-confidence choices",
            bg=COLORS["panel"],
            fg=COLORS["orange"],
            font=("Segoe UI", 13, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            header,
            text="Pick the correct player name. Applying a choice updates the slot and clears that mark.",
            bg=COLORS["panel"],
            fg=COLORS["text"],
            font=("Segoe UI", 9),
            anchor="w",
        ).pack(fill="x", pady=(4, 0))

        body_shell = tk.Frame(dialog, bg=COLORS["line"])
        body_shell.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        canvas = tk.Canvas(body_shell, bg=COLORS["panel_2"], highlightthickness=0)
        scrollbar = ttk.Scrollbar(body_shell, orient="vertical", command=canvas.yview, style="OW.Vertical.TScrollbar")
        content = tk.Frame(canvas, bg=COLORS["panel_2"])
        content.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=content, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        scrollbar.pack(side="right", fill="y")

        for index, suggestion in enumerate(suggestions, start=1):
            card = tk.Frame(content, bg=COLORS["panel_3"], padx=12, pady=10)
            card.pack(fill="x", padx=10, pady=(10, 0))
            context_type = getattr(suggestion, "context_type", "?")
            context_id = getattr(suggestion, "context_id", "?")
            team = getattr(suggestion, "team", "?")
            slot_index = getattr(suggestion, "slot_index", "?")
            stored_name = getattr(suggestion, "stored_name", "")
            reason = getattr(suggestion, "reason", "")
            tk.Label(
                card,
                text=f"{index}. {context_type} #{context_id} {team}{slot_index}: current '{stored_name}'",
                bg=COLORS["panel_3"],
                fg=COLORS["text"],
                font=("Segoe UI", 10, "bold"),
                anchor="w",
            ).pack(fill="x")
            tk.Label(
                card,
                text=str(reason),
                bg=COLORS["panel_3"],
                fg=COLORS["muted"],
                font=("Segoe UI", 8),
                anchor="w",
                wraplength=640,
            ).pack(fill="x", pady=(2, 6))
            buttons = tk.Frame(card, bg=COLORS["panel_3"])
            buttons.pack(fill="x")
            for candidate in list(getattr(suggestion, "candidates", []) or [])[:4]:
                name = str(getattr(candidate, "name", "") or "").strip()
                if not name:
                    continue
                confidence = float(getattr(candidate, "confidence", 0.0) or 0.0)
                score = float(getattr(candidate, "score", 0.0) or 0.0)
                votes = int(getattr(candidate, "votes", 0) or 0)
                known_matches = int(getattr(candidate, "known_matches", 0) or 0)
                label = f"{name}  conf {confidence:.2f}  votes {votes}"
                if known_matches:
                    label += f"  seen {known_matches}"
                label += f"  score {score:.2f}"
                tk.Button(
                    buttons,
                    text=label,
                    command=lambda s=suggestion, n=name, d=dialog: self.apply_ocr_suggestion(s, n, d),
                    bg=COLORS["blue"],
                    fg="#06111c",
                    activebackground=COLORS["orange"],
                    activeforeground="#06111c",
                    relief="flat",
                    padx=10,
                    pady=6,
                    font=("Segoe UI", 9, "bold"),
                ).pack(side="left", padx=(0, 8), pady=(0, 4))

            manual = tk.Frame(card, bg=COLORS["panel_3"])
            manual.pack(fill="x", pady=(6, 0))
            tk.Label(
                manual,
                text="Manual fix",
                bg=COLORS["panel_3"],
                fg=COLORS["muted"],
                font=("Segoe UI", 8, "bold"),
            ).pack(side="left", padx=(0, 8))
            manual_value = tk.StringVar(value=str(stored_name).strip())
            entry = tk.Entry(
                manual,
                textvariable=manual_value,
                bg=COLORS["panel"],
                fg=COLORS["text"],
                insertbackground=COLORS["orange"],
                relief="flat",
                width=22,
                font=("Segoe UI", 9, "bold"),
            )
            entry.pack(side="left", padx=(0, 8), ipady=5)
            tk.Button(
                manual,
                text="Apply manual",
                command=lambda s=suggestion, v=manual_value, d=dialog: self.apply_ocr_suggestion(
                    s,
                    v.get(),
                    d,
                ),
                bg=COLORS["orange"],
                fg="#06111c",
                activebackground=COLORS["blue"],
                activeforeground="#06111c",
                relief="flat",
                padx=10,
                pady=5,
                font=("Segoe UI", 9, "bold"),
            ).pack(side="left")
            entry.bind(
                "<Return>",
                lambda _event, s=suggestion, v=manual_value, d=dialog: self.apply_ocr_suggestion(
                    s,
                    v.get(),
                    d,
                ),
            )

        footer = tk.Frame(dialog, bg=COLORS["panel"])
        footer.pack(fill="x", padx=16, pady=(0, 14))
        tk.Button(
            footer,
            text="Close",
            command=dialog.destroy,
            bg=COLORS["panel_4"],
            fg=COLORS["text"],
            relief="flat",
            padx=18,
            pady=7,
        ).pack(side="right")

    def apply_ocr_suggestion(self, suggestion: object, player_name: str, dialog: tk.Toplevel | None = None) -> None:
        player_name = player_name.strip()
        if not player_name:
            self.status_var.set("Manual OCR fix needs a player name.")
            self.log("Auto OCR choice skipped: empty player name.")
            return
        context_type = str(getattr(suggestion, "context_type", ""))
        context_id = int(getattr(suggestion, "context_id", 0) or 0)
        team = str(getattr(suggestion, "team", ""))
        slot_index = int(getattr(suggestion, "slot_index", 0) or 0)
        mark_id = int(getattr(suggestion, "mark_id", 0) or 0)
        old_name = str(getattr(suggestion, "stored_name", "") or "")
        try:
            if context_type == "match":
                update_match_player_name(
                    match_id=context_id,
                    team=team,
                    slot_index=slot_index,
                    player_name=player_name,
                )
            elif context_type == "scan":
                update_opening_scan_player_name(
                    scan_id=context_id,
                    team=team,
                    slot_index=slot_index,
                    player_name=player_name,
                )
            else:
                raise ValueError(f"Unsupported OCR suggestion context: {context_type}")
            if mark_id:
                delete_debug_mark(mark_id)
        except Exception as exc:
            self.status_var.set(f"Could not apply OCR choice: {exc}")
            self.log(f"Auto OCR choice failed: {exc}")
            return

        self.log(
            f"Auto OCR choice applied: {context_type} #{context_id} {team}{slot_index} "
            f"{old_name} -> {player_name}"
        )
        self.status_var.set(f"Applied OCR choice: {old_name} -> {player_name}")
        if dialog is not None:
            dialog.destroy()
        self.refresh_mark_status()
        self.refresh_data()
        if context_type == "match":
            self.show_match_by_id(context_id)
        elif context_type == "scan":
            scans = [dict(row) for row in latest_opening_scans(1000) if int(row["id"]) == context_id]
            if scans:
                self.show_scan_row(scans[0])

    def clear_debug_marks_from_ui(self) -> None:
        count = clear_debug_marks()
        self.status_var.set(f"Cleared {count} debug mark(s).")
        self.log(f"Cleared {count} debug mark(s); old jsonl log was archived if it had content.")
        self.refresh_mark_status()

    def refresh_mark_status(self) -> None:
        count = debug_mark_count()
        self.mark_status_var.set(f"Debug marks: {count}")
        self.mark_badge_var.set(str(count))
        if hasattr(self, "mark_debug_button"):
            self.mark_debug_button.configure(text=f"Mark wrong ({count})")
        if hasattr(self, "mark_badge_label"):
            self.mark_badge_label.configure(
                bg=COLORS["red"] if count else COLORS["panel_4"],
                fg="#ffffff" if count else COLORS["muted_2"],
            )
        if hasattr(self, "auto_ocr_marks_button"):
            self.auto_ocr_marks_button.configure(state="normal" if count else "disabled")
        self.clear_marks_button.configure(state="normal" if count else "disabled")

    def poll_mark_status(self) -> None:
        self.refresh_mark_status()
        self.root.after(3000, self.poll_mark_status)

    def clear_player_tree(self) -> None:
        for item in self.player_tree.get_children():
            self.player_tree.delete(item)
        self.player_row_sort_values.clear()
        self.player_row_players.clear()

    def reload_match_rows(self) -> None:
        self.match_rows = [dict(row) for row in latest_matches(1000)]

    def show_latest_match(self) -> None:
        self.reload_match_rows()
        if not self.match_rows:
            self.show_total_view()
            return
        self.show_match_at_index(0)

    def show_previous_match(self) -> None:
        if not self.match_rows:
            self.reload_match_rows()
        if not self.match_rows:
            return
        if self.current_match_id is None:
            self.show_match_at_index(1 if len(self.match_rows) > 1 else 0)
            return
        self.show_match_at_index(min(len(self.match_rows) - 1, self.match_index + 1))

    def show_next_match(self) -> None:
        if not self.match_rows:
            self.reload_match_rows()
        if not self.match_rows:
            return
        if self.current_match_id is None:
            self.show_match_at_index(0)
            return
        self.show_match_at_index(max(0, self.match_index - 1))

    def show_match_by_id(self, match_id: int) -> None:
        self.reload_match_rows()
        for index, match in enumerate(self.match_rows):
            if int(match["id"]) == match_id:
                self.show_match_at_index(index)
                return
        self.show_latest_match()

    def show_match_at_index(self, index: int) -> None:
        if not self.match_rows:
            self.show_total_view()
            return

        self.clear_auto_history_sort()
        self.match_index = max(0, min(index, len(self.match_rows) - 1))
        match = self.match_rows[self.match_index]
        match_id = int(match["id"])
        players = match_players(match_id)
        self.current_match_id = match_id
        position = "Latest match" if self.match_index == 0 else f"Match {self.match_index + 1} of {len(self.match_rows)}"
        result = str(match["match_result"] or "Not set")
        captured_at = self.format_timestamp_minute(match.get("captured_at"))
        recorded_at = self.format_timestamp_minute(match.get("created_at"))
        self.match_title_var.set(
            f"{position} | #{match_id} | {match['game_mode']} | captured {captured_at} | recorded {recorded_at} | result {result}"
        )
        self.set_current_screenshot(
            str(match["screenshot_path"]),
            context_type="match",
            context_id=match_id,
            label=f"match #{match_id}",
        )
        self.review_summary_var.set(
            f"{match['game_mode']} | result {result} | {len(players)} players | compare screenshot with rows on the left"
        )
        self.show_player_rows(players, f"Match #{match_id}", view_mode="match")
        self.update_match_controls()

    def show_total_view(self, scope: str | None = None) -> None:
        if scope is not None:
            self.total_scope = scope if scope in TOTAL_SCOPE_LABELS else "total"

        label = TOTAL_SCOPE_LABELS.get(self.total_scope, "Total")
        captured_since = self.total_scope_start(self.total_scope)
        players = all_tracked_player_histories(captured_since=captured_since)
        self.sort_column = "matches"
        self.sort_descending = True
        self.auto_history_sort_active = True
        self.current_match_id = None
        self.view_mode = "history"
        self.clear_current_screenshot(f"Screenshot check | {label.lower()} view")
        if players:
            appearances = sum(int(player.get("matches", 0) or 0) for player in players)
            since_text = f" | since {self.format_timestamp_minute(captured_since)}" if captured_since else ""
            self.show_player_rows(players, f"{label} recorded history", view_mode="history")
            self.match_title_var.set(
                f"{label} | {len(players)} unique players | {appearances} appearances{since_text}"
            )
        else:
            self.show_empty_players(
                f"No {label.lower()} match history yet. Press = or =w/=l/=d on the scoreboard to record a match."
            )
            self.match_title_var.set(f"{label} | no recorded matches")
        self.update_match_controls()

    def save_current_match_result(self, result: str | None) -> None:
        if self.current_match_id is None:
            return

        match_id = self.current_match_id
        update_match_result(match_id, result)
        label = result if result is not None else "blank"
        self.log(f"Match #{match_id} result saved as {label}.")
        self.refresh_data()
        for index, match in enumerate(self.match_rows):
            if int(match["id"]) == match_id:
                self.show_match_at_index(index)
                break

    def delete_current_match(self) -> None:
        if self.current_match_id is None:
            return

        match_id = int(self.current_match_id)
        match_index = self.match_index
        match = self.match_rows[match_index] if 0 <= match_index < len(self.match_rows) else {}
        result = str(match.get("match_result") or "Not set")
        captured_at = self.format_timestamp_minute(match.get("captured_at"))
        screenshot_path = str(match.get("screenshot_path") or "")
        confirmed = messagebox.askyesno(
            "Delete match",
            (
                f"Delete match #{match_id} from OWTracker stats?\n\n"
                f"Result: {result}\n"
                f"Captured: {captured_at}\n\n"
                "This removes the match and its player rows from the database. "
                "The screenshot file will stay on disk."
            ),
            parent=self.root,
        )
        if not confirmed:
            return

        deleted = delete_match(match_id)
        if not deleted.get("matches"):
            self.status_var.set(f"Match #{match_id} was already deleted.")
            self.log(f"Delete match skipped: match #{match_id} no longer exists.")
        else:
            self.status_var.set(f"Deleted match #{match_id}; screenshot kept.")
            self.log(
                f"Deleted match #{match_id}: removed {deleted.get('players', 0)} player rows; "
                f"screenshot kept at {screenshot_path or 'unknown'}."
            )

        self.refresh_data()
        if self.match_rows:
            self.show_match_at_index(min(match_index, len(self.match_rows) - 1))
        else:
            self.show_total_view()

    def update_match_controls(self) -> None:
        showing_match = self.current_match_id is not None and bool(self.match_rows)
        self.previous_button.configure(
            state="normal"
            if (showing_match and self.match_index < len(self.match_rows) - 1)
            or (not showing_match and len(self.match_rows) > 1)
            else "disabled"
        )
        self.next_button.configure(state="normal" if showing_match and self.match_index > 0 else "disabled")
        self.latest_button.configure(state="normal" if self.match_rows else "disabled")
        self.delete_match_button.configure(state="normal" if showing_match else "disabled")
        for scope, button in self.total_scope_buttons.items():
            selected = self.view_mode == "history" and scope == self.total_scope
            button.configure(
                bg=COLORS["blue_dark"] if selected else COLORS["panel_3"],
                relief="sunken" if selected else "flat",
            )

        current_result = None
        if showing_match:
            current_result = self.match_rows[self.match_index].get("match_result")
        missing_result = showing_match and current_result is None

        if missing_result:
            self.result_label_var.set("BLUE RESULT MISSING - choose W/D/L")
            self.result_row.configure(bg="#3a2710", highlightbackground=COLORS["orange"], highlightthickness=2)
            self.result_label.configure(bg="#3a2710", fg=COLORS["orange"])
        elif showing_match:
            self.result_label_var.set(f"BLUE RESULT: {current_result}")
            self.result_row.configure(bg=COLORS["panel_2"], highlightbackground=COLORS["line"], highlightthickness=1)
            self.result_label.configure(bg=COLORS["panel_2"], fg=COLORS["muted_2"])
        else:
            self.result_label_var.set("BLUE RESULT")
            self.result_row.configure(bg=COLORS["panel_2"], highlightbackground=COLORS["line"], highlightthickness=1)
            self.result_label.configure(bg=COLORS["panel_2"], fg=COLORS["muted"])

        for value, button in self.result_buttons.items():
            base_color = self.result_button_colors.get(value, COLORS["panel_3"])
            enabled = showing_match and (value is not None or current_result is not None)
            selected = showing_match and current_result is not None and value == current_result
            result_text = "Clear" if value is None else str(value)
            if selected:
                result_text = f"✓ {result_text}"
            inactive_color = self.dim_color(base_color, 0.58) if value is not None else COLORS["panel_4"]
            button_color = base_color if (selected or missing_result or value is None) else inactive_color
            text_color = "#ffffff" if selected else COLORS["text"]
            button.configure(
                state="normal" if enabled else "disabled",
                text=result_text,
                bg=button_color,
                activebackground=base_color,
                fg=text_color,
                activeforeground="#ffffff",
                highlightbackground=COLORS["orange"] if selected or (missing_result and value is not None) else button_color,
                highlightcolor=COLORS["orange"] if selected or (missing_result and value is not None) else button_color,
                highlightthickness=3 if selected else (2 if missing_result and value is not None else 0),
                relief="solid" if selected else "flat",
            )

    def load_all_history_into_table(self) -> None:
        self.show_total_view("total")

    def load_latest_scan_into_table(self) -> None:
        scans = latest_opening_scans(1)
        if not scans:
            self.show_empty_players("No scan yet. Open the scoreboard in Overwatch and press -.")
            return

        scan = scans[0]
        self.show_scan_row(dict(scan))

    def show_scan_row(self, scan: dict[str, object]) -> None:
        self.clear_auto_history_sort()
        players = [dict(row) for row in opening_scan_players(int(scan["id"]))]
        if players:
            self.show_player_rows(players, f"scan #{scan['id']}", view_mode="scan")
        else:
            self.show_empty_players(f"Latest - scan #{scan['id']} had no readable players. Press - again on the scoreboard.")
        self.current_match_id = None
        self.match_title_var.set(
            f"- lobby scan #{scan['id']} | {scan['game_mode']} | {len(players)} players"
        )
        self.set_current_screenshot(
            str(scan["screenshot_path"]),
            context_type="scan",
            context_id=int(scan["id"]),
            label=f"scan #{scan['id']}",
        )
        self.review_summary_var.set(
            f"{scan['game_mode']} | {len(players)} players | opening scan history preview"
        )
        self.update_match_controls()

    def format_player_values(self, player: object) -> tuple[object, ...]:
        team = str(self.player_value(player, "team", "unknown") or "unknown")
        teammate_wins = int(self.player_value(player, "teammate_wins", 0) or 0)
        teammate_losses = int(self.player_value(player, "teammate_losses", 0) or 0)
        teammate_draws = int(self.player_value(player, "teammate_draws", 0) or 0)
        opponent_wins = int(self.player_value(player, "opponent_wins", 0) or 0)
        opponent_losses = int(self.player_value(player, "opponent_losses", 0) or 0)
        opponent_draws = int(self.player_value(player, "opponent_draws", 0) or 0)

        avg_kad = ""
        if self.player_value(player, "history_stat_matches", self.player_value(player, "stat_matches", 0)):
            avg_kad = (
                f"{self.format_decimal(self.player_value(player, 'history_avg_eliminations', self.player_value(player, 'avg_eliminations')))}/"
                f"{self.format_decimal(self.player_value(player, 'history_avg_assists', self.player_value(player, 'avg_assists')))}/"
                f"{self.format_decimal(self.player_value(player, 'history_avg_deaths', self.player_value(player, 'avg_deaths')))}"
            )

        teammate_win_rate = self.player_value(player, "teammate_win_rate")
        opponent_win_rate = self.player_value(player, "opponent_win_rate")
        total_win_rate = self.player_value(
            player,
            "history_win_rate",
            self.player_value(player, "win_rate"),
        )
        match_kad = ""
        match_eliminations = self.player_value(player, "match_eliminations")
        match_assists = self.player_value(player, "match_assists")
        match_deaths = self.player_value(player, "match_deaths")
        if any(value is not None for value in (match_eliminations, match_assists, match_deaths)):
            match_kad = (
                f"{match_eliminations if match_eliminations is not None else '-'}/"
                f"{match_assists if match_assists is not None else '-'}/"
                f"{match_deaths if match_deaths is not None else '-'}"
            )
        if self.view_mode == "match":
            hero = self.player_value(player, "match_hero_name") or ""
            if not hero:
                hero = "DROP HERO"
        elif self.view_mode == "history":
            hero = self.player_value(player, "hero_summary") or ""
        else:
            hero = self.player_value(player, "hero_name") or self.player_value(player, "hero_summary") or ""

        return (
            self.player_mark_label(player),
            TEAM_LABELS.get(team, team.title()),
            self.player_value(player, "player_name", ""),
            hero,
            self.format_seen(player),
            f"{float(total_win_rate):.1f}%" if total_win_rate is not None else "",
            f"{teammate_wins}-{teammate_draws}-{teammate_losses}",
            f"{float(teammate_win_rate):.1f}%" if teammate_win_rate is not None else "",
            f"{opponent_wins}-{opponent_draws}-{opponent_losses}",
            f"{float(opponent_win_rate):.1f}%" if opponent_win_rate is not None else "",
            avg_kad,
            self.format_decimal(self.player_value(player, "history_kda", self.player_value(player, "kda"))),
            self.format_decimal(self.player_value(player, "history_kd", self.player_value(player, "kd"))),
            match_kad,
        )

    def handle_player_row_click(self, event: tk.Event) -> None:
        region = self.player_tree.identify_region(event.x, event.y)
        if region not in ("cell", "tree"):
            return
        item_id = self.player_tree.identify_row(event.y)
        if not item_id:
            return
        player = self.player_row_players.get(item_id)
        if not player:
            return
        player_name = str(player.get("player_name") or "").strip()
        if not player_name:
            return
        self.show_player_detail(player_name, player)

    def show_player_detail(self, player_name: str, current_player: dict[str, object]) -> None:
        self.selected_player_name = player_name
        self.selected_player_context = dict(current_player)
        history = player_history(player_name)
        recent = player_recent_matches(player_name, limit=6)
        matches = int(history.get("matches", 0) or 0)
        stat_matches = int(history.get("stat_matches", 0) or 0)
        teammate_wld = self.format_wdl(
            history.get("teammate_wins", 0),
            history.get("teammate_draws", 0),
            history.get("teammate_losses", 0),
        )
        opponent_wld = self.format_wdl(
            history.get("opponent_wins", 0),
            history.get("opponent_draws", 0),
            history.get("opponent_losses", 0),
        )
        teammate_wr = self.format_percent(history.get("teammate_win_rate"))
        opponent_wr = self.format_percent(history.get("opponent_win_rate"))
        total_wr = self.format_percent(history.get("win_rate"))
        watch_message = self.player_watch_message(history)
        avg_kad = (
            f"{self.format_decimal(history.get('avg_eliminations'))}/"
            f"{self.format_decimal(history.get('avg_assists'))}/"
            f"{self.format_decimal(history.get('avg_deaths'))}"
            if stat_matches
            else "-"
        )
        hero_summary = str(history.get("hero_summary") or "no hero history yet")
        current_side = str(current_player.get("team") or "unknown")
        current_hero = str(current_player.get("hero_name") or current_player.get("hero_summary") or "").strip()
        side_note = f"current: {current_side}"
        if current_hero:
            side_note += f" | hero: {current_hero}"
        note_kind = str(history.get("note_kind") or current_player.get("note_kind") or "")
        note_label = PLAYER_NOTE_LABELS.get(note_kind, ("", "none"))[1] if note_kind else "none"
        self.player_note_var.set(f"Mark: {note_label}")
        self.update_player_note_controls(note_kind or None)

        self.player_detail_title_var.set(f"PLAYER HISTORY | {player_name}")
        self.player_detail_summary_var.set(
            f"{side_note} | seen {matches} ({history.get('five_v_five_matches', 0)}x 5v5, "
            f"{history.get('six_v_six_matches', 0)}x 6v6) | avg K/A/D {avg_kad} | "
            f"KDA {self.format_decimal(history.get('kda'))} | K/D {self.format_decimal(history.get('kd'))}"
        )

        lines = [
            f"total WR {total_wr}    teammate W-D-L {teammate_wld} | WR {teammate_wr}    opponent W-D-L {opponent_wld} | WR {opponent_wr}",
            f"heroes: {hero_summary}",
        ]
        if watch_message:
            lines.insert(0, watch_message)
        if recent:
            lines.append("recent:")
            for row in recent:
                result = row.get("player_result") or "?"
                hero = row.get("hero_name") or "-"
                kad = self.format_match_kad(row)
                captured_at = self.format_timestamp_minute(row.get("captured_at"))
                lines.append(
                    f"  #{row.get('match_id')} {captured_at} {row.get('game_mode')} "
                    f"{row.get('team')} result {result} {hero} {kad}"
                )
        else:
            lines.append("recent: no stored matches yet. This player may be new.")

        self.player_detail_text.configure(state="normal")
        self.player_detail_text.delete("1.0", "end")
        self.player_detail_text.insert("end", "\n".join(lines))
        self.player_detail_text.configure(state="disabled")

        focus_match_id = None
        if self.view_mode == "match":
            try:
                focus_match_id = int(current_player.get("match_id") or self.current_match_id or 0) or None
            except (TypeError, ValueError):
                focus_match_id = self.current_match_id
        if self.view_mode in ("match", "history"):
            self.load_player_screenshot_browser(player_name, focus_match_id=focus_match_id)

    def update_player_note_controls(self, selected_note: str | None) -> None:
        has_selection = bool(self.selected_player_name)
        for note_kind, button in self.player_note_buttons.items():
            enabled = has_selection and (note_kind is not None or selected_note is not None)
            base_color = COLORS["panel_3"] if note_kind is not None else COLORS["panel_4"]
            is_selected = note_kind is not None and note_kind == selected_note
            button.configure(
                state="normal" if enabled else "disabled",
                bg=COLORS["orange"] if is_selected else base_color,
                fg="#08111c" if is_selected else COLORS["text"],
                relief="sunken" if is_selected else "flat",
            )
        if hasattr(self, "merge_player_button"):
            self.update_merge_player_button_state()

    def handle_player_selection_change(self, _event: tk.Event) -> None:
        self.update_merge_player_button_state()

    def selected_player_names_for_merge(self) -> list[str]:
        names: list[str] = []
        seen: set[str] = set()
        for item_id in self.player_tree.selection():
            player = self.player_row_players.get(item_id)
            if not player:
                continue
            name = str(player.get("player_name") or "").strip()
            if not name:
                continue
            normalized = name.casefold()
            if normalized in seen:
                continue
            seen.add(normalized)
            names.append(name)
        return names

    def update_merge_player_button_state(self) -> None:
        if not hasattr(self, "merge_player_button"):
            return
        names = self.selected_player_names_for_merge()
        enabled = len(names) == 2
        self.merge_player_button.configure(
            state="normal" if enabled else "disabled",
            text=f"Merge {len(names)}/2" if names else "Merge",
        )

    def save_selected_player_note(self, note_kind: str | None) -> None:
        if not self.selected_player_name:
            return
        set_player_note(self.selected_player_name, note_kind)
        label = PLAYER_NOTE_LABELS.get(note_kind, ("", "none"))[1] if note_kind else "none"
        self.log(f"Player mark saved: {self.selected_player_name} -> {label}")
        self.refresh_current_view()

    def prompt_merge_selected_player(self) -> None:
        names = self.selected_player_names_for_merge()
        if len(names) != 2:
            messagebox.showinfo(
                "Merge player names",
                "Select exactly two different player rows, then press Merge.",
                parent=self.root,
            )
            return

        try:
            plan = player_name_merge_plan(names[0], names[1])
        except Exception as exc:
            messagebox.showerror("Merge player names", str(exc), parent=self.root)
            return

        canonical = plan["canonical"]
        merged = plan["merged"]
        confirmed = messagebox.askyesno(
            "Confirm manual merge",
            (
                "Merge the two selected entries now?\n\n"
                f"Keep: {canonical['display_name']} "
                f"({canonical['matches']} match(es), {canonical['scans']} scan(s))\n"
                f"Merge into it: {merged['display_name']} "
                f"({merged['matches']} match(es), {merged['scans']} scan(s))\n\n"
                "This updates stored match rows, scan rows, and player marks. "
                "It only happens because you manually selected these two rows."
            ),
            parent=self.root,
        )
        if not confirmed:
            return

        try:
            report = merge_player_names(names[0], names[1])
        except Exception as exc:
            messagebox.showerror("Merge player names", str(exc), parent=self.root)
            return

        self.selected_player_name = str(report["canonical_name"])
        self.log(
            f"Merged player names: {report['merged_name']} -> {report['canonical_name']} "
            f"({report['updated_match_rows']} match row(s), {report['updated_scan_rows']} scan row(s))."
        )
        self.status_var.set(f"Merged {report['merged_name']} into {report['canonical_name']}.")
        self.refresh_current_view()

    def refresh_current_view(self) -> None:
        selected_player_name = self.selected_player_name
        if self.current_match_id is not None:
            self.show_match_by_id(self.current_match_id)
        elif self.view_mode == "history":
            self.show_total_view(self.total_scope)
        elif self.current_debug_context_type == "scan" and self.current_debug_context_id is not None:
            scans = [dict(row) for row in latest_opening_scans(1000) if int(row["id"]) == self.current_debug_context_id]
            if scans:
                self.show_scan_row(scans[0])
            else:
                self.load_latest_scan_into_table()
        else:
            self.load_latest_scan_into_table()
        if selected_player_name:
            for item_id, player in self.player_row_players.items():
                if str(player.get("player_name") or "").strip().lower() == selected_player_name.lower():
                    self.player_tree.selection_set(item_id)
                    self.player_tree.see(item_id)
                    self.show_player_detail(selected_player_name, player)
                    break

    @staticmethod
    def note_short_label(note_kind: object) -> str:
        if note_kind is None:
            return ""
        return PLAYER_NOTE_LABELS.get(str(note_kind), ("", ""))[0]

    def player_mark_label(self, player: object) -> str:
        note_label = self.note_short_label(self.player_value(player, "note_kind"))
        if note_label:
            return note_label
        return self.player_watch_signal(player)

    def player_watch_signal(self, player: object) -> str:
        return WATCH_LABEL if self.player_watch_message(player) else ""

    def player_watch_message(self, player: object) -> str:
        matches = int(self.player_value(player, "history_matches", self.player_value(player, "matches", 0)) or 0)
        # During a lobby scan, one stored match means this is the second encounter now.
        minimum_matches = 1 if self.view_mode == "scan" else 2
        if matches < minimum_matches:
            return ""

        stat_matches = int(
            self.player_value(player, "history_stat_matches", self.player_value(player, "stat_matches", 0)) or 0
        )
        if stat_matches < 1:
            return ""

        kda = self.player_value(player, "history_kda", self.player_value(player, "kda"))
        total_win_rate = self.player_value(player, "history_win_rate", self.player_value(player, "win_rate"))
        if kda is None or total_win_rate is None:
            return ""

        try:
            kda_value = float(kda)
            win_rate_value = float(total_win_rate)
        except (TypeError, ValueError):
            return ""

        if kda_value < WATCH_KDA_THRESHOLD and win_rate_value < WATCH_WIN_RATE_THRESHOLD:
            return (
                f"soft warning: seen {matches}, KDA {kda_value:.2f} < {WATCH_KDA_THRESHOLD:.1f}, "
                f"Total WR {win_rate_value:.1f}% < {WATCH_WIN_RATE_THRESHOLD:.0f}%"
            )
        return ""

    @staticmethod
    def format_wdl(wins: object, draws: object, losses: object) -> str:
        return f"{int(wins or 0)}-{int(draws or 0)}-{int(losses or 0)}"

    @staticmethod
    def format_percent(value: object) -> str:
        if value is None:
            return "-"
        return f"{float(value):.1f}%"

    @staticmethod
    def format_match_kad(row: dict[str, object]) -> str:
        eliminations = row.get("eliminations")
        assists = row.get("assists")
        deaths = row.get("deaths")
        if all(value is None for value in (eliminations, assists, deaths)):
            return "K/A/D -"
        return (
            f"K/A/D {eliminations if eliminations is not None else '-'}/"
            f"{assists if assists is not None else '-'}/"
            f"{deaths if deaths is not None else '-'}"
        )

    @staticmethod
    def dim_color(hex_color: str, factor: float) -> str:
        color = hex_color.lstrip("#")
        if len(color) != 6:
            return hex_color
        try:
            red = int(color[0:2], 16)
            green = int(color[2:4], 16)
            blue = int(color[4:6], 16)
        except ValueError:
            return hex_color
        factor = max(0.0, min(1.0, factor))
        return f"#{int(red * factor):02x}{int(green * factor):02x}{int(blue * factor):02x}"

    @staticmethod
    def player_value(player: object, key: str, default: object = None) -> object:
        if isinstance(player, dict):
            return player.get(key, default)
        if hasattr(player, "keys") and key in player.keys():
            return player[key]
        return default

    @staticmethod
    def format_decimal(value: object) -> str:
        if value is None or value == "":
            return ""
        return f"{float(value):.2f}"

    def format_seen(self, player: object) -> str:
        matches = int(self.player_value(player, "history_matches", self.player_value(player, "matches", 0)) or 0)
        five_v_five = int(
            self.player_value(
                player,
                "history_5v5_matches",
                self.player_value(player, "five_v_five_matches", 0),
            )
            or 0
        )
        six_v_six = int(
            self.player_value(
                player,
                "history_6v6_matches",
                self.player_value(player, "six_v_six_matches", 0),
            )
            or 0
        )
        parts = []
        if five_v_five:
            parts.append(f"{five_v_five} 5v5")
        if six_v_six:
            parts.append(f"{six_v_six} 6v6")
        if parts:
            return " / ".join(parts)
        return str(matches)

    def player_sort_values(self, player: object) -> dict[str, object]:
        teammate_wins = int(self.player_value(player, "teammate_wins", 0) or 0)
        teammate_losses = int(self.player_value(player, "teammate_losses", 0) or 0)
        teammate_draws = int(self.player_value(player, "teammate_draws", 0) or 0)
        opponent_wins = int(self.player_value(player, "opponent_wins", 0) or 0)
        opponent_losses = int(self.player_value(player, "opponent_losses", 0) or 0)
        opponent_draws = int(self.player_value(player, "opponent_draws", 0) or 0)
        avg_eliminations = self.player_value(
            player,
            "history_avg_eliminations",
            self.player_value(player, "avg_eliminations"),
        )
        avg_assists = self.player_value(
            player,
            "history_avg_assists",
            self.player_value(player, "avg_assists"),
        )
        avg_deaths = self.player_value(
            player,
            "history_avg_deaths",
            self.player_value(player, "avg_deaths"),
        )
        match_eliminations = self.player_value(player, "match_eliminations")
        match_assists = self.player_value(player, "match_assists")
        match_deaths = self.player_value(player, "match_deaths")
        if self.view_mode == "match":
            hero = self.player_value(player, "match_hero_name") or ""
        elif self.view_mode == "history":
            hero = self.player_value(player, "hero_summary") or ""
        else:
            hero = self.player_value(player, "hero_name") or self.player_value(player, "hero_summary") or ""

        return {
            "note": self.player_mark_label(player).casefold(),
            "team": str(self.player_value(player, "team", "") or "").casefold(),
            "player": str(self.player_value(player, "player_name", "") or "").casefold(),
            "hero": str(hero).casefold(),
            "matches": int(
                self.player_value(player, "history_matches", self.player_value(player, "matches", 0)) or 0
            ),
            "teammate_wld": (teammate_wins, teammate_draws, -teammate_losses),
            "total_wr": self.player_value(player, "history_win_rate", self.player_value(player, "win_rate")),
            "teammate_wr": self.player_value(player, "teammate_win_rate"),
            "opponent_wld": (opponent_wins, opponent_draws, -opponent_losses),
            "opponent_wr": self.player_value(player, "opponent_win_rate"),
            "avg_kad": (
                float(avg_eliminations or 0),
                float(avg_assists or 0),
                -float(avg_deaths or 0),
            )
            if any(value is not None for value in (avg_eliminations, avg_assists, avg_deaths))
            else None,
            "kda": self.player_value(player, "history_kda", self.player_value(player, "kda")),
            "kd": self.player_value(player, "history_kd", self.player_value(player, "kd")),
            "match_kad": (
                int(match_eliminations or 0),
                int(match_assists or 0),
                -int(match_deaths or 0),
            )
            if any(value is not None for value in (match_eliminations, match_assists, match_deaths))
            else None,
        }

    def sort_player_tree(self, column: str) -> None:
        self.auto_history_sort_active = False
        if self.sort_column == column:
            self.sort_descending = not self.sort_descending
        else:
            self.sort_column = column
            self.sort_descending = column not in ("team", "player")
        self.apply_player_sort()

    def clear_auto_history_sort(self) -> None:
        if not self.auto_history_sort_active:
            return
        self.sort_column = None
        self.sort_descending = True
        self.auto_history_sort_active = False
        for heading_column, title_text, _weight, _min_width in PLAYER_COLUMNS:
            self.player_tree.heading(heading_column, text=title_text)

    def apply_player_sort(self) -> None:
        if not self.sort_column:
            return

        column = self.sort_column
        children = list(self.player_tree.get_children())
        populated = [
            item_id
            for item_id in children
            if self.player_row_sort_values.get(item_id, {}).get(column) is not None
        ]
        missing = [item_id for item_id in children if item_id not in populated]
        populated.sort(
            key=lambda item_id: self.player_row_sort_values[item_id][column],
            reverse=self.sort_descending,
        )
        for index, item_id in enumerate(populated + missing):
            self.player_tree.move(item_id, "", index)

        for heading_column, title_text, _weight, _min_width in PLAYER_COLUMNS:
            marker = ""
            if heading_column == column:
                marker = " [desc]" if self.sort_descending else " [asc]"
            self.player_tree.heading(heading_column, text=f"{title_text}{marker}")

    def refresh_data(self) -> None:
        self.reload_match_rows()
        total_matches = len(self.match_rows)
        missing_results = sum(1 for row in self.match_rows if not row.get("match_result"))
        self.match_meta_var.set(f"{total_matches} matches | {missing_results} need result")
        self.refresh_mark_status()
        self.recent_match_list.delete(0, "end")
        self.recent_scan_list.delete(0, "end")
        self.recent_match_items = []
        self.recent_scan_items = []

        match_count = 0
        for row in latest_matches(8):
            result = row["match_result"] or "MISSING"
            prefix = "!" if row["match_result"] is None else "="
            recorded_at = self.format_timestamp_minute(row["created_at"])
            self.recent_match_list.insert(
                "end",
                f"{prefix} #{row['id']} | {row['game_mode']} | {result} | {recorded_at}",
            )
            self.recent_match_items.append({"type": "match", "id": int(row["id"])})
            match_count += 1
        if match_count == 0:
            self.recent_match_list.insert("end", "No matches yet.")
            self.recent_match_items.append({"type": "empty"})

        scan_count = 0
        for row in latest_opening_scans(8):
            recorded_at = self.format_timestamp_minute(row["created_at"])
            self.recent_scan_list.insert(
                "end",
                f"- #{row['id']} | {row['scan_status']} | {row['game_mode']} | {recorded_at}",
            )
            self.recent_scan_items.append({"type": "scan", "row": dict(row)})
            scan_count += 1
        if scan_count == 0:
            self.recent_scan_list.insert("end", "No scans yet.")
            self.recent_scan_items.append({"type": "empty"})

    def handle_recent_match_select(self, _event: tk.Event) -> None:
        selection = self.recent_match_list.curselection()
        if not selection:
            return
        index = int(selection[0])
        if index >= len(self.recent_match_items):
            return

        item = self.recent_match_items[index]
        if item.get("type") == "match":
            self.show_match_by_id(int(item["id"]))

    def handle_recent_scan_select(self, _event: tk.Event) -> None:
        selection = self.recent_scan_list.curselection()
        if not selection:
            return
        index = int(selection[0])
        if index >= len(self.recent_scan_items):
            return

        item = self.recent_scan_items[index]
        if item.get("type") == "scan":
            self.show_scan_row(dict(item["row"]))

    def resize_player_columns(self, event: tk.Event) -> None:
        width = max(1, event.width - 18)
        fixed_min_width = sum(min_width for _column, _title, _weight, min_width in PLAYER_COLUMNS)
        if width <= fixed_min_width:
            for column, _title, _weight, min_width in PLAYER_COLUMNS:
                self.player_tree.column(column, width=min_width)
            return

        remaining = width - fixed_min_width
        for column, _title, weight, min_width in PLAYER_COLUMNS:
            self.player_tree.column(column, width=min_width + int(remaining * weight))

    def set_initial_pane_position(self) -> None:
        if self.main_pane is None:
            return
        try:
            width = self.main_pane.winfo_width()
            if width <= 1:
                self.root.after(120, self.set_initial_pane_position)
                return
            sash_x = max(540, min(width - 500, int(width * 0.64)))
            self.main_pane.sash_place(0, sash_x, 1)
        except tk.TclError:
            pass

    def resize_panels(self, event: tk.Event) -> None:
        if event.widget is not self.root:
            return
        if self.current_screenshot_path:
            if self.preview_resize_job is not None:
                try:
                    self.root.after_cancel(self.preview_resize_job)
                except tk.TclError:
                    pass
            self.preview_resize_job = self.root.after(120, self.refresh_screenshot_preview_after_resize)

    def refresh_screenshot_preview_after_resize(self) -> None:
        self.preview_resize_job = None
        self.update_screenshot_preview()

    def update_foreground_label(self) -> None:
        self.foreground_var.set(f"Foreground: {format_window(get_foreground_window())}")
        self.root.after(1500, self.update_foreground_label)

    def log(self, text: str) -> None:
        self.message.configure(state="normal")
        self.message.insert("end", f"{text}\n")
        self.message.see("end")
        self.message.configure(state="disabled")

    def raise_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(1200, lambda: self.root.attributes("-topmost", False))

    def on_close(self) -> None:
        self.uninstall_keyboard_hook()
        self.root.destroy()


def main() -> int:
    root = tk.Tk()
    app = OWTrackerUI(root)
    root.mainloop()
    app.uninstall_keyboard_hook()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
