"""TeleKu Pro Fase 5: notifikasi ke user (hasil job & perubahan status).

Semua fungsi aman gagal: notifikasi yang gagal terkirim tidak boleh
menjatuhkan job/worker yang memicunya.
"""
from __future__ import annotations

import inspect
import logging
import re

logger = logging.getLogger("teleku.pro.notify")

_KIND_LABEL = {
    "send": "Kirim pesan",
    "join": "Gabung grup",
    "automation": "Automation",
    "schedule": "Jadwal",
    "txt": "Kirim file TXT",
    "send_txt": "Kirim file TXT",
    "healthcheck": "Cek kesehatan akun",
}

_STATUS_ICON = {
    "succeeded": "✅",
    "success": "✅",
    "failed": "❌",
    "cancelled": "🚫",
    "canceled": "🚫",
    "running": "⏳",
    "queued": "🕐",
}

_STATUS_LABEL = {
    "succeeded": "selesai",
    "success": "selesai",
    "failed": "gagal",
    "cancelled": "dibatalkan",
    "canceled": "dibatalkan",
    "running": "sedang berjalan",
    "queued": "dalam antrean",
}


_SECRET_RE = re.compile(r"[A-Za-z0-9_\-+/=]{24,}")
_MAX_TEXT = 4000  # batas pesan Telegram 4096


def _safe(value) -> str:
    return _SECRET_RE.sub("[redacted]", str(value))


def _result_text(result) -> str:
    if result is None:
        return ""
    if isinstance(result, dict):
        parts = []
        if "sukses" in result or "gagal" in result:
            parts.append(
                f"Sukses {result.get('sukses', 0)}, gagal {result.get('gagal', 0)}")
        for key in ("result", "message", "detail", "error"):
            val = result.get(key)
            if isinstance(val, str) and val.strip():
                parts.append(_safe(val.strip()))
                break
            if isinstance(val, (list, tuple)) and val:
                joined = "\n".join(_safe(v) for v in val[:5])
                if joined.strip():
                    parts.append(joined)
                    break
        return "\n".join(parts)
    return _safe(str(result).strip())


def format_job_notification(job, result=None) -> str:
    """Format notifikasi hasil job. ``job`` dict repository, ``result``
    str/dict ringkasan (opsional; fallback ke job['result'])."""
    job = job or {}
    kind = str(job.get("kind") or "job")
    label = _KIND_LABEL.get(kind, kind.replace("_", " ").title())
    status = str(job.get("status") or "").lower()
    icon = _STATUS_ICON.get(status, "🔔")
    status_label = _STATUS_LABEL.get(status, status or "selesai")
    lines = [f"{icon} {label} {status_label}."]
    payload = job.get("payload") or {}
    if isinstance(payload, dict) and isinstance(
            payload.get("target"), (str, int)):
        lines.append(f"Target: {_safe(payload['target'])}")
    text = _result_text(result if result is not None else job.get("result"))
    if text:
        lines.append(text[:500])
    return "\n".join(lines)[:_MAX_TEXT]


async def notify_user(bot, telegram_id, text) -> bool:
    """Kirim pesan ke user via bot PTB (atau callable). True bila terkirim.

    Kegagalan apa pun (user memblokir bot, jaringan, bot None) ditelan
    dan dikembalikan sebagai False — tidak pernah raise.
    """
    if bot is None or not telegram_id or not text:
        return False
    try:
        send = getattr(bot, "send_message", None)
        if send is None and callable(bot):
            send = bot
        if send is None:
            return False
        outcome = send(chat_id=int(telegram_id), text=_safe(text)[:_MAX_TEXT])
        if inspect.isawaitable(outcome):
            await outcome
        return True
    except Exception as exc:  # noqa: BLE001 - notifikasi tidak boleh menjatuhkan caller
        logger.warning("notifikasi ke %s gagal: %s", telegram_id, type(exc).__name__)
        return False


def make_notify(bot):
    """Adapter ``notify(telegram_id, text)`` untuk healthcheck_loop/worker."""
    async def _notify(telegram_id, text):
        return await notify_user(bot, telegram_id, text)

    return _notify
