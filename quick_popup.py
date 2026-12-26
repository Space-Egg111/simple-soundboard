"""Frameless always-on-top Quick Sound Popup overlay that keeps game keyboard focus intact."""

from __future__ import annotations

import logging
from pathlib import Path
import time
import tkinter as tk
import tkinter.font as tkfont
from typing import Callable, Optional

import customtkinter as ctk

from hotkey_manager import format_hotkey_display
from window_focus import (
    force_foreground,
    get_cursor_pos,
    get_foreground_hwnd,
    get_monitor_work_area_at,
    get_window_rect,
    get_window_root_hwnd,
    is_window_valid,
    release_cursor_clip,
    set_window_noactivate,
    show_window_topmost_noactivate,
)

logger = logging.getLogger(__name__)

# Matches main Soundboard dark-studio palette
BG_OVERLAY = "#13161E"
BG_HEADER = "#181C26"
BG_TILE = "#1F2430"
BG_TILE_HOVER = "#2A3242"
BG_TILE_ACTIVE = "#17324D"
BORDER_OUTER = "#38BDF8"
BORDER_TILE = "#2B3242"
BORDER_TILE_HOVER = "#475569"
TEXT_PRIMARY = "#F1F5F9"
TEXT_MUTED = "#94A3B8"
ACCENT_BLUE = "#38BDF8"
ACCENT_BLUE_BG = "#1B3652"
DANGER_RED = "#DC2626"
DANGER_RED_HOVER = "#B91C1C"


def _rounded_rect_points(x0: float, y0: float, x1: float, y1: float, r: float) -> list[float]:
    r = max(1.0, min(r, (x1 - x0) / 2.0, (y1 - y0) / 2.0))
    return [
        x0 + r, y0, x0 + r, y0,
        x1 - r, y0, x1 - r, y0,
        x1, y0, x1, y0 + r, x1, y0 + r,
        x1, y1 - r, x1, y1 - r,
        x1, y1, x1 - r, y1, x1 - r, y1,
        x0 + r, y1, x0 + r, y1,
        x0, y1, x0, y1 - r, x0, y1 - r,
        x0, y0 + r, x0, y0 + r,
        x0, y0,
    ]


