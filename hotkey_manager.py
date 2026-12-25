"""Global background hotkey listener and key-combination capture manager."""

from __future__ import annotations

import logging
import queue
import threading
from typing import Callable, Optional

from pynput import keyboard, mouse

logger = logging.getLogger(__name__)

_MODIFIER_ORDER = ("<ctrl>", "<alt>", "<shift>", "<cmd>")
_MODIFIER_SET = set(_MODIFIER_ORDER)

_SPECIAL_KEY_MAP = {
    keyboard.Key.ctrl: "<ctrl>",
    keyboard.Key.ctrl_l: "<ctrl>",
    keyboard.Key.ctrl_r: "<ctrl>",
    keyboard.Key.alt: "<alt>",
    keyboard.Key.alt_l: "<alt>",
    keyboard.Key.alt_r: "<alt>",
    keyboard.Key.alt_gr: "<alt>",
    keyboard.Key.shift: "<shift>",
    keyboard.Key.shift_l: "<shift>",
    keyboard.Key.shift_r: "<shift>",
    keyboard.Key.cmd: "<cmd>",
    keyboard.Key.cmd_l: "<cmd>",
    keyboard.Key.cmd_r: "<cmd>",
    keyboard.Key.space: "<space>",
    keyboard.Key.enter: "<enter>",
    keyboard.Key.tab: "<tab>",
    keyboard.Key.esc: "<esc>",
    keyboard.Key.backspace: "<backspace>",
    keyboard.Key.delete: "<delete>",
    keyboard.Key.insert: "<insert>",
    keyboard.Key.home: "<home>",
    keyboard.Key.end: "<end>",
    keyboard.Key.page_up: "<page_up>",
    keyboard.Key.page_down: "<page_down>",
    keyboard.Key.up: "<up>",
    keyboard.Key.down: "<down>",
    keyboard.Key.left: "<left>",
    keyboard.Key.right: "<right>",
    keyboard.Key.pause: "<pause>",
    keyboard.Key.print_screen: "<print_screen>",
    keyboard.Key.scroll_lock: "<scroll_lock>",
    keyboard.Key.caps_lock: "<caps_lock>",
    keyboard.Key.num_lock: "<num_lock>",
    keyboard.Key.menu: "<menu>",
}

# Add F1..F24 safely
for _f_idx in range(1, 25):
    _f_key = getattr(keyboard.Key, f"f{_f_idx}", None)
    if _f_key is not None:
        _SPECIAL_KEY_MAP[_f_key] = f"<f{_f_idx}>"

_NUMPAD_VK_MAP = {
    96: "<numpad_0>",
    97: "<numpad_1>",
    98: "<numpad_2>",
    99: "<numpad_3>",
    100: "<numpad_4>",
    101: "<numpad_5>",
    102: "<numpad_6>",
    103: "<numpad_7>",
    104: "<numpad_8>",
    105: "<numpad_9>",
    106: "<numpad_mul>",
    107: "<numpad_add>",
    109: "<numpad_sub>",
    110: "<numpad_dec>",
    111: "<numpad_div>",
}

_OEM_VK_MAP = {
    186: ";",
    187: "=",
    188: ",",
    189: "-",
    190: ".",
    191: "/",
    192: "`",
    219: "[",
    220: "\\",
    221: "]",
    222: "'",
}

_MOUSE_BUTTON_MAP = {
    mouse.Button.x1: "<mouse_x1>",
    mouse.Button.x2: "<mouse_x2>",
    mouse.Button.middle: "<mouse_middle>",
}

_DISPLAY_NAMES = {
    "<mouse_x1>": "Mouse 4",
    "<mouse_x2>": "Mouse 5",
    "<mouse_middle>": "Mouse 3",
    "<ctrl>": "Ctrl",
    "<alt>": "Alt",
    "<shift>": "Shift",
    "<cmd>": "Win",
    "<space>": "Space",
    "<enter>": "Enter",
    "<tab>": "Tab",
    "<esc>": "Esc",
    "<backspace>": "Backspace",
    "<delete>": "Del",
    "<insert>": "Ins",
    "<home>": "Home",
    "<end>": "End",
    "<page_up>": "PgUp",
    "<page_down>": "PgDn",
    "<up>": "Up",
    "<down>": "Down",
    "<left>": "Left",
    "<right>": "Right",
    "<pause>": "Pause",
    "<print_screen>": "PrtSc",
    "<scroll_lock>": "ScrLk",
    "<caps_lock>": "Caps",
    "<num_lock>": "NumLk",
    "<menu>": "Menu",
    "<numpad_mul>": "Num *",
    "<numpad_add>": "Num +",
    "<numpad_sub>": "Num -",
    "<numpad_dec>": "Num .",
    "<numpad_div>": "Num /",
}
for _n in range(10):
    _DISPLAY_NAMES[f"<numpad_{_n}>"] = f"Num {_n}"
