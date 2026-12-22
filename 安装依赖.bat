@echo off
cd /d "%~dp0"
echo ======================================================
echo   ECUST Course Helper - Install Dependencies
echo ======================================================
echo.
echo [1/1] Installing playwright (uses your local Chrome)...
echo.
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo Default PyPI failed, retrying with Tsinghua mirror...
    python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
)
if errorlevel 1 (
    echo.
    echo [ERROR] Installation failed. Please check network or pip.
    pause
    exit /b 1
)
echo.
echo [OK] Dependencies installed! Now double-click the launcher.
pause