class QuickSoundPopup:
    """Fast, frameless floating sound picker that never steals OS focus unless Search is clicked."""

    CARD_W = 148
    CARD_H = 66
    GAP_X = 8
    GAP_Y = 8
    PAD_X = 10
    PAD_Y = 10
    MAX_COLS = 4
    MAX_VISIBLE_ROWS = 5
    HEADER_H = 46
    SCROLLBAR_W = 10

    def __init__(
        self,
        parent: ctk.CTk,
        on_play: Callable[[str], None],
        on_stop_all: Callable[[], None],
        register_click_callback: Callable[[Optional[Callable[[int, int], None]]], None],
    ) -> None:
        self._parent = parent
        self._on_play = on_play
        self._on_stop_all = on_stop_all
        self._register_click_callback = register_click_callback

        self._is_open = False
        self._destroyed = False
        self._prev_hwnd = 0
        self._popup_hwnd = 0
        self._opened_at = 0.0
        self._search_focused = False
        self._restore_after_id: Optional[str] = None

        self._all_items: list[tuple[str, str]] = []  # (filename, hotkey)
        self._visible_items: list[tuple[str, str]] = []
        self._cols = 4
        self._card_w = float(self.CARD_W)
        self._hovered_idx: Optional[int] = None
        self._pressed_idx: Optional[int] = None
        self._tile_rects: list[tuple[float, float, float, float]] = []
        self._text_cache: dict[tuple[str, int], str] = {}

        # Independent top-level window (NO transient() so it works while main app is in tray!)
        self._win = tk.Toplevel(parent)
        self._win.withdraw()
        self._win.overrideredirect(True)
        self._win.attributes("-topmost", True)
        self._win.configure(bg=BORDER_OUTER)

        self._inner = tk.Frame(self._win, bg=BG_OVERLAY, bd=0, highlightthickness=0)
        self._inner.pack(fill="both", expand=True, padx=1, pady=1)
        self._inner.grid_columnconfigure(0, weight=1)
        self._inner.grid_rowconfigure(1, weight=1)

        self._title_font = tkfont.Font(family="Segoe UI", size=9, weight="bold")
        self._badge_font = tkfont.Font(family="Segoe UI", size=7, weight="bold")
        self._header_font = tkfont.Font(family="Segoe UI", size=10, weight="bold")
        self._hint_font = tkfont.Font(family="Segoe UI", size=8)

        self._build_header()
        self._build_canvas_area()
        self._bind_events()

        # Pre-mark top-level HWND as WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW before it is ever shown
        self._win.update_idletasks()
        self._popup_hwnd = get_window_root_hwnd(self._win.winfo_id())
        if self._popup_hwnd:
            set_window_noactivate(self._popup_hwnd, True)

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    def _build_header(self) -> None:
        header = tk.Frame(self._inner, bg=BG_HEADER, height=self.HEADER_H)
        header.grid(row=0, column=0, sticky="ew")
        header.grid_propagate(False)

        left = tk.Frame(header, bg=BG_HEADER)
        left.pack(side="left", padx=(12, 8), fill="y")

        tk.Label(
            left,
            text="Quick Sounds",
            bg=BG_HEADER,
            fg=TEXT_PRIMARY,
            font=self._header_font,
        ).pack(side="left", pady=10)

        self._hk_badge = tk.Label(
            left,
            text="",
            bg=ACCENT_BLUE_BG,
            fg=ACCENT_BLUE,
            font=self._badge_font,
            padx=6,
            pady=2,
        )
        self._hk_badge.pack(side="left", padx=(8, 0))

        # Right controls: close, STOP ALL
        right = tk.Frame(header, bg=BG_HEADER)
        right.pack(side="right", padx=(6, 8), fill="y")

        self._close_btn = tk.Label(
            right,
            text="✕",
            bg=BG_HEADER,
            fg=TEXT_MUTED,
            font=tkfont.Font(family="Segoe UI", size=11, weight="bold"),
            cursor="hand2",
            padx=7,
            pady=4,
        )
        self._close_btn.pack(side="right", pady=8)
        self._close_btn.bind("<Enter>", lambda _e: self._close_btn.configure(fg=TEXT_PRIMARY))
        self._close_btn.bind("<Leave>", lambda _e: self._close_btn.configure(fg=TEXT_MUTED))
        self._close_btn.bind("<ButtonRelease-1>", lambda _e: self.dismiss(restore_focus=True))

        self._stop_btn = tk.Label(
            right,
            text="STOP ALL",
            bg=DANGER_RED,
            fg="#FFFFFF",
            font=tkfont.Font(family="Segoe UI", size=8, weight="bold"),
            cursor="hand2",
            padx=9,
            pady=4,
        )
        self._stop_btn.pack(side="right", padx=(6, 4), pady=10)
        self._stop_btn.bind("<Enter>", lambda _e: self._stop_btn.configure(bg=DANGER_RED_HOVER))
        self._stop_btn.bind("<Leave>", lambda _e: self._stop_btn.configure(bg=DANGER_RED))
        self._stop_btn.bind("<Button-1>", lambda _e: self._on_stop_all())
        self._stop_btn.bind("<ButtonRelease-1>", lambda _e: self.dismiss(restore_focus=True))

        # Search input (passive until clicked so game keeps full keyboard control)
        self._search_wrap = tk.Frame(header, bg=BG_OVERLAY, highlightbackground=BORDER_TILE, highlightthickness=1)
        self._search_wrap.pack(side="right", padx=(4, 6), pady=10)

        self._search_icon = tk.Label(
            self._search_wrap,
            text="⌕",
            bg=BG_OVERLAY,
            fg=TEXT_MUTED,
            font=tkfont.Font(family="Segoe UI", size=10),
            cursor="xterm",
        )
        self._search_icon.pack(side="left", padx=(6, 2))

        self._search_var = tk.StringVar()
        self._search_var.trace_add("write", lambda *_: self._apply_filter())
        self._search_entry = tk.Entry(
            self._search_wrap,
            textvariable=self._search_var,
            bg=BG_OVERLAY,
            fg=TEXT_PRIMARY,
            insertbackground=ACCENT_BLUE,
            relief="flat",
            bd=0,
            width=15,
            font=tkfont.Font(family="Segoe UI", size=9),
        )
        self._search_entry.pack(side="left", padx=(0, 7), pady=3)

        self._search_placeholder = tk.Label(
            self._search_entry,
            text="Click to search",
            bg=BG_OVERLAY,
            fg=TEXT_MUTED,
            font=tkfont.Font(family="Segoe UI", size=8),
            cursor="xterm",
        )
        self._update_search_placeholder()

        # Subtle bottom divider under header
        tk.Frame(self._inner, bg=BORDER_TILE, height=1).grid(row=0, column=0, sticky="sew")

    def _build_canvas_area(self) -> None:
        area = tk.Frame(self._inner, bg=BG_OVERLAY)
        area.grid(row=1, column=0, sticky="nsew")
        area.grid_columnconfigure(0, weight=1)
        area.grid_rowconfigure(0, weight=1)

        self._canvas = tk.Canvas(
            area,
            bg=BG_OVERLAY,
            highlightthickness=0,
            bd=0,
            yscrollincrement=36,
        )
        self._canvas.grid(row=0, column=0, sticky="nsew")

        self._scrollbar = ctk.CTkScrollbar(
            area,
            orientation="vertical",
            width=self.SCROLLBAR_W,
            command=self._canvas.yview,
            fg_color=BG_OVERLAY,
            button_color="#2D3648",
            button_hover_color="#3E4B63",
        )
        self._scrollbar.grid(row=0, column=1, sticky="ns", padx=(0, 3), pady=6)
        self._canvas.configure(yscrollcommand=self._scrollbar.set)

    def _bind_events(self) -> None:
        self._win.bind("<Escape>", lambda _e: self.dismiss(restore_focus=True))
        self._search_entry.bind("<Escape>", lambda _e: self.dismiss(restore_focus=True))
        self._search_entry.bind("<Return>", self._on_search_enter)
        self._search_entry.bind("<Button-1>", self._on_search_click)
        self._search_entry.bind("<FocusOut>", self._on_search_focus_out)
        self._search_wrap.bind("<Button-1>", self._on_search_click)
        self._search_icon.bind("<Button-1>", self._on_search_click)
        self._search_placeholder.bind("<Button-1>", self._on_search_click)
        self._win.bind("<MouseWheel>", self._on_mousewheel)
        self._canvas.bind("<MouseWheel>", self._on_mousewheel)

        self._canvas.bind("<Motion>", self._on_mouse_move)
        self._canvas.bind("<Leave>", self._on_mouse_leave)
        self._canvas.bind("<Button-1>", self._on_left_press)
        self._canvas.bind("<ButtonRelease-1>", self._on_left_release)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    @property
    def is_open(self) -> bool:
        return self._is_open

    def toggle(
        self,
        items: list[tuple[str, str]],
        hotkey: str,
    ) -> None:
        if self._destroyed:
            return
        if self._is_open:
            self.dismiss(restore_focus=True)
        else:
            self.show(items, hotkey)

    def show(
        self,
        items: list[tuple[str, str]],
        hotkey: str,
    ) -> None:
        if self._destroyed:
            return

        # Cancel any pending focus restore from a prior close
        if self._restore_after_id is not None:
            try:
                self._parent.after_cancel(self._restore_after_id)
            except Exception:
                pass
            self._restore_after_id = None

        # Remember the currently focused window in case the user opts into Search typing
        current_fg = get_foreground_hwnd()
        if current_fg and current_fg != self._popup_hwnd:
            self._prev_hwnd = current_fg

        mx, my = get_cursor_pos()

        # Free OS cursor clip in case a fullscreen/borderless game had trapped the pointer
        release_cursor_clip()

        # Update badge
        hk_display = format_hotkey_display(hotkey)
        if hk_display:
            self._hk_badge.configure(text=hk_display)
            if not self._hk_badge.winfo_ismapped():
                self._hk_badge.pack(side="left", padx=(8, 0))
        else:
            self._hk_badge.pack_forget()

        self._all_items = list(items)
        self._hovered_idx = None
        self._pressed_idx = None
        self._search_focused = False
        self._search_wrap.configure(highlightbackground=BORDER_TILE)
        self._search_var.set("")
        self._update_search_placeholder()
        self._visible_items = list(self._all_items)

        win_w, win_h, needs_scroll = self._compute_geometry_size(len(self._visible_items))
        if needs_scroll:
            self._scrollbar.grid()
        else:
            self._scrollbar.grid_remove()

        x, y = self._clamp_to_monitor(mx, my, win_w, win_h)
        self._win.geometry(f"{win_w}x{win_h}+{x}+{y}")

        self._draw_tiles(win_w, needs_scroll)
        self._canvas.yview_moveto(0.0)

        self._is_open = True
        self._opened_at = time.monotonic()

        # Ensure WS_EX_NOACTIVATE is active BEFORE mapping so Windows never steals focus from the game
        hwnd = get_window_root_hwnd(self._win.winfo_id())
        if hwnd:
            self._popup_hwnd = hwnd
            set_window_noactivate(self._popup_hwnd, True)

        self._win.deiconify()
        self._win.update_idletasks()

        hwnd = get_window_root_hwnd(self._win.winfo_id())
        if hwnd:
            self._popup_hwnd = hwnd
            set_window_noactivate(self._popup_hwnd, True)
            show_window_topmost_noactivate(self._popup_hwnd, x, y, win_w, win_h)

        # Register global outside-click listener
        self._register_click_callback(self._on_global_click_threadsafe)

    def dismiss(self, restore_focus: bool = True, delay_restore_ms: int = 12) -> None:
        if not self._is_open or self._destroyed:
            return
        self._is_open = False
        self._pressed_idx = None
        self._hovered_idx = None
        self._register_click_callback(None)

        took_focus = self._search_focused or (
            self._popup_hwnd != 0 and get_foreground_hwnd() == self._popup_hwnd
        )
        self._search_focused = False
        self._search_wrap.configure(highlightbackground=BORDER_TILE)
        self._update_search_placeholder()

        if self._popup_hwnd:
            set_window_noactivate(self._popup_hwnd, True)

        target_hwnd = self._prev_hwnd
        try:
            self._win.withdraw()
            self._win.update_idletasks()
        except Exception:
            pass

        # Only restore OS focus if the popup actually took focus (e.g. user clicked Search);
        # otherwise the game never lost focus, so leave it completely undisturbed.
        if restore_focus and took_focus and target_hwnd:
            if delay_restore_ms <= 0:
                self._restore_previous_focus(target_hwnd)
            else:
                self._restore_after_id = self._parent.after(
                    delay_restore_ms,
                    lambda h=target_hwnd: self._restore_previous_focus(h),
                )

    def destroy(self) -> None:
        if self._destroyed:
            return
        self._destroyed = True
        self._is_open = False
        self._register_click_callback(None)
        if self._restore_after_id is not None:
            try:
                self._parent.after_cancel(self._restore_after_id)
            except Exception:
                pass
            self._restore_after_id = None
        try:
            self._win.destroy()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Focus Management (opt-in only when user clicks Search)
    # ------------------------------------------------------------------
    def _update_search_placeholder(self) -> None:
        if not self._search_focused and not self._search_var.get():
            self._search_placeholder.place(in_=self._search_entry, x=1, rely=0.5, anchor="w")
        else:
            self._search_placeholder.place_forget()

    def _on_search_click(self, _event: tk.Event) -> None:
        if not self._is_open or self._destroyed:
            return
        if self._search_focused:
            return
        current_fg = get_foreground_hwnd()
        if current_fg and current_fg != self._popup_hwnd:
            self._prev_hwnd = current_fg
        self._search_focused = True
        self._search_wrap.configure(highlightbackground=ACCENT_BLUE)
        self._update_search_placeholder()
        if self._popup_hwnd:
            set_window_noactivate(self._popup_hwnd, False)
            force_foreground(self._popup_hwnd)
        try:
            self._search_entry.focus_set()
        except Exception:
            pass

    def _on_search_focus_out(self, _event: tk.Event) -> None:
        if not self._search_focused:
            return
        self._search_focused = False
        self._search_wrap.configure(highlightbackground=BORDER_TILE)
        self._update_search_placeholder()
        if self._popup_hwnd:
            set_window_noactivate(self._popup_hwnd, True)

    def _restore_previous_focus(self, target_hwnd: int) -> None:
        self._restore_after_id = None
        if self._destroyed or self._is_open:
            return
        if not is_window_valid(target_hwnd):
            return
        try:
            main_hwnd = get_window_root_hwnd(self._parent.winfo_id())
            if target_hwnd == main_hwnd and not self._parent.winfo_viewable():
                return
        except Exception:
            pass
        force_foreground(target_hwnd)

    def _on_global_click_threadsafe(self, x: int, y: int) -> None:
        if not self._is_open or self._destroyed:
            return
        self._parent.after(0, lambda px=x, py=y: self._handle_global_click(px, py))

    def _handle_global_click(self, x: int, y: int) -> None:
        if not self._is_open or self._destroyed:
            return
        if time.monotonic() - self._opened_at < 0.08:
            return

        rect = get_window_rect(self._popup_hwnd) if self._popup_hwnd else None
        if rect is None:
            try:
                left = self._win.winfo_rootx()
                top = self._win.winfo_rooty()
                rect = (left, top, left + self._win.winfo_width(), top + self._win.winfo_height())
            except Exception:
                return

        left, top, right, bottom = rect
        if left <= x <= right and top <= y <= bottom:
            return

        # Clicked outside: hide popup (restore focus only if user had focused Search)
        self.dismiss(restore_focus=True, delay_restore_ms=35)

    # ------------------------------------------------------------------
    # Sizing & Multi-Monitor Clamping
    # ------------------------------------------------------------------
    def _compute_geometry_size(self, count: int) -> tuple[int, int, bool]:
        if count <= 0:
            self._cols = 2
            content_w = 460
            content_h = 110
            return content_w + 2, self.HEADER_H + content_h + 3, False

        cols = min(self.MAX_COLS, max(3, count)) if count >= 3 else max(2, count)
        # Ensure header controls always fit comfortably
        min_content_w = 490
        grid_w = self.PAD_X * 2 + cols * self.CARD_W + (cols - 1) * self.GAP_X
        needs_scroll = ((count + cols - 1) // cols) > self.MAX_VISIBLE_ROWS
        content_w = max(min_content_w, grid_w + (self.SCROLLBAR_W + 4 if needs_scroll else 0))

        rows = (count + cols - 1) // cols
        vis_rows = min(self.MAX_VISIBLE_ROWS, max(1, rows))
        content_h = self.PAD_Y * 2 + vis_rows * self.CARD_H + max(0, vis_rows - 1) * self.GAP_Y

        self._cols = cols
        return content_w + 2, self.HEADER_H + content_h + 3, needs_scroll

    def _clamp_to_monitor(self, mx: int, my: int, win_w: int, win_h: int) -> tuple[int, int]:
        area = get_monitor_work_area_at(mx, my)
        if area is None:
            sw = self._win.winfo_screenwidth()
            sh = self._win.winfo_screenheight()
            area = (0, 0, sw, sh)

        left, top, right, bottom = area
        margin = 12
        x = mx - win_w // 2
        y = my - win_h // 2
        x = max(left + margin, min(right - win_w - margin, x))
        y = max(top + margin, min(bottom - win_h - margin, y))
        return int(x), int(y)

    # ------------------------------------------------------------------
    # Filtering & Canvas Rendering
    # ------------------------------------------------------------------
    def _apply_filter(self) -> None:
        self._update_search_placeholder()
        if not self._is_open and not self._all_items:
            return
        query = self._search_var.get().strip().lower()
        self._visible_items = [
            item for item in self._all_items
            if not query or query in item[0].lower()
        ]
        self._hovered_idx = None
        self._pressed_idx = None

        win_w = max(492, self._win.winfo_width())
        rows = (len(self._visible_items) + self._cols - 1) // self._cols if self._visible_items else 0
        needs_scroll = rows > self.MAX_VISIBLE_ROWS
        if needs_scroll:
            self._scrollbar.grid()
        else:
            self._scrollbar.grid_remove()

        self._draw_tiles(win_w, needs_scroll)
        self._canvas.yview_moveto(0.0)

    def _draw_tiles(self, win_w: int, needs_scroll: bool) -> None:
        self._canvas.delete("all")
        self._tile_rects.clear()

        inner_w = max(200, win_w - 2 - (self.SCROLLBAR_W + 4 if needs_scroll else 0))
        count = len(self._visible_items)

        if count == 0:
            msg = "No clips loaded. Select a folder in Soundboard." if not self._all_items else "No matching sounds."
            self._canvas.create_text(
                inner_w / 2.0,
                55,
                text=msg,
                font=self._header_font,
                fill=TEXT_MUTED,
                anchor="center",
            )
            self._canvas.configure(scrollregion=(0, 0, inner_w, 110))
            return

        cols = self._cols
        card_w = (inner_w - self.PAD_X * 2 - (cols - 1) * self.GAP_X) / cols
        if abs(card_w - self._card_w) > 0.5:
            self._card_w = card_w
            self._text_cache.clear()

        rows = (count + cols - 1) // cols
        total_h = self.PAD_Y * 2 + rows * self.CARD_H + max(0, rows - 1) * self.GAP_Y
        self._canvas.configure(scrollregion=(0, 0, inner_w, total_h))

        for idx, (filename, hotkey) in enumerate(self._visible_items):
            r, c = divmod(idx, cols)
            x0 = self.PAD_X + c * (card_w + self.GAP_X)
            y0 = self.PAD_Y + r * (self.CARD_H + self.GAP_Y)
            x1 = x0 + card_w
            y1 = y0 + self.CARD_H
            self._tile_rects.append((x0, y0, x1, y1))

            self._canvas.create_polygon(
                *_rounded_rect_points(x0, y0, x1, y1, 9),
                smooth=True,
                splinesteps=8,
                fill=BG_TILE,
                outline=BORDER_TILE,
                width=1,
                tags=(f"card_{idx}",),
            )

            title_y = (y0 + y1) / 2.0
            if hotkey:
                hk_label = format_hotkey_display(hotkey)
                tw = self._badge_font.measure(hk_label)
                bw = min(tw + 10, int(card_w - 14))
                bx0, by0 = x0 + 7, y0 + 6
                bx1, by1 = bx0 + bw, by0 + 16
                self._canvas.create_polygon(
                    *_rounded_rect_points(bx0, by0, bx1, by1, 4),
                    smooth=True,
                    splinesteps=5,
                    fill=ACCENT_BLUE_BG,
                    outline="",
                )
                self._canvas.create_text(
                    bx0 + 5,
                    (by0 + by1) / 2.0,
                    text=hk_label,
                    font=self._badge_font,
                    fill=ACCENT_BLUE,
                    anchor="w",
                )
                title_y = y0 + 42

            title = self._truncate_two_lines(Path(filename).stem, max(40, int(card_w - 16)))
            self._canvas.create_text(
                (x0 + x1) / 2.0,
                title_y,
                text=title,
                font=self._title_font,
                fill=TEXT_PRIMARY,
                anchor="center",
                justify="center",
            )

    def _update_tile_style(self, idx: int) -> None:
        if idx < 0 or idx >= len(self._visible_items):
            return
        if self._pressed_idx == idx:
            fill, outline, width = BG_TILE_ACTIVE, ACCENT_BLUE, 2
        elif self._hovered_idx == idx:
            fill, outline, width = BG_TILE_HOVER, BORDER_TILE_HOVER, 1
        else:
            fill, outline, width = BG_TILE, BORDER_TILE, 1
        self._canvas.itemconfigure(f"card_{idx}", fill=fill, outline=outline, width=width)

    def _truncate_two_lines(self, stem: str, max_w: int) -> str:
        key = (stem, max_w)
        cached = self._text_cache.get(key)
        if cached is not None:
            return cached

        if self._title_font.measure(stem) <= max_w:
            self._text_cache[key] = stem
            return stem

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
            res = f"{line1}\n{self._elide(rem, max_w)}" if rem else line1
        else:
            cut = len(stem)
            while cut > 1 and self._title_font.measure(stem[:cut]) > max_w:
                cut -= 1
            line2 = self._elide(stem[cut:], max_w)
            res = f"{stem[:cut]}\n{line2}" if line2 else stem[:cut]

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

    # ------------------------------------------------------------------
    # Pointer & Keyboard Handlers
    # ------------------------------------------------------------------
    def _hit_test(self, event_x: int, event_y: int) -> Optional[int]:
        cx = self._canvas.canvasx(event_x)
        cy = self._canvas.canvasy(event_y)
        for idx, (x0, y0, x1, y1) in enumerate(self._tile_rects):
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                return idx
        return None

    def _on_mouse_move(self, event: tk.Event) -> None:
        idx = self._hit_test(event.x, event.y)
        if idx == self._hovered_idx:
            return
        prev = self._hovered_idx
        self._hovered_idx = idx
        self._canvas.configure(cursor="hand2" if idx is not None else "")
        if prev is not None:
            self._update_tile_style(prev)
        if idx is not None:
            self._update_tile_style(idx)

    def _on_mouse_leave(self, _event: tk.Event) -> None:
        prev = self._hovered_idx
        self._hovered_idx = None
        self._canvas.configure(cursor="")
        if prev is not None:
            self._update_tile_style(prev)

    def _on_left_press(self, event: tk.Event) -> None:
        idx = self._hit_test(event.x, event.y)
        if idx is None:
            return
        self._pressed_idx = idx
        self._update_tile_style(idx)
        # Trigger audio immediately on mouse-down for zero latency;
        # defer dismissing until mouse-up so no stray release leaks into the app underneath.
        filename = self._visible_items[idx][0]
        self._on_play(filename)

    def _on_left_release(self, _event: tk.Event) -> None:
        if self._pressed_idx is None:
            return
        prev = self._pressed_idx
        self._pressed_idx = None
        self._update_tile_style(prev)
        self.dismiss(restore_focus=True, delay_restore_ms=10)

    def _on_search_enter(self, _event: tk.Event) -> str:
        if self._visible_items:
            self._on_play(self._visible_items[0][0])
        self.dismiss(restore_focus=True, delay_restore_ms=10)
        return "break"

    def _on_mousewheel(self, event: tk.Event) -> Optional[str]:
        if not self._scrollbar.winfo_ismapped():
            return None
        step = int(-1 * (event.delta / 120))
        if step == 0 and event.delta != 0:
            step = -1 if event.delta > 0 else 1
        if step != 0:
            self._canvas.yview_scroll(step, "units")
        return "break"
