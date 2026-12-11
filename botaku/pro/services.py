"""TeleKu Pro Fase 2 services: join, kirim TXT, automation, jadwal.

Semua fungsi hanya memakai akun aktif milik owner dari ``profile``.
Tanpa enkripsi: session/api_hash dibaca PLAINTEXT apa adanya dari
database session, tempat password 2FA akun juga tersimpan plaintext
(modul ini tidak memakainya; parameter ``vault`` diabaikan).
Semua panggilan Telethon bisa di-inject (``join_one``/``send_one``/
``click_one``) agar test offline penuh.
"""
from __future__ import annotations

import asyncio
import logging
import random
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Tanpa limit per user (keputusan Mudin 2026-12-11): reserve_usage tetap
# dipanggil dengan daily_limit=None untuk statistik admin, tidak pernah
# memblokir. Plafon per proses di bawah adalah keamanan proses, bukan kuota.

logger = logging.getLogger("teleku.pro.services")

MAX_JOIN_TARGETS = 50
MAX_TXT_BYTES = 2 * 1024 * 1024
MAX_TXT_LINES = 5000
MAX_AUTOMATION_STEPS = 50
MAX_AUTOMATION_LOOPS = 100
MAX_DELAY_SECONDS = 600
ACTIVE_STATUSES = {"aktif", "active"}

_INVITE_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?t(?:elegram)?\.me/(?:joinchat/|\+)([A-Za-z0-9_\-]+)/?$",
    re.IGNORECASE,
)
_PUBLIC_URL_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?t(?:elegram)?\.me/([A-Za-z0-9_]+)(?:/.*)?$",
    re.IGNORECASE,
)
_USERNAME_RE = re.compile(r"^@?([A-Za-z][A-Za-z0-9_]{3,31})$")
_RESERVED_PATHS = {
    "joinchat", "addstickers", "share", "proxy", "socks", "iv", "s", "c",
    "setlanguage", "bg", "emoji", "confirmphone", "addlist", "addtheme",
}




# --------------------------------------------------------------------- parse
def _parse_one_target(raw: str) -> dict | None:
    s = (raw or "").strip().strip("\"' \t\r\n")
    if not s:
        return None
    m = _INVITE_RE.match(s)
    if m and m.group(1).lower() not in _RESERVED_PATHS:
        code = m.group(1)
        return {"type": "private", "value": code, "display": f"t.me/+{code[:6]}…"}
    m = _PUBLIC_URL_RE.match(s)
    if m:
        uname = m.group(1).lstrip("@")
        if uname.lower() not in _RESERVED_PATHS and len(uname) >= 3:
            return {"type": "public", "value": uname, "display": f"@{uname}"}
        return None
    m = _USERNAME_RE.match(s)
    if m:
        uname = m.group(1).lstrip("@")
        if uname.lower() not in _RESERVED_PATHS:
            return {"type": "public", "value": uname, "display": f"@{uname}"}
        return None
    if s.startswith("+") and len(s) > 5 and "/" not in s and " " not in s:
        code = s[1:]
        return {"type": "private", "value": code, "display": f"t.me/+{code[:6]}…"}
    return None


def parse_join_targets(text: str) -> tuple[list[dict], list[str]]:
    """Parse target join per baris. Return (valid, invalid); dedup; maks 50."""
    valid: list[dict] = []
    invalid: list[str] = []
    seen: set[tuple[str, str]] = set()
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parsed = _parse_one_target(line)
        if parsed is None:
            invalid.append(line)
            continue
        key = (parsed["type"], parsed["value"].lower())
        if key in seen:
            continue
        seen.add(key)
        if len(valid) >= MAX_JOIN_TARGETS:
            invalid.append(line)  # melebihi plafon 50/proses
            continue
        valid.append(parsed)
    return valid, invalid


def parse_txt_lines(raw: bytes) -> list[str]:
    """Parse file TXT jadi list pesan. ValueError bila >2MB/>5000 baris/kosong."""
    if raw is None:
        raise ValueError("file kosong")
    if len(raw) > MAX_TXT_BYTES:
        raise ValueError("ukuran file maksimal 2 MB")
    try:
        text = bytes(raw).decode("utf-8")
    except UnicodeDecodeError:
        text = bytes(raw).decode("latin-1", errors="replace")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise ValueError("file TXT kosong / tidak ada baris valid")
    if len(lines) > MAX_TXT_LINES:
        raise ValueError(f"maksimal {MAX_TXT_LINES} baris (Anda kirim {len(lines)})")
    return lines


