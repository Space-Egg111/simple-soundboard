@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment in .venv...
    python -m venv .venv
    if errorlevel 1 (
        echo Failed to create .venv. Make sure Python 3.10+ is on PATH.
        goto :fail
    )
)

call ".venv\Scripts\activate.bat"
if errorlevel 1 (
    echo Failed to activate .venv.
    goto :fail
)

echo Installing/verifying dependencies from requirements.txt...
python -m pip install --upgrade pip
pip install -r requirements.txt
if errorlevel 1 (
    echo Dependency installation failed.
    goto :fail
)

echo Building standalone Soundboard.exe...
pyinstaller --noconfirm --onefile --windowed --name "Soundboard" ^
  --collect-all customtkinter ^
  --collect-all sounddevice ^
  --collect-all soundfile ^
  --hidden-import pynput.keyboard._win32 ^
  --hidden-import pynput.mouse._win32 ^
  --hidden-import pystray._win32 ^
  --hidden-import PIL._tkinter_finder ^
  main.py

if errorlevel 1 (
    echo PyInstaller build failed.
    goto :fail
)

echo.
echo Build complete: "%~dp0dist\Soundboard.exe"
echo %CMDCMDLINE% | find /i "/c" >nul && pause
exit /b 0

:fail
echo %CMDCMDLINE% | find /i "/c" >nul && pause
exit /b 1
