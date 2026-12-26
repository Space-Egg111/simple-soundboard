"""Modern dark-mode CustomTkinter UI, hotkey capture modal, clip popover, and system tray."""

from __future__ import annotations

import logging
from pathlib import Path
import threading
import tkinter as tk
from tkinter import filedialog
import tkinter.font as tkfont
from typing import Callable, Optional

import customtkinter as ctk
from PIL import Image, ImageDraw
import pystray

from audio_engine import AudioDeviceInfo, AudioEngine
from config_manager import ConfigManager
from hotkey_manager import (
    HotkeyManager,
    build_combo_string,
    format_hotkey_display,
)
from quick_popup import QuickSoundPopup

logger = logging.getLogger(__name__)

# Color palette (clean modern dark studio theme)
BG_ROOT = "#111318"
BG_SURFACE = "#181B22"
BG_CARD = "#1F242E"
BG_CARD_HOVER = "#272E3B"
BG_CARD_FLASH = "#0EA5E9"
BORDER_SUBTLE = "#2B313F"
TEXT_PRIMARY = "#F1F5F9"
TEXT_MUTED = "#94A3B8"
ACCENT_BLUE = "#38BDF8"
ACCENT_BLUE_DARK = "#0284C7"
ACCENT_PURPLE = "#818CF8"
DANGER_RED = "#DC2626"
DANGER_RED_HOVER = "#B91C1C"
WARN_AMBER = "#F59E0B"
SUCCESS_GREEN = "#22C55E"

NONE_DEVICE_LABEL = "None (Disabled)"


def create_tray_icon_image() -> Image.Image:
    """Generate a crisp 64x64 dark soundboard equalizer icon for the system tray."""
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded dark background
    draw.rounded_rectangle((2, 2, 61, 61), radius=14, fill=(24, 27, 34, 255), outline=(56, 189, 248, 255), width=3)

    # Equalizer bars
    bars = [
        (14, 30, 21, 48, (56, 189, 248, 255)),
        (25, 16, 32, 48, (129, 140, 248, 255)),
        (36, 22, 43, 48, (56, 189, 248, 255)),
        (47, 34, 54, 48, (34, 197, 94, 255)),
    ]
    for x0, y0, x1, y1, color in bars:
        draw.rounded_rectangle((x0, y0, x1, y1), radius=3, fill=color)

    return img


