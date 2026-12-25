"""Lightweight Win32 helpers for focus handoff, cursor clip release, and multi-monitor bounds."""

from __future__ import annotations

import logging
import sys
from typing import Optional

logger = logging.getLogger(__name__)

_IS_WINDOWS = sys.platform == "win32"

if _IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    _GA_ROOT = 2
    _MONITOR_DEFAULTTONEAREST = 2

    class _POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class _RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", _RECT),
            ("rcWork", _RECT),
            ("dwFlags", wintypes.DWORD),
        ]


def get_foreground_hwnd() -> int:
    """Return the currently active top-level window handle, or 0 if unavailable."""
    if not _IS_WINDOWS:
        return 0
    try:
        return int(user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def get_window_root_hwnd(widget_hwnd: int) -> int:
    """Resolve a Tkinter widget HWND to its OS top-level window HWND."""
    if not _IS_WINDOWS or not widget_hwnd:
        return 0
    try:
        root = int(user32.GetAncestor(wintypes.HWND(widget_hwnd), _GA_ROOT) or 0)
        return root if root else int(widget_hwnd)
    except Exception:
        return int(widget_hwnd)


def get_cursor_pos() -> tuple[int, int]:
    """Return the current global screen cursor position (x, y)."""
    if not _IS_WINDOWS:
        return (0, 0)
    try:
        pt = _POINT()
        if user32.GetCursorPos(ctypes.byref(pt)):
            return (int(pt.x), int(pt.y))
    except Exception:
        pass
    return (0, 0)


def release_cursor_clip() -> None:
    """Release any OS cursor confinement (e.g., set by a fullscreen/borderless game)."""
    if not _IS_WINDOWS:
        return
    try:
        user32.ClipCursor(None)
    except Exception:
        pass


def get_window_rect(hwnd: int) -> Optional[tuple[int, int, int, int]]:
    """Return (left, top, right, bottom) screen coordinates for hwnd, or None."""
    if not _IS_WINDOWS or not hwnd:
        return None
    try:
        rect = _RECT()
        if user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
            return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    except Exception:
        pass
    return None


def get_monitor_work_area_at(x: int, y: int) -> Optional[tuple[int, int, int, int]]:
    """Return the work area (left, top, right, bottom) of the monitor containing (x, y)."""
    if not _IS_WINDOWS:
        return None
    try:
        pt = _POINT(int(x), int(y))
        hmon = user32.MonitorFromPoint(pt, _MONITOR_DEFAULTTONEAREST)
        if not hmon:
            return None
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcWork
            return (int(r.left), int(r.top), int(r.right), int(r.bottom))
    except Exception:
        pass
    return None


def is_window_valid(hwnd: int) -> bool:
    if not _IS_WINDOWS or not hwnd:
        return False
    try:
        return bool(user32.IsWindow(wintypes.HWND(hwnd))) and bool(user32.IsWindowVisible(wintypes.HWND(hwnd)))
    except Exception:
        return False


def force_foreground(hwnd: int) -> bool:
    """Reliably move OS keyboard/mouse foreground focus to hwnd.

    Uses AttachThreadInput between the current thread and the active foreground
    thread (and target thread if different) so Windows allows focus handoff
    even when invoked from a background tray app or over a borderless game.
    """
    if not _IS_WINDOWS or not hwnd:
        return False
    if not is_window_valid(hwnd):
        return False

    try:
        target = wintypes.HWND(hwnd)
        fg = user32.GetForegroundWindow()
        if fg and int(fg) == int(hwnd):
            return True

        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        target_tid = user32.GetWindowThreadProcessId(target, None)

        attached_fg = False
        attached_target = False
        try:
            if fg_tid and fg_tid != cur_tid:
                attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
            if target_tid and target_tid != cur_tid and target_tid != fg_tid:
                attached_target = bool(user32.AttachThreadInput(cur_tid, target_tid, True))

            user32.BringWindowToTop(target)
            ok = bool(user32.SetForegroundWindow(target))
            if ok:
                return True

            # Fallback: try SetActiveWindow + SetFocus via SW_SHOW
            user32.ShowWindow(target, 5)  # SW_SHOW
            user32.BringWindowToTop(target)
            return bool(user32.SetForegroundWindow(target))
        finally:
            if attached_target:
                user32.AttachThreadInput(cur_tid, target_tid, False)
            if attached_fg:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
    except Exception as exc:
        logger.debug("force_foreground(%s) failed: %s", hwnd, exc)
        return False
