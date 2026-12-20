@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"
python --version >nul 2>&1
if errorlevel 1 (
    echo [FEHLER] Python nicht gefunden!
    pause
    exit /b 1
)

set "PROJECT_ROOT=%CD%"
set "PYTHONPATH=%PROJECT_ROOT%\src"
set "PYGAME_HIDE_SUPPORT_PROMPT=1"
set "SCANNER=%PROJECT_ROOT%\..\..\_tools\build_exclude_scanner.py"
set "DIST_DIR=C:\_Local_DEV\codex-safe-start\bin"
set "WORK_DIR=C:\_Local_DEV\codex_build\safe-start-for-codex"
set "SPEC_DIR=C:\_Local_DEV\codex_build\safe-start-for-codex-spec"

if not exist "%SCANNER%" set "SCANNER=%USERPROFILE%\OneDrive\.TOPICS\.SOFTWARE\_tools\build_exclude_scanner.py"
if not exist "%SCANNER%" exit /b 1
if defined SAFE_BUILD_ROOT (
    set "DIST_DIR=%SAFE_BUILD_ROOT%\dist"
    set "WORK_DIR=%SAFE_BUILD_ROOT%\work"
    set "SPEC_DIR=%SAFE_BUILD_ROOT%\spec"
)
python -m compileall -q src tests
if errorlevel 1 pause & exit /b 1

REM Keep the build isolated from unrelated projects that may be present in the parent shell.
set "PYTHONPATH=%PROJECT_ROOT%\src"

set "LOCAL_WHEELS="
if defined CODEX_COMPAT_WHEELS set LOCAL_WHEELS=--add-data "%CODEX_COMPAT_WHEELS%;compat_wheels"
set "EXCLUDES="
if exist "%SCANNER%" (
  for /f "delims=" %%E in ('python "%SCANNER%" --project "%PROJECT_ROOT%" --emit pyinstaller') do set "EXCLUDES=%%E"
  echo [build] Auto-Excludes: !EXCLUDES!
)

if not "%SAFE_PREPARED_ENV%"=="1" python -m pip install --upgrade "pyinstaller>=6.0" "pillow>=12.2.0" "pystray>=0.19"
if errorlevel 1 pause & exit /b 1

python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name CodexSafeStart ^
  --icon "%PROJECT_ROOT%\assets\codex_safe_start.ico" ^
  --add-data "%PROJECT_ROOT%\assets\codex_safe_start.ico;." ^
  --paths "%PROJECT_ROOT%\src" ^
  --hidden-import safe_start_for_codex.cli ^
  --hidden-import zombie_killer_tray.killer ^
  --collect-submodules pystray ^
  --collect-submodules PIL ^
  --hidden-import pystray._win32 ^
  %LOCAL_WHEELS% ^
  %EXCLUDES% ^
  --distpath "%DIST_DIR%" ^
  --workpath "%WORK_DIR%" ^
  --specpath "%SPEC_DIR%" ^
  "%PROJECT_ROOT%\src\safe_start_for_codex\tray_app.py"

if errorlevel 1 pause & exit /b 1
echo EXE erstellt: %DIST_DIR%\CodexSafeStart.exe
