"""Crash-safe JSON configuration manager with atomic writes and automatic backup recovery."""

from __future__ import annotations

import copy
import json
import logging
import os
from pathlib import Path
import sys
import threading
from typing import Any, Optional

logger = logging.getLogger(__name__)

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "sound_folder": "",
    "output_1": {
        "device": {"name": "", "hostapi": ""},
        "volume": 1.0,
    },
    "output_2": {
        "device": {"name": "", "hostapi": ""},
        "volume": 1.0,
    },
    "stop_all_hotkey": "",
    "quick_popup_hotkey": "",
    "clips": {},
}


class ConfigManager:
    """Thread-safe configuration persistence with zero-reset atomic swap and .bak recovery."""

    def __init__(self, config_path: Optional[Path] = None) -> None:
        if getattr(sys, "frozen", False):
            base_dir = Path(os.path.dirname(sys.executable)).resolve()
        else:
            base_dir = Path(__file__).resolve().parent
        self.config_path: Path = Path(config_path) if config_path else base_dir / "config.json"
        self.tmp_path: Path = self.config_path.with_name(self.config_path.name + ".tmp")
        self.bak_path: Path = self.config_path.with_name(self.config_path.name + ".bak")
        self.bak_tmp_path: Path = self.config_path.with_name(self.config_path.name + ".bak.tmp")
        self._lock = threading.RLock()
        self._data: dict[str, Any] = self._load_initial()

    # ------------------------------------------------------------------
    # Loading & Recovery
    # ------------------------------------------------------------------
    @staticmethod
    def _validate_and_normalize(raw: Any) -> dict[str, Any]:
        """Validate parsed JSON structure and fill missing defaults without discarding data."""
        if not isinstance(raw, dict):
            raise ValueError("Root config must be a JSON object")

        cfg = copy.deepcopy(raw)
        cfg.setdefault("version", 1)
        if not isinstance(cfg.get("sound_folder"), str):
            cfg["sound_folder"] = ""

        for out_key in ("output_1", "output_2"):
            out = cfg.get(out_key)
            if not isinstance(out, dict):
                out = {}
            dev = out.get("device")
            if not isinstance(dev, dict):
                dev = {}
            out["device"] = {
                "name": str(dev.get("name", "")),
                "hostapi": str(dev.get("hostapi", "")),
            }
            try:
                vol = float(out.get("volume", 1.0))
            except (TypeError, ValueError):
                vol = 1.0
            out["volume"] = max(0.0, min(1.5, vol))
            cfg[out_key] = out

        if not isinstance(cfg.get("stop_all_hotkey"), str):
            cfg["stop_all_hotkey"] = ""

        if not isinstance(cfg.get("quick_popup_hotkey"), str):
            cfg["quick_popup_hotkey"] = ""

        clips = cfg.get("clips")
        if not isinstance(clips, dict):
            clips = {}
        normalized_clips: dict[str, dict[str, Any]] = {}
        for fname, entry in clips.items():
            if not isinstance(fname, str) or not isinstance(entry, dict):
                continue
            hk = entry.get("hotkey", "")
            if not isinstance(hk, str):
                hk = ""
            try:
                cvol = float(entry.get("volume", 1.0))
            except (TypeError, ValueError):
                cvol = 1.0
            normalized_clips[fname] = {
                "hotkey": hk,
                "volume": max(0.0, min(2.0, cvol)),
            }
        cfg["clips"] = normalized_clips
        return cfg

    @staticmethod
    def _read_json_file(path: Path) -> Optional[dict[str, Any]]:
        if not path.is_file():
            return None
        try:
            text = path.read_text(encoding="utf-8")
            if not text.strip():
                return None
            parsed = json.loads(text)
            return ConfigManager._validate_and_normalize(parsed)
        except Exception as exc:
            logger.warning("Failed to parse config file %s: %s", path, exc)
            return None

    def _load_initial(self) -> dict[str, Any]:
        with self._lock:
            primary = self._read_json_file(self.config_path)
            if primary is not None:
                return primary

            # Primary missing or corrupted: attempt automatic .bak recovery
            backup = self._read_json_file(self.bak_path)
            if backup is not None:
                logger.warning(
                    "Primary config %s missing/corrupt; restoring from %s",
                    self.config_path.name,
                    self.bak_path.name,
                )
                self._data = backup
                self._atomic_write(backup, update_backup=False)
                return copy.deepcopy(backup)

            # Fresh installation: initialize defaults and persist safely
            fresh = copy.deepcopy(DEFAULT_CONFIG)
            self._data = fresh
            self._atomic_write(fresh, update_backup=False)
            return copy.deepcopy(fresh)

    # ------------------------------------------------------------------
    # Atomic Write Guarantee
    # ------------------------------------------------------------------
    def _atomic_write(self, data: dict[str, Any], update_backup: bool = True) -> None:
        """Write -> flush -> fsync -> validate JSON -> backup -> atomic os.replace."""
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"

        # 1. Write to temporary file and flush to disk
        with open(self.tmp_path, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())

        # 2. Validate written tmp file parses cleanly before touching live config
        validated = self._read_json_file(self.tmp_path)
        if validated is None:
            raise RuntimeError("Serialized temporary config failed JSON validation")

        # 3. Preserve valid existing config.json as config.json.bak atomically
        if update_backup and self._read_json_file(self.config_path) is not None:
            existing_bytes = self.config_path.read_bytes()
            with open(self.bak_tmp_path, "wb") as bfh:
                bfh.write(existing_bytes)
                bfh.flush()
                os.fsync(bfh.fileno())
            os.replace(self.bak_tmp_path, self.bak_path)

        # 4. Atomic swap tmp -> config.json
        os.replace(self.tmp_path, self.config_path)

    def save(self) -> None:
        with self._lock:
            self._atomic_write(self._data, update_backup=True)

    # ------------------------------------------------------------------
    # Typed Getters / Setters
    # ------------------------------------------------------------------
    def get_sound_folder(self) -> str:
        with self._lock:
            return str(self._data.get("sound_folder", ""))

    def set_sound_folder(self, folder: str) -> None:
        with self._lock:
            self._data["sound_folder"] = str(folder)
            self.save()

    def get_output_device(self, output_num: int) -> dict[str, str]:
        key = f"output_{output_num}"
        with self._lock:
            return dict(self._data[key]["device"])

    def set_output_device(self, output_num: int, name: str, hostapi: str) -> None:
        key = f"output_{output_num}"
        with self._lock:
            self._data[key]["device"] = {"name": name, "hostapi": hostapi}
            self.save()

    def get_output_volume(self, output_num: int) -> float:
        key = f"output_{output_num}"
        with self._lock:
            return float(self._data[key]["volume"])

    def set_output_volume(self, output_num: int, volume: float, persist: bool = True) -> None:
        key = f"output_{output_num}"
        clamped = max(0.0, min(1.5, float(volume)))
        with self._lock:
            self._data[key]["volume"] = round(clamped, 4)
            if persist:
                self.save()

    def get_stop_all_hotkey(self) -> str:
        with self._lock:
            return str(self._data.get("stop_all_hotkey", ""))

    def set_stop_all_hotkey(self, hotkey: str) -> None:
        with self._lock:
            self._data["stop_all_hotkey"] = str(hotkey)
            self.save()

    def get_quick_popup_hotkey(self) -> str:
        with self._lock:
            return str(self._data.get("quick_popup_hotkey", ""))

    def set_quick_popup_hotkey(self, hotkey: str) -> None:
        with self._lock:
            self._data["quick_popup_hotkey"] = str(hotkey)
            self.save()

    def get_clip_settings(self, filename: str) -> dict[str, Any]:
        with self._lock:
            entry = self._data["clips"].get(filename)
            if entry is None:
                return {"hotkey": "", "volume": 1.0}
            return {"hotkey": str(entry.get("hotkey", "")), "volume": float(entry.get("volume", 1.0))}

    def set_clip_hotkey(self, filename: str, hotkey: str) -> None:
        with self._lock:
            clips = self._data["clips"]
            entry = clips.setdefault(filename, {"hotkey": "", "volume": 1.0})
            entry["hotkey"] = str(hotkey)
            self.save()

    def set_clip_volume(self, filename: str, volume: float, persist: bool = True) -> None:
        clamped = max(0.0, min(2.0, float(volume)))
        with self._lock:
            clips = self._data["clips"]
            entry = clips.setdefault(filename, {"hotkey": "", "volume": 1.0})
            entry["volume"] = round(clamped, 4)
            if persist:
                self.save()

    def get_all_clip_hotkeys(self) -> dict[str, str]:
        """Return {filename: hotkey} for all clips with non-empty hotkeys."""
        with self._lock:
            return {
                fname: str(entry.get("hotkey", ""))
                for fname, entry in self._data["clips"].items()
                if entry.get("hotkey")
            }

    def find_hotkey_owner(self, hotkey: str) -> Optional[str]:
        """Return the owner label ('STOP_ALL', 'QUICK_POPUP', or filename) if a hotkey is already bound."""
        if not hotkey:
            return None
        with self._lock:
            if self._data.get("stop_all_hotkey") == hotkey:
                return "STOP_ALL"
            if self._data.get("quick_popup_hotkey") == hotkey:
                return "QUICK_POPUP"
            for fname, entry in self._data["clips"].items():
                if entry.get("hotkey") == hotkey:
                    return fname
        return None