for _f_idx in range(1, 25):
    _DISPLAY_NAMES[f"<f{_f_idx}>"] = f"F{_f_idx}"


def format_hotkey_display(combo: str) -> str:
    """Convert canonical combo string (e.g. '<ctrl>+<alt>+1') to clean badge text ('Ctrl+Alt+1')."""
    if not combo:
        return ""
    parts = [p.strip() for p in combo.split("+") if p.strip()]
    formatted: list[str] = []
    for part in parts:
        if part in _DISPLAY_NAMES:
            formatted.append(_DISPLAY_NAMES[part])
        elif len(part) == 1:
            formatted.append(part.upper())
        else:
            formatted.append(part.strip("<>").replace("_", " ").title())
    return "+".join(formatted)


def normalize_key(key: keyboard.Key | keyboard.KeyCode) -> tuple[Optional[str], Optional[str]]:
    """Return (raw_key_id, canonical_token) for a pynput key event."""
    if isinstance(key, keyboard.Key):
        token = _SPECIAL_KEY_MAP.get(key)
        if token is None:
            name = getattr(key, "name", None)
            if name:
                token = f"<{name}>"
        raw_id = f"K:{getattr(key, 'name', str(key))}"
        return raw_id, token

    if isinstance(key, keyboard.KeyCode):
        vk = getattr(key, "vk", None)
        char = getattr(key, "char", None)

        if vk is not None:
            raw_id = f"VK:{vk}"
            if vk in _NUMPAD_VK_MAP:
                return raw_id, _NUMPAD_VK_MAP[vk]
            if 65 <= vk <= 90:
                return raw_id, chr(vk).lower()
            if 48 <= vk <= 57:
                return raw_id, chr(vk)
            if 112 <= vk <= 135:
                return raw_id, f"<f{vk - 111}>"
            if vk in _OEM_VK_MAP:
                return raw_id, _OEM_VK_MAP[vk]
            # Windows left/right modifiers sometimes surface as raw VK codes
            if vk in (160, 161, 16):
                return raw_id, "<shift>"
            if vk in (162, 163, 17):
                return raw_id, "<ctrl>"
            if vk in (164, 165, 18):
                return raw_id, "<alt>"
            if vk in (91, 92):
                return raw_id, "<cmd>"

        if char and len(char) == 1 and ord(char) >= 32:
            raw_id = f"CH:{char.lower()}"
            return raw_id, char.lower()

        if vk is not None:
            return f"VK:{vk}", f"<vk_{vk}>"

    return None, None


def build_combo_string(modifiers: set[str], trigger_token: str) -> str:
    """Build deterministic canonical hotkey string."""
    ordered_mods = [m for m in _MODIFIER_ORDER if m in modifiers]
    if not trigger_token:
        return "+".join(ordered_mods)
    return "+".join(ordered_mods + [trigger_token])


