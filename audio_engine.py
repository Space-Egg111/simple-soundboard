"""Core dual-output real-time audio engine for the Soundboard application."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import logging
from pathlib import Path
import shutil
import subprocess
import threading
from typing import Callable, Optional

import numpy as np
from scipy.signal import resample_poly
import sounddevice as sd
import soundfile as sf

logger = logging.getLogger(__name__)

TARGET_SAMPLE_RATE = 48000
TARGET_CHANNELS = 2
BLOCKSIZE = 512  # 512 / 48000 = 10.67 ms (< 20 ms kill-switch latency)
MAX_POLYPHONY = 64
SUPPORTED_EXTENSIONS = {".wav", ".mp3", ".ogg", ".flac"}

_HOSTAPI_PRIORITY = {
    "Windows WASAPI": 0,
    "Windows DirectSound": 1,
    "MME": 2,
    "Windows WDM-KS": 3,
}


@dataclass(frozen=True)
class AudioDeviceInfo:
    """Represents a physical or virtual audio output endpoint."""

    index: int
    name: str
    hostapi: str
    max_channels: int
    default_samplerate: float

    @property
    def label(self) -> str:
        clean_name = " ".join(self.name.split())
        return f"{clean_name} [{self.hostapi}]"

    def to_spec(self) -> dict[str, str]:
        return {"name": self.name, "hostapi": self.hostapi}


@dataclass
class ActiveVoice:
    """Single overlapping playback instance with independent cursors per output stream."""

    filename: str
    data: np.ndarray  # (N, 2) float32 contiguous
    gain: float
    pos_1: int = 0
    pos_2: int = 0


class AudioEngine:
    """Dual simultaneous 48kHz stereo OutputStream mixer with zero-latency voice cache."""

    def __init__(self) -> None:
        self._voices_lock = threading.Lock()
        self._stream_lock = threading.Lock()
        self._cache_lock = threading.Lock()

        self._voices: list[ActiveVoice] = []
        self._cache: dict[str, np.ndarray] = {}
        self._file_paths: dict[str, Path] = {}

        self._stream_1: Optional[sd.OutputStream] = None
        self._stream_2: Optional[sd.OutputStream] = None
        self._device_1: Optional[AudioDeviceInfo] = None
        self._device_2: Optional[AudioDeviceInfo] = None

        self._volume_1: float = 1.0
        self._volume_2: float = 1.0

        self._preload_generation: int = 0

    # ------------------------------------------------------------------
    # Device discovery & matching
    # ------------------------------------------------------------------
    @staticmethod
    def list_output_devices() -> list[AudioDeviceInfo]:
        """Return stereo-capable output devices sorted by host API reliability."""
        try:
            hostapis = sd.query_hostapis()
            devices = sd.query_devices()
        except Exception as exc:
            logger.error("Failed to query audio devices: %s", exc)
            return []

        result: list[AudioDeviceInfo] = []
        for idx, dev in enumerate(devices):
            max_ch = int(dev.get("max_output_channels", 0))
            if max_ch < TARGET_CHANNELS:
                continue
            hostapi_idx = int(dev.get("hostapi", 0))
            hostapi_name = (
                str(hostapis[hostapi_idx].get("name", "Unknown"))
                if 0 <= hostapi_idx < len(hostapis)
                else "Unknown"
            )
            result.append(
                AudioDeviceInfo(
                    index=idx,
                    name=str(dev.get("name", f"Device {idx}")),
                    hostapi=hostapi_name,
                    max_channels=max_ch,
                    default_samplerate=float(dev.get("default_samplerate", TARGET_SAMPLE_RATE)),
                )
            )

        result.sort(
            key=lambda d: (
                _HOSTAPI_PRIORITY.get(d.hostapi, 99),
                d.name.lower(),
            )
        )
        return result

    @staticmethod
    def match_device(
        spec: Optional[dict[str, str]],
        devices: Optional[list[AudioDeviceInfo]] = None,
    ) -> Optional[AudioDeviceInfo]:
        """Match a saved {name, hostapi} spec cleanly against current devices."""
        if not spec:
            return None
        target_name = str(spec.get("name", "")).strip()
        target_api = str(spec.get("hostapi", "")).strip()
        if not target_name:
            return None

        if devices is None:
            devices = AudioEngine.list_output_devices()

        # 1. Exact name + hostapi match
        for dev in devices:
            if dev.name == target_name and dev.hostapi == target_api:
                return dev

        # 2. Fallback: exact name across any hostapi (already sorted by priority)
        for dev in devices:
            if dev.name == target_name:
                return dev

        return None

    # ------------------------------------------------------------------
    # Volume & Stream management
    # ------------------------------------------------------------------
    def set_volume(self, output_num: int, volume: float) -> None:
        clamped = max(0.0, min(1.5, float(volume)))
        if output_num == 1:
            self._volume_1 = clamped
        elif output_num == 2:
            self._volume_2 = clamped

    def get_volume(self, output_num: int) -> float:
        return self._volume_1 if output_num == 1 else self._volume_2

    def get_active_device(self, output_num: int) -> Optional[AudioDeviceInfo]:
        return self._device_1 if output_num == 1 else self._device_2

    def open_output(
        self,
        output_num: int,
        device: Optional[AudioDeviceInfo],
    ) -> tuple[bool, str]:
        """Open (or close when device is None) Output 1 or Output 2 stream."""
        if output_num not in (1, 2):
            raise ValueError(f"Invalid output_num: {output_num}")

        with self._stream_lock:
            self._close_output_locked(output_num)

            if device is None:
                return True, ""

            callback = self._make_callback(output_num)
            stream: Optional[sd.OutputStream] = None
            last_error = ""

            for bsize in (BLOCKSIZE, 0):
                try:
                    stream = sd.OutputStream(
                        device=device.index,
                        samplerate=TARGET_SAMPLE_RATE,
                        channels=TARGET_CHANNELS,
                        dtype="float32",
                        blocksize=bsize,
                        latency="low",
                        callback=callback,
                    )
                    stream.start()
                    break
                except Exception as exc:
                    last_error = str(exc)
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
                        stream = None

            if stream is None:
                logger.warning(
                    "Could not open Output %d (%s): %s",
                    output_num,
                    device.label,
                    last_error,
                )
                return False, last_error

            if output_num == 1:
                self._stream_1 = stream
                self._device_1 = device
            else:
                self._stream_2 = stream
                self._device_2 = device

            logger.info("Opened Output %d -> %s", output_num, device.label)
            return True, ""

    def _close_output_locked(self, output_num: int) -> None:
        stream = self._stream_1 if output_num == 1 else self._stream_2
        if output_num == 1:
            self._stream_1 = None
            self._device_1 = None
        else:
            self._stream_2 = None
            self._device_2 = None

        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass

        # If both streams are now closed, clear any pending voices
        if self._stream_1 is None and self._stream_2 is None:
            with self._voices_lock:
                self._voices.clear()

    def shutdown(self) -> None:
        """Stop all audio and close both output streams cleanly."""
        self.stop_all()
        with self._stream_lock:
            self._close_output_locked(1)
            self._close_output_locked(2)

    # ------------------------------------------------------------------
    # Real-time audio callback
    # ------------------------------------------------------------------
    def _make_callback(self, stream_num: int) -> Callable:
        def callback(
            outdata: np.ndarray,
            frames: int,
            _time_info,
            _status,
        ) -> None:
            mix = np.zeros((frames, TARGET_CHANNELS), dtype=np.float32)

            with self._voices_lock:
                if self._voices:
                    s1_active = self._stream_1 is not None
                    s2_active = self._stream_2 is not None
                    surviving: list[ActiveVoice] = []

                    for voice in self._voices:
                        data = voice.data
                        total = data.shape[0]
                        pos = voice.pos_1 if stream_num == 1 else voice.pos_2

                        if pos < total:
                            avail = min(frames, total - pos)
                            mix[:avail] += data[pos : pos + avail] * voice.gain
                            new_pos = pos + avail
                            if stream_num == 1:
                                voice.pos_1 = new_pos
                            else:
                                voice.pos_2 = new_pos

                        done_1 = (not s1_active) or (voice.pos_1 >= total)
                        done_2 = (not s2_active) or (voice.pos_2 >= total)
                        if not (done_1 and done_2):
                            surviving.append(voice)

                    self._voices = surviving

            vol = self._volume_1 if stream_num == 1 else self._volume_2
            if vol <= 0.0:
                outdata.fill(0.0)
                return

            mix *= vol
            np.tanh(mix, out=outdata)

        return callback

    # ------------------------------------------------------------------
    # Playback & kill switch
    # ------------------------------------------------------------------
    def play(self, filename: str, clip_gain: float = 1.0) -> bool:
        """Spawn a new overlapping voice for the given clip filename."""
        data = self._get_or_load(filename)
        if data is None or data.shape[0] == 0:
            return False

        # If neither stream is open, don't accumulate orphaned voices
        if self._stream_1 is None and self._stream_2 is None:
            return False

        gain = max(0.0, min(2.0, float(clip_gain)))
        voice = ActiveVoice(filename=filename, data=data, gain=gain)

        with self._voices_lock:
            if len(self._voices) >= MAX_POLYPHONY:
                self._voices.pop(0)
            self._voices.append(voice)
        return True

    def stop_sound(self, filename: str) -> None:
        """Immediately stop all active instances of a specific sound clip."""
        with self._voices_lock:
            self._voices = [v for v in self._voices if v.filename != filename]

    def stop_all(self) -> None:
        """Instant kill switch: clears all active playback voices immediately."""
        with self._voices_lock:
            self._voices.clear()

    def get_active_filenames(self) -> set[str]:
        with self._voices_lock:
            return {v.filename for v in self._voices}

    # ------------------------------------------------------------------
    # Audio decoding, resampling & memory cache
    # ------------------------------------------------------------------
    def scan_and_preload_folder(
        self,
        folder: Path,
        on_done: Optional[Callable[[list[str]], None]] = None,
    ) -> list[str]:
        """Scan a flat folder for audio files, clear stale cache, and preload in background."""
        if not folder or not folder.is_dir():
            with self._cache_lock:
                self._file_paths.clear()
                self._cache.clear()
            if on_done:
                on_done([])
            return []

        files = sorted(
            (
                p
                for p in folder.iterdir()
                if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
            ),
            key=lambda p: p.name.lower(),
        )
        filenames = [p.name for p in files]

        with self._cache_lock:
            self._preload_generation += 1
            generation = self._preload_generation
            self._file_paths = {p.name: p for p in files}
            # Drop deleted files from cache, keep existing decoded arrays if path still exists
            self._cache = {k: v for k, v in self._cache.items() if k in self._file_paths}

        def _worker() -> None:
            for p in files:
                with self._cache_lock:
                    if generation != self._preload_generation:
                        return
                    if p.name in self._cache:
                        continue
                arr = self._decode_and_resample(p)
                if arr is not None:
                    with self._cache_lock:
                        if generation != self._preload_generation:
                            return
                        self._cache[p.name] = arr
            if on_done:
                on_done(filenames)

        threading.Thread(target=_worker, name="AudioPreloader", daemon=True).start()
        return filenames

    def invalidate_cache(self) -> None:
        with self._cache_lock:
            self._cache.clear()

    def _get_or_load(self, filename: str) -> Optional[np.ndarray]:
        with self._cache_lock:
            cached = self._cache.get(filename)
            if cached is not None:
                return cached
            path = self._file_paths.get(filename)

        if path is None or not path.is_file():
            return None

        arr = self._decode_and_resample(path)
        if arr is not None:
            with self._cache_lock:
                self._cache[filename] = arr
        return arr

    @staticmethod
    def _decode_and_resample(filepath: Path) -> Optional[np.ndarray]:
        """Decode WAV/MP3/OGG/FLAC into stereo 48kHz float32 NumPy array."""
        data: Optional[np.ndarray] = None
        sr: int = TARGET_SAMPLE_RATE

        try:
            raw, file_sr = sf.read(str(filepath), dtype="float32", always_2d=True)
            data = raw
            sr = int(file_sr)
        except Exception as sf_err:
            logger.debug("soundfile failed on %s (%s); trying fallback", filepath.name, sf_err)
            data, sr = AudioEngine._decode_fallback(filepath)

        if data is None or data.size == 0 or sr <= 0:
            logger.warning("Could not decode audio file: %s", filepath)
            return None

        # Normalize to 2 channels (stereo)
        if data.ndim == 1:
            data = np.column_stack((data, data))
        elif data.shape[1] == 1:
            data = np.repeat(data, 2, axis=1)
        elif data.shape[1] > TARGET_CHANNELS:
            data = data[:, :TARGET_CHANNELS]

        # Resample to 48000 Hz using polyphase filtering
        if sr != TARGET_SAMPLE_RATE:
            ratio = Fraction(TARGET_SAMPLE_RATE, sr).limit_denominator(500)
            data = resample_poly(data, ratio.numerator, ratio.denominator, axis=0)

        return np.ascontiguousarray(data, dtype=np.float32)

    @staticmethod
    def _decode_fallback(filepath: Path) -> tuple[Optional[np.ndarray], int]:
        """Fallback decoder using ffmpeg (if installed) or scipy wavfile."""
        ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin:
            try:
                proc = subprocess.run(
                    [
                        ffmpeg_bin,
                        "-v",
                        "error",
                        "-i",
                        str(filepath),
                        "-f",
                        "f32le",
                        "-acodec",
                        "pcm_f32le",
                        "-ar",
                        str(TARGET_SAMPLE_RATE),
                        "-ac",
                        str(TARGET_CHANNELS),
                        "pipe:1",
                    ],
                    capture_output=True,
                    check=True,
                )
                if proc.stdout:
                    arr = np.frombuffer(proc.stdout, dtype=np.float32)
                    frames = len(arr) // TARGET_CHANNELS
                    if frames > 0:
                        return arr[: frames * TARGET_CHANNELS].reshape((frames, TARGET_CHANNELS)), TARGET_SAMPLE_RATE
            except Exception as exc:
                logger.debug("ffmpeg fallback failed on %s: %s", filepath.name, exc)

        if filepath.suffix.lower() == ".wav":
            try:
                from scipy.io import wavfile

                sr, arr = wavfile.read(str(filepath))
                if arr.dtype.kind in ("i", "u"):
                    info = np.iinfo(arr.dtype)
                    if arr.dtype.kind == "u":
                        arr = (arr.astype(np.float32) - (info.max + 1) / 2.0) / ((info.max + 1) / 2.0)
                    else:
                        arr = arr.astype(np.float32) / float(max(abs(info.min), info.max))
                else:
                    arr = arr.astype(np.float32, copy=False)
                if arr.ndim == 1:
                    arr = np.column_stack((arr, arr))
                return arr, int(sr)
            except Exception as exc:
                logger.debug("scipy wavfile fallback failed on %s: %s", filepath.name, exc)

        return None, 0
