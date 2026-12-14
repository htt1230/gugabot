@echo off
setlocal

pushd "%~dp0" || goto :directory_error
set "VENV_PYTHON=.venv\Scripts\python.exe"
if not exist "%VENV_PYTHON%" set "VENV_PYTHON=%USERPROFILE%\.venv\Scripts\python.exe"
if not exist "%VENV_PYTHON%" goto :missing_venv

"%VENV_PYTHON%" musebot.py run
set "BOT_EXIT_CODE=%ERRORLEVEL%"
popd
if "%BOT_EXIT_CODE%"=="0" exit /b 0

echo.
echo MuseBot exited with code %BOT_EXIT_CODE%.
pause
exit /b %BOT_EXIT_CODE%

:missing_venv
echo Python virtual environment not found. Run the Windows setup in README.md.
popd
pause
exit /b 1

:directory_error
echo Could not open the MuseBot project directory.
pause
exit /b 1
