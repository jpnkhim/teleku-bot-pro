"""TeleKu Pro Fase 4 — Web API untuk Telegram Mini App.

Auth memakai initData Telegram WebApp (HMAC-SHA256). Semua endpoint
terfilter owner_id dari profile user yang terautentikasi; tidak pernah
mengembalikan session/api_hash/password_2fa (nomor penuh milik sendiri
ditampilkan, sesuai keputusan tanpa enkripsi).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from urllib.parse import parse_qsl

logger = logging.getLogger("teleku.pro.webapi")

_GET_PATHS = frozenset({
    "/api/me", "/api/dashboard", "/api/accounts", "/api/automations",
    "/api/jobs", "/api/workspaces", "/api/stats", "/api/gallery",
    "/api/donors", "/api/templates", "/api/favorites",
})
_POST_PATHS = frozenset({
    "/api/workspaces", "/api/workspaces/join", "/api/gallery/copy",
    "/api/gallery/rate", "/api/donors/visibility",
})

BANNED_STATUSES = {"banned", "suspended", "deleted"}
MAX_BODY_BYTES = 64 * 1024
MAX_INIT_DATA_LEN = 16 * 1024
_SECRET_KEY_PARTS = ("session", "api_hash", "api_key", "apikey", "ciphertext",
                     "phone_hash", "phone_number", "vault", "password", "otp",
                     "token", "pepper", "secret", "credential", "private_key",
                     "access_key", "authorization", "cookie", "dsn",
                     "invite_code", "connection_string", "database_url",
                     "signature", "bearer")
# phone_masked kini berisi nomor penuh milik sendiri dan memang ditampilkan
# di Mini App (keputusan tanpa enkripsi); jangan ikut terbuang sanitasi.
_SANITIZE_ALLOW_KEYS = frozenset({"phone_masked"})


def validate_init_data(init_data, bot_token, max_age=86400, now=None):
    """Validasi initData WebApp; return user dict atau None bila invalid."""
    if not init_data or not bot_token or not isinstance(init_data, str):
        return None
    if len(init_data) > MAX_INIT_DATA_LEN:
        return None
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=False)
    except ValueError:
        return None
    data = {}
    for key, value in pairs:
        if key in data:  # duplikat = mencurigakan
            return None
        data[key] = value
    received_hash = data.pop("hash", None)
    if not received_hash or len(received_hash) != 64 or any(
            c not in "0123456789abcdefABCDEF" for c in received_hash):
        return None
    data_check = "\n".join(f"{k}={data[k]}" for k in sorted(data))
    secret = hmac.new(b"WebAppData", str(bot_token).encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received_hash):
        return None
    raw_auth_date = data.get("auth_date", "")
    # int() Python menerima "1_700_000_000", "+123", " 123 " — Telegram
    # hanya mengirim digit ASCII polos, tolak bentuk lain.
    if not raw_auth_date.isascii() or not raw_auth_date.isdigit() \
            or len(raw_auth_date) > 12:
        return None
    auth_date = int(raw_auth_date)
    if auth_date <= 0:
        return None
    current = int(time.time() if now is None else now)
    if auth_date > current + 300:  # dari masa depan
        return None
    if max_age is not None and current - auth_date > int(max_age):
        return None
    try:
        user = json.loads(data.get("user", ""))
    except (ValueError, TypeError):
        return None
    uid = user.get("id") if isinstance(user, dict) else None
    if not isinstance(user, dict) or type(uid) is not int or uid <= 0:
        return None
    return user


def _sanitize(value, _depth=0):
    """Buang rekursif kunci berbau secret dari payload keluar.

    Tuple/set ikut direkursi (sebelumnya lolos apa adanya) dan kedalaman
    dibatasi agar struktur bersarang ekstrem tidak memicu RecursionError.
    """
    if _depth > 32:
        return None
    if isinstance(value, dict):
        return {
            k: _sanitize(v, _depth + 1) for k, v in value.items()
            if str(k).lower() in _SANITIZE_ALLOW_KEYS
            or not any(part in str(k).lower() for part in _SECRET_KEY_PARTS)
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_sanitize(v, _depth + 1) for v in value]
    return value


def _pick(row, fields):
    if not isinstance(row, dict):
        return {}
    return {k: row[k] for k in fields if k in row}


def _header(headers, name):
    if not isinstance(headers, dict):
        return None
    lname = name.lower()
    for key, value in headers.items():
        if str(key).lower() == lname:
            return value
    return None


def _err(status, message):
    return status, {"ok": False, "error": message}


def _is_blocked(profile):
    if not isinstance(profile, dict):
        return True
    return str(profile.get("status") or "active").strip().lower() in BANNED_STATUSES


def _workspace_view(row):
    """Whitelist workspace; invite_code hanya untuk owner/admin.

    Member biasa tidak boleh melihat/menyebarkan kode undangan (selaras
    handlers bot), dan owner_id internal tidak diekspos.
    """
    if not isinstance(row, dict):
        return {}
    view = _sanitize(_pick(row, ("id", "name", "role", "member_count", "created_at")))
    if str(row.get("role") or "").lower() in ("owner", "admin") and row.get("invite_code"):
        view["invite_code"] = row["invite_code"]
    return view


def _rows(value):
    return value if isinstance(value, list) else []


def _strict_int(value):
    """int murni (bukan bool/float); string digit ASCII diterima.

    Digit Unicode (mis. "²") dan string digit raksasa (>4300 digit)
    membuat int() melempar ValueError — dulu lolos jadi 500, kini None.
    """
    if type(value) is int:
        return value
    if isinstance(value, str):
        text = value.strip()
        digits = text[1:] if text.startswith("-") else text
        if digits and len(digits) <= 18 and digits.isascii() and digits.isdigit():
            return int(text)
    return None


def _query_int(query, key, default, lo, hi):
    value = _strict_int(query.get(key, default)) if isinstance(query, dict) else None
    if value is None:
        value = default
    return max(lo, min(value, hi))


def _str_field(data, key, max_len):
    value = data.get(key)
    if not isinstance(value, str):
        return None
    value = value.strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        return None
    return value if 0 < len(value) <= max_len else None


def _parse_json_body(body):
    """Return (data dict, error tuple|None) untuk body POST/webhook."""
    if body is None or body == b"" or body == "":
        return {}, None
    if not isinstance(body, (bytes, str)):
        return None, _err(400, "body harus JSON valid")
    if len(body) > MAX_BODY_BYTES:
        return None, _err(413, "body terlalu besar")
    try:
        data = json.loads(body)
    except (ValueError, TypeError, RecursionError):
        # JSON bersarang ekstrem -> RecursionError, bukan 500.
        return None, _err(400, "body harus JSON valid")
    if not isinstance(data, dict):
        return None, _err(400, "body harus objek JSON")
    return data, None


async def _maintenance_error(repo):
    """503 bila mode maintenance ON (selaras guard bot), else None.

    Sebelumnya Mini App + webhook tetap jalan saat maintenance, hanya
    bot yang memblokir. Owner tidak dikecualikan di sini (webapi tidak
    menerima daftar owner); panel bot tetap bisa mematikan maintenance.
    """
    getter = getattr(repo, "get_platform_setting", None)
    if getter is None:
        return None
    try:
        maint = await getter("maintenance_mode")
    except Exception:
        return None
    if maint not in (True, 1, "1", "on", "true", "True"):
        return None
    message = None
    try:
        message = await getter("maintenance_message")
    except Exception:
        message = None
    if not isinstance(message, str) or not message.strip():
        message = "🛠 Bot sedang maintenance. Coba lagi nanti ya."
    return _err(503, message.strip()[:200])



async def _handle_webhook(repo, method, path, headers, body):
    """POST /api/webhook/run — auth X-API-Token pribadi, bukan initData."""
    if path != "/api/webhook/run":
        return _err(404, "endpoint tidak ditemukan")
    if method != "POST":
        return _err(405, "metode tidak diizinkan")
    token = _header(headers, "X-API-Token")
    if not isinstance(token, str) or not token.strip() or len(token) > 512 \
            or not hasattr(repo, "find_profile_by_api_token"):
        return _err(401, "token API tidak valid")
    try:
        profile = await repo.find_profile_by_api_token(token.strip())
    except Exception:
        profile = None
    if not isinstance(profile, dict) or not profile:
        return _err(401, "token API tidak valid")
    if _is_blocked(profile) or not profile.get("id"):
        return _err(403, "akun Anda dibatasi")
    maint = await _maintenance_error(repo)
    if maint is not None:
        return maint
    data, error = _parse_json_body(body)
    if error is not None:
        return error
    automation_id = _str_field(data, "automation_id", 128)
    target = _str_field(data, "target", 512)
    if not automation_id:
        return _err(400, "automation_id wajib diisi")
    if not target:
        return _err(400, "target wajib diisi")
    loop_raw = _strict_int(data.get("loop", 1))
    if loop_raw is None:
        return _err(400, "loop harus angka")
    loop_count = max(1, min(loop_raw, 100))
    owner_id = profile["id"]
    automation = await repo.get_automation(owner_id, automation_id)
    if automation is None and hasattr(repo, "get_shared_automation"):
        automation = await repo.get_shared_automation(owner_id, automation_id)
    if automation is None:
        return _err(404, "automation tidak ditemukan")
    job = await repo.create_job(owner_id, "automation", {
        "automation_id": automation_id, "target": target,
        "loop": loop_count, "source": "webhook"})
    return 202, {"ok": True, "job_id": job.get("id"),
                 "status": job.get("status", "queued")}


async def handle_api(repo, bot_token, method, path, query, headers, body):
    """Tangani satu request API; return (status, payload dict JSON-safe)."""
    method = str(method or "GET").upper()
    path = "/" + str(path or "").strip().strip("/")
    query = query or {}

    if path.startswith("/api/webhook"):
        try:
            return await _handle_webhook(repo, method, path, headers, body)
        except Exception as exc:
            logger.warning("webhook error type=%s", type(exc).__name__)
            return _err(500, "terjadi kesalahan server")

    user = validate_init_data(_header(headers, "X-Telegram-Init-Data"), bot_token)
    if user is None:
        return _err(401, "autentikasi tidak valid")

    try:
        profile = await repo.get_profile(user["id"])
        if profile is None:
            # first_name/username dari initData bisa bertipe apa pun di
            # payload hasil tanda tangan; hanya string wajar yang disimpan.
            first_name = user.get("first_name")
            username = user.get("username")
            profile = await repo.upsert_profile(
                user["id"],
                first_name.strip()[:128] if isinstance(first_name, str) else None,
                username.strip()[:64] if isinstance(username, str) else None)
        if not isinstance(profile, dict) or _is_blocked(profile) \
                or not profile.get("id"):
            return _err(403, "akun Anda dibatasi")
        maint = await _maintenance_error(repo)
        if maint is not None:
            return maint
        owner_id = profile["id"]

        if method == "GET":
            if path == "/api/me":
                return 200, {"ok": True, "me": _sanitize(_pick(profile, (
                    "telegram_user_id", "first_name", "username", "status", "is_supporter",
                     "donor_public")))}
            if path == "/api/dashboard":
                stats = await repo.dashboard_stats(owner_id)
                if not isinstance(stats, dict):
                    stats = {}
                if "join_today" not in stats and hasattr(repo, "usage_today"):
                    stats = {**stats, "join_today": await repo.usage_today(owner_id, "join")}
                return 200, {"ok": True, "dashboard": _sanitize({
                    **stats, "is_supporter": bool(profile.get("is_supporter")),
                    "unlimited": True})}
            if path == "/api/accounts":
                rows = _rows(await repo.list_accounts(owner_id))
                return 200, {"ok": True, "accounts": [
                    _sanitize(_pick(r, ("id", "name", "username", "phone_masked",
                                         "status", "created_at"))) for r in rows]}
            if path == "/api/automations":
                rows = _rows(await repo.list_automations(owner_id))
                return 200, {"ok": True, "automations": [
                    _sanitize(_pick(r, ("id", "name", "steps", "workspace_id",
                                         "created_at"))) for r in rows]}
            if path == "/api/jobs":
                limit = _query_int(query, "limit", 10, 1, 100)
                rows = _rows(await repo.list_jobs(owner_id, limit))
                return 200, {"ok": True, "jobs": [
                    _sanitize(_pick(r, ("id", "kind", "status", "result",
                                         "created_at", "finished_at"))) for r in rows]}
            if path == "/api/workspaces":
                rows = _rows(await repo.list_workspaces(owner_id))
                return 200, {"ok": True, "workspaces": [_workspace_view(r) for r in rows]}
            if path == "/api/stats":
                days = _query_int(query, "days", 7, 1, 30)
                series = {}
                for metric in ("send", "join"):
                    rows = []
                    if hasattr(repo, "usage_series"):
                        rows = await repo.usage_series(owner_id, metric, days)
                    series[metric] = [
                        {"day": str(r.get("day")),
                         "amount": _strict_int(r.get("amount")) or 0}
                        for r in _rows(rows) if isinstance(r, dict)]
                return 200, {"ok": True, "days": days, "stats": series}
            if path == "/api/gallery":
                limit = _query_int(query, "limit", 20, 1, 100)
                rows = []
                if hasattr(repo, "list_public_automations"):
                    rows = _rows(await repo.list_public_automations(limit))
                return 200, {"ok": True, "gallery": [
                    _sanitize(_pick(r, ("id", "name", "steps", "uses",
                                         "rating_avg", "rating_count")))
                    for r in rows]}
            if path == "/api/donors":
                donors, goal = [], {"target_idr": 0, "collected_idr": 0}
                if hasattr(repo, "list_public_donors"):
                    donors = _rows(await repo.list_public_donors(50))
                if hasattr(repo, "donation_goal"):
                    got = await repo.donation_goal()
                    if isinstance(got, dict):
                        goal = got
                return 200, {"ok": True, "donors": [
                    _sanitize(_pick(r, ("name", "total_idr"))) for r in donors],
                    "goal": _sanitize(goal)}
            if path == "/api/templates":
                rows = []
                if hasattr(repo, "list_templates"):
                    rows = _rows(await repo.list_templates(owner_id))
                return 200, {"ok": True, "templates": [
                    _sanitize(_pick(r, ("id", "name", "body", "created_at")))
                    for r in rows]}
            if path == "/api/favorites":
                rows = []
                if hasattr(repo, "list_favorite_targets"):
                    rows = _rows(await repo.list_favorite_targets(owner_id))
                return 200, {"ok": True, "favorites": [
                    _sanitize(_pick(r, ("id", "target", "label", "created_at")))
                    for r in rows]}
            if path in _POST_PATHS:
                return _err(405, "metode tidak diizinkan")
            return _err(404, "endpoint tidak ditemukan")

        if method == "POST":
            if path not in _POST_PATHS:
                if path in _GET_PATHS:
                    return _err(405, "metode tidak diizinkan")
                return _err(404, "endpoint tidak ditemukan")
            data, error = _parse_json_body(body)
            if error is not None:
                return error
            if path == "/api/gallery/copy":
                automation_id = _str_field(data, "automation_id", 128)
                if not automation_id or not hasattr(repo, "copy_public_automation"):
                    return _err(400, "automation_id wajib diisi")
                copied = await repo.copy_public_automation(owner_id, automation_id)
                if copied is None:
                    return _err(404, "template galeri tidak ditemukan")
                return 201, {"ok": True, "automation": _sanitize(
                    _pick(copied, ("id", "name", "steps", "created_at")))}
            if path == "/api/gallery/rate":
                automation_id = _str_field(data, "automation_id", 128)
                stars = _strict_int(data.get("stars"))
                if stars is None:
                    return _err(400, "stars harus 1-5")
                if not automation_id or not 1 <= stars <= 5 or not hasattr(repo, "rate_public_automation"):
                    return _err(400, "rating tidak valid")
                ok = await repo.rate_public_automation(owner_id, automation_id, stars)
                if not ok:
                    return _err(404, "template galeri tidak ditemukan")
                return 200, {"ok": True}
            if path == "/api/donors/visibility":
                if not hasattr(repo, "set_donor_public"):
                    return _err(404, "endpoint tidak ditemukan")
                if type(data.get("public")) is not bool:
                    return _err(400, "public harus boolean")
                await repo.set_donor_public(owner_id, data["public"])
                return 200, {"ok": True, "public": data["public"]}
            if path == "/api/workspaces":
                name = _str_field(data, "name", 80)
                if not name:
                    return _err(400, "nama workspace 1-80 karakter")
                try:
                    ws = await repo.create_workspace(owner_id, name)
                except Exception as exc:
                    if type(exc).__name__ == "QuotaExceeded":
                        return _err(409, "workspace belum bisa dibuat, coba lagi")
                    if isinstance(exc, ValueError):
                        return _err(400, "nama workspace tidak valid")
                    raise
                return 201, {"ok": True, "workspace": _workspace_view({**ws, "role": ws.get("role") or "owner"})}
            code = _str_field(data, "invite_code", 64)
            if not code:
                return _err(400, "kode undangan tidak valid")
            ws = await repo.join_workspace(owner_id, code)
            if ws is None:
                return _err(404, "kode undangan tidak ditemukan")
            return 200, {"ok": True, "workspace": _workspace_view(ws)}

        if path in _GET_PATHS or path in _POST_PATHS:
            return _err(405, "metode tidak diizinkan")
        return _err(404, "endpoint tidak ditemukan")
    except Exception as exc:  # jangan bocorkan detail internal/secret
        logger.warning("webapi error type=%s path=%r", type(exc).__name__, path[:200])
        return _err(500, "terjadi kesalahan server")
