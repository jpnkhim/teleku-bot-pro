@echo off
cd /d %~dp0
python -c "import dotenv, asyncpg, telegram, telethon" 2>nul
if errorlevel 1 (
  echo Menginstall dependency dulu, sekali saja...
  python -m pip install -r requirements.txt
  if errorlevel 1 (
    echo Install gagal. Pastikan Python terinstall dari python.org dan centang "Add to PATH".
    pause
    exit /b 1
  )
)
if not exist .env (
  echo .env belum ada, menjalankan setup dulu...
  python scripts\setup_teleku.py
  if errorlevel 1 (
    echo Setup belum selesai, bot tidak dijalankan.
    pause
    exit /b 1
  )
)
python main_pro.py
pause
