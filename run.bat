@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m wechat_exporter %*
    goto :done
)
where python >nul 2>nul
if %errorlevel%==0 (
    python -m wechat_exporter %*
    goto :done
)
where py >nul 2>nul
if %errorlevel%==0 (
    py -3 -m wechat_exporter %*
    goto :done
)
echo [ERROR] Python 3.10+ not found. Please install Python or create .venv first.
pause
exit /b 1

:done
if errorlevel 1 (
    echo.
    echo [ERROR] Failed to launch WeChat Chat Exporter.
    pause
)
