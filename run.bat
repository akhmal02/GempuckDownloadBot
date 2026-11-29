@echo off
setlocal

if not exist ".env" (
    echo [ERROR] .env file not found!
    echo Copy .env.example to .env and paste your TELEGRAM_BOT_TOKEN from @BotFather.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating Python 3.12 virtual environment...
    py -3.12 -m venv .venv
    .venv\Scripts\python.exe -m pip install --upgrade pip
    .venv\Scripts\python.exe -m pip install -r requirements-dev.txt
)

echo Starting Media Saver Bot...
.venv\Scripts\python.exe -m bot
pause
