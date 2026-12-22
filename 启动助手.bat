@echo off
cd /d "%~dp0"
echo Starting ECUST Course Helper...
python -c "import playwright" >nul 2>nul
if errorlevel 1 (
    echo playwright not found, installing now...
    python -m pip install -r requirements.txt
    if errorlevel 1 (
        echo Default PyPI failed, retrying with Tsinghua mirror...
        python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
    )
    if errorlevel 1 (
        echo.
        echo [ERROR] Failed to install playwright.
        pause
        exit /b 1
    )
)
python main.py
if errorlevel 1 (
    echo.
    echo [ERROR] Program exited abnormally. See message above.
    pause
)
