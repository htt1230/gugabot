@echo off
setlocal

pushd "%~dp0" || goto :directory_error
set "VENV_PYTHON=.venv\Scripts\python.exe"
if not exist "%VENV_PYTHON%" set "VENV_PYTHON=%USERPROFILE%\.venv\Scripts\python.exe"
if not exist "%VENV_PYTHON%" goto :missing_venv

"%VENV_PYTHON%" -c "from discord import app_commands; from dotenv import load_dotenv; from PIL import AvifImagePlugin, Image; from playwright.async_api import async_playwright" >nul 2>&1
if errorlevel 1 (
    echo Installing Python dependencies...
    "%VENV_PYTHON%" -m pip install -r requirements.txt
    if errorlevel 1 goto :setup_failed
)

"%VENV_PYTHON%" -c "from pathlib import Path; from playwright.sync_api import sync_playwright; playwright = sync_playwright().start(); installed = Path(playwright.chromium.executable_path).is_file(); playwright.stop(); raise SystemExit(0 if installed else 1)" >nul 2>&1
if errorlevel 1 (
    echo Installing Chromium...
    "%VENV_PYTHON%" -m playwright install chromium
    if errorlevel 1 goto :setup_failed
)

if /i "%~1"=="send-image" (
    "%VENV_PYTHON%" musebot.py send-image "%~2"
) else (
    "%VENV_PYTHON%" musebot.py run
)
set "BOT_EXIT_CODE=%ERRORLEVEL%"
popd
if "%BOT_EXIT_CODE%"=="0" exit /b 0

echo.
echo MuseBot exited with code %BOT_EXIT_CODE%.
pause
exit /b %BOT_EXIT_CODE%

:setup_failed
echo.
echo MuseBot setup failed. Check the error above.
popd
pause
exit /b 1

:missing_venv
echo Python virtual environment not found. Run the Windows setup in README.md.
popd
pause
exit /b 1

:directory_error
echo Could not open the MuseBot project directory.
pause
exit /b 1
