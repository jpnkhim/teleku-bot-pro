"""TeleKu Pro Fase 5: cek kesehatan akun berkala + notifikasi perubahan.

Tanpa enkripsi: session/api_hash dibaca PLAINTEXT apa adanya dari
database session, tempat password 2FA akun juga tersimpan plaintext
(modul ini tidak memakainya; parameter ``vault`` diabaikan).
Probe Telethon bisa di-inject (``probe``) agar test offline penuh.
Notifikasi hanya dikirim bila ada status akun yang BERUBAH.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import re

logger = logging.getLogger("teleku.pro.healthcheck")

ACTIVE_STATUSES = {"aktif", "active"}
SKIP_USER_STATUSES = {"banned", "suspended", "deleted"}
_PAGE_SIZE = 100




_SECRET_RE = re.compile(r"[A-Za-z0-9_\-+/=]{24,}")


def _safe_error(err, limit=120) -> str:
    return _SECRET_RE.sub("[redacted]", str(err or ""))[:limit]


def _is_transient(exc, msg: str) -> bool:
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return True
    text = (msg or "").lower()
    return any(k in text for k in (
        "timed out", "timeout", "connection", "network", "temporarily"))


def _label(acc: dict) -> str:
    return acc.get("phone_masked") or acc.get("name") or str(acc.get("id"))[:8]


async def _default_probe(api_id, api_hash, session_string):
    """Probe Telethon: True bila session terotorisasi & get_me berhasil."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    client = TelegramClient(StringSession(session_string), int(api_id), str(api_hash))
    try:
        await asyncio.wait_for(client.connect(), timeout=15)
        if not await asyncio.wait_for(client.is_user_authorized(), timeout=15):
            return False
        me = await asyncio.wait_for(client.get_me(), timeout=15)
        return me is not None
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def check_accounts(repo, vault, profile, *, probe=None) -> dict:
    """Cek semua akun milik ``profile``; update status bila berubah.

    Return {checked, aktif, bermasalah, berubah, detail:[{account_id,
    label, old_status, new_status, changed, error}]}. Label = nomor
    penuh milik sendiri; detail tidak memuat session/api_hash.
    """
    owner_id = profile["id"]
    probe = probe or _default_probe
    detail = []
    aktif = bermasalah = berubah = 0
    for acc in await repo.list_accounts(owner_id):
        old_status = acc.get("status") or "bermasalah"
        error = ""
        try:
            secret = await repo.get_account_secret(owner_id, acc["id"])
            if not secret:
                raise ValueError("secret tidak ditemukan")
            session = secret.get("session_ciphertext") or ""
            api_hash = secret.get("api_hash_ciphertext") or ""
            if not session or not api_hash:
                raise ValueError("secret kosong")
            outcome = probe(secret.get("api_id"), api_hash, session)
            if inspect.isawaitable(outcome):
                outcome = await asyncio.wait_for(outcome, timeout=60)
            new_status = "aktif" if outcome else "bermasalah"
            if not outcome:
                error = "session tidak terotorisasi"
        except Exception as exc:  # noqa: BLE001 - satu akun gagal != semua gagal
            msg = str(exc)
            from .services import _is_flood

            if _is_flood(msg, exc):
                new_status = "flood_wait"
            elif _is_transient(exc, msg):
                # Gangguan jaringan/timeout sesaat bukan session mati:
                # pertahankan status lama, hindari notify flapping
                # aktif<->bermasalah tiap putaran.
                new_status = old_status
            else:
                new_status = "bermasalah"
            error = _safe_error(msg or type(exc).__name__)
        changed = new_status != old_status and not (
            new_status in ACTIVE_STATUSES and old_status in ACTIVE_STATUSES)
        if changed:
            try:
                await repo.set_account_status(owner_id, acc["id"], new_status)
                berubah += 1
            except Exception:
                # Update gagal = status tersimpan tidak berubah; jangan
                # hitung/notify, kalau tidak user di-notify berulang tiap putaran.
                changed = False
                logger.warning("update status akun %s gagal", acc.get("id"))
        if new_status in ACTIVE_STATUSES:
            aktif += 1
        else:
            bermasalah += 1
        detail.append({
            "account_id": acc["id"],
            "label": _label(acc),
            "old_status": old_status,
            "new_status": new_status,
            "changed": changed,
            "error": error,
        })
    return {
        "checked": len(detail),
        "aktif": aktif,
        "bermasalah": bermasalah,
        "berubah": berubah,
        "detail": detail,
    }


