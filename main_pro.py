"""main_pro.py - Entry point TeleKu Pro (Fase 1 MVP multi-user + Supabase).

Terpisah dari legacy main.py. Fail-fast bila konfigurasi tidak lengkap,
health server sederhana di $PORT (GET /health dan /), koneksi repository
dibuka sebelum polling dan ditutup rapi saat shutdown.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

try:
    from botaku.pro.observability import METRICS, health_payload, setup_logging
    setup_logging(logging.INFO)
except Exception:  # pragma: no cover - fallback bila modul belum ada
    logging.basicConfig(level=logging.INFO)
    METRICS = None
    health_payload = None
logger = logging.getLogger("teleku.pro.main")

_HTTPD: ThreadingHTTPServer | None = None

# Konteks Mini App/API (Fase 4). Di-set configure_web_server() dari _run()
# setelah repo+config siap; handler membaca global saat request datang,
# jadi health server boleh start lebih dulu sebelum config termuat.
_REPO = None
_BOT_TOKEN = None
_API_LOOP = None  # event loop utama (asyncpg pool terikat loop ini)
_WEBAPP_DIR = Path(__file__).resolve().parent / "webapp"
handle_api = None  # lazy-import botaku.pro.webapi.handle_api; monkeypatchable
_MAX_API_BODY = 64 * 1024
_STATIC_FILES = {
    "/app": ("index.html", "text/html; charset=utf-8"),
    "/app/": ("index.html", "text/html; charset=utf-8"),
    "/app/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app/style.css": ("style.css", "text/css; charset=utf-8"),
}


def configure_web_server(repo=None, bot_token=None, webapp_dir=None, loop=None):
    """Set konteks /api + /app. Panggil ulang untuk update (mis. loop siap)."""
    global _REPO, _BOT_TOKEN, _API_LOOP, _WEBAPP_DIR
    if repo is not None:
        _REPO = repo
    if bot_token is not None:
        _BOT_TOKEN = bot_token
    if webapp_dir is not None:
        _WEBAPP_DIR = Path(webapp_dir)
    if loop is not None:
        _API_LOOP = loop


def _get_handle_api():
    global handle_api
    if handle_api is None:
        from botaku.pro.webapi import handle_api as _impl
        handle_api = _impl
    return handle_api


def _cfg(config, *names, default=None):
    for name in names:
        value = getattr(config, name, None)
        if value not in (None, ""):
            return value
    return default


class HealthHandler(BaseHTTPRequestHandler):
    def _send(self, status, body, content_type, head_only=False):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head_only and body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass  # klien putus di tengah respons

    def _send_json(self, status, payload, head_only=False):
        self._send(status, json.dumps(payload).encode("utf-8"),
                   "application/json; charset=utf-8", head_only)

    def _serve_static(self, path, head_only=False):
        filename, content_type = _STATIC_FILES[path]
        root = _WEBAPP_DIR.resolve()
        target = (root / filename).resolve()
        if root not in target.parents:  # jaga-jaga symlink/traversal
            self._send_json(400, {"status": "bad_path"}, head_only)
            return
        try:
            body = target.read_bytes()
        except OSError:
            self._send_json(404, {"status": "not_found"}, head_only)
            return
        self._send(200, body, content_type, head_only)

    def _serve_api(self, method, path, query_string):
        if _REPO is None or not _BOT_TOKEN:
            self._send_json(503, {"status": "api_not_configured"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._send_json(400, {"status": "bad_content_length"})
            return
        if length < 0:
            self._send_json(400, {"status": "bad_content_length"})
            return
        if length > _MAX_API_BODY:
            self._send_json(413, {"status": "body_too_large"})
            return
        body = self.rfile.read(length) if length else b""
        query = {k: v[0] for k, v in parse_qs(query_string).items()}
        headers = {}
        for key, value in self.headers.items():
            headers[key] = value
            headers.setdefault(key.lower(), value)
        if METRICS is not None:
            METRICS.inc("api_requests")
        try:
            impl = _get_handle_api()
            coro = impl(_REPO, _BOT_TOKEN, method, path, query, headers, body)
            loop = _API_LOOP
            if loop is not None and loop.is_running():
                # Pool asyncpg terikat loop utama: jalankan di sana.
                future = asyncio.run_coroutine_threadsafe(coro, loop)
                try:
                    status, payload = future.result(timeout=30)
                except TimeoutError:
                    future.cancel()  # jangan biarkan jalan di belakang 500
                    raise
            else:
                status, payload = asyncio.run(coro)
        except Exception as exc:
            logger.warning("API %s %s gagal: %s", method, path, type(exc).__name__)
            self._send_json(500, {"status": "internal_error"})
            return
        self._send_json(int(status), payload)

    def _handle(self, method, head_only=False):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if "\\" in path or "\x00" in path or ".." in path.split("/"):
            self._send_json(400, {"status": "bad_path"}, head_only)
            return
        if method == "GET" and path == "/health":
            if METRICS is not None:
                METRICS.inc("health_checks")
            payload = (health_payload(METRICS) if health_payload is not None else {
                "status": "healthy", "service": "teleku-pro",
                "uptime_seconds": 0, "metrics": {},
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })
            self._send_json(200, payload, head_only)
        elif method == "GET" and path == "/":
            self._send(200, b"TeleKu Pro OK\n",
                       "text/plain; charset=utf-8", head_only)
        elif method == "GET" and path in _STATIC_FILES:
            self._serve_static(path, head_only)
        elif path == "/api" or path.startswith("/api/"):
            if head_only:
                self._send_json(404, {"status": "not_found"}, head_only)
            else:
                self._serve_api(method, path, parsed.query)
        else:
            self._send_json(404, {"status": "not_found"}, head_only)

    def do_GET(self):  # noqa: N802 - nama dari BaseHTTPRequestHandler
        self._handle("GET")

    def do_POST(self):  # noqa: N802
        self._handle("POST")

    def do_HEAD(self):  # noqa: N802
        self._handle("GET", head_only=True)

    def log_message(self, format, *args):  # diamkan log probe
        pass


def start_health_server(port: int, repo=None, bot_token=None,
                        webapp_dir=None, loop=None) -> ThreadingHTTPServer | None:
    """Jalankan health+MiniApp server di thread daemon. None bila port terpakai."""
    global _HTTPD
    configure_web_server(repo=repo, bot_token=bot_token,
                         webapp_dir=webapp_dir, loop=loop)
    try:
        httpd = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
    except OSError as exc:
        logger.warning("Health server tidak jalan di port %s: %s", port, exc)
        return None
    _HTTPD = httpd
    threading.Thread(target=httpd.serve_forever, daemon=True,
                     name="health-server").start()
    logger.info("Health/MiniApp server listening on 0.0.0.0:%s (/health, /app, /api/*)", port)
    return httpd


def stop_health_server() -> None:
    global _HTTPD, _REPO, _BOT_TOKEN, _API_LOOP, _WEBAPP_DIR
    if _HTTPD is not None:
        try:
            _HTTPD.shutdown()
        except Exception:
            pass
        try:
            _HTTPD.server_close()
        except Exception:
            pass
        _HTTPD = None
    _REPO = None
    _BOT_TOKEN = None
    _API_LOOP = None
    _WEBAPP_DIR = Path(__file__).resolve().parent / "webapp"


def _build_repository(config, postgres_factory=None, multi_factory=None,
                      dual_factory=None):
    """Bangun repository sesuai config; log hanya jumlah pool, tanpa DSN.

    Split DB (USER_DATABASE_URLS + SESSION_DATABASE_URLS): DualRepository
    di atas user repo (MultiRepository bila >1) + session repo per shard
    mode session_only. Tanpa split: perilaku lama persis (multi/tunggal).
    Factory bisa di-inject untuk test.
    """
    if postgres_factory is None:
        from botaku.pro.repository import PostgresRepository
        postgres_factory = PostgresRepository

    capacity = getattr(config, "db_capacity_per_shard", 10000)

    def _with_capacity(factory, *args):
        # Factory test lama mungkin belum menerima capacity.
        import inspect
        try:
            params = inspect.signature(factory).parameters
        except (TypeError, ValueError):
            params = {}
        if "capacity" in params or any(
                p.kind is inspect.Parameter.VAR_KEYWORD
                for p in params.values()):
            return factory(*args, capacity=capacity)
        return factory(*args)

    def _multi(repos):
        if multi_factory is not None:
            return _with_capacity(multi_factory, repos)
        from botaku.pro.multirepo import MultiRepository
        return MultiRepository(repos, capacity=capacity)

    def _pool(urls):
        if len(urls) > 1:
            return _multi([postgres_factory(url) for url in urls])
        return postgres_factory(urls[0])

    user_urls = list(getattr(config, "user_database_urls", ()) or ())
    session_urls = list(getattr(config, "session_database_urls", ()) or ())
    if bool(user_urls) != bool(session_urls):
        raise ValueError(
            "USER_DATABASE_URLS dan SESSION_DATABASE_URLS pasangan wajib: "
            "isi keduanya untuk split DB, atau kosongkan keduanya")
    if user_urls:
        user_repo = _pool(user_urls)
        session_repos = []
        for url in session_urls:
            try:
                session_repos.append(postgres_factory(url, session_only=True))
            except TypeError:  # repository lama tanpa mode session_only
                session_repos.append(postgres_factory(url))
        if dual_factory is not None:
            repo = _with_capacity(dual_factory, user_repo, session_repos)
        else:
            from botaku.pro.dualrepo import DualRepository
            repo = DualRepository(user_repo, session_repos,
                                  capacity=capacity)
        logger.info("Split DB aktif: %d user DB + %d session DB "
                    "(kapasitas penempatan %d/shard)",
                    len(user_urls), len(session_urls), capacity)
        return repo

    database_urls = list(getattr(config, "database_urls", ()) or ())
    if len(database_urls) > 1:
        logger.info("Multi-Supabase aktif: %d shard "
                    "(kapasitas penempatan %d/shard)",
                    len(database_urls), capacity)
        return _pool(database_urls)
    database_url = _cfg(config, "database_url", "dsn", "supabase_database_url")
    return postgres_factory(database_url)


async def _run(config) -> None:
    from botaku.pro.crypto import Vault
    from botaku.pro.handlers import build_pro_application
    from botaku.pro.worker import job_queue_loop, scheduler_loop

    database_url = _cfg(config, "database_url", "dsn", "supabase_database_url")
    user_urls = list(getattr(config, "user_database_urls", ()) or ())
    if not (database_url or user_urls):
        raise ValueError(
            "DATABASE_URL (atau USER_DATABASE_URLS + SESSION_DATABASE_URLS) "
            "wajib di-set (lihat .env.pro.example)"
        )

    repo = _build_repository(config)
    vault = Vault()  # passthrough plaintext; enkripsi dihapus
    configure_web_server(
        repo=repo,
        bot_token=_cfg(config, "bot_token", "token", "teleku_bot_token"),
        loop=asyncio.get_running_loop(),
    )
    app = build_pro_application(config, repo, vault)
    try:  # error handler global: log teredaksi + metrik + pesan ramah
        from botaku.pro.observability import make_error_handler
        app.add_error_handler(make_error_handler(METRICS))
    except Exception as exc:  # pragma: no cover
        logger.warning("error handler global tidak terpasang: %s", exc)
    if METRICS is not None:
        METRICS.inc("starts")

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except (NotImplementedError, RuntimeError):
            pass  # Windows / thread bukan main

    try:
        await repo.connect()
        await app.initialize()
        await app.start()
        await app.updater.start_polling(
            drop_pending_updates=True,
            allowed_updates=["message", "callback_query"],
        )
        logger.info("TeleKu Pro berjalan (polling). Semua fitur gratis, donasi QRIS.")
        async def _notify(telegram_id, text):
            try:
                from botaku.pro.notify import notify_user
                await notify_user(app.bot, telegram_id, text)
            except Exception:
                try:
                    await app.bot.send_message(chat_id=telegram_id, text=text)
                except Exception:
                    pass  # notifikasi gagal diam

        tasks = [
            asyncio.create_task(
                scheduler_loop(repo, vault, notify=_notify),
                name="teleku-scheduler"),
            asyncio.create_task(
                job_queue_loop(repo, vault, notify=_notify),
                name="teleku-job-queue"),
        ]
        try:
            from botaku.pro.healthcheck import healthcheck_loop
            tasks.append(asyncio.create_task(
                healthcheck_loop(repo, vault, _notify),
                name="teleku-healthcheck"))
        except Exception as exc:
            logger.warning("healthcheck loop tidak jalan: %s", exc)
        def _task_done(task):
            if task.cancelled():
                return
            exc = task.exception()
            if exc is not None:
                # Loop latar mati = bot setengah hidup; log + shutdown rapi
                # agar platform me-restart, bukan diam selamanya.
                logger.error("Task latar %s mati: %s",
                             task.get_name(), type(exc).__name__)
                stop_event.set()
        for task in tasks:
            task.add_done_callback(_task_done)
        try:
            await stop_event.wait()
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
    finally:
        logger.info("Shutdown TeleKu Pro...")
        try:
            # Tiap langkah dijaga: kegagalan shutdown tidak boleh
            # menutupi error asli / mencegah repo ditutup.
            for step in (
                    lambda: app.updater.stop()
                    if app.updater and app.updater.running else None,
                    lambda: app.stop() if app.running else None,
                    app.shutdown):
                try:
                    result = step()
                    if result is not None:
                        await result
                except Exception as exc:
                    logger.warning("Shutdown langkah gagal: %s",
                                   type(exc).__name__)
        finally:
            try:
                await repo.close()
            except Exception as exc:
                logger.warning("repo.close gagal: %s", type(exc).__name__)


def main() -> int:
    # Health server lebih dulu agar probe platform sukses saat startup,
    # tapi konfigurasi invalid tetap fail-fast sebelum polling.
    try:
        port = int(os.getenv("PORT", "8000"))
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        logger.error("PORT tidak valid, memakai 8000")
        port = 8000
    start_health_server(port)

    try:
        try:
            from dotenv import load_dotenv
            load_dotenv(Path(__file__).with_name(".env"))
        except Exception:
            pass
        from botaku.pro.config import load_config
        config = load_config()
    except Exception as exc:  # ValueError config / ImportError modul
        logger.error("Konfigurasi TeleKu Pro tidak valid: %s", exc)
        logger.error("Periksa env: TELEKU_BOT_TOKEN, DATABASE_URL "
                     "(atau USER_DATABASE_URLS + SESSION_DATABASE_URLS), "
                     "OWNER_USER_IDS (lihat .env.pro.example)")
        stop_health_server()
        return 1

    cfg_port = _cfg(config, "port")
    try:
        cfg_port_int = int(cfg_port) if cfg_port else None
    except (TypeError, ValueError):
        cfg_port_int = None
        logger.warning("PORT di config tidak valid: %r (diabaikan)", cfg_port)
    if cfg_port_int and cfg_port_int != port:
        logger.info("PORT dari config (%s) berbeda dari env (%s); health tetap di %s",
                    cfg_port, port, port)

    try:
        asyncio.run(_run(config))
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        logger.error("TeleKu Pro berhenti karena error: %s", exc)
        return 1
    finally:
        stop_health_server()
    return 0


if __name__ == "__main__":
    sys.exit(main())