# ------------------------------------------------------------------ accounts
async def _active_accounts(repo, vault, profile) -> list[dict]:
    """Akun aktif milik owner + secret plaintext. Secret hilang = skip."""
    owner_id = profile["id"]
    accounts = []
    for acc in await repo.list_accounts(owner_id):
        if acc.get("status") not in ACTIVE_STATUSES:
            continue
        secret = await repo.get_account_secret(owner_id, acc["id"])
        if not secret:
            continue
        session = secret.get("session_ciphertext") or ""
        api_hash = secret.get("api_hash_ciphertext") or ""
        if not session or not api_hash:
            logger.warning("secret akun %s kosong, di-skip", acc.get("id"))
            continue
        try:
            int(secret.get("api_id"))
        except (TypeError, ValueError):
            logger.warning("api_id akun %s tidak valid, di-skip", acc.get("id"))
            continue
        accounts.append({
            "id": acc["id"], "name": acc.get("name") or "",
            "phone_masked": acc.get("phone_masked") or "",
            "api_id": secret.get("api_id"), "api_hash": api_hash,
            "session": session,
        })
    return accounts


_SECRET_RE = re.compile(r"[A-Za-z0-9_\-+/=]{24,}")


def _safe_error(err, limit=120) -> str:
    """Pesan error aman ditampilkan: token/session panjang diredaksi."""
    text = str(err or "gagal")
    text = _SECRET_RE.sub("[redacted]", text)
    return text[:limit]


_FLOOD_WAIT_RE = re.compile(r"wait of \d+ seconds is required", re.IGNORECASE)


def _is_flood(err, exc=None) -> bool:
    """Deteksi FloodWait Telethon.

    PENTING: str(FloodWaitError) = "A wait of 123 seconds is required
    (caused by ...)" — TIDAK mengandung kata "flood", jadi cek substring
    "flood" saja gagal total di produksi. Cek nama tipe + pola pesan.
    """
    if exc is not None:
        if "flood" in type(exc).__name__.lower():
            return True
        if getattr(exc, "seconds", None) is not None and "wait" in str(exc).lower():
            return True
    text = str(err or "").lower()
    return "flood" in text or bool(_FLOOD_WAIT_RE.search(text))


def _clamp_delay(delay, default=2):
    try:
        value = float(delay)
    except (TypeError, ValueError):
        return default
    if value != value or value in (float("inf"), float("-inf")):
        return default
    return min(max(value, 0), MAX_DELAY_SECONDS)


def _label(acc: dict) -> str:
    return acc.get("phone_masked") or acc.get("name") or str(acc.get("id"))[:8]


# ------------------------------------------------------------- Telethon def.
async def _telethon_client(api_id, api_hash, session_string):
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    client = TelegramClient(StringSession(session_string), int(api_id), str(api_hash))
    await asyncio.wait_for(client.connect(), timeout=15)
    if not await asyncio.wait_for(client.is_user_authorized(), timeout=15):
        await client.disconnect()
        raise RuntimeError("session tidak terotorisasi")
    return client


