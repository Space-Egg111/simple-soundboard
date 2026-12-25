"""Application entry point wiring AudioEngine, ConfigManager, HotkeyManager, and UI."""

from __future__ import annotations

import logging
import sys

from audio_engine import AudioEngine
from config_manager import ConfigManager
from hotkey_manager import HotkeyManager
from ui import SoundboardApp


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)],
    )


def main() -> None:
    configure_logging()

    config = ConfigManager()
    engine = AudioEngine()

    app_holder: list[SoundboardApp] = []

    def _on_clip_hotkey(filename: str) -> None:
        if app_holder:
            app_holder[0].on_hotkey_play_clip(filename)

    def _on_stop_all_hotkey() -> None:
        if app_holder:
            app_holder[0].on_hotkey_stop_all()

    def _on_quick_popup_hotkey() -> None:
        if app_holder:
            app_holder[0].on_hotkey_quick_popup()

    hotkeys = HotkeyManager(
        on_clip_hotkey=_on_clip_hotkey,
        on_stop_all=_on_stop_all_hotkey,
        on_quick_popup=_on_quick_popup_hotkey,
    )

    app = SoundboardApp(config=config, engine=engine, hotkeys=hotkeys)
    app_holder.append(app)

    hotkeys.start()
    try:
        app.mainloop()
    finally:
        hotkeys.stop()
        engine.shutdown()


if __name__ == "__main__":
    main()