def format_health_notification(changes) -> str:
    """Teks notifikasi untuk daftar detail akun yang statusnya berubah."""
    lines = ["🩺 Status akun berubah:"]
    shown = list(changes)[:50]
    for item in shown:
        icon = "✅" if item["new_status"] in ACTIVE_STATUSES else "⚠️"
        lines.append(
            f"{icon} {item['label']}: {item['old_status']} → {item['new_status']}")
    if len(changes) > len(shown):
        lines.append(f"…dan {len(changes) - len(shown)} akun lain berubah.")
    lines.append("Buka menu Akun Saya untuk detail/tindakan.")
    return "\n".join(lines)


async def _iter_profiles(repo):
    """Semua profile via admin_list_users (paginasi), fallback list_all."""
    list_users = getattr(repo, "admin_list_users", None)
    if list_users is None:
        return
    offset = 0
    seen = set()
    while True:
        page = await list_users(limit=_PAGE_SIZE, offset=offset)
        if not page:
            return
        for row in page:
            rid = row.get("id")
            if rid is not None:
                if rid in seen:  # paginasi geser saat user baru masuk
                    continue
                seen.add(rid)
            yield row
        if len(page) < _PAGE_SIZE:
            return
        offset += len(page)


async def run_healthcheck_once(repo, vault, notify, *, probe=None) -> dict:
    """Satu putaran cek semua user; notify hanya yang statusnya berubah."""
    users = checked = changed = notified = 0
    async for row in _iter_profiles(repo):
        if (row.get("status") or "active") in SKIP_USER_STATUSES:
            continue
        profile = row
        get_by_id = getattr(repo, "get_profile_by_id", None)
        if get_by_id is not None and row.get("id") is not None:
            try:
                profile = await get_by_id(row["id"]) or row
            except Exception:
                profile = row
        users += 1
        try:
            result = await check_accounts(repo, vault, profile, probe=probe)
        except Exception:
            logger.warning("healthcheck user %s gagal", row.get("id"))
            continue
        checked += result["checked"]
        changes = [d for d in result["detail"] if d["changed"]]
        changed += len(changes)
        telegram_id = profile.get("telegram_user_id") or row.get("telegram_user_id")
        if changes and notify is not None and telegram_id:
            try:
                outcome = notify(telegram_id, format_health_notification(changes))
                if inspect.isawaitable(outcome):
                    outcome = await outcome
                if outcome is not False:
                    notified += 1
            except Exception:
                logger.warning("notifikasi healthcheck ke %s gagal", telegram_id)
    return {"users": users, "checked": checked, "changed": changed,
            "notified": notified}


async def healthcheck_loop(repo, vault, notify, interval=21600, *,
                           probe=None, max_rounds=None, sleep=None):
    """Loop cek berkala (default 6 jam). CancelledError diteruskan rapi."""
    sleep = sleep or asyncio.sleep
    interval = max(60, interval or 21600)
    rounds = 0
    while True:
        try:
            stats = await run_healthcheck_once(repo, vault, notify, probe=probe)
            logger.info("healthcheck selesai: %s", stats)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("putaran healthcheck gagal, lanjut putaran berikut")
        rounds += 1
        if max_rounds is not None and rounds >= max_rounds:
            return
        await sleep(interval)
