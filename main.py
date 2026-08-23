"""
main.py - Entry point for TeleKu Bot (Koyeb Free Web Service Ready)
- Production-grade HTTP /health and / endpoint on 0.0.0.0:$PORT
- Singleton lock to prevent duplicate polling instances
- Clean SIGTERM/SIGINT signal handling for graceful shutdown
- Comprehensive feature orchestration (Kirim, File TXT, OTP, Join, Accounts, Automation, Scheduler, Export)
"""
from __future__ import annotations
import os
import sys
import time
import json
import signal
import socket
import logging
import threading
import http.server
import socketserver
from datetime import datetime, timezone

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)
logger = logging.getLogger("telekubot")

from botaku.config import BOT_TOKEN, MONGO_URL, ADMIN_USER_IDS, BASE_DIR
from botaku.database import init_database

_HTTPD_SERVER = None
_RUNNING_APP = None

def check_port_in_use(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.5)
    try:
        s.connect(("127.0.0.1", port))
        s.close()
        return True
    except Exception:
        return False

class HealthHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        status_payload = {
            "status": "healthy",
            "service": "teleku-bot",
            "environment": "koyeb-free",
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
        body = json.dumps(status_payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()

    def log_message(self, format, *args):
        # Suppress noisy health probe logs
        pass

def start_health_check_server():
    global _HTTPD_SERVER
    port = int(os.getenv("PORT", "8000"))
    if check_port_in_use(port):
        logger.info(f"ℹ️ Port {port} already in use, health server active")
        return

    def _run():
        global _HTTPD_SERVER
        try:
            socketserver.TCPServer.allow_reuse_address = True
            with socketserver.TCPServer(("0.0.0.0", port), HealthHandler) as httpd:
                _HTTPD_SERVER = httpd
                logger.info(f"🚀 Health check server listening on 0.0.0.0:{port} (GET /health, GET /)")
                httpd.serve_forever()
        except OSError as e:
            if e.errno == 98:
                logger.info(f"Port {port} in use, skipping duplicate listener")
            else:
                logger.warning(f"Health server warning: {e}")

    t = threading.Thread(target=_run, daemon=True, name="health-server")
    t.start()

try:
    import fcntl
    HAS_FCNTL = True
except ImportError:
    HAS_FCNTL = False

def acquire_singleton_lock():
    if not HAS_FCNTL:
        return None
    try:
        lock_file = open("/tmp/teleku_bot.lock", "w")
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock_file.write(str(os.getpid()))
        lock_file.flush()
        logger.info("✅ Singleton process lock acquired")
        return lock_file
    except (IOError, OSError):
        logger.error("❌ Another bot instance is already running; terminating to prevent Conflict")
        sys.exit(1)

def register_signal_handlers():
    def _shutdown(signum, frame):
        logger.info(f"🛑 Received signal {signum}, initiating graceful shutdown...")
        global _HTTPD_SERVER
        if _HTTPD_SERVER:
            try:
                _HTTPD_SERVER.shutdown()
            except Exception:
                pass
        sys.exit(0)

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

def main():
    register_signal_handlers()

    # 1. Start health check server FIRST so Koyeb / Cloud health probes succeed immediately
    start_health_check_server()

    logger.info("=" * 60)
    logger.info("🚀 Starting TeleKu Bot — Koyeb Free Web Service Production Engine")
    logger.info("=" * 60)
    logger.info(f"• BASE_DIR: {BASE_DIR}")
    logger.info(f"• PORT: {os.getenv('PORT', '8000')}")
    logger.info(f"• ADMIN_USER_IDS count: {len(ADMIN_USER_IDS)}")
    logger.info("• Core Features: Kirim Pesan, Kirim Cepat, File TXT, OTP, Bulk Join, Kelola Akun, Automation Engine, Scheduler, JSON Export")
    logger.info("=" * 60)

    global _singleton_lock
    _singleton_lock = acquire_singleton_lock()

    # 2. Database connection with retry loop
    client = None
    retry_count = 0
    max_retries = 5
    while client is None and retry_count < max_retries:
        retry_count += 1
        client, db, collection = init_database()
        if client is None:
            logger.warning(f"⚠️ Database connection attempt {retry_count}/{max_retries} failed. Retrying in 3 seconds...")
            time.sleep(3)

    if client is None:
        logger.error("❌ Database initialization failed. Please check MONGODB_URI environment variable on Koyeb / Host.")
        # If in container, keep health server alive so logs can be inspected without crash loop
        time.sleep(30)
        sys.exit(1)

    from botaku.bot import build_application
    app = build_application()
    logger.info("✅ Telegram Bot initialized successfully with PTB 20.x ApplicationBuilder")

    # Start long polling with automatic update clearing and rate limiting protection
    app.run_polling(
        drop_pending_updates=True,
        allowed_updates=["message", "callback_query"],
        poll_interval=1.0,
        close_loop=False
    )

if __name__ == "__main__":
    main()