class HotkeyCaptureModal(ctk.CTkToplevel):
    """Modal dialog that captures a live global key combination via HotkeyManager."""

    def __init__(
        self,
        parent: ctk.CTk,
        title_label: str,
        current_hotkey: str,
        hotkey_manager: HotkeyManager,
        conflict_checker: Callable[[str], Optional[str]],
        on_result: Callable[[Optional[str]], None],
    ) -> None:
        super().__init__(parent)
        self.title("Record Hotkey")
        self.geometry("420x250")
        self.resizable(False, False)
        self.configure(fg_color=BG_SURFACE)

        self._hotkey_manager = hotkey_manager
        self._conflict_checker = conflict_checker
        self._on_result = on_result
        self._captured_combo: str = current_hotkey
        self._closed = False

        self.transient(parent)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._cancel)

        # Center over parent
        self.update_idletasks()
        px = parent.winfo_rootx() + (parent.winfo_width() - 420) // 2
        py = parent.winfo_rooty() + (parent.winfo_height() - 250) // 2
        self.geometry(f"420x250+{max(0, px)}+{max(0, py)}")

        ctk.CTkLabel(
            self,
            text=f"Bind Hotkey: {title_label}",
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(pady=(18, 4), padx=20)

        ctk.CTkLabel(
            self,
            text="Press any key, combo, or mouse side button (e.g. Ctrl+Alt+1, F9, Mouse 4/5)",
            font=ctk.CTkFont(size=12),
            text_color=TEXT_MUTED,
        ).pack(pady=(0, 14), padx=20)

        self._preview_box = ctk.CTkFrame(
            self,
            fg_color=BG_ROOT,
            border_width=2,
            border_color=ACCENT_BLUE,
            corner_radius=10,
            height=54,
        )
        self._preview_box.pack(fill="x", padx=28, pady=(0, 8))
        self._preview_box.pack_propagate(False)

        initial_text = format_hotkey_display(current_hotkey) if current_hotkey else "Listening..."
        self._preview_label = ctk.CTkLabel(
            self._preview_box,
            text=initial_text,
            font=ctk.CTkFont(size=17, weight="bold"),
            text_color=ACCENT_BLUE if current_hotkey else TEXT_MUTED,
        )
        self._preview_label.pack(expand=True)

        self._conflict_label = ctk.CTkLabel(
            self,
            text="",
            font=ctk.CTkFont(size=11),
            text_color=WARN_AMBER,
        )
        self._conflict_label.pack(pady=(0, 10), padx=20)

        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.pack(fill="x", padx=28, pady=(4, 16))

        self._save_btn = ctk.CTkButton(
            btn_row,
            text="Save",
            width=105,
            fg_color=ACCENT_BLUE_DARK,
            hover_color=ACCENT_BLUE,
            command=self._save,
        )
        self._save_btn.pack(side="right", padx=(8, 0))

        ctk.CTkButton(
            btn_row,
            text="Cancel",
            width=90,
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            command=self._cancel,
        ).pack(side="right", padx=(8, 0))

        ctk.CTkButton(
            btn_row,
            text="Clear",
            width=80,
            fg_color="#3F2428",
            hover_color=DANGER_RED_HOVER,
            text_color="#FCA5A5",
            command=self._clear,
        ).pack(side="left")

        self._refresh_conflict_warning()
        self._hotkey_manager.start_capture(self._on_key_event)

    def _on_key_event(self, modifiers: set[str], trigger_token: Optional[str]) -> None:
        if self._closed:
            return
        self.after(0, lambda m=set(modifiers), t=trigger_token: self._update_capture_ui(m, t))

    def _update_capture_ui(self, modifiers: set[str], trigger_token: Optional[str]) -> None:
        if self._closed:
            return
        if trigger_token is not None:
            combo = build_combo_string(modifiers, trigger_token)
            self._captured_combo = combo
            self._preview_label.configure(
                text=format_hotkey_display(combo),
                text_color=ACCENT_BLUE,
            )
            self._refresh_conflict_warning()
        elif modifiers:
            partial = build_combo_string(modifiers, "")
            self._preview_label.configure(
                text=f"{format_hotkey_display(partial)} + ...",
                text_color=TEXT_PRIMARY,
            )

    def _refresh_conflict_warning(self) -> None:
        if not self._captured_combo:
            self._conflict_label.configure(text="")
            return
        owner = self._conflict_checker(self._captured_combo)
        if owner:
            self._conflict_label.configure(
                text=f"Currently bound to '{owner}' (saving will reassign)"
            )
        else:
            self._conflict_label.configure(text="")

    def _save(self) -> None:
        result = self._captured_combo
        self._close()
        self._on_result(result)

    def _clear(self) -> None:
        self._close()
        self._on_result("")

    def _cancel(self) -> None:
        self._close()
        self._on_result(None)

    def _close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._hotkey_manager.stop_capture()
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()


class ClipOptionsDialog(ctk.CTkToplevel):
    """Compact popover/dialog for per-clip hotkey, gain (0-200%), and stop actions."""

    def __init__(
        self,
        parent: ctk.CTk,
        filename: str,
        current_hotkey: str,
        current_gain: float,
        on_bind_hotkey: Callable[[], None],
        on_clear_hotkey: Callable[[], None],
        on_gain_change: Callable[[float, bool], None],
        on_stop_clip: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self.title("Clip Settings")
        self.geometry("340x270")
        self.resizable(False, False)
        self.configure(fg_color=BG_SURFACE)

        self._on_gain_change = on_gain_change
        self._closed = False

        self.transient(parent)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._close)

        # Position near cursor, clamped inside screen bounds
        self.update_idletasks()
        mx = parent.winfo_pointerx() - 170
        my = parent.winfo_pointery() - 40
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        mx = max(16, min(sw - 356, mx))
        my = max(16, min(sh - 300, my))
        self.geometry(f"340x270+{mx}+{my}")

        stem = Path(filename).stem
        ctk.CTkLabel(
            self,
            text=stem,
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).pack(fill="x", padx=20, pady=(16, 2))

        ctk.CTkLabel(
            self,
            text=filename,
            font=ctk.CTkFont(size=11),
            text_color=TEXT_MUTED,
            anchor="w",
        ).pack(fill="x", padx=20, pady=(0, 14))

        # Hotkey row
        hk_frame = ctk.CTkFrame(self, fg_color=BG_CARD, corner_radius=8)
        hk_frame.pack(fill="x", padx=20, pady=(0, 12))

        hk_text = format_hotkey_display(current_hotkey) if current_hotkey else "Not bound"
        ctk.CTkLabel(
            hk_frame,
            text=f"Hotkey: {hk_text}",
            font=ctk.CTkFont(size=12, weight="bold" if current_hotkey else "normal"),
            text_color=ACCENT_BLUE if current_hotkey else TEXT_MUTED,
        ).pack(side="left", padx=12, pady=10)

        if current_hotkey:
            ctk.CTkButton(
                hk_frame,
                text="Clear",
                width=54,
                height=26,
                fg_color="#3F2428",
                hover_color=DANGER_RED_HOVER,
                text_color="#FCA5A5",
                command=lambda: (self._close(), on_clear_hotkey()),
            ).pack(side="right", padx=(4, 10), pady=8)

        ctk.CTkButton(
            hk_frame,
            text="Bind",
            width=64,
            height=26,
            fg_color=ACCENT_BLUE_DARK,
            hover_color=ACCENT_BLUE,
            command=lambda: (self._close(), on_bind_hotkey()),
        ).pack(side="right", padx=(0, 6 if not current_hotkey else 2), pady=8)

        # Gain slider row (0% - 200%)
        gain_header = ctk.CTkFrame(self, fg_color="transparent")
        gain_header.pack(fill="x", padx=20, pady=(2, 2))

        ctk.CTkLabel(
            gain_header,
            text="Clip Gain",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(side="left")

        self._gain_pct_label = ctk.CTkLabel(
            gain_header,
            text=f"{int(round(current_gain * 100))}%",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=ACCENT_BLUE,
        )
        self._gain_pct_label.pack(side="right")

        self._gain_slider = ctk.CTkSlider(
            self,
            from_=0.0,
            to=2.0,
            number_of_steps=200,
            button_color=ACCENT_BLUE,
            progress_color=ACCENT_BLUE_DARK,
            command=self._handle_slider_move,
        )
        self._gain_slider.set(current_gain)
        self._gain_slider.pack(fill="x", padx=20, pady=(2, 14))
        self._gain_slider.bind("<ButtonRelease-1>", lambda _e: self._on_gain_change(float(self._gain_slider.get()), True))

        # Action buttons
        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.pack(fill="x", padx=20, pady=(4, 14))

        ctk.CTkButton(
            actions,
            text="Stop This Sound",
            height=32,
            fg_color="#3F2428",
            hover_color=DANGER_RED_HOVER,
            text_color="#FCA5A5",
            command=lambda: (on_stop_clip(), self._close()),
        ).pack(side="left", expand=True, fill="x", padx=(0, 6))

        ctk.CTkButton(
            actions,
            text="Done",
            width=84,
            height=32,
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            command=self._close,
        ).pack(side="right")

    def _handle_slider_move(self, value: float) -> None:
        self._gain_pct_label.configure(text=f"{int(round(value * 100))}%")
        self._on_gain_change(float(value), False)

    def _close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._on_gain_change(float(self._gain_slider.get()), True)
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()


def _rounded_rect_points(x0: float, y0: float, x1: float, y1: float, r: float) -> list[float]:
    """Return polygon vertices for a smooth rounded rectangle on tk.Canvas."""
    r = max(1.0, min(r, (x1 - x0) / 2.0, (y1 - y0) / 2.0))
    return [
        x0 + r, y0,
        x0 + r, y0,
        x1 - r, y0,
        x1 - r, y0,
        x1, y0,
        x1, y0 + r,
        x1, y0 + r,
        x1, y1 - r,
        x1, y1 - r,
        x1, y1,
        x1 - r, y1,
        x1 - r, y1,
        x0 + r, y1,
        x0 + r, y1,
        x0, y1,
        x0, y1 - r,
        x0, y1 - r,
        x0, y0 + r,
        x0, y0 + r,
        x0, y0,
    ]


class _CanvasTileSlot:
    """Recyclable set of lightweight tk.Canvas primitives representing one sound tile."""

    def __init__(
        self,
        canvas: tk.Canvas,
        title_font: tkfont.Font,
        badge_font: tkfont.Font,
        menu_font: tkfont.Font,
    ) -> None:
        self.canvas = canvas
        self.card_bg = canvas.create_polygon(
            0, 0, 1, 1,
            smooth=True,
            splinesteps=10,
            fill=BG_CARD,
            outline=BORDER_SUBTLE,
            width=1,
            state="hidden",
        )
        self.hotkey_bg = canvas.create_polygon(
            0, 0, 1, 1,
            smooth=True,
            splinesteps=6,
            fill="#1E3A5F",
            outline="",
            state="hidden",
        )
        self.hotkey_text = canvas.create_text(
            0, 0,
            text="",
            font=badge_font,
            fill=ACCENT_BLUE,
            anchor="w",
            state="hidden",
        )
        self.gain_bg = canvas.create_polygon(
            0, 0, 1, 1,
            smooth=True,
            splinesteps=6,
            fill="#2A2F3D",
            outline="",
            state="hidden",
        )
        self.gain_text = canvas.create_text(
            0, 0,
            text="",
            font=badge_font,
            fill=TEXT_MUTED,
            anchor="w",
            state="hidden",
        )
        self.menu_bg = canvas.create_polygon(
            0, 0, 1, 1,
            smooth=True,
            splinesteps=6,
            fill=BG_CARD,
            outline="",
            state="hidden",
        )
        self.menu_text = canvas.create_text(
            0, 0,
            text="⋮",
            font=menu_font,
            fill=TEXT_MUTED,
            anchor="center",
            state="hidden",
        )
        self.title_text = canvas.create_text(
            0, 0,
            text="",
            font=title_font,
            fill=TEXT_PRIMARY,
            anchor="center",
            justify="center",
            state="hidden",
        )

    def hide(self) -> None:
        for item in (
            self.card_bg,
            self.hotkey_bg,
            self.hotkey_text,
            self.gain_bg,
            self.gain_text,
            self.menu_bg,
            self.menu_text,
            self.title_text,
        ):
            self.canvas.itemconfigure(item, state="hidden")


class VirtualizedSoundGrid(ctk.CTkFrame):
    """60 FPS virtualized tk.Canvas + CTkScrollbar sound grid rendering only visible rows (+1 buffer)."""

    CARD_MIN_W = 175
    CARD_H = 96
    GAP_X = 10
    GAP_Y = 10
    PAD_X = 8
    PAD_Y = 8

    def __init__(
        self,
        parent: ctk.CTk,
        on_play: Callable[[str], None],
        on_menu: Callable[[str], None],
    ) -> None:
        super().__init__(parent, fg_color=BG_ROOT, corner_radius=0)
        self._on_play = on_play
        self._on_menu = on_menu

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._canvas = tk.Canvas(
            self,
            bg=BG_ROOT,
            highlightthickness=0,
            bd=0,
            yscrollincrement=48,
        )
        self._canvas.grid(row=0, column=0, sticky="nsew")

        self._scrollbar = ctk.CTkScrollbar(
            self,
            orientation="vertical",
            command=self._on_scrollbar,
            fg_color=BG_ROOT,
            button_color=BG_CARD,
            button_hover_color=BG_CARD_HOVER,
        )
        self._scrollbar.grid(row=0, column=1, sticky="ns", padx=(4, 0))
        self._canvas.configure(yscrollcommand=self._on_canvas_yscroll)

        self._title_font = tkfont.Font(family="Segoe UI", size=10, weight="bold")
        self._badge_font = tkfont.Font(family="Segoe UI", size=8, weight="bold")
        self._menu_font = tkfont.Font(family="Segoe UI", size=12, weight="bold")
        self._empty_font = tkfont.Font(family="Segoe UI", size=11)

        self._empty_text_id = self._canvas.create_text(
            200, 80,
            text="Select a folder containing .wav, .mp3, .ogg, or .flac clips to begin.",
            font=self._empty_font,
            fill=TEXT_MUTED,
            anchor="center",
            state="normal",
        )

        # Data & virtualization state
        self._items: list[tuple[str, str, float]] = []  # (filename, hotkey, gain)
        self._filename_to_idx: dict[str, int] = {}
        self._empty_message: str = "Select a folder containing .wav, .mp3, .ogg, or .flac clips to begin."

        self._active_slots: dict[int, _CanvasTileSlot] = {}
        self._free_slots: list[_CanvasTileSlot] = []
        self._dirty_indices: set[int] = set()
        self._layout_dirty: bool = True

        self._cols: int = 4
        self._card_w: float = 180.0
        self._total_height: int = 1
        self._canvas_w: int = 800
        self._canvas_h: int = 500

        self._hovered_idx: Optional[int] = None
        self._hovered_menu: bool = False
        self._flashing: dict[str, str] = {}
        self._text_cache: dict[tuple[str, int], str] = {}
        self._resize_after_id: Optional[str] = None

        # Bind canvas interactions once (O(1) hit-testing)
        self._canvas.bind("<Configure>", self._on_canvas_configure)
        self._canvas.bind("<Motion>", self._on_mouse_move)
        self._canvas.bind("<Leave>", self._on_mouse_leave)
        self._canvas.bind("<Button-1>", self._on_left_click)
        self._canvas.bind("<Button-3>", self._on_right_click)
        self._canvas.bind("<MouseWheel>", self.handle_mousewheel)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def set_items(
        self,
        items: list[tuple[str, str, float]],
        empty_message: str,
        reset_scroll: bool = True,
    ) -> None:
        self._items = list(items)
        self._filename_to_idx = {fname: i for i, (fname, _hk, _g) in enumerate(self._items)}
        self._empty_message = empty_message
        self._hovered_idx = None
        self._hovered_menu = False
        self._canvas.configure(cursor="")

        # Recycle all active slots cleanly
        for slot in self._active_slots.values():
            slot.hide()
            self._free_slots.append(slot)
        self._active_slots.clear()
        self._dirty_indices.clear()
        self._layout_dirty = True

        self._recompute_scrollregion()
        if reset_scroll:
            self._canvas.yview_moveto(0.0)
        self._render_visible()

    def update_clip(self, filename: str, hotkey: str, gain: float) -> None:
        idx = self._filename_to_idx.get(filename)
        if idx is None:
            return
        self._items[idx] = (filename, hotkey, gain)
        if idx in self._active_slots:
            self._render_slot(idx, self._active_slots[idx])

    def flash_clip(self, filename: str) -> None:
        prev_after = self._flashing.pop(filename, None)
        if prev_after is not None:
            try:
                self.after_cancel(prev_after)
            except Exception:
                pass
        self._flashing[filename] = self.after(160, lambda f=filename: self._end_flash(f))
        idx = self._filename_to_idx.get(filename)
        if idx is not None and idx in self._active_slots:
            self._render_slot(idx, self._active_slots[idx])

    def _end_flash(self, filename: str) -> None:
        self._flashing.pop(filename, None)
        idx = self._filename_to_idx.get(filename)
        if idx is not None and idx in self._active_slots:
            self._render_slot(idx, self._active_slots[idx])

    def handle_mousewheel(self, event: tk.Event) -> Optional[str]:
        if not self._items:
            return None
        top = self.winfo_toplevel()
        grab = top.grab_current()
        if grab is not None and grab is not top:
            return None
        if self._total_height <= max(1, self._canvas.winfo_height()):
            return None

        step = int(-1 * (event.delta / 120))
        if step == 0 and event.delta != 0:
            step = -1 if event.delta > 0 else 1
        if step != 0:
            self._canvas.yview_scroll(step, "units")
            self._render_visible()
        return "break"

    # ------------------------------------------------------------------
    # Scroll & Layout
    # ------------------------------------------------------------------
    def _on_scrollbar(self, *args) -> None:
        self._canvas.yview(*args)
        self._render_visible()

    def _on_canvas_yscroll(self, first: str, last: str) -> None:
        self._scrollbar.set(first, last)
        self._render_visible()

    def _on_canvas_configure(self, event: tk.Event) -> None:
        new_w = max(200, int(event.width))
        new_h = max(100, int(event.height))
        width_changed = new_w != self._canvas_w
        self._canvas_w = new_w
        self._canvas_h = new_h

        if width_changed:
            if self._resize_after_id is not None:
                self.after_cancel(self._resize_after_id)
            self._resize_after_id = self.after(30, self._apply_resize)
        else:
            self._render_visible()

    def _apply_resize(self) -> None:
        self._resize_after_id = None
        self._layout_dirty = True
        self._recompute_scrollregion()
        self._render_visible()

    def _recompute_scrollregion(self) -> None:
        w = max(200, self._canvas.winfo_width() if self._canvas.winfo_width() > 1 else self._canvas_w)
        h = max(100, self._canvas.winfo_height() if self._canvas.winfo_height() > 1 else self._canvas_h)
        self._canvas_w = w
        self._canvas_h = h

        usable_w = max(self.CARD_MIN_W, w - 2 * self.PAD_X)
        cols = max(2, min(7, (usable_w + self.GAP_X) // (self.CARD_MIN_W + self.GAP_X)))
        card_w = (usable_w - (cols - 1) * self.GAP_X) / cols

        if cols != self._cols or abs(card_w - self._card_w) > 0.5:
            self._cols = cols
            self._card_w = card_w
            self._text_cache.clear()
            self._layout_dirty = True

        n = len(self._items)
        if n == 0:
            self._total_height = h
            self._canvas.configure(scrollregion=(0, 0, w, h))
            return

        total_rows = (n + cols - 1) // cols
        self._total_height = (
            self.PAD_Y * 2
            + total_rows * self.CARD_H
            + max(0, total_rows - 1) * self.GAP_Y
        )
        self._canvas.configure(scrollregion=(0, 0, w, max(h, self._total_height)))

    def _tile_bounds(self, idx: int) -> tuple[float, float, float, float]:
        row, col = divmod(idx, self._cols)
        x0 = self.PAD_X + col * (self._card_w + self.GAP_X)
        y0 = self.PAD_Y + row * (self.CARD_H + self.GAP_Y)
        return x0, y0, x0 + self._card_w, y0 + self.CARD_H

    def _render_visible(self) -> None:
        n = len(self._items)
        if n == 0:
            for slot in self._active_slots.values():
                slot.hide()
                self._free_slots.append(slot)
            self._active_slots.clear()
            self._canvas.coords(self._empty_text_id, self._canvas_w / 2.0, min(140.0, self._canvas_h / 2.0))
            self._canvas.itemconfigure(
                self._empty_text_id,
                text=self._empty_message,
                width=max(240, self._canvas_w - 40),
                state="normal",
            )
            return

        self._canvas.itemconfigure(self._empty_text_id, state="hidden")

        row_stride = self.CARD_H + self.GAP_Y
        y_top = self._canvas.canvasy(0)
        y_bottom = y_top + max(1, self._canvas.winfo_height() if self._canvas.winfo_height() > 1 else self._canvas_h)

        total_rows = (n + self._cols - 1) // self._cols
        first_vis_row = int((y_top - self.PAD_Y) // row_stride)
        last_vis_row = int((y_bottom - self.PAD_Y) // row_stride)

        start_row = max(0, first_vis_row - 1)
        end_row = min(total_rows - 1, last_vis_row + 1)

        if end_row < start_row:
            needed_range = range(0, 0)
        else:
            start_idx = start_row * self._cols
            end_idx = min(n - 1, (end_row + 1) * self._cols - 1)
            needed_range = range(start_idx, end_idx + 1)

        needed_set = set(needed_range)

        # Return off-screen slots to the pool
        for idx in list(self._active_slots.keys()):
            if idx not in needed_set:
                slot = self._active_slots.pop(idx)
                slot.hide()
                self._free_slots.append(slot)

        # Populate newly visible or dirty slots
        for idx in needed_range:
            slot = self._active_slots.get(idx)
            if slot is None:
                slot = self._free_slots.pop() if self._free_slots else _CanvasTileSlot(
                    self._canvas,
                    self._title_font,
                    self._badge_font,
                    self._menu_font,
                )
                self._active_slots[idx] = slot
                self._render_slot(idx, slot)
            elif self._layout_dirty or idx in self._dirty_indices:
                self._render_slot(idx, slot)

        self._layout_dirty = False
        self._dirty_indices.clear()

    def _truncate_two_lines(self, stem: str, max_w: int) -> str:
        key = (stem, max_w)
        cached = self._text_cache.get(key)
        if cached is not None:
            return cached

        if self._title_font.measure(stem) <= max_w:
            self._text_cache[key] = stem
            return stem

        # Split into up to 2 lines with ellipsis if still overflowing
        words = stem.replace("_", " ").replace("-", " ").split()
        if len(words) > 1:
            line1 = ""
            split_i = 0
            for i, word in enumerate(words):
                cand = f"{line1} {word}".strip()
                if self._title_font.measure(cand) <= max_w or not line1:
                    line1 = cand
                    split_i = i + 1
                else:
                    break
            if self._title_font.measure(line1) > max_w:
                line1 = self._elide(line1, max_w)
            rem = " ".join(words[split_i:])
            if not rem:
                res = line1
            else:
                line2 = self._elide(rem, max_w)
                res = f"{line1}\n{line2}"
        else:
            # Single long token: split across 2 lines cleanly
            cut = len(stem)
            while cut > 1 and self._title_font.measure(stem[:cut]) > max_w:
                cut -= 1
            line1 = stem[:cut]
            line2 = self._elide(stem[cut:], max_w)
            res = f"{line1}\n{line2}" if line2 else line1

        self._text_cache[key] = res
        return res

    def _elide(self, text: str, max_w: int) -> str:
        if self._title_font.measure(text) <= max_w:
            return text
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self._title_font.measure(text[:mid] + "…") <= max_w:
                lo = mid
            else:
                hi = mid - 1
        return (text[:lo] + "…") if lo > 0 else "…"

    def _render_slot(self, idx: int, slot: _CanvasTileSlot) -> None:
        filename, hotkey, gain = self._items[idx]
        x0, y0, x1, y1 = self._tile_bounds(idx)
        c = self._canvas

        is_flashing = filename in self._flashing
        is_hovered = self._hovered_idx == idx

        if is_flashing:
            card_fill = "#17324D"
            card_border = ACCENT_BLUE
            border_w = 2
        elif is_hovered and not self._hovered_menu:
            card_fill = BG_CARD_HOVER
            card_border = "#3A4254"
            border_w = 1
        else:
            card_fill = BG_CARD
            card_border = BORDER_SUBTLE
            border_w = 1

        c.coords(slot.card_bg, *_rounded_rect_points(x0, y0, x1, y1, 11))
        c.itemconfigure(slot.card_bg, fill=card_fill, outline=card_border, width=border_w, state="normal")

        # Top-right menu button (⋮)
        mx0, my0, mx1, my1 = x1 - 30, y0 + 6, x1 - 6, y0 + 28
        menu_fill = "#333B4D" if (is_hovered and self._hovered_menu) else card_fill
        c.coords(slot.menu_bg, *_rounded_rect_points(mx0, my0, mx1, my1, 6))
        c.itemconfigure(slot.menu_bg, fill=menu_fill, state="normal")
        c.coords(slot.menu_text, (mx0 + mx1) / 2.0, (my0 + my1) / 2.0 - 1)
        c.itemconfigure(slot.menu_text, fill=TEXT_PRIMARY if (is_hovered and self._hovered_menu) else TEXT_MUTED, state="normal")

        # Top-left badges (hotkey + optional gain)
        bx = x0 + 9
        by0, by1 = y0 + 7, y0 + 25
        max_badge_right = mx0 - 6

        if hotkey:
            hk_label = format_hotkey_display(hotkey)
            tw = self._badge_font.measure(hk_label)
            bw = min(tw + 12, max(24, int(max_badge_right - bx)))
            if bw >= 24:
                c.coords(slot.hotkey_bg, *_rounded_rect_points(bx, by0, bx + bw, by1, 5))
                c.itemconfigure(slot.hotkey_bg, state="normal")
                c.coords(slot.hotkey_text, bx + 6, (by0 + by1) / 2.0)
                c.itemconfigure(slot.hotkey_text, text=hk_label, state="normal")
                bx += bw + 4
            else:
                c.itemconfigure(slot.hotkey_bg, state="hidden")
                c.itemconfigure(slot.hotkey_text, state="hidden")
        else:
            c.itemconfigure(slot.hotkey_bg, state="hidden")
            c.itemconfigure(slot.hotkey_text, state="hidden")

        pct = int(round(gain * 100))
        if pct != 100 and (max_badge_right - bx) >= 34:
            g_label = f"{pct}%"
            gw = self._badge_font.measure(g_label) + 10
            c.coords(slot.gain_bg, *_rounded_rect_points(bx, by0, bx + gw, by1, 5))
            c.itemconfigure(slot.gain_bg, state="normal")
            c.coords(slot.gain_text, bx + 5, (by0 + by1) / 2.0)
            c.itemconfigure(slot.gain_text, text=g_label, state="normal")
        else:
            c.itemconfigure(slot.gain_bg, state="hidden")
            c.itemconfigure(slot.gain_text, state="hidden")

        # Centered clip stem title
        max_title_w = max(40, int((x1 - x0) - 20))
        title_str = self._truncate_two_lines(Path(filename).stem, max_title_w)
        c.coords(slot.title_text, (x0 + x1) / 2.0, y0 + 60)
        c.itemconfigure(slot.title_text, text=title_str, state="normal")

    # ------------------------------------------------------------------
    # O(1) Coordinate Hit-Testing
    # ------------------------------------------------------------------
    def _hit_test(self, event_x: int, event_y: int) -> tuple[Optional[int], bool]:
        if not self._items:
            return None, False

        cx = self._canvas.canvasx(event_x)
        cy = self._canvas.canvasy(event_y)

        if cx < self.PAD_X or cy < self.PAD_Y:
            return None, False

        col_stride = self._card_w + self.GAP_X
        row_stride = self.CARD_H + self.GAP_Y

        col = int((cx - self.PAD_X) // col_stride)
        row = int((cy - self.PAD_Y) // row_stride)
        if col < 0 or col >= self._cols or row < 0:
            return None, False

        idx = row * self._cols + col
        if idx >= len(self._items):
            return None, False

        x0, y0, x1, y1 = self._tile_bounds(idx)
        if not (x0 <= cx <= x1 and y0 <= cy <= y1):
            return None, False

        in_menu = (x1 - 32 <= cx <= x1 - 4) and (y0 + 4 <= cy <= y0 + 30)
        return idx, in_menu

    def _on_mouse_move(self, event: tk.Event) -> None:
        idx, in_menu = self._hit_test(event.x, event.y)
        if idx == self._hovered_idx and in_menu == self._hovered_menu:
            return

        prev_idx = self._hovered_idx
        self._hovered_idx = idx
        self._hovered_menu = in_menu
        self._canvas.configure(cursor="hand2" if idx is not None else "")

        if prev_idx is not None and prev_idx in self._active_slots:
            self._render_slot(prev_idx, self._active_slots[prev_idx])
        if idx is not None and idx in self._active_slots:
            self._render_slot(idx, self._active_slots[idx])

    def _on_mouse_leave(self, _event: tk.Event) -> None:
        if self._hovered_idx is None:
            return
        prev_idx = self._hovered_idx
        self._hovered_idx = None
        self._hovered_menu = False
        self._canvas.configure(cursor="")
        if prev_idx in self._active_slots:
            self._render_slot(prev_idx, self._active_slots[prev_idx])

    def _on_left_click(self, event: tk.Event) -> None:
        idx, in_menu = self._hit_test(event.x, event.y)
        if idx is None:
            return
        filename = self._items[idx][0]
        if in_menu:
            self._on_menu(filename)
        else:
            self._on_play(filename)

    def _on_right_click(self, event: tk.Event) -> None:
        idx, _ = self._hit_test(event.x, event.y)
        if idx is None:
            return
        filename = self._items[idx][0]
        self._on_menu(filename)


class SoundboardApp(ctk.CTk):
    """Main Soundboard window coordinating AudioEngine, ConfigManager, HotkeyManager, and Tray."""

    def __init__(
        self,
        config: ConfigManager,
        engine: AudioEngine,
        hotkeys: HotkeyManager,
    ) -> None:
        super().__init__()
        self._config = config
        self._engine = engine
        self._hotkeys = hotkeys

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.title("Soundboard")
        self.geometry("1040x700")
        self.minsize(780, 520)
        self.configure(fg_color=BG_ROOT)

        self._devices: list[AudioDeviceInfo] = []
        self._label_to_device: dict[str, AudioDeviceInfo] = {}
        self._ordered_filenames: list[str] = []

        self._tray_icon: Optional[pystray.Icon] = None
        self._quitting = False

        self._quick_popup = QuickSoundPopup(
            parent=self,
            on_play=self.play_clip,
            on_stop_all=self._trigger_stop_all,
            register_click_callback=self._hotkeys.set_global_click_callback,
        )

        self._build_ui()
        self._bind_shortcuts()
        self._init_tray()

        self.protocol("WM_DELETE_WINDOW", self._minimize_to_tray)

        # Initialize audio devices, volumes, hotkeys, and sound folder
        self._refresh_audio_devices()
        self._sync_hotkey_bindings()
        saved_folder = self._config.get_sound_folder()
        if saved_folder:
            self._load_folder(Path(saved_folder))

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # Top Control Bar
        top_bar = ctk.CTkFrame(self, fg_color=BG_SURFACE, corner_radius=0, border_width=0)
        top_bar.grid(row=0, column=0, sticky="ew")
        top_bar.grid_columnconfigure(0, weight=1)

        # Row 1: Folder, Search, Stop All
        row1 = ctk.CTkFrame(top_bar, fg_color="transparent")
        row1.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 8))
        row1.grid_columnconfigure(2, weight=1)

        ctk.CTkButton(
            row1,
            text="Select Sound Folder",
            width=155,
            height=34,
            fg_color=ACCENT_BLUE_DARK,
            hover_color=ACCENT_BLUE,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._choose_folder,
        ).grid(row=0, column=0, padx=(0, 8))

        ctk.CTkButton(
            row1,
            text="Refresh",
            width=82,
            height=34,
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            command=self._refresh_all,
        ).grid(row=0, column=1, padx=(0, 12))

        self._folder_label = ctk.CTkLabel(
            row1,
            text="No folder selected",
            font=ctk.CTkFont(size=12),
            text_color=TEXT_MUTED,
            anchor="w",
        )
        self._folder_label.grid(row=0, column=2, sticky="ew", padx=(0, 12))

        # Search input
        search_frame = ctk.CTkFrame(row1, fg_color="transparent")
        search_frame.grid(row=0, column=3, padx=(0, 14))

        self._search_var = tk.StringVar()
        self._search_var.trace_add("write", lambda *_: self._apply_filter_and_layout())
        self._search_entry = ctk.CTkEntry(
            search_frame,
            textvariable=self._search_var,
            placeholder_text="Search sounds... (Ctrl+F)",
            width=220,
            height=34,
            fg_color=BG_ROOT,
            border_color=BORDER_SUBTLE,
        )
        self._search_entry.pack(side="left")

        # Prominent Red STOP ALL + Hotkey bind button
        stop_frame = ctk.CTkFrame(row1, fg_color="transparent")
        stop_frame.grid(row=0, column=4, sticky="e")

        self._stop_all_btn = ctk.CTkButton(
            stop_frame,
            text="STOP ALL",
            width=145,
            height=36,
            fg_color=DANGER_RED,
            hover_color=DANGER_RED_HOVER,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._trigger_stop_all,
        )
        self._stop_all_btn.pack(side="left", padx=(0, 4))
        self._stop_all_btn.bind("<Button-3>", lambda _e: self._bind_stop_all_hotkey())

        self._stop_hotkey_btn = ctk.CTkButton(
            stop_frame,
            text="Bind",
            width=52,
            height=36,
            fg_color=BG_CARD,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            font=ctk.CTkFont(size=11),
            command=self._bind_stop_all_hotkey,
        )
        self._stop_hotkey_btn.pack(side="left")

        # Row 2: Output 1 & Output 2 Device + Volume Sliders
        row2 = ctk.CTkFrame(top_bar, fg_color="transparent")
        row2.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 8))
        row2.grid_columnconfigure(0, weight=1)
        row2.grid_columnconfigure(1, weight=1)

        self._out1_controls = self._build_output_panel(row2, col=0, output_num=1, title="Output 1 (Monitor / Headphones)")
        self._out2_controls = self._build_output_panel(row2, col=1, output_num=2, title="Output 2 (VoiceMeeter / Cable)")

        # Row 3: Quick Popup overlay hotkey strip
        popup_bar = ctk.CTkFrame(
            top_bar,
            fg_color=BG_CARD,
            corner_radius=8,
            border_width=1,
            border_color=BORDER_SUBTLE,
            height=40,
        )
        popup_bar.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 10))
        popup_bar.grid_propagate(False)

        ctk.CTkLabel(
            popup_bar,
            text="Quick Popup",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(side="left", padx=(12, 8))

        self._popup_hk_badge = ctk.CTkLabel(
            popup_bar,
            text="Not bound",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=TEXT_MUTED,
            fg_color=BG_SURFACE,
            corner_radius=6,
            padx=8,
            pady=2,
        )
        self._popup_hk_badge.pack(side="left", padx=(0, 10))

        ctk.CTkLabel(
            popup_bar,
            text="Mouse 4/5 or any key — pops up near cursor without stealing game keyboard focus (click search to type)",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_MUTED,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            popup_bar,
            text="Preview",
            width=72,
            height=26,
            fg_color=BG_SURFACE,
            hover_color=BG_CARD_HOVER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            font=ctk.CTkFont(size=11),
            command=self._toggle_quick_popup,
        ).pack(side="right", padx=(4, 10), pady=6)

        ctk.CTkButton(
            popup_bar,
            text="Bind Hotkey",
            width=86,
            height=26,
            fg_color=ACCENT_BLUE_DARK,
            hover_color=ACCENT_BLUE,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._bind_quick_popup_hotkey,
        ).pack(side="right", padx=(4, 4), pady=6)

        # Subtle divider
        ctk.CTkFrame(top_bar, fg_color=BORDER_SUBTLE, height=1).grid(row=3, column=0, sticky="ew")

        # Virtualized Sound Grid
        self._grid = VirtualizedSoundGrid(
            self,
            on_play=self.play_clip,
            on_menu=self._open_clip_options,
        )
        self._grid.grid(row=1, column=0, sticky="nsew", padx=8, pady=8)

        # Bottom Status Bar
        status_bar = ctk.CTkFrame(self, fg_color=BG_SURFACE, height=28, corner_radius=0)
        status_bar.grid(row=2, column=0, sticky="ew")
        status_bar.grid_propagate(False)

        self._status_label = ctk.CTkLabel(
            status_bar,
            text="Ready",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_MUTED,
            anchor="w",
        )
        self._status_label.pack(side="left", padx=14, fill="x", expand=True)

        self._clip_count_label = ctk.CTkLabel(
            status_bar,
            text="0 clips",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_MUTED,
        )
        self._clip_count_label.pack(side="right", padx=14)

        self._update_stop_all_label()

    def _build_output_panel(
        self,
        parent: ctk.CTkFrame,
        col: int,
        output_num: int,
        title: str,
    ) -> dict:
        card = ctk.CTkFrame(parent, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER_SUBTLE)
        card.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 6, 6 if col == 0 else 0))
        card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            card,
            text=title,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=12, pady=(8, 4))

        dropdown = ctk.CTkOptionMenu(
            card,
            values=[NONE_DEVICE_LABEL],
            height=30,
            fg_color=BG_SURFACE,
            button_color="#2A3140",
            button_hover_color="#353E52",
            dropdown_fg_color=BG_SURFACE,
            command=lambda label, n=output_num: self._on_device_selected(n, label),
        )
        dropdown.grid(row=1, column=0, columnspan=3, sticky="ew", padx=12, pady=(0, 8))

        vol_initial = self._config.get_output_volume(output_num)
        self._engine.set_volume(output_num, vol_initial)

        ctk.CTkLabel(
            card,
            text="Vol",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_MUTED,
        ).grid(row=2, column=0, sticky="w", padx=(12, 6), pady=(0, 10))

        slider = ctk.CTkSlider(
            card,
            from_=0.0,
            to=1.5,
            number_of_steps=150,
            button_color=ACCENT_BLUE if output_num == 1 else ACCENT_PURPLE,
            progress_color=ACCENT_BLUE_DARK if output_num == 1 else "#4F46E5",
            command=lambda val, n=output_num: self._on_volume_slide(n, val),
        )
        slider.set(vol_initial)
        slider.grid(row=2, column=1, sticky="ew", pady=(0, 10))
        slider.bind("<ButtonRelease-1>", lambda _e, n=output_num, s=slider: self._on_volume_commit(n, s.get()))

        pct_label = ctk.CTkLabel(
            card,
            text=f"{int(round(vol_initial * 100))}%",
            width=44,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=ACCENT_BLUE if output_num == 1 else ACCENT_PURPLE,
            anchor="e",
        )
        pct_label.grid(row=2, column=2, sticky="e", padx=(6, 12), pady=(0, 10))

        return {"dropdown": dropdown, "slider": slider, "pct_label": pct_label}

    def _bind_shortcuts(self) -> None:
        self.bind("<Control-f>", self._focus_search)
        self.bind("<Control-F>", self._focus_search)
        self.bind("<MouseWheel>", self._grid.handle_mousewheel)
        self._search_entry.bind("<Escape>", lambda _e: self._clear_search())

    def _focus_search(self, _event=None) -> str:
        self._search_entry.focus_set()
        self._search_entry.select_range(0, "end")
        return "break"

    def _clear_search(self) -> None:
        self._search_var.set("")
        self.focus_set()

    # ------------------------------------------------------------------
    # Audio Devices & Volumes
    # ------------------------------------------------------------------
    def _refresh_audio_devices(self) -> None:
        self._devices = AudioEngine.list_output_devices()
        self._label_to_device = {d.label: d for d in self._devices}
        labels = [NONE_DEVICE_LABEL] + [d.label for d in self._devices]

        warnings: list[str] = []
        for out_num in (1, 2):
            ctrl = self._out1_controls if out_num == 1 else self._out2_controls
            ctrl["dropdown"].configure(values=labels)

            saved_spec = self._config.get_output_device(out_num)
            matched = AudioEngine.match_device(saved_spec, self._devices)

            if matched is not None:
                ctrl["dropdown"].set(matched.label)
                ok, err = self._engine.open_output(out_num, matched)
                if not ok:
                    warnings.append(f"Output {out_num} error: {err}")
            elif saved_spec.get("name"):
                # Keep saved device in config.json! Show disconnected indicator safely.
                ctrl["dropdown"].set(NONE_DEVICE_LABEL)
                self._engine.open_output(out_num, None)
                warnings.append(f"Output {out_num} missing: {saved_spec['name']}")
            else:
                ctrl["dropdown"].set(NONE_DEVICE_LABEL)
                self._engine.open_output(out_num, None)

        if warnings:
            self._set_status(" | ".join(warnings), color=WARN_AMBER)

    def _on_device_selected(self, output_num: int, label: str) -> None:
        if label == NONE_DEVICE_LABEL:
            self._engine.open_output(output_num, None)
            self._config.set_output_device(output_num, "", "")
            self._set_status(f"Output {output_num} disabled")
            return

        dev = self._label_to_device.get(label)
        if dev is None:
            return

        ok, err = self._engine.open_output(output_num, dev)
        if ok:
            self._config.set_output_device(output_num, dev.name, dev.hostapi)
            self._set_status(f"Output {output_num} -> {dev.label}", color=SUCCESS_GREEN)
        else:
            ctrl = self._out1_controls if output_num == 1 else self._out2_controls
            ctrl["dropdown"].set(NONE_DEVICE_LABEL)
            self._set_status(f"Failed to open Output {output_num}: {err}", color=WARN_AMBER)

    def _on_volume_slide(self, output_num: int, value: float) -> None:
        self._engine.set_volume(output_num, value)
        ctrl = self._out1_controls if output_num == 1 else self._out2_controls
        ctrl["pct_label"].configure(text=f"{int(round(value * 100))}%")

    def _on_volume_commit(self, output_num: int, value: float) -> None:
        self._engine.set_volume(output_num, value)
        self._config.set_output_volume(output_num, value, persist=True)

    # ------------------------------------------------------------------
    # Sound Folder & Grid
    # ------------------------------------------------------------------
    def _choose_folder(self) -> None:
        initial = self._config.get_sound_folder() or str(Path.home())
        chosen = filedialog.askdirectory(initialdir=initial, title="Select Sound Clips Folder")
        if not chosen:
            return
        self._config.set_sound_folder(chosen)
        self._load_folder(Path(chosen))

    def _refresh_all(self) -> None:
        self._refresh_audio_devices()
        folder = self._config.get_sound_folder()
        if folder:
            self._engine.invalidate_cache()
            self._load_folder(Path(folder))
        else:
            self._set_status("Refreshed audio devices")

    def _load_folder(self, folder: Path) -> None:
        if not folder.is_dir():
            self._folder_label.configure(text=f"Missing folder: {folder}", text_color=WARN_AMBER)
            self._rebuild_tiles([])
            self._set_status("Configured sound folder does not exist", color=WARN_AMBER)
            return

        self._folder_label.configure(text=str(folder), text_color=TEXT_MUTED)
        self._set_status("Scanning and preloading clips to 48kHz stereo...")

        def _on_preload_done(loaded_files: list[str]) -> None:
            self.after(0, lambda: self._set_status(f"Cached {len(loaded_files)} clips at 48kHz stereo", color=SUCCESS_GREEN))

        filenames = self._engine.scan_and_preload_folder(folder, on_done=_on_preload_done)
        self._rebuild_tiles(filenames)

    def _rebuild_tiles(self, filenames: list[str]) -> None:
        self._ordered_filenames = list(filenames)
        self._apply_filter_and_layout(reset_scroll=True)

    def _apply_filter_and_layout(self, reset_scroll: bool = False) -> None:
        query = self._search_var.get().strip().lower()

        visible = [
            fname for fname in self._ordered_filenames
            if not query or query in fname.lower()
        ]

        items: list[tuple[str, str, float]] = []
        for fname in visible:
            settings = self._config.get_clip_settings(fname)
            items.append((fname, settings["hotkey"], settings["volume"]))

        if not self._ordered_filenames:
            empty_msg = "No audio files found. Select a folder with .wav, .mp3, .ogg, or .flac clips."
        else:
            empty_msg = f"No clips match '{self._search_var.get().strip()}'"

        self._grid.set_items(items, empty_message=empty_msg, reset_scroll=reset_scroll)
        self._clip_count_label.configure(text=f"{len(visible)} / {len(self._ordered_filenames)} clips")

    # ------------------------------------------------------------------
    # Playback & Stop All
    # ------------------------------------------------------------------
    def play_clip(self, filename: str) -> None:
        """Play clip overlapping with current voices and trigger UI flash feedback."""
        settings = self._config.get_clip_settings(filename)
        played = self._engine.play(filename, clip_gain=settings["volume"])
        if played:
            self._grid.flash_clip(filename)
        else:
            if self._engine.get_active_device(1) is None and self._engine.get_active_device(2) is None:
                self._set_status("Select Output 1 or Output 2 to hear playback", color=WARN_AMBER)

    def _trigger_stop_all(self) -> None:
        self._engine.stop_all()
        self._set_status("Stopped all active sounds")

    def on_hotkey_play_clip(self, filename: str) -> None:
        """Called from HotkeyDispatcher background thread."""
        settings = self._config.get_clip_settings(filename)
        played = self._engine.play(filename, clip_gain=settings["volume"])
        if played:
            self.after(0, lambda f=filename: self._flash_tile_safe(f))

    def on_hotkey_stop_all(self) -> None:
        """Called from HotkeyDispatcher background thread."""
        self._engine.stop_all()
        self.after(0, lambda: self._set_status("Kill switch triggered (STOP ALL)"))

    def on_hotkey_quick_popup(self) -> None:
        """Called from HotkeyDispatcher background thread."""
        self.after(0, self._toggle_quick_popup)

    def _toggle_quick_popup(self) -> None:
        if self._quitting:
            return
        items: list[tuple[str, str]] = []
        for fname in self._ordered_filenames:
            settings = self._config.get_clip_settings(fname)
            items.append((fname, settings["hotkey"]))
        popup_hk = self._config.get_quick_popup_hotkey()
        self._quick_popup.toggle(items=items, hotkey=popup_hk)

    def _flash_tile_safe(self, filename: str) -> None:
        self._grid.flash_clip(filename)

    # ------------------------------------------------------------------
    # Hotkey & Clip Options Modals
    # ------------------------------------------------------------------
    def _sync_hotkey_bindings(self) -> None:
        clip_hotkeys = self._config.get_all_clip_hotkeys()
        stop_hk = self._config.get_stop_all_hotkey()
        popup_hk = self._config.get_quick_popup_hotkey()
        self._hotkeys.update_bindings(clip_hotkeys, stop_hk, popup_hk)
        self._update_stop_all_label()
        self._update_quick_popup_label()

    def _update_stop_all_label(self) -> None:
        hk = self._config.get_stop_all_hotkey()
        if hk:
            disp = format_hotkey_display(hk)
            self._stop_all_btn.configure(text=f"STOP ALL [{disp}]")
        else:
            self._stop_all_btn.configure(text="STOP ALL")

    def _update_quick_popup_label(self) -> None:
        hk = self._config.get_quick_popup_hotkey()
        if hk:
            self._popup_hk_badge.configure(
                text=format_hotkey_display(hk),
                text_color=ACCENT_BLUE,
                fg_color="#1B3652",
            )
        else:
            self._popup_hk_badge.configure(
                text="Not bound",
                text_color=TEXT_MUTED,
                fg_color=BG_SURFACE,
            )

    def _format_owner_label(self, owner: str) -> str:
        if owner == "STOP_ALL":
            return "STOP ALL"
        if owner == "QUICK_POPUP":
            return "Quick Popup"
        return owner

    def _bind_stop_all_hotkey(self) -> None:
        current = self._config.get_stop_all_hotkey()

        def _conflict(combo: str) -> Optional[str]:
            owner = self._config.find_hotkey_owner(combo)
            if owner in (None, "STOP_ALL"):
                return None
            return self._format_owner_label(owner)

        def _on_done(result: Optional[str]) -> None:
            if result is None:
                return
            if result:
                prev_owner = self._config.find_hotkey_owner(result)
                if prev_owner == "QUICK_POPUP":
                    self._config.set_quick_popup_hotkey("")
                elif prev_owner and prev_owner != "STOP_ALL":
                    self._config.set_clip_hotkey(prev_owner, "")
                    self._refresh_tile_badges(prev_owner)
            self._config.set_stop_all_hotkey(result)
            self._sync_hotkey_bindings()
            self._set_status(
                f"Stop All hotkey set to {format_hotkey_display(result)}" if result else "Stop All hotkey cleared"
            )

        HotkeyCaptureModal(
            self,
            title_label="STOP ALL (Kill Switch)",
            current_hotkey=current,
            hotkey_manager=self._hotkeys,
            conflict_checker=_conflict,
            on_result=_on_done,
        )

    def _bind_quick_popup_hotkey(self) -> None:
        current = self._config.get_quick_popup_hotkey()

        def _conflict(combo: str) -> Optional[str]:
            owner = self._config.find_hotkey_owner(combo)
            if owner in (None, "QUICK_POPUP"):
                return None
            return self._format_owner_label(owner)

        def _on_done(result: Optional[str]) -> None:
            if result is None:
                return
            if result:
                prev_owner = self._config.find_hotkey_owner(result)
                if prev_owner == "STOP_ALL":
                    self._config.set_stop_all_hotkey("")
                elif prev_owner and prev_owner != "QUICK_POPUP":
                    self._config.set_clip_hotkey(prev_owner, "")
                    self._refresh_tile_badges(prev_owner)
            self._config.set_quick_popup_hotkey(result)
            self._sync_hotkey_bindings()
            self._set_status(
                f"Quick Popup hotkey set to {format_hotkey_display(result)}"
                if result
                else "Quick Popup hotkey cleared"
            )

        HotkeyCaptureModal(
            self,
            title_label="Quick Popup Overlay",
            current_hotkey=current,
            hotkey_manager=self._hotkeys,
            conflict_checker=_conflict,
            on_result=_on_done,
        )

    def _open_clip_options(self, filename: str) -> None:
        settings = self._config.get_clip_settings(filename)

        def _bind() -> None:
            self._bind_clip_hotkey(filename)

        def _clear() -> None:
            self._config.set_clip_hotkey(filename, "")
            self._refresh_tile_badges(filename)
            self._sync_hotkey_bindings()

        def _gain_change(val: float, persist: bool) -> None:
            self._config.set_clip_volume(filename, val, persist=persist)
            self._refresh_tile_badges(filename)

        ClipOptionsDialog(
            self,
            filename=filename,
            current_hotkey=settings["hotkey"],
            current_gain=settings["volume"],
            on_bind_hotkey=_bind,
            on_clear_hotkey=_clear,
            on_gain_change=_gain_change,
            on_stop_clip=lambda: self._engine.stop_sound(filename),
        )

    def _bind_clip_hotkey(self, filename: str) -> None:
        current = self._config.get_clip_settings(filename)["hotkey"]

        def _conflict(combo: str) -> Optional[str]:
            owner = self._config.find_hotkey_owner(combo)
            if owner is None or owner == filename:
                return None
            return self._format_owner_label(owner)

        def _on_done(result: Optional[str]) -> None:
            if result is None:
                return
            if result:
                prev_owner = self._config.find_hotkey_owner(result)
                if prev_owner == "STOP_ALL":
                    self._config.set_stop_all_hotkey("")
                elif prev_owner == "QUICK_POPUP":
                    self._config.set_quick_popup_hotkey("")
                elif prev_owner and prev_owner != filename:
                    self._config.set_clip_hotkey(prev_owner, "")
                    self._refresh_tile_badges(prev_owner)
            self._config.set_clip_hotkey(filename, result)
            self._refresh_tile_badges(filename)
            self._sync_hotkey_bindings()

        HotkeyCaptureModal(
            self,
            title_label=Path(filename).stem,
            current_hotkey=current,
            hotkey_manager=self._hotkeys,
            conflict_checker=_conflict,
            on_result=_on_done,
        )

    def _refresh_tile_badges(self, filename: str) -> None:
        settings = self._config.get_clip_settings(filename)
        self._grid.update_clip(filename, settings["hotkey"], settings["volume"])

    def _set_status(self, message: str, color: str = TEXT_MUTED) -> None:
        self._status_label.configure(text=message, text_color=color)

    # ------------------------------------------------------------------
    # System Tray Integration
    # ------------------------------------------------------------------
    def _init_tray(self) -> None:
        menu = pystray.Menu(
            pystray.MenuItem("Show", self._tray_show, default=True),
            pystray.MenuItem("Quick Popup", lambda _icon, _item: self.after(0, self._toggle_quick_popup)),
            pystray.MenuItem("Stop All Sounds", lambda _icon, _item: self._engine.stop_all()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", self._tray_quit),
        )
        self._tray_icon = pystray.Icon(
            "Soundboard",
            create_tray_icon_image(),
            "Soundboard (Active)",
            menu,
        )
        threading.Thread(target=self._tray_icon.run, name="SystemTray", daemon=True).start()

    def _minimize_to_tray(self) -> None:
        if self._quitting:
            return
        self.withdraw()

    def _tray_show(self, _icon=None, _item=None) -> None:
        self.after(0, self._restore_window)

    def _restore_window(self) -> None:
        self.deiconify()
        self.lift()
        self.focus_force()

    def _tray_quit(self, _icon=None, _item=None) -> None:
        self.after(0, self.quit_app)

    def quit_app(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        try:
            self._config.save()
        except Exception:
            logger.exception("Error saving config on exit")

        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()
            except Exception:
                pass

        self._quick_popup.destroy()
        self._hotkeys.stop()
        self._engine.shutdown()
        self.destroy()
