@echo off
cd /d "%~dp0"
echo Generando icono y compilando AsteriaTracker.exe...
".\.venv\Scripts\python.exe" -c "from asteria.icon_gen import ensure_assets_icons; ensure_assets_icons('web/assets', force=True)"
if errorlevel 1 exit /b 1
".\.venv\Scripts\python.exe" -m PyInstaller --clean --noconfirm AsteriaTracker.spec
if errorlevel 1 exit /b 1
".\.venv\Scripts\python.exe" -c "import ctypes; from pathlib import Path; exe = str(Path('dist/AsteriaTracker.exe').resolve()); s = ctypes.windll.shell32; s.SHChangeNotify(0x00002000, 0x0005, exe, None); s.SHChangeNotify(0x08000000, 0x0000, None, None)"
if exist "%SystemRoot%\System32\ie4uinit.exe" "%SystemRoot%\System32\ie4uinit.exe" -show >nul 2>&1
echo Listo: dist\AsteriaTracker.exe
