#!/bin/sh
cd "$(dirname "$0")"
if ! python3 -c "import dotenv, asyncpg, telegram, telethon" 2>/dev/null; then
  echo "Menginstall dependency dulu, sekali saja..."
  python3 -m pip install -r requirements.txt || exit 1
fi
if [ ! -f .env ]; then
  echo ".env belum ada, menjalankan setup dulu..."
  python3 scripts/setup_teleku.py || { echo "Setup belum selesai, bot tidak dijalankan."; exit 1; }
fi
exec python3 main_pro.py
