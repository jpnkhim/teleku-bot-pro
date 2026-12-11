"""Observability TeleKu Pro Fase 3: metrics, health, logging terstruktur.

Tanpa dependensi eksternal. Metrics in-memory thread-safe (health server
berjalan di thread terpisah dari event loop bot). Logging format key=value
dengan redaksi pola secret umum agar token/password/DSN tidak bocor ke log.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime, timezone

__all__ = [
    "Metrics",
    "METRICS",
    "health_payload",
    "redact",
    "StructuredFormatter",
    "setup_logging",
    "make_error_handler",
    "ptb_error_handler",
]

# DSN berpassword, termasuk varian driver (postgresql+asyncpg://),
# user kosong (redis://:pass@host), dan password yang mengandung "@"
# (authority diambil sampai "@" terakhir sebelum path).
_DSN_RE = re.compile(
    r"\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|amqp)"
    r"(?:\+[A-Za-z0-9_]+)?://[^\s\"']+", re.I)


def _redact_dsn(match: re.Match) -> str:
    url = match.group(0)
    scheme, _, rest = url.partition("://")
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    if "@" not in authority:
        return url
    userinfo, _, host = authority.rpartition("@")
    if ":" not in userinfo:
        return url
    user = userinfo.split(":", 1)[0]
    return f"{scheme}://{user}:***@{host}{rest[len(authority):]}"


# Inti nama kunci sensitif. Kunci boleh berprefix/suffix kata lain
# (password_2fa, session_ciphertext, api_hash_ciphertext, BOT_TOKEN,
# TELEKU_VAULT_KEY) dan boleh berquote gaya JSON/dict repr
# ({"password": "x"}, {'api_hash': 'x'}) — semuanya dulu bocor.
_SECRET_CORE = (
    r"password|passwd|pwd|otp|api[_-]?key|apikey|api[_-]?hash|secret|"
    r"credentials?|private[_-]?key|access[_-]?key|session|token|vault|"
    r"pepper|invite[_-]?code|cookie|authorization|dsn|"
    r"connection[_-]?string|database[_-]?urls?|init[_-]?data|signature|"
    r"hash|phone"
)
_KEY_VALUE_RE = re.compile(
    r"(?<![A-Za-z0-9_-])"
    r"([\"']?[A-Za-z0-9_-]*?(?:" + _SECRET_CORE + r")[A-Za-z0-9_-]*[\"']?)"
    r"(\s*[:=]\s*)"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s,;}\]]+)", re.I)
# auth= polos (tanpa menelan author=/auth_date= yang tidak sensitif).
_AUTH_VALUE_RE = re.compile(
    r"(?<![A-Za-z0-9_-])([\"']?auth[\"']?)(\s*[:=]\s*)"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s,;}\]]+)", re.I)

# Pola secret yang wajib diredaksi dari log/error message.
_REDACT_PATTERNS = [
    # Authorization: Basic/Bearer/Digest <kredensial> — skema dipertahankan,
    # kredensialnya yang diredaksi (dulu hanya skemanya yang teredaksi).
    (re.compile(r"\b(authorization)(\s*[:=]\s*)"
                r"((?:Basic|Bearer|Digest|Token|ApiKey)\s+)?\S+", re.I),
     r"\1\2\3***"),
    # Cookie/Set-Cookie: nilai bisa mengandung "; " — redaksi sebaris.
    (re.compile(r"\b(set-cookie|cookie)(\s*[:=]\s*)[^\r\n]+", re.I), r"\1\2***"),
    # Bearer xxx berdiri sendiri.
    (re.compile(r"\b(Bearer)\s+\S+", re.I), r"\1 ***"),
    # Header sensitif: X-API-Token / X-Telegram-Init-Data / X-Api-Key.
    (re.compile(r"\b(x-api-token|x-telegram-init-data|x-api-key)(\s*[:=]\s*)\S+",
                re.I), r"\1\2***"),
    (_KEY_VALUE_RE, r"\1\2***"),
    (_AUTH_VALUE_RE, r"\1\2***"),
    # Token API pribadi TeleKu: tkp_....
    (re.compile(r"\btkp_[A-Za-z0-9_-]{8,}\b"), "***"),
    # JWT
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}\b"), "***"),
    # Token bot Telegram: 123456789:AA....
    (re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{30,}\b"), "***"),
    # Nomor telepon internasional polos (+62812...) di teks log.
    (re.compile(r"\+\d{10,15}\b"), "***"),
]


def redact(text) -> str:
    """Redaksi pola secret umum dari teks sebelum di-log/ditampilkan."""
    out = str(text if text is not None else "")
    out = _DSN_RE.sub(_redact_dsn, out)
    for pattern, repl in _REDACT_PATTERNS:
        out = pattern.sub(repl, out)
    return out


class Metrics:
    """Counter in-memory thread-safe + uptime sejak dibuat."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._started = clock()
        self._lock = threading.Lock()
        self._counters: dict[str, int] = {}

    def inc(self, name: str, amount: int = 1) -> int:
        """Tambah counter `name`; return nilai baru."""
        if type(amount) is not int or amount < 0:
            raise ValueError("amount harus int tidak negatif")
        key = str(name)[:128]
        with self._lock:
            self._counters[key] = self._counters.get(key, 0) + amount
            return self._counters[key]

    def get(self, name: str) -> int:
        with self._lock:
            return self._counters.get(str(name), 0)

    def uptime_seconds(self) -> float:
        return max(0.0, self._clock() - self._started)

    def snapshot(self) -> dict:
        """Salinan counters (aman dimutasi pemanggil) + uptime."""
        with self._lock:
            counters = dict(self._counters)
        return {
            "counters": counters,
            "uptime_seconds": round(self.uptime_seconds(), 3),
        }

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
        self._started = self._clock()