class HotkeyManager:
    """Global non-blocking keyboard & mouse hook manager for clips, kill switch, popup, and capture."""

    def __init__(
        self,
        on_clip_hotkey: Callable[[str], None],
        on_stop_all: Callable[[], None],
        on_quick_popup: Optional[Callable[[], None]] = None,
    ) -> None:
        self._on_clip_hotkey = on_clip_hotkey
        self._on_stop_all = on_stop_all
        self._on_quick_popup = on_quick_popup

        self._lock = threading.Lock()
        self._active_raw_keys: dict[str, str] = {}
        self._clip_bindings: dict[str, str] = {}  # combo -> filename
        self._stop_all_combo: str = ""
        self._quick_popup_combo: str = ""
        self._suppressed_mouse_buttons: set[str] = set()

        self._capture_callback: Optional[Callable[[set[str], Optional[str]], None]] = None
        self._global_click_callback: Optional[Callable[[int, int], None]] = None

        # Dispatch callbacks off the Windows WH_KEYBOARD_LL / WH_MOUSE_LL hook threads
        self._dispatch_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self._running = False
        self._listener: Optional[keyboard.Listener] = None
        self._mouse_listener: Optional[mouse.Listener] = None
        self._worker_thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._worker_thread = threading.Thread(
            target=self._dispatch_worker,
            name="HotkeyDispatcher",
            daemon=True,
        )
        self._worker_thread.start()

        self._listener = keyboard.Listener(
            on_press=self._handle_press,
            on_release=self._handle_release,
        )
        self._listener.daemon = True
        self._listener.start()

        self._mouse_listener = mouse.Listener(
            on_click=self._handle_mouse_click,
        )
        self._mouse_listener.daemon = True
        self._mouse_listener.start()
        logger.info("Global keyboard and mouse hotkey listeners started")

    def stop(self) -> None:
        self._running = False
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None
        if self._mouse_listener is not None:
            try:
                self._mouse_listener.stop()
            except Exception:
                pass
            self._mouse_listener = None
        try:
            self._dispatch_queue.put_nowait(("__EXIT__", ""))
        except Exception:
            pass

    def update_bindings(
        self,
        clip_hotkeys: dict[str, str],
        stop_all_hotkey: str,
        quick_popup_hotkey: str = "",
    ) -> None:
        """Update active hotkey lookup tables atomically.

        Args:
            clip_hotkeys: Mapping of {filename: combo_string}.
            stop_all_hotkey: Combo string for Stop All.
            quick_popup_hotkey: Combo string for toggling Quick Sound Popup.
        """
        new_clip_map: dict[str, str] = {}
        for fname, combo in clip_hotkeys.items():
            if combo:
                new_clip_map[combo] = fname

        with self._lock:
            self._clip_bindings = new_clip_map
            self._stop_all_combo = stop_all_hotkey or ""
            self._quick_popup_combo = quick_popup_hotkey or ""

    def set_global_click_callback(self, callback: Optional[Callable[[int, int], None]]) -> None:
        """Register or clear a callback notified of global mouse button presses (x, y)."""
        with self._lock:
            self._global_click_callback = callback

    def start_capture(self, callback: Callable[[set[str], Optional[str]], None]) -> None:
        """Temporarily suspend normal triggers and stream pressed modifiers/key/mouse button to UI."""
        with self._lock:
            self._active_raw_keys.clear()
            self._suppressed_mouse_buttons.clear()
            self._capture_callback = callback

    def stop_capture(self) -> None:
        with self._lock:
            self._capture_callback = None
            self._active_raw_keys.clear()
            self._suppressed_mouse_buttons.clear()

    def clear_pressed_state(self) -> None:
        with self._lock:
            self._active_raw_keys.clear()
            self._suppressed_mouse_buttons.clear()

    def _match_combo_locked(self, combo: str) -> Optional[tuple[str, str]]:
        if self._quick_popup_combo and combo == self._quick_popup_combo:
            return ("QUICK_POPUP", "")
        if self._stop_all_combo and combo == self._stop_all_combo:
            return ("STOP_ALL", "")
        if combo in self._clip_bindings:
            return ("CLIP", self._clip_bindings[combo])
        return None

    # ------------------------------------------------------------------
    # Low-level hook handlers (must return immediately)
    # ------------------------------------------------------------------
    def _handle_press(self, key: keyboard.Key | keyboard.KeyCode) -> None:
        raw_id, token = normalize_key(key)
        if not raw_id or not token:
            return

        dispatch_item: Optional[tuple[str, str]] = None
        capture_cb: Optional[Callable[[set[str], Optional[str]], None]] = None
        capture_mods: set[str] = set()
        capture_trigger: Optional[str] = None

        with self._lock:
            already_held = raw_id in self._active_raw_keys
            self._active_raw_keys[raw_id] = token
            active_tokens = set(self._active_raw_keys.values())
            modifiers = active_tokens & _MODIFIER_SET

            if self._capture_callback is not None:
                capture_cb = self._capture_callback
                capture_mods = modifiers
                capture_trigger = None if token in _MODIFIER_SET else token
            elif not already_held and token not in _MODIFIER_SET:
                combo = build_combo_string(modifiers, token)
                dispatch_item = self._match_combo_locked(combo)

        if capture_cb is not None:
            try:
                capture_cb(capture_mods, capture_trigger)
            except Exception:
                logger.exception("Error in hotkey capture callback")
        elif dispatch_item is not None:
            self._dispatch_queue.put_nowait(dispatch_item)

    def _handle_release(self, key: keyboard.Key | keyboard.KeyCode) -> None:
        raw_id, token = normalize_key(key)
        capture_cb: Optional[Callable[[set[str], Optional[str]], None]] = None
        capture_mods: set[str] = set()

        with self._lock:
            if raw_id:
                self._active_raw_keys.pop(raw_id, None)
            if token:
                # Defensive cleanup in case Windows sent left/right key variant mismatch
                stale_ids = [
                    rid
                    for rid, tok in self._active_raw_keys.items()
                    if tok == token and (token in _MODIFIER_SET or rid == raw_id)
                ]
                for rid in stale_ids:
                    self._active_raw_keys.pop(rid, None)

            if self._capture_callback is not None:
                capture_cb = self._capture_callback
                capture_mods = set(self._active_raw_keys.values()) & _MODIFIER_SET

        if capture_cb is not None:
            try:
                capture_cb(capture_mods, None)
            except Exception:
                pass

    def _handle_mouse_click(self, x: int, y: int, button: mouse.Button, pressed: bool) -> None:
        token = _MOUSE_BUTTON_MAP.get(button)
        raw_id = f"M:{token}" if token else None
        should_suppress = False
        dispatch_item: Optional[tuple[str, object]] = None
        capture_cb: Optional[Callable[[set[str], Optional[str]], None]] = None
        capture_mods: set[str] = set()
        capture_trigger: Optional[str] = None
        notify_global_click = False

        with self._lock:
            if (
                pressed
                and self._global_click_callback is not None
                and self._capture_callback is None
                and button in (
                    mouse.Button.left,
                    mouse.Button.right,
                    mouse.Button.middle,
                )
            ):
                notify_global_click = True

            if token and raw_id:
                if pressed:
                    already_held = raw_id in self._active_raw_keys
                    self._active_raw_keys[raw_id] = token
                    modifiers = set(self._active_raw_keys.values()) & _MODIFIER_SET

                    if self._capture_callback is not None:
                        capture_cb = self._capture_callback
                        capture_mods = modifiers
                        capture_trigger = token
                        if button in (mouse.Button.x1, mouse.Button.x2):
                            self._suppressed_mouse_buttons.add(raw_id)
                            should_suppress = True
                    elif not already_held:
                        combo = build_combo_string(modifiers, token)
                        matched = self._match_combo_locked(combo)
                        if matched is not None:
                            dispatch_item = matched
                            self._suppressed_mouse_buttons.add(raw_id)
                            should_suppress = True
                else:
                    self._active_raw_keys.pop(raw_id, None)
                    if raw_id in self._suppressed_mouse_buttons:
                        self._suppressed_mouse_buttons.discard(raw_id)
                        should_suppress = True

        if notify_global_click and dispatch_item is None and capture_cb is None:
            self._dispatch_queue.put_nowait(("GLOBAL_CLICK", (int(x), int(y))))

        if capture_cb is not None:
            try:
                capture_cb(capture_mods, capture_trigger)
            except Exception:
                logger.exception("Error in mouse hotkey capture callback")
        elif dispatch_item is not None:
            self._dispatch_queue.put_nowait(dispatch_item)

        if should_suppress and self._mouse_listener is not None:
            self._mouse_listener.suppress_event()

    def _dispatch_worker(self) -> None:
        while self._running:
            try:
                kind, payload = self._dispatch_queue.get(timeout=0.5)
            except queue.Empty:
                continue

            if kind == "__EXIT__":
                break
            try:
                if kind == "QUICK_POPUP":
                    if self._on_quick_popup is not None:
                        self._on_quick_popup()
                elif kind == "STOP_ALL":
                    self._on_stop_all()
                elif kind == "CLIP":
                    self._on_clip_hotkey(str(payload))
                elif kind == "GLOBAL_CLICK":
                    with self._lock:
                        cb = self._global_click_callback
                    if cb is not None and isinstance(payload, tuple) and len(payload) == 2:
                        cb(int(payload[0]), int(payload[1]))
            except Exception:
                logger.exception("Error executing hotkey action (%s, %s)", kind, payload)
