@echo off
rem Builds AccessibleVideoEditor.exe from ave.py. Put this file in the same folder as ave.py.
cd /d "%~dp0"
echo Building Accessible Video Editor. This takes a few minutes.

python --version >nul 2>nul
if errorlevel 1 (
  echo Python was not found. Install Python from python.org, tick "Add python.exe to PATH", then run this again.
  pause
  exit /b 1
)

echo Installing the libraries the program needs...
python -m pip install --upgrade pip
python -m pip install wxPython accessible_output2 imageio-ffmpeg pyinstaller
if errorlevel 1 (
  echo Installing the libraries failed. Check your internet connection and try again.
  pause
  exit /b 1
)

echo Compiling...
python -m PyInstaller ave.py --noconfirm --clean --windowed --onefile --name AccessibleVideoEditor --collect-all accessible_output2 --collect-all imageio_ffmpeg
if errorlevel 1 (
  echo The build failed. Scroll up to see the error.
  pause
  exit /b 1
)

copy /y "dist\AccessibleVideoEditor.exe" "AccessibleVideoEditor.exe" >nul
echo.
echo Done. AccessibleVideoEditor.exe is now in this folder:
echo %~dp0
pause