#: Instance global proses (dipakai main_pro health + error handler).
METRICS = Metrics()


def health_payload(metrics: Metrics | None = None,
                   status: str = "healthy") -> dict:
    """Payload JSON /health. Testable tanpa server."""
    m = metrics if metrics is not None else METRICS
    snap = m.snapshot()
    return {
        "status": status,
        "service": "teleku-pro",
        "uptime_seconds": snap["uptime_seconds"],
        "metrics": snap["counters"],
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


class StructuredFormatter(logging.Formatter):
    """Format log key=value satu baris, pesan diredaksi dari secret."""

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, timezone.utc).isoformat()
        msg = redact(record.getMessage()).replace("\n", "\\n")
        line = (f"time={ts} level={record.levelname} "
                f"logger={record.name} msg={msg!r}")
        if record.exc_info and record.exc_info[0] is not None:
            exc = redact(self.formatException(record.exc_info))
            line += f" exc={exc!r}"
        return line


def setup_logging(level: int = logging.INFO) -> None:
    """Pasang StructuredFormatter ke root logger (idempotent-ish)."""
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        root.addHandler(logging.StreamHandler())
    for handler in root.handlers:
        handler.setFormatter(StructuredFormatter())


def make_error_handler(metrics: Metrics | None = None):
    """Buat error handler PTB: log teredaksi, metrik errors, pesan ramah."""
    m = metrics if metrics is not None else METRICS
    log = logging.getLogger("teleku.pro.errors")

    async def _handler(update, context) -> None:
        error = getattr(context, "error", None)
        m.inc("errors")
        if error is not None:
            m.inc(f"errors.{type(error).__name__}")
        log.error("error saat memproses update: %s", redact(error)[:2000])
        # Pesan ramah ke user bila memungkinkan; kegagalan kirim diabaikan.
        try:
            message = getattr(update, "effective_message", None)
            if message is not None:
                await message.reply_text(
                    "Maaf, terjadi kesalahan. Silakan coba lagi sebentar lagi."
                )
        except Exception:  # noqa: BLE001 - error handler tidak boleh crash
            log.warning("gagal mengirim pesan error ke user")

    return _handler


#: Handler siap pakai dengan METRICS global.
ptb_error_handler = make_error_handler()