async def _default_join_one(api_id, api_hash, session_string, target):
    from telethon.errors import UserAlreadyParticipantError
    from telethon.tl.functions.channels import JoinChannelRequest
    from telethon.tl.functions.messages import ImportChatInviteRequest

    client = await _telethon_client(api_id, api_hash, session_string)
    try:
        if target.get("type") == "private":
            await asyncio.wait_for(
                client(ImportChatInviteRequest(target["value"])), timeout=30)
        else:
            entity = await asyncio.wait_for(
                client.get_entity(target["value"]), timeout=30)
            await asyncio.wait_for(client(JoinChannelRequest(entity)), timeout=30)
        return True, None
    except UserAlreadyParticipantError:
        return True, None
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def _default_send_one(api_id, api_hash, session_string, target, text):
    client = await _telethon_client(api_id, api_hash, session_string)
    try:
        entity_target = (int(target) if re.fullmatch(r"-?\d+", str(target).strip())
                         else target)
        await asyncio.wait_for(client.send_message(entity_target, text), timeout=30)
        return True
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def _default_click_one(api_id, api_hash, session_string, target, button_id):
    """Klik inline button dengan callback data == button_id di pesan terbaru."""
    client = await _telethon_client(api_id, api_hash, session_string)
    try:
        entity_target = (int(target) if re.fullmatch(r"-?\d+", str(target).strip())
                         else target)
        messages = await asyncio.wait_for(
            client.get_messages(entity_target, limit=20), timeout=30)
        wanted = str(button_id).encode()
        for msg in messages or []:
            for row in (msg.buttons or []):
                for btn in row:
                    data = getattr(btn, "data", None)
                    if data == wanted or (data and data.decode("utf-8", "ignore") == str(button_id)):
                        await asyncio.wait_for(btn.click(), timeout=30)
                        return True
        raise RuntimeError("button tidak ditemukan di pesan terbaru")
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


# ---------------------------------------------------------------------- join
async def run_join(repo, vault, profile, targets, *, join_one=None, delay=30) -> dict:
    """Tiap akun aktif join tiap target. Tanpa limit harian; usage dicatat."""
    join_one = join_one or _default_join_one
    norm: list[dict] = []
    for t in targets or []:
        if isinstance(t, dict) and t.get("type") and t.get("value"):
            norm.append(t)
        else:
            parsed = _parse_one_target(str(t))
            if parsed:
                norm.append(parsed)
    norm = norm[:MAX_JOIN_TARGETS]
    accounts = await _active_accounts(repo, vault, profile)
    total = len(accounts) * len(norm)
    result = {"total": total, "sukses": 0, "gagal": 0, "detail": []}
    if not accounts:
        result["detail"].append("⚠️ Tidak ada akun aktif.")
        return result
    if not norm:
        result["detail"].append("⚠️ Tidak ada target valid.")
        return result

    delay = _clamp_delay(delay, default=30)
    owner_id = profile["id"]
    first = True
    for acc in accounts:
        for ti, target in enumerate(norm):
            await repo.reserve_usage(owner_id, "join", 1, None)
            if not first and delay and delay > 0:
                await asyncio.sleep(delay)
            first = False
            try:
                res = await join_one(acc["api_id"], acc["api_hash"],
                                     acc["session"], target)
                if isinstance(res, tuple):
                    ok, err = res
                else:
                    ok, err = bool(res), None
            except Exception as exc:  # FloodWait dll dari Telethon
                ok, err = False, exc
            disp = target.get("display") or (
                f"t.me/+{str(target['value'])[:6]}…" if target.get("type") == "private"
                else f"@{target['value']}")
            if ok:
                result["sukses"] += 1
                result["detail"].append(f"✅ {_label(acc)} → {disp}")
            else:
                result["gagal"] += 1
                err_s = str(err or "gagal")
                result["detail"].append(
                    f"❌ {_label(acc)} → {disp}: {_safe_error(err_s)}")
                if _is_flood(err_s, err if isinstance(err, Exception) else None):
                    await repo.set_account_status(owner_id, acc["id"], "flood_wait")
                    # akun ini berhenti; sisa targetnya dihitung gagal di loop
                    result["gagal"] += len(norm) - (ti + 1)
                    result["detail"].append(
                        f"⏸ {_label(acc)} kena FloodWait, dikeluarkan dari proses.")
                    break
    return result


