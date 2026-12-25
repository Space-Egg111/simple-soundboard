# Soundboard (Local Desktop Soundboard)

A lightweight, rock-solid local desktop soundboard for Windows built in Python (`CustomTkinter` + `sounddevice` + `soundfile` + `numpy` + `scipy` + `pynput` + `pystray`) as a clean replacement for Soundux—focused on zero config-reset bugs, dual independent audio outputs, and instant overlapping playback.

## Features

- **Dual Simultaneous 48 kHz Stereo Outputs:**
  - **Output 1 (Monitor / Headphones):** Local monitoring with independent `0%–150%` master volume.
  - **Output 2 (Virtual Cable / VoiceMeeter Input):** Direct routing into VoiceMeeter or VB-Cable with independent `0%–150%` master volume.
- **Overlapping / Spam Playback & Soft-Clipping:** Every trigger spawns an independent voice cursor so rapid key presses stack cleanly without cutting off previous instances, summed through `np.tanh` soft-clipping.
- **Instant Kill Switch (`STOP ALL`):** Clears all active voices in under one audio buffer (`512` frames ≈ `10.7 ms` at `48000 Hz`).
- **Smart Audio Loader & Memory Cache:** Decodes `.wav`, `.mp3`, `.ogg`, and `.flac` via `soundfile` (with `ffmpeg` / `scipy` fallback), normalizes mono/multichannel to stereo, polyphase-resamples to `48000 Hz` via `scipy.signal.resample_poly`, and caches arrays in RAM for zero-latency triggering.
- **Zero-Reset Config Persistence (`config.json`):** Writes to `config.json.tmp`, flushes and `fsync`s to disk, validates JSON integrity, copies the previous valid `config.json` to `config.json.bak`, and atomically swaps via `os.replace()`. Missing or corrupted configs automatically recover from `config.json.bak`.
- **Resilient Device Matching:** Matches audio devices by `name + hostapi` (e.g., `Windows WASAPI`) instead of shifting PortAudio integer indices, preserving saved selections if a device is temporarily unplugged.
- **Global Hotkeys & Capture Modal:** Background `pynput` listener supporting combinations (`Ctrl+Alt+1`, `F9`, `Numpad` keys, etc.) and a live "Record Hotkey" modal—works in fullscreen/borderless games.
- **System Tray:** Closing the window minimizes to the system tray (`Show`, `Stop All Sounds`, `Quit`) so global hotkeys remain active.

## Project Structure

- `main.py` — Application entry point
- `audio_engine.py` — Dual-stream 48 kHz stereo mixer, resampler, and memory cache
- `config_manager.py` — Atomic config persistence and `.bak` auto-recovery
- `hotkey_manager.py` — Global keyboard hook listener, key normalizer, and capture mode
- `ui.py` — Dark-mode CustomTkinter UI with virtualized 60 FPS canvas grid, clip options popover, capture modal, and system tray
- `requirements.txt` — Python dependencies
- `build_exe.bat` — One-click Windows `.exe` builder via PyInstaller

## Installation & Setup

### 1. Create a virtual environment (recommended)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

### 2. Install dependencies

```powershell
pip install -r requirements.txt
```

### 3. Run the application

```powershell
python main.py
```

## Building a Standalone Windows `.exe`

Double-click `build_exe.bat` (or run `.\build_exe.bat` in a terminal). It will automatically create/activate `.venv`, install `requirements.txt`, and output a standalone console-free executable at `dist\Soundboard.exe`. Config files (`config.json` and `config.json.bak`) are saved directly next to `Soundboard.exe`.

## Usage Tips

1. **Audio Setup (VoiceMeeter):**
   - Set **Output 1** to your headphones/speakers (prefer `[Windows WASAPI]`).
   - Set **Output 2** to your VoiceMeeter input (e.g., `Voicemeeter AUX Input (VB-Audio Voicemeeter VAIO) [Windows WASAPI]`).
   - Adjust Output 1 vs Output 2 sliders independently so you can hear clips quietly while sending full volume into VoiceMeeter.
2. **Clips & Hotkeys:**
   - Click **Select Sound Folder** and pick a flat folder containing `.wav`, `.mp3`, `.ogg`, or `.flac` files.
   - Right-click any sound tile (or click its `⋮` button) to **Bind Hotkey**, adjust **Clip Gain (0%–200%)**, or **Stop This Sound**.
   - Click **Bind** next to **STOP ALL** (or right-click **STOP ALL**) to bind a global Kill Switch hotkey.
   - Press **`Ctrl+F`** anytime to jump straight to the search filter.