# ------------------------------------------------------------------ send txt
async def run_send_txt(repo, vault, profile, target, lines, *,
                       send_one=None, delay=None) -> dict:
    """Kirim baris TXT round-robin akun aktif. Tanpa limit; usage dicatat."""
    send_one = send_one or _default_send_one
    lines = [str(ln).strip() for ln in (lines or []) if str(ln).strip()]
    result = {"total": len(lines), "sukses": 0, "gagal": 0, "detail": []}
    if not lines:
        result["detail"].append("⚠️ Tidak ada baris pesan.")
        return result
    accounts = await _active_accounts(repo, vault, profile)
    if not accounts:
        result["gagal"] = len(lines)
        result["detail"].append("⚠️ Tidak ada akun aktif.")
        return result
    owner_id = profile["id"]
    await repo.reserve_usage(owner_id, "send", len(lines), None)
    if delay is None:
        try:
            settings = await repo.get_settings(owner_id)
            delay = settings.get("kirim_delay", 2)
        except Exception:
            delay = 2
    delay = _clamp_delay(delay)

    from collections import deque

    alive = deque(accounts)
    for i, line in enumerate(lines):
        if not alive:
            result["gagal"] += len(lines) - i
            result["detail"].append("⏸ Semua akun berhenti (FloodWait).")
            break
        acc = alive[0]
        alive.rotate(-1)
        if i > 0 and delay and delay > 0:
            await asyncio.sleep(delay)
        try:
            res = await send_one(acc["api_id"], acc["api_hash"],
                                 acc["session"], target, line)
            ok = res[0] if isinstance(res, tuple) else bool(res)
            err = res[1] if isinstance(res, tuple) and len(res) > 1 else None
        except Exception as exc:
            ok, err = False, exc
        if ok:
            result["sukses"] += 1
        else:
            result["gagal"] += 1
            err_s = str(err or "gagal")
            result["detail"].append(f"❌ {_label(acc)}: {_safe_error(err_s)}")
            if _is_flood(err_s, err if isinstance(err, Exception) else None):
                await repo.set_account_status(owner_id, acc["id"], "flood_wait")
                alive = deque(a for a in alive if a["id"] != acc["id"])
    return result


# ---------------------------------------------------------------- automation
def _step_message_estimate(step: dict, n_accounts: int) -> int:
    t = step.get("type")
    if t == "send_message":
        return n_accounts
    if t == "send_txt_line":
        return len([ln for ln in step.get("lines") or [] if str(ln).strip()])
    if t == "send_txt_random":
        return 1 if step.get("lines") else 0
    return 0  # delay / click_button tidak dihitung sebagai pesan terkirim


async def run_automation(repo, vault, profile, automation, target,
                         loop_count=1, *, send_one=None, click_one=None,
                         sleep=None) -> dict:
    """Jalankan automation loop_count kali ke target dengan akun aktif owner."""
    send_one = send_one or _default_send_one
    click_one = click_one or _default_click_one
    sleep = sleep or asyncio.sleep
    if isinstance(loop_count, bool):
        raise ValueError(f"loop harus 1-{MAX_AUTOMATION_LOOPS}")
    try:
        loop_count = int(loop_count)
    except (TypeError, ValueError):
        raise ValueError(f"loop harus 1-{MAX_AUTOMATION_LOOPS}") from None
    if not 1 <= loop_count <= MAX_AUTOMATION_LOOPS:
        raise ValueError(f"loop harus 1-{MAX_AUTOMATION_LOOPS}")
    steps = [st for st in ((automation or {}).get("steps") or [])
             if isinstance(st, dict)]
    if not steps:
        raise ValueError("automation tidak punya step")
    if len(steps) > MAX_AUTOMATION_STEPS:
        raise ValueError(f"step maksimal {MAX_AUTOMATION_STEPS}")

    accounts = await _active_accounts(repo, vault, profile)
    result = {"loops": 0, "sukses": 0, "gagal": 0, "log": []}
    if not accounts:
        result["log"].append("⚠️ Tidak ada akun aktif.")
        return result

    estimate = loop_count * sum(
        _step_message_estimate(s, len(accounts)) for s in steps)
    owner_id = profile["id"]
    if estimate > 0:
        await repo.reserve_usage(owner_id, "send", estimate, None)

    alive = list(accounts)
    flood_dead: set = set()

    def _kill_flood(acc):
        if acc["id"] not in flood_dead:
            flood_dead.add(acc["id"])
            alive[:] = [a for a in alive if a["id"] != acc["id"]]

    async def _send(acc, text) -> bool:
        try:
            res = await send_one(acc["api_id"], acc["api_hash"],
                                 acc["session"], target, text)
            ok = res[0] if isinstance(res, tuple) else bool(res)
            err = res[1] if isinstance(res, tuple) and len(res) > 1 else None
        except Exception as exc:
            ok, err = False, exc
        if ok:
            result["sukses"] += 1
        else:
            result["gagal"] += 1
            err_s = str(err or "gagal")
            result["log"].append(f"❌ {_label(acc)}: {_safe_error(err_s)}")
            if _is_flood(err_s, err if isinstance(err, Exception) else None):
                _kill_flood(acc)
                await repo.set_account_status(owner_id, acc["id"], "flood_wait")
        return ok

    for loop_no in range(1, loop_count + 1):
        result["loops"] = loop_no
        for step in steps:
            t = step.get("type")
            if t == "send_message":
                text = str(step.get("text") or "").strip()
                if not text:
                    result["log"].append("⚠️ Step kirim pesan kosong, di-skip")
                else:
                    for acc in list(alive):
                        await _send(acc, text)
            elif t == "delay":
                try:
                    secs = int(step.get("seconds") or 0)
                except (TypeError, ValueError):
                    secs = 0
                secs = min(max(secs, 0), MAX_DELAY_SECONDS)
                if secs:
                    await sleep(secs)
                result["log"].append(f"⏳ Delay {secs} detik")
            elif t == "click_button":
                for acc in list(alive):
                    err_s = ""
                    click_exc = None
                    try:
                        res = await click_one(
                            acc["api_id"], acc["api_hash"], acc["session"],
                            target, step.get("button_id"))
                        ok = res[0] if isinstance(res, tuple) else bool(res)
                        if isinstance(res, tuple) and len(res) > 1 and res[1]:
                            err_s = str(res[1])
                    except Exception as exc:
                        ok = False
                        click_exc = exc
                        err_s = str(exc)
                        result["log"].append(
                            f"❌ Klik {_label(acc)}: {_safe_error(err_s)}")
                    if not ok and _is_flood(err_s, click_exc):
                        _kill_flood(acc)
                        await repo.set_account_status(
                            owner_id, acc["id"], "flood_wait")
                    if ok:
                        result["sukses"] += 1
                    else:
                        result["gagal"] += 1
            elif t == "send_txt_line":
                lines = [str(ln).strip() for ln in step.get("lines") or []
                         if str(ln).strip()]
                for i, line in enumerate(lines):
                    if not alive:
                        result["gagal"] += len(lines) - i
                        break
                    await _send(alive[i % len(alive)], line)
            elif t == "send_txt_random":
                lines = [str(ln).strip() for ln in step.get("lines") or []
                         if str(ln).strip()]
                if lines and alive:
                    await _send(alive[0], random.choice(lines))
                elif lines:
                    result["gagal"] += 1
            else:
                result["log"].append(f"⚠️ Step tidak dikenal: {t!r}, di-skip")
        result["log"] = result["log"][-200:]
    return result


# ------------------------------------------------------------------ schedule
def compute_next_run(mode, value, timezone_name, now=None) -> datetime:
    """Hitung run berikutnya; return datetime aware UTC.

    daily: value 'HH:MM' waktu lokal timezone user.
    interval: value detik, minimal 60.
    """
    if now is None:
        now_utc = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now_utc = now.replace(tzinfo=timezone.utc)
    else:
        now_utc = now.astimezone(timezone.utc)

    if mode == "interval":
        if isinstance(value, bool):
            raise ValueError("interval harus angka detik")
        try:
            secs = int(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("interval harus angka detik") from exc
        if secs < 60:
            raise ValueError("interval minimal 60 detik")
        if secs > 366 * 86400:
            raise ValueError("interval maksimal 366 hari")
        return now_utc + timedelta(seconds=secs)

    if mode == "daily":
        m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(value).strip())
        if not m:
            raise ValueError("format jam harus HH:MM")
        try:
            tz = ZoneInfo(timezone_name or "Asia/Jakarta")
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"timezone tidak dikenal: {timezone_name!r}") from exc
        local_now = now_utc.astimezone(tz)
        candidate = local_now.replace(
            hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
        if candidate <= local_now:
            candidate += timedelta(days=1)
        return candidate.astimezone(timezone.utc)

    raise ValueError(f"mode jadwal tidak valid: {mode!r} (daily|interval)")
