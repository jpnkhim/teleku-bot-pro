"""Repository layer TeleKu Pro Fase 1 (Supabase Postgres / in-memory).

Semua akses data user WAJIB terfilter ``owner_id`` (= profiles.id).
Backend memakai koneksi Postgres langsung (service role / pooler) yang
melewati RLS, jadi filter owner_id di sini adalah isolasi utama; RLS di
migrasi adalah lapis kedua. Akses data milik owner lain selalu terlihat
sebagai "tidak ditemukan" (None/False), bukan error kepemilikan.
"""
from __future__ import annotations

import asyncio
import copy
import json
import secrets
import string
import uuid
from datetime import datetime, time, timedelta, timezone
from typing import Any, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:  # konstanta limit milik config.py; None = unlimited (tanpa limit)
    from .config import (
        MAX_ACCOUNTS, MAX_AUTOMATIONS, MAX_SCHEDULES, MAX_SEND_PER_DAY,
        MAX_WORKSPACE_MEMBERS, MAX_WORKSPACES_OWNED,
    )
except Exception:  # config belum ada saat test modul ini saja
    MAX_ACCOUNTS = None
    MAX_AUTOMATIONS = None
    MAX_SCHEDULES = None
    MAX_SEND_PER_DAY = None
    MAX_WORKSPACE_MEMBERS = None
    MAX_WORKSPACES_OWNED = None

DEFAULT_SETTINGS: dict[str, Any] = {"kirim_delay": 2, "parallel_batch": 3}
ACCOUNT_METADATA_FIELDS = ("id", "name", "username", "phone_masked", "status", "created_at")


class DuplicateAccount(Exception):
    """(owner_id, phone_hash) sudah ada untuk owner yang sama."""


class QuotaExceeded(Exception):
    """Legacy: dulu untuk kuota per user. Semua user kini tanpa limit,
    jadi repository tidak lagi melempar ini; dipertahankan untuk
    kompatibilitas pemanggil lama yang menangkapnya."""


class Repository(Protocol):
    async def upsert_profile(self, telegram_user_id: int, first_name: str | None,
                             username: str | None) -> dict: ...
    async def get_profile(self, telegram_user_id: int) -> dict | None: ...
    async def get_settings(self, owner_id: str) -> dict: ...
    async def set_setting(self, owner_id: str, key: str, value: Any) -> dict: ...
    async def list_accounts(self, owner_id: str) -> list[dict]: ...
    async def create_account(self, owner_id: str, *, name: str, username: str | None,
                             phone_masked: str, phone_hash: str, api_id: int,
                             session_ciphertext: str, api_hash_ciphertext: str,
                             key_version: int = 1,
                             password_2fa: str | None = None) -> dict: ...
    async def get_account_secret(self, owner_id: str, account_id: str) -> dict | None: ...
    async def delete_account(self, owner_id: str, account_id: str) -> bool: ...
    async def set_account_status(self, owner_id: str, account_id: str, status: str) -> bool: ...
    async def reserve_usage(self, owner_id: str, metric: str, amount: int,
                            daily_limit: int | None) -> bool: ...
    async def usage_today(self, owner_id: str, metric: str) -> int: ...
    async def dashboard_stats(self, owner_id: str) -> dict: ...
    async def claim_donation(self, owner_id: str, telegram_user_id: int,
                             amount_idr: int) -> dict: ...
    async def list_pending_donations(self) -> list[dict]: ...
    async def verify_donation(self, donation_id: str, verified_by: int) -> bool: ...
    async def get_profile_by_id(self, owner_id: str) -> dict | None: ...
    async def create_automation(self, owner_id: str, name: str, steps: list[dict]) -> dict: ...
    async def list_automations(self, owner_id: str) -> list[dict]: ...
    async def get_automation(self, owner_id: str, automation_id: str) -> dict | None: ...
    async def delete_automation(self, owner_id: str, automation_id: str) -> bool: ...
    async def create_schedule(self, owner_id: str, automation_id: str, mode: str,
                              value: Any, target: str,
                              timezone: str = "Asia/Jakarta") -> dict: ...
    async def list_schedules(self, owner_id: str) -> list[dict]: ...
    async def delete_schedule(self, owner_id: str, schedule_id: str) -> bool: ...
    async def set_schedule_enabled(self, owner_id: str, schedule_id: str,
                                   enabled: bool) -> bool: ...
    async def due_schedules(self, now_iso: str) -> list[dict]: ...
    async def mark_schedule_ran(self, schedule_id: str, next_run_at_iso: str) -> bool: ...
    async def claim_schedule(self, schedule_id: str, expected_next_run_iso: str,
                             new_next_run_iso: str) -> bool: ...
    async def create_job(self, owner_id: str, kind: str, payload: dict) -> dict: ...
    async def list_jobs(self, owner_id: str, limit: int = 10) -> list[dict]: ...
    async def finish_job(self, owner_id: str, job_id: str, status: str,
                         result: str) -> bool: ...
    # Fase 3 admin/audit/abuse: metadata agregat saja, TIDAK PERNAH
    # mengembalikan session/api_hash ciphertext maupun nomor penuh.
    async def admin_stats(self) -> dict: ...
    async def admin_list_users(self, limit: int = 20, offset: int = 0) -> list[dict]: ...
    async def admin_set_user_status(self, telegram_user_id: int, status: str) -> bool: ...
    async def admin_top_users(self, metric: str = "send", limit: int = 10) -> list[dict]: ...
    async def log_audit(self, actor_telegram_id: int, action: str, target: Any,
                        detail: str = "") -> dict: ...
    async def list_audit(self, limit: int = 20) -> list[dict]: ...
    async def abuse_signals(self) -> list[dict]: ...
    # Fase 4 workspace tim: berbagi template automation saja; akun Telegram
    # tidak pernah dibagi, menjalankan template memakai akun penjalan.
    async def create_workspace(self, owner_id: str, name: str) -> dict: ...
    async def list_workspaces(self, owner_id: str) -> list[dict]: ...
    async def join_workspace(self, owner_id: str, invite_code: str) -> dict | None: ...
    async def list_workspace_members(self, owner_id: str,
                                     workspace_id: str) -> list[dict] | None: ...
    async def leave_workspace(self, owner_id: str, workspace_id: str) -> bool: ...
    async def remove_workspace_member(self, owner_id: str, workspace_id: str,
                                      telegram_user_id: int) -> bool: ...
    async def set_member_role(self, owner_id: str, workspace_id: str,
                              telegram_user_id: int, role: str) -> bool: ...
    async def share_automation(self, owner_id: str, automation_id: str,
                               workspace_id: str) -> bool: ...
    async def list_shared_automations(self, owner_id: str,
                                      workspace_id: str) -> list[dict] | None: ...
    async def get_shared_automation(self, owner_id: str,
                                    automation_id: str) -> dict | None: ...
    # Fase 5: template/grup/favorit/referral/galeri/donatur/platform/
    # log akun/API token (plaintext, tanpa enkripsi)/antrean job/statistik/broadcast.
    async def create_template(self, owner_id: str, name: str, body: str) -> dict: ...
    async def list_templates(self, owner_id: str) -> list[dict]: ...
    async def get_template(self, owner_id: str, template_id: str) -> dict | None: ...
    async def delete_template(self, owner_id: str, template_id: str) -> bool: ...
    async def create_account_group(self, owner_id: str, name: str) -> dict: ...
    async def list_account_groups(self, owner_id: str) -> list[dict]: ...
    async def delete_account_group(self, owner_id: str, group_id: str) -> bool: ...
    async def set_account_group(self, owner_id: str, account_id: str,
                                group_id: str | None) -> bool: ...
    async def list_accounts_in_group(self, owner_id: str,
                                     group_id: str) -> list[dict]: ...
    async def add_favorite_target(self, owner_id: str, target: str,
                                  label: str = "") -> dict: ...
    async def list_favorite_targets(self, owner_id: str) -> list[dict]: ...
    async def delete_favorite_target(self, owner_id: str, favorite_id: str) -> bool: ...
    async def get_or_create_referral_code(self, owner_id: str) -> str: ...
    async def apply_referral(self, owner_id: str, code: str) -> bool: ...
    async def referral_stats(self, owner_id: str) -> dict: ...
    async def publish_automation(self, owner_id: str, automation_id: str) -> bool: ...
    async def list_public_automations(self, limit: int = 20) -> list[dict]: ...
    async def copy_public_automation(self, owner_id: str,
                                     automation_id: str) -> dict | None: ...
    async def rate_public_automation(self, owner_id: str, automation_id: str,
                                     stars: int) -> bool: ...
    async def set_donor_public(self, owner_id: str, public: bool) -> bool: ...
    async def list_public_donors(self, limit: int = 20) -> list[dict]: ...
    async def donation_goal(self) -> dict: ...
    async def get_platform_setting(self, key: str, default: Any = None) -> Any: ...
    async def set_platform_setting(self, key: str, value: Any) -> Any: ...
    async def set_language(self, owner_id: str, lang: str) -> bool: ...
    async def log_account_activity(self, owner_id: str, account_id: str,
                                   action: str, target: str = "",
                                   result: str = "") -> dict | None: ...
    async def list_account_activity(self, owner_id: str,
                                    account_id: str | None = None,
                                    limit: int = 20) -> list[dict]: ...
    async def create_api_token(self, owner_id: str, name: str = "") -> dict: ...
    async def list_api_tokens(self, owner_id: str) -> list[dict]: ...
    async def revoke_api_token(self, owner_id: str, token_id: str) -> bool: ...
    async def find_profile_by_api_token(self, token: str) -> dict | None: ...
    async def claim_next_job(self, worker_id: str) -> dict | None: ...
    async def update_job_progress(self, owner_id: str, job_id: str,
                                  progress: int, result: str = "") -> bool: ...
    async def requeue_stale_jobs(self, older_than_seconds: int = 900) -> int: ...
    async def usage_series(self, owner_id: str, metric: str,
                           days: int = 7) -> list[dict]: ...
    async def list_all_telegram_ids(self) -> list[int]: ...
    async def record_login_fingerprint(self, owner_id: str,
                                       fingerprint: str) -> bool: ...


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today_utc():
    return datetime.now(timezone.utc).date()


def _validate_donation(amount_idr: int) -> None:
    if isinstance(amount_idr, bool) or not isinstance(amount_idr, int) \
            or amount_idr <= 0:
        raise ValueError("amount_idr harus bilangan bulat positif")


def _is_uuid(value) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, AttributeError, TypeError):
        return False


def _require_uuid(value, label="id") -> str:
    if not _is_uuid(value):
        raise ValueError(f"{label} tidak valid")
    return str(value)


def _valid_telegram_id(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value != 0


def _require_telegram_id(value) -> int:
    if not _valid_telegram_id(value):
        raise ValueError("telegram_user_id tidak valid")
    return value


def _json_normalize(value, label="data"):
    """Normalisasi seperti jsonb Postgres (kunci int -> str) dan tolak
    nilai yang tidak bisa diserialisasi, agar InMemory == Postgres."""
    try:
        return json.loads(json.dumps(value, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} harus bisa diserialisasi JSON") from exc


def _validate_usage(metric, amount) -> str:
    metric = _require_text(metric, "metric", 100)
    if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
        raise ValueError("amount harus bilangan bulat positif")
    return metric


def _normalize_schedule_value(mode, value) -> str:
    if mode == "interval":
        if isinstance(value, bool):
            raise ValueError("interval harus angka detik")
        return str(int(value))
    hour, minute = str(value).strip().split(":")
    return f"{int(hour):02d}:{int(minute):02d}"


def _validate_automation(name: str, steps: list[dict]) -> str:
    name = name.strip() if isinstance(name, str) else ""
    if not name:
        raise ValueError("nama automation tidak boleh kosong")
    if not isinstance(steps, list) or not steps:
        raise ValueError("steps automation tidak boleh kosong")
    if len(steps) > 50:
        raise ValueError("steps automation maksimal 50")
    if any(not isinstance(step, dict) for step in steps):
        raise ValueError("setiap step automation harus dict")
    return name


def _parse_iso(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"timestamp ISO tidak valid: {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _initial_next_run(mode: str, value: Any, timezone_name: str,
                      now: datetime | None = None) -> datetime:
    """Hitung next_run_at awal (UTC aware) untuk jadwal baru."""
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if mode == "interval":
        if isinstance(value, bool):
            raise ValueError("interval harus angka detik")
        try:
            seconds = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("interval harus angka detik") from exc
        if seconds < 60:
            raise ValueError("interval minimal 60 detik")
        return now_utc + timedelta(seconds=seconds)
    if mode == "daily":
        try:
            tz = ZoneInfo(timezone_name or "Asia/Jakarta")
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"timezone tidak dikenal: {timezone_name!r}") from exc
        parts = str(value).strip().split(":")
        if len(parts) != 2:
            raise ValueError("jadwal daily harus format HH:MM")
        try:
            hour, minute = int(parts[0]), int(parts[1])
            run_time = time(hour, minute)
        except ValueError as exc:
            raise ValueError("jadwal daily harus format HH:MM valid") from exc
        local_now = now_utc.astimezone(tz)
        candidate = datetime.combine(local_now.date(), run_time, tzinfo=tz)
        if candidate <= local_now:
            candidate += timedelta(days=1)
        return candidate.astimezone(timezone.utc)
    raise ValueError("mode jadwal harus 'daily' atau 'interval'")


def _validate_schedule(mode: str, value: Any, target: str, timezone_name: str) -> str:
    target = target.strip() if isinstance(target, str) else ""
    if not target:
        raise ValueError("target jadwal tidak boleh kosong")
    _initial_next_run(mode, value, timezone_name)  # validasi mode/value/timezone
    return target


JOB_FINAL_STATUSES = {"succeeded", "failed", "cancelled"}
ADMIN_USER_STATUSES = {"active", "suspended", "banned"}
# Ambang sinyal abuse (Fase 3).
ABUSE_SHARED_PHONE_MIN_OWNERS = 3
# Sinyal saja (bukan limit): kirim >= ambang absolut ini per hari.
ABUSE_HEAVY_SENDER_MIN_PER_DAY = 10000
ABUSE_MANY_PROBLEM_MIN = 5
# Workspace tim (Fase 4): MAX_WORKSPACES_OWNED/MAX_WORKSPACE_MEMBERS dari
# config, keduanya None = unlimited.
WORKSPACE_ROLES = {"owner", "admin", "member"}
_INVITE_ALPHABET = string.ascii_letters + string.digits


def _new_invite_code() -> str:
    return "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(10))


def _validate_workspace_name(name: str) -> str:
    name = name.strip() if isinstance(name, str) else ""
    if not name:
        raise ValueError("nama workspace tidak boleh kosong")
    return name[:100]


def _clamp_limit(limit, default=20, maximum=100) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int):
        return max(1, min(default, maximum))
    return max(1, min(limit, maximum))


def _clamp_offset(offset) -> int:
    if isinstance(offset, bool) or not isinstance(offset, int):
        return 0
    return max(0, offset)


def _require_bool(value, label):
    if not isinstance(value, bool):
        raise ValueError(f"{label} harus boolean")
    return value


def _normalize_metric(metric) -> str:
    return _require_text(metric, "metric", 100)


def _validate_admin_status(status: str) -> str:
    if status not in ADMIN_USER_STATUSES:
        raise ValueError(f"status user tidak valid: {status!r}")
    return status


def _validate_audit(action: str, target, detail: str):
    action = action.strip() if isinstance(action, str) else ""
    if not action:
        raise ValueError("action audit tidak boleh kosong")
    # Target/detail dipotong agar audit tidak jadi tempat menyimpan secret.
    return action[:100], str(target)[:200], str(detail or "")[:500]


# --- Fase 5 helpers --------------------------------------------------------
def _require_text(value, label: str, max_len: int = 200) -> str:
    text = (value or "").strip() if isinstance(value, str) else ""
    if not text:
        raise ValueError(f"{label} tidak boleh kosong")
    return text[:max_len]


def _new_referral_code() -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(8))


def _validate_stars(stars) -> int:
    if isinstance(stars, bool) or not isinstance(stars, int) or not 1 <= stars <= 5:
        raise ValueError("stars harus bilangan bulat 1-5")
    return stars


def _validate_progress(progress) -> int:
    if isinstance(progress, bool) or not isinstance(progress, int) \
            or not 0 <= progress <= 100:
        raise ValueError("progress harus bilangan bulat 0-100")
    return progress


def _validate_days(days) -> int:
    if isinstance(days, bool) or not isinstance(days, int):
        raise ValueError("days harus bilangan bulat")
    return max(1, min(days, 3650))


# ---------------------------------------------------------------------------
# In-memory (test / dev tanpa database) — semantik sama dengan Postgres
# ---------------------------------------------------------------------------
class InMemoryRepository:
    def __init__(self, session_only: bool = False) -> None:
        # session_only: DB khusus session (split DB) — method akun tidak
        # menuntut profile/grup ada di DB yang sama.
        self.session_only = bool(session_only)
        self._profiles: dict[int, dict] = {}          # telegram_user_id -> profile
        self._settings: dict[str, dict] = {}          # owner_id -> settings
        self._accounts: dict[str, dict] = {}          # account_id -> row (termasuk secret)
        self._usage: dict[tuple[str, str, str], int] = {}  # (owner, metric, day)
        self._donations: dict[str, dict] = {}
        self._automations: dict[str, dict] = {}
        self._schedules: dict[str, dict] = {}
        self._jobs: dict[str, dict] = {}
        self._audit: list[dict] = []
        self._workspaces: dict[str, dict] = {}
        # (workspace_id, profile_id) -> {workspace_id, profile_id, role, created_at}
        self._workspace_members: dict[tuple[str, str], dict] = {}
        self._profile_created: dict[str, str] = {}  # owner_id -> created_at ISO
        # Fase 5
        self._templates: dict[str, dict] = {}
        self._account_groups: dict[str, dict] = {}
        self._favorite_targets: dict[str, dict] = {}
        self._referral_codes: dict[str, str] = {}   # owner_id -> code
        self._referred_by: dict[str, str] = {}      # owner_id -> referrer owner_id
        self._donor_public: set[str] = set()
        self._automation_ratings: dict[tuple[str, str], int] = {}
        self._platform_settings: dict[str, Any] = {}
        self._account_activity: list[dict] = []
        self._api_tokens: dict[str, dict] = {}      # id -> row (token plaintext di kolom token_hash)
        self._login_fingerprints: dict[str, set[str]] = {}  # owner -> fingerprint apa adanya

    async def upsert_profile(self, telegram_user_id, first_name, username):
        _require_telegram_id(telegram_user_id)
        if (first_name is not None and not isinstance(first_name, str)) or \
                (username is not None and not isinstance(username, str)):
            raise ValueError("first_name/username harus teks")
        profile = self._profiles.get(telegram_user_id)
        if profile is None:
            profile = {
                "id": str(uuid.uuid4()),
                "telegram_user_id": telegram_user_id,
                "first_name": first_name,
                "username": username,
                "status": "active",
                "is_supporter": False,
            }
            self._profiles[telegram_user_id] = profile
            self._profile_created[profile["id"]] = _now_iso()
        else:
            profile["first_name"] = first_name
            profile["username"] = username
        return copy.deepcopy(profile)

    async def get_profile(self, telegram_user_id):
        if not _valid_telegram_id(telegram_user_id):
            return None
        profile = self._profiles.get(telegram_user_id)
        return copy.deepcopy(profile) if profile else None

    async def get_profile_by_id(self, owner_id):
        for profile in self._profiles.values():
            if profile["id"] == owner_id:
                return copy.deepcopy(profile)
        return None

    async def get_settings(self, owner_id):
        merged = copy.deepcopy(DEFAULT_SETTINGS)
        if isinstance(owner_id, str):
            merged.update(copy.deepcopy(self._settings.get(owner_id, {})))
        return merged

    async def set_setting(self, owner_id, key, value):
        if not isinstance(key, str) or not key:
            raise ValueError("key setting tidak valid")
        if not self._profile_exists(owner_id):
            raise ValueError("profile tidak ditemukan")
        self._settings.setdefault(owner_id, {})[key] = _json_normalize(value, "setting")
        return await self.get_settings(owner_id)

    def _own_accounts(self, owner_id):
        return [a for a in self._accounts.values() if a["owner_id"] == owner_id]

    async def list_accounts(self, owner_id):
        rows = sorted(self._own_accounts(owner_id), key=lambda a: a["created_at"])
        return [{k: row[k] for k in ACCOUNT_METADATA_FIELDS} for row in rows]

    async def create_account(self, owner_id, *, name, username, phone_masked, phone_hash,
                             api_id, session_ciphertext, api_hash_ciphertext, key_version=1,
                             password_2fa=None):
        if password_2fa is not None and not isinstance(password_2fa, str):
            raise ValueError("password_2fa harus teks")
        if not isinstance(name, str) or not name.strip() or \
                (username is not None and not isinstance(username, str)) or \
                not isinstance(phone_masked, str) or not phone_masked or \
                not isinstance(phone_hash, str) or not phone_hash or \
                isinstance(api_id, bool) or not isinstance(api_id, int) or \
                not isinstance(session_ciphertext, str) or \
                not isinstance(api_hash_ciphertext, str) or \
                isinstance(key_version, bool) or not isinstance(key_version, int):
            raise ValueError("field akun tidak valid")
        if not self.session_only and not self._profile_exists(owner_id):
            raise ValueError("profile tidak ditemukan")
        own = self._own_accounts(owner_id)
        if any(a["phone_hash"] == phone_hash for a in own):
            raise DuplicateAccount("nomor ini sudah terdaftar di akun Anda")
        row = {
            "id": str(uuid.uuid4()), "owner_id": owner_id, "name": name,
            "username": username, "phone_masked": phone_masked,
            "phone_hash": phone_hash, "api_id": api_id,
            "session_ciphertext": session_ciphertext,
            "api_hash_ciphertext": api_hash_ciphertext,
            # Plaintext sesuai keputusan tanpa enkripsi; hanya keluar
            # lewat get_account_secret, tidak di metadata.
            "password_2fa": password_2fa or None,
            "key_version": key_version, "status": "aktif", "group_id": None,
            "created_at": _now_iso(),
        }
        self._accounts[row["id"]] = row
        return {k: row[k] for k in ACCOUNT_METADATA_FIELDS}

    async def get_account_secret(self, owner_id, account_id):
        row = self._accounts.get(account_id)
        if row is None or row["owner_id"] != owner_id:
            return None
        return copy.deepcopy(row)

    async def delete_account(self, owner_id, account_id):
        row = self._accounts.get(account_id)
        if row is None or row["owner_id"] != owner_id:
            return False
        del self._accounts[account_id]
        # FK cascade Postgres menghapus log aktivitas akun ini.
        self._account_activity = [r for r in self._account_activity
                                  if r["account_id"] != account_id]
        return True

    async def set_account_status(self, owner_id, account_id, status):
        if not isinstance(status, str) or not status.strip():
            raise ValueError("status akun harus teks")
        row = self._accounts.get(account_id)
        if row is None or row["owner_id"] != owner_id:
            return False
        row["status"] = status
        return True

    async def reserve_usage(self, owner_id, metric, amount, daily_limit):
        metric = _validate_usage(metric, amount)
        if daily_limit is not None and (isinstance(daily_limit, bool)
                or not isinstance(daily_limit, int) or daily_limit < 0):
            raise ValueError("daily_limit harus bilangan bulat >= 0 atau None")
        if not self._profile_exists(owner_id):
            raise ValueError("profile tidak ditemukan")
        key = (owner_id, metric, _today_utc().isoformat())
        current = self._usage.get(key, 0)
        # daily_limit None = unlimited: selalu berhasil, tetap dicatat.
        if daily_limit is not None and current + amount > daily_limit:
            return False
        self._usage[key] = current + amount
        return True

    async def usage_today(self, owner_id, metric):
        return self._usage.get(
            (owner_id, _normalize_metric(metric), _today_utc().isoformat()), 0)

    async def dashboard_stats(self, owner_id):
        own = self._own_accounts(owner_id)
        active = sum(1 for a in own if a["status"] == "aktif")
        return {
            "accounts_total": len(own),
            "accounts_active": active,
            "accounts_problem": len(own) - active,
            "send_today": 0 if self.session_only else await self.usage_today(owner_id, "send"),
        }

    async def claim_donation(self, owner_id, telegram_user_id, amount_idr):
        _validate_donation(amount_idr)
        profile = next((p for p in self._profiles.values()
                        if p["id"] == owner_id), None)
        if profile is None:
            raise ValueError("profile tidak ditemukan")
        if not _valid_telegram_id(telegram_user_id) or \
                profile["telegram_user_id"] != telegram_user_id:
            raise ValueError("telegram_user_id tidak cocok dengan owner")
        row = {
            "id": str(uuid.uuid4()), "owner_id": owner_id,
            "telegram_user_id": telegram_user_id, "amount_idr": amount_idr,
            "status": "claimed", "is_anonymous": False,
            "verified_by": None, "verified_at": None, "created_at": _now_iso(),
        }
        self._donations[row["id"]] = row
        return copy.deepcopy(row)

    async def list_pending_donations(self):
        rows = [d for d in self._donations.values() if d["status"] == "claimed"]
        return copy.deepcopy(sorted(rows, key=lambda d: d["created_at"]))

    async def verify_donation(self, donation_id, verified_by):
        if not _valid_telegram_id(verified_by):
            return False
        row = self._donations.get(donation_id)
        if row is None or row["status"] != "claimed":
            return False
        row["status"] = "verified"
        row["verified_by"] = verified_by
        row["verified_at"] = _now_iso()
        for profile in self._profiles.values():
            if profile["id"] == row["owner_id"]:
                profile["is_supporter"] = True
        return True


    # -- automations / schedules / jobs (Fase 2) ---------------------------
    async def create_automation(self, owner_id, name, steps):
        name = _validate_automation(name, steps)
        steps = _json_normalize(steps, "steps")
        if not self._profile_exists(owner_id):
            raise ValueError("profile tidak ditemukan")
        own = [a for a in self._automations.values() if a["owner_id"] == owner_id]
        row = {"id": str(uuid.uuid4()), "owner_id": owner_id, "name": name,
               "steps": copy.deepcopy(steps), "workspace_id": None,
               "is_public": False, "public_uses": 0,
               "created_at": _now_iso()}
        self._automations[row["id"]] = row
        return copy.deepcopy(row)

    async def list_automations(self, owner_id):
        rows = [a for a in self._automations.values() if a["owner_id"] == owner_id]
        return copy.deepcopy(sorted(rows, key=lambda a: a["created_at"]))

    async def get_automation(self, owner_id, automation_id):
        row = self._automations.get(automation_id)
        if row is None or row["owner_id"] != owner_id:
            return None
        return copy.deepcopy(row)

    async def delete_automation(self, owner_id, automation_id):
        row = self._automations.get(automation_id)
        if row is None or row["owner_id"] != owner_id:
            return False
        del self._automations[automation_id]
        self._automation_ratings = {
            k: v for k, v in self._automation_ratings.items()
            if k[0] != automation_id}
        # Jadwal yang menunjuk automation ini ikut hilang (cascade di SQL).
        self._schedules = {k: v for k, v in self._schedules.items()
                           if v["automation_id"] != automation_id}
        return True

    async def create_schedule(self, owner_id, automation_id, mode, value, target,
                              timezone="Asia/Jakarta"):
        target = _validate_schedule(mode, value, target, timezone)
        automation = self._automations.get(automation_id)
        if automation is None or automation["owner_id"] != owner_id:
            raise ValueError("automation tidak ditemukan")
        own = [x for x in self._schedules.values() if x["owner_id"] == owner_id]
        row = {"id": str(uuid.uuid4()), "owner_id": owner_id,
               "automation_id": automation_id, "mode": mode,
               "value": _normalize_schedule_value(mode, value),
               "target": target, "timezone": timezone or "Asia/Jakarta",
               "enabled": True,
               "next_run_at": _initial_next_run(mode, value, timezone).isoformat(),
               "last_run_at": None, "created_at": _now_iso()}
        self._schedules[row["id"]] = row
        return copy.deepcopy(row)

    async def list_schedules(self, owner_id):
        rows = [x for x in self._schedules.values() if x["owner_id"] == owner_id]
        return copy.deepcopy(sorted(rows, key=lambda x: x["created_at"]))

    async def delete_schedule(self, owner_id, schedule_id):
        row = self._schedules.get(schedule_id)
        if row is None or row["owner_id"] != owner_id:
            return False
        del self._schedules[schedule_id]
        return True

    async def set_schedule_enabled(self, owner_id, schedule_id, enabled):
        _require_bool(enabled, "enabled")
        row = self._schedules.get(schedule_id)
        if row is None or row["owner_id"] != owner_id:
            return False
        row["enabled"] = enabled
        if enabled:
            # Aktifkan ulang: jadwalkan dari sekarang, jangan langsung due
            # karena next_run_at lama sudah lewat.
            row["next_run_at"] = _initial_next_run(
                row["mode"], row["value"], row["timezone"]).isoformat()
        return True

    async def due_schedules(self, now_iso):
        now = _parse_iso(now_iso)
        rows = [x for x in self._schedules.values()
                if x["enabled"] and _parse_iso(x["next_run_at"]) <= now]
        return copy.deepcopy(sorted(rows, key=lambda x: x["next_run_at"]))

    async def mark_schedule_ran(self, schedule_id, next_run_at_iso):
        row = self._schedules.get(schedule_id)
        if row is None:
            return False
        row["last_run_at"] = _now_iso()
        row["next_run_at"] = _parse_iso(next_run_at_iso).isoformat()
        return True

    async def claim_schedule(self, schedule_id, expected_next_run_iso,
                             new_next_run_iso):
        """Claim atomik: hanya berhasil bila next_run_at masih yang diharapkan."""
        row = self._schedules.get(schedule_id)
        if row is None or not row.get("enabled", True):
            return False
        try:
            expected = _parse_iso(expected_next_run_iso)
            current = _parse_iso(row["next_run_at"])
        except Exception:
            return False
        if current != expected:
            return False
        row["last_run_at"] = _now_iso()
        row["next_run_at"] = _parse_iso(new_next_run_iso).isoformat()
        return True

    async def create_job(self, owner_id, kind, payload):
        kind = kind.strip() if isinstance(kind, str) else ""
        if not kind:
            raise ValueError("kind job tidak boleh kosong")
        if not isinstance(payload, dict):
            raise ValueError("payload job harus dict")
        if not self._profile_exists(owner_id):
            raise ValueError("profile tidak ditemukan")
        row = {"id": str(uuid.uuid4()), "owner_id": owner_id, "kind": kind,
               "payload": _json_normalize(payload, "payload"), "status": "queued",
               "result": None, "progress": 0, "worker_id": None,
               "claimed_at": None,
               "created_at": _now_iso(), "finished_at": None}
        self._jobs[row["id"]] = row
        return copy.deepcopy(row)

    async def list_jobs(self, owner_id, limit=10):
        limit = _clamp_limit(limit, default=10)
        rows = [j for j in self._jobs.values() if j["owner_id"] == owner_id]
        rows.sort(key=lambda j: j["created_at"], reverse=True)
        return copy.deepcopy(rows[:limit])

    async def finish_job(self, owner_id, job_id, status, result):
        if status not in JOB_FINAL_STATUSES:
            raise ValueError(f"status akhir job tidak valid: {status!r}")
        row = self._jobs.get(job_id)
        if row is None or row["owner_id"] != owner_id:
            return False
        if result is not None and not isinstance(result, str):
            raise ValueError("result job harus teks")
        if row["status"] in JOB_FINAL_STATUSES:
            return False  # status akhir tidak boleh ditimpa worker lain
        row["status"] = status
        row["result"] = result
        row["finished_at"] = _now_iso()
        return True

    # -- admin / audit / abuse (Fase 3) ------------------------------------
    # Hanya metadata agregat; tidak ada ciphertext/nomor penuh di sini.
    async def admin_stats(self):
        profiles = list(self._profiles.values())
        accounts = list(self._accounts.values())
        today = _today_utc().isoformat()
        jobs_today = [j for j in self._jobs.values()
                      if str(j["created_at"])[:10] == today]
        return {
            "total_users": 0 if self.session_only else len(profiles),
            "active_users": 0 if self.session_only else sum(1 for p in profiles if p["status"] == "active"),
            "banned_users": 0 if self.session_only else sum(1 for p in profiles if p["status"] == "banned"),
            "supporters": 0 if self.session_only else sum(1 for p in profiles if p["is_supporter"]),
            "total_accounts": len(accounts),
            "accounts_aktif": sum(1 for a in accounts if a["status"] == "aktif"),
            "accounts_bermasalah": sum(1 for a in accounts if a["status"] != "aktif"),
            "sends_today": 0 if self.session_only else sum(v for (o, m, d), v in self._usage.items()
                               if m == "send" and d == today),
            "joins_today": 0 if self.session_only else sum(v for (o, m, d), v in self._usage.items()
                               if m == "join" and d == today),
            "jobs_today": 0 if self.session_only else len(jobs_today),
            "jobs_failed_today": 0 if self.session_only else sum(1 for j in jobs_today if j["status"] == "failed"),
            "donations_pending": sum(1 for d in self._donations.values()
                                     if d["status"] == "claimed"),
            "donations_verified_total_idr": sum(
                d["amount_idr"] for d in self._donations.values()
                if d["status"] == "verified"),
        }

    async def admin_list_users(self, limit=20, offset=0):
        limit = _clamp_limit(limit)
        offset = _clamp_offset(offset)
        profiles = sorted(
            self._profiles.values(),
            key=lambda p: self._profile_created.get(p["id"], ""), reverse=True)
        return [{
            "id": p["id"], "telegram_user_id": p["telegram_user_id"],
            "first_name": p["first_name"], "username": p["username"],
            "status": p["status"], "is_supporter": p["is_supporter"],
            "account_count": len(self._own_accounts(p["id"])),
            "created_at": self._profile_created.get(p["id"]),
        } for p in profiles[offset:offset + limit]]

    async def admin_set_user_status(self, telegram_user_id, status):
        _validate_admin_status(status)
        if not _valid_telegram_id(telegram_user_id):
            return False
        profile = self._profiles.get(telegram_user_id)
        if profile is None:
            return False
        profile["status"] = status
        return True

    async def admin_top_users(self, metric="send", limit=10):
        metric = _normalize_metric(metric)
        limit = _clamp_limit(limit, default=10)
        today = _today_utc().isoformat()
        by_id = {p["id"]: p for p in self._profiles.values()}
        rows = []
        for (owner, m, day), amount in self._usage.items():
            if m == metric and day == today and amount > 0 and owner in by_id:
                p = by_id[owner]
                rows.append({
                    "owner_id": owner, "telegram_user_id": p["telegram_user_id"],
                    "first_name": p["first_name"], "username": p["username"],
                    "metric": metric, "amount": amount,
                })
        rows.sort(key=lambda r: r["amount"], reverse=True)
        return rows[:limit]

    async def log_audit(self, actor_telegram_id, action, target, detail=""):
        _require_telegram_id(actor_telegram_id)
        action, target, detail = _validate_audit(action, target, detail)
        row = {"id": str(uuid.uuid4()), "actor_telegram_id": actor_telegram_id,
               "action": action, "target": target, "detail": detail,
               "created_at": _now_iso()}
        self._audit.append(row)
        return copy.deepcopy(row)

    async def list_audit(self, limit=20):
        limit = _clamp_limit(limit)
        return copy.deepcopy(list(reversed(self._audit))[:limit])

    async def abuse_signals(self):
        signals = []
        by_id = {p["id"]: p for p in self._profiles.values()}
        # Nomor (phone_hash) yang sama dipakai >=3 owner berbeda.
        owners_by_hash: dict[str, set] = {}
        for a in self._accounts.values():
            owners_by_hash.setdefault(a["phone_hash"], set()).add(a["owner_id"])
        for phone_hash, owners in owners_by_hash.items():
            if len(owners) >= ABUSE_SHARED_PHONE_MIN_OWNERS:
                signals.append({
                    "type": "shared_phone",
                    "detail": (f"{len(owners)} user memakai nomor yang sama "
                               f"(hash {str(phone_hash)[:8]}…)"),
                    "count": len(owners),
                })
        # Pengirim berat: ambang absolut, sinyal saja (tanpa limit).
        today = _today_utc().isoformat()
        heavy_rows = [] if self.session_only else [{"owner_id": o, "amount": v,
                       "telegram_user_id": by_id[o]["telegram_user_id"]}
                      for (o, m, d), v in self._usage.items()
                      if m == "send" and d == today and o in by_id]
        for row in sorted(heavy_rows, key=lambda r: -r["amount"]):
            if row["amount"] >= ABUSE_HEAVY_SENDER_MIN_PER_DAY:
                signals.append({
                    "type": "heavy_sender",
                    "detail": (f"user {row['telegram_user_id']} kirim "
                               f"{row['amount']} hari ini (tanpa limit)"),
                    "count": row["amount"],
                    "telegram_user_id": row["telegram_user_id"],
                    "owner_id": row["owner_id"],
                })
        # Banyak akun bermasalah dalam satu user.
        problem: dict[str, int] = {}
        for a in self._accounts.values():
            if a["status"] != "aktif":
                problem[a["owner_id"]] = problem.get(a["owner_id"], 0) + 1
        for owner, count in problem.items():
            if count >= ABUSE_MANY_PROBLEM_MIN and (owner in by_id or self.session_only):
                tid = by_id[owner]["telegram_user_id"] if owner in by_id else None
                signals.append({
                    "type": "many_problem_accounts",
                    "detail": (f"user {tid} punya {count} akun bermasalah"
                               if tid is not None else
                               f"owner {owner} punya {count} akun bermasalah"),
                    "count": count,
                    "telegram_user_id": tid,
                    "owner_id": owner,
                })
        return signals


    # -- workspace tim (Fase 4) -------------------------------------------
    def _ws_view(self, workspace, owner_id):
        members = [m for m in self._workspace_members.values()
                   if m["workspace_id"] == workspace["id"]]
        mine = self._workspace_members.get((workspace["id"], owner_id))
        view = copy.deepcopy(workspace)
        view["role"] = mine["role"] if mine else None
        if view["role"] not in ("owner", "admin"):
            view["invite_code"] = None  # member biasa tidak boleh menyebar undangan
        view["member_count"] = len(members)
        return view

    def _profile_by_telegram(self, telegram_user_id):
        if not _valid_telegram_id(telegram_user_id):
            return None
        return self._profiles.get(telegram_user_id)

    async def create_workspace(self, owner_id, name):
        name = _validate_workspace_name(name)
        if not any(p["id"] == owner_id for p in self._profiles.values()):
            raise ValueError("profile tidak ditemukan")
        code = _new_invite_code()
        while any(w["invite_code"] == code for w in self._workspaces.values()):
            code = _new_invite_code()
        row = {"id": str(uuid.uuid4()), "owner_id": owner_id, "name": name,
               "invite_code": code, "created_at": _now_iso()}
        self._workspaces[row["id"]] = row
        self._workspace_members[(row["id"], owner_id)] = {
            "workspace_id": row["id"], "profile_id": owner_id,
            "role": "owner", "created_at": _now_iso()}
        return self._ws_view(row, owner_id)

    async def list_workspaces(self, owner_id):
        rows = [self._workspaces[m["workspace_id"]]
                for m in self._workspace_members.values()
                if m["profile_id"] == owner_id
                and m["workspace_id"] in self._workspaces]
        rows.sort(key=lambda w: w["created_at"])
        return [self._ws_view(w, owner_id) for w in rows]

    async def join_workspace(self, owner_id, invite_code):
        code = (invite_code or "").strip()
        workspace = next((w for w in self._workspaces.values()
                          if w["invite_code"] == code), None)
        if workspace is None or not code:
            return None
        if not self._profile_exists(owner_id):
            raise ValueError("profile tidak ditemukan")
        if (workspace["id"], owner_id) in self._workspace_members:
            return self._ws_view(workspace, owner_id)
        self._workspace_members[(workspace["id"], owner_id)] = {
            "workspace_id": workspace["id"], "profile_id": owner_id,
            "role": "member", "created_at": _now_iso()}
        return self._ws_view(workspace, owner_id)

    async def list_workspace_members(self, owner_id, workspace_id):
        if (workspace_id, owner_id) not in self._workspace_members:
            return None
        by_id = {p["id"]: p for p in self._profiles.values()}
        rows = [m for m in self._workspace_members.values()
                if m["workspace_id"] == workspace_id]
        rows.sort(key=lambda m: m["created_at"])
        out = []
        for m in rows:
            profile = by_id.get(m["profile_id"], {})
            out.append({
                "telegram_user_id": profile.get("telegram_user_id"),
                "first_name": profile.get("first_name"),
                "username": profile.get("username"),
                "role": m["role"],
            })
        return out

    async def leave_workspace(self, owner_id, workspace_id):
        mine = self._workspace_members.get((workspace_id, owner_id))
        if mine is None or mine["role"] == "owner":
            return False
        del self._workspace_members[(workspace_id, owner_id)]
        return True

    async def remove_workspace_member(self, owner_id, workspace_id,
                                      telegram_user_id):
        mine = self._workspace_members.get((workspace_id, owner_id))
        if mine is None or mine["role"] not in ("owner", "admin"):
            return False
        target_profile = self._profile_by_telegram(telegram_user_id)
        if target_profile is None:
            return False
        target = self._workspace_members.get((workspace_id, target_profile["id"]))
        if target is None or target["role"] == "owner":
            return False
        # Admin hanya boleh mengeluarkan member biasa; owner siapa pun
        # selain owner workspace.
        if mine["role"] == "admin" and target["role"] != "member":
            return False
        del self._workspace_members[(workspace_id, target_profile["id"])]
        return True

    async def set_member_role(self, owner_id, workspace_id, telegram_user_id,
                              role):
        if role not in ("admin", "member"):
            raise ValueError("role harus 'admin' atau 'member'")
        mine = self._workspace_members.get((workspace_id, owner_id))
        if mine is None or mine["role"] != "owner":
            return False
        target_profile = self._profile_by_telegram(telegram_user_id)
        if target_profile is None:
            return False
        target = self._workspace_members.get((workspace_id, target_profile["id"]))
        if target is None or target["role"] == "owner":
            return False
        target["role"] = role
        return True

    async def share_automation(self, owner_id, automation_id, workspace_id):
        automation = self._automations.get(automation_id)
        if automation is None or automation["owner_id"] != owner_id:
            return False
        if (workspace_id, owner_id) not in self._workspace_members:
            return False
        automation["workspace_id"] = workspace_id
        return True

    def _shared_view(self, automation):
        by_id = {p["id"]: p for p in self._profiles.values()}
        sharer = by_id.get(automation["owner_id"], {})
        return {
            "id": automation["id"], "name": automation["name"],
            "steps": copy.deepcopy(automation["steps"]),
            "owner_id": automation["owner_id"],
            "workspace_id": automation.get("workspace_id"),
            "shared_by_telegram_id": sharer.get("telegram_user_id"),
            "created_at": automation["created_at"],
        }

    async def list_shared_automations(self, owner_id, workspace_id):
        if (workspace_id, owner_id) not in self._workspace_members:
            return None
        rows = [a for a in self._automations.values()
                if a.get("workspace_id") == workspace_id]
        rows.sort(key=lambda a: a["created_at"])
        return [self._shared_view(a) for a in rows]

    async def get_shared_automation(self, owner_id, automation_id):
        automation = self._automations.get(automation_id)
        if automation is None or not automation.get("workspace_id"):
            return None
        if (automation["workspace_id"], owner_id) not in self._workspace_members:
            return None
        return self._shared_view(automation)

    # -- Fase 5 ------------------------------------------------------------
    def _profile_exists(self, owner_id):
        return any(p["id"] == owner_id for p in self._profiles.values())

    async def create_template(self, owner_id, name, body):
        if not self._profile_exists(owner_id):
            raise ValueError("profile tidak ditemukan")
        row = {"id": str(uuid.uuid4()), "owner_id": owner_id,
               "name": _require_text(name, "nama template", 100),
               "body": _require_text(body, "isi template", 10000),
               "created_at": _now_iso()}
        self._templates[row["id"]] = row
        return copy.deepcopy(row)

    async def list_templates(self, owner_id):
        rows = [t for t in self._templates.values() if t["owner_id"] == owner_id]
        return copy.deepcopy(sorted(rows, key=lambda t: t["created_at"]))

    async def get_template(self, owner_id, template_id):
        row = self._templates.get(template_id)
        if row is None or row["owner_id"] != owner_id:
            return None
        return copy.deepcopy(row)

    async def delete_template(self, owner_id, template_id):
        row = self._templates.get(template_id)
        if row is None or row["owner_id"] != owner_id:
            return False
        del self._templates[template_id]
        return True

    async def create_account_group(self, owner_id, name):
        if not self._profile_exists(owner_id):
            raise ValueError("profile tidak ditemukan")
        row = {"id": str(uuid.uuid4()), "owner_id": owner_id,
               "name": _require_text(name, "nama grup", 100),
               "created_at": _now_iso()}
        self._account_groups[row["id"]] = row
        return {**copy.deepcopy(row), "account_count": 0}

    async def list_account_groups(self, owner_id):
        rows = [g for g in self._account_groups.values()
                if g["owner_id"] == owner_id]
        rows.sort(key=lambda g: g["created_at"])
        return [{**copy.deepcopy(g),
                 "account_count": sum(1 for a in self._accounts.values()
                                      if a.get("group_id") == g["id"]
                                      and a["owner_id"] == owner_id)}
                for g in rows]

    async def delete_account_group(self, owner_id, group_id):
        row = self._account_groups.get(group_id)
        if row is not None and row["owner_id"] != owner_id:
            return False
        if row is None and not self.session_only:
            return False
        # session_only: grup hidup di user DB; di sini cukup lepaskan akun.
        if row is not None:
            del self._account_groups[group_id]
        touched = False
        for account in self._accounts.values():
            if account.get("group_id") == group_id and account["owner_id"] == owner_id:
                account["group_id"] = None  # set null, akun tidak terhapus
                touched = True
        return row is not None or touched

    async def set_account_group(self, owner_id, account_id, group_id):
        account = self._accounts.get(account_id)
        if account is None or account["owner_id"] != owner_id:
            return False
        if group_id is not None and not self.session_only:
            group = self._account_groups.get(group_id)
            if group is None or group["owner_id"] != owner_id:
                return False
        account["group_id"] = group_id
        return True

    async def list_accounts_in_group(self, owner_id, group_id):
        if not self.session_only:
            group = self._account_groups.get(group_id)
            if group is None or group["owner_id"] != owner_id:
                return []
        rows = [a for a in self._own_accounts(owner_id)
                if a.get("group_id") == group_id]
        rows.sort(key=lambda a: a["created_at"])
        return [{k: row[k] for k in ACCOUNT_METADATA_FIELDS} for row in rows]

    async def add_favorite_target(self, owner_id, target, label=""):
        if not self._profile_exists(owner_id):
            raise ValueError("profile tidak ditemukan")
        target = _require_text(target, "target favorit", 500)
        for row in self._favorite_targets.values():
            if row["owner_id"] == owner_id and row["target"] == target:
                row["label"] = str(label or "")[:100]
                return copy.deepcopy(row)
        row = {"id": str(uuid.uuid4()), "owner_id": owner_id, "target": target,
               "label": str(label or "")[:100], "created_at": _now_iso()}
        self._favorite_targets[row["id"]] = row
        return copy.deepcopy(row)

    async def list_favorite_targets(self, owner_id):
        rows = [f for f in self._favorite_targets.values()
                if f["owner_id"] == owner_id]
        return copy.deepcopy(sorted(rows, key=lambda f: f["created_at"]))

    async def delete_favorite_target(self, owner_id, favorite_id):
        row = self._favorite_targets.get(favorite_id)
        if row is None or row["owner_id"] != owner_id:
            return False
        del self._favorite_targets[favorite_id]
        return True

    async def get_or_create_referral_code(self, owner_id):
        if not self._profile_exists(owner_id):
            raise ValueError("profile tidak ditemukan")
        code = self._referral_codes.get(owner_id)
        if code is None:
            code = _new_referral_code()
            while code in self._referral_codes.values():
                code = _new_referral_code()
            self._referral_codes[owner_id] = code
        return code

    async def apply_referral(self, owner_id, code):
        code = (code or "").strip().upper()
        if not self._profile_exists(owner_id):
            return False
        if not code or owner_id in self._referred_by:
            return False
        referrer = next((o for o, c in self._referral_codes.items()
                         if c == code), None)
        if referrer is None or referrer == owner_id:
            return False
        self._referred_by[owner_id] = referrer
        return True

    async def referral_stats(self, owner_id):
        return {"code": await self.get_or_create_referral_code(owner_id),
                "invited": sum(1 for r in self._referred_by.values()
                               if r == owner_id)}

    async def publish_automation(self, owner_id, automation_id):
        row = self._automations.get(automation_id)
        if row is None or row["owner_id"] != owner_id:
            return False
        row["is_public"] = True
        return True

    def _public_view(self, automation):
        stars = [v for (aid, _), v in self._automation_ratings.items()
                 if aid == automation["id"]]
        return {"id": automation["id"], "name": automation["name"],
                "steps": copy.deepcopy(automation["steps"]),
                "uses": automation.get("public_uses", 0),
                "rating_avg": (int(sum(stars) * 100 / len(stars) + 0.5) / 100) if stars else 0.0,
                "rating_count": len(stars),
                "created_at": automation["created_at"]}

    async def list_public_automations(self, limit=20):
        rows = [a for a in self._automations.values() if a.get("is_public")]
        rows.sort(key=lambda a: (a.get("public_uses", 0), a["created_at"]),
                  reverse=True)
        return [self._public_view(a) for a in rows[:_clamp_limit(limit)]]

    async def copy_public_automation(self, owner_id, automation_id):
        if not self._profile_exists(owner_id):
            raise ValueError("profile tidak ditemukan")
        source = self._automations.get(automation_id)
        if source is None or not source.get("is_public"):
            return None
        source["public_uses"] = source.get("public_uses", 0) + 1
        row = {"id": str(uuid.uuid4()), "owner_id": owner_id,
               "name": source["name"], "steps": copy.deepcopy(source["steps"]),
               "workspace_id": None, "is_public": False, "public_uses": 0,
               "created_at": _now_iso()}
        self._automations[row["id"]] = row
        return copy.deepcopy(row)

    async def rate_public_automation(self, owner_id, automation_id, stars):
        stars = _validate_stars(stars)
        row = self._automations.get(automation_id)
        if row is None or not row.get("is_public") or row["owner_id"] == owner_id:
            return False
        if not self._profile_exists(owner_id):
            return False
        self._automation_ratings[(automation_id, owner_id)] = stars
        return True

    async def set_donor_public(self, owner_id, public):
        _require_bool(public, "public")
        if not self._profile_exists(owner_id):
            return False
        if public:
            self._donor_public.add(owner_id)
        else:
            self._donor_public.discard(owner_id)
        return True

    async def list_public_donors(self, limit=20):
        by_id = {p["id"]: p for p in self._profiles.values()}
        totals: dict[str, int] = {}
        for d in self._donations.values():
            if (d["status"] == "verified" and not d.get("is_anonymous")
                    and d["owner_id"] in self._donor_public):
                totals[d["owner_id"]] = totals.get(d["owner_id"], 0) + d["amount_idr"]
        rows = [{"name": (by_id[o].get("first_name") or by_id[o].get("username")
                          or "Supporter") if o in by_id else "Supporter",
                 "total_idr": total} for o, total in totals.items()]
        rows.sort(key=lambda r: r["total_idr"], reverse=True)
        return rows[:_clamp_limit(limit)]

    async def donation_goal(self):
        target = self._platform_settings.get("donation_target_idr", 0)
        month = _today_utc().isoformat()[:7]
        collected = sum(d["amount_idr"] for d in self._donations.values()
                        if d["status"] == "verified"
                        and str(d.get("verified_at") or "")[:7] == month)
        return {"target_idr": int(target or 0), "collected_idr": collected}

    async def get_platform_setting(self, key, default=None):
        if not isinstance(key, str):
            return copy.deepcopy(default)
        return copy.deepcopy(self._platform_settings.get(key, default))

    async def set_platform_setting(self, key, value):
        key = _require_text(key, "key platform setting", 100)
        value = _json_normalize(value, "platform setting")
        self._platform_settings[key] = copy.deepcopy(value)
        return copy.deepcopy(value)

    async def set_language(self, owner_id, lang):
        if lang not in ("id", "en"):
            raise ValueError("bahasa harus 'id' atau 'en'")
        await self.set_setting(owner_id, "language", lang)
        return True

    async def log_account_activity(self, owner_id, account_id, action,
                                   target="", result=""):
        account = self._accounts.get(account_id)
        if account is None or account["owner_id"] != owner_id:
            return None
        row = {"id": str(uuid.uuid4()), "owner_id": owner_id,
               "account_id": account_id,
               "action": _require_text(action, "action", 100),
               "target": str(target or "")[:500],
               "result": str(result or "")[:500],
               "created_at": _now_iso()}
        self._account_activity.append(row)
        return copy.deepcopy(row)

    async def list_account_activity(self, owner_id, account_id=None, limit=20):
        rows = [r for r in self._account_activity
                if r["owner_id"] == owner_id
                and (account_id is None or r["account_id"] == account_id)]
        return copy.deepcopy(list(reversed(rows))[:_clamp_limit(limit)])

    async def create_api_token(self, owner_id, name=""):
        if not self._profile_exists(owner_id):
            raise ValueError("profile tidak ditemukan")
        token = "tkp_" + secrets.token_urlsafe(32)
        row = {"id": str(uuid.uuid4()), "owner_id": owner_id,
               "name": (name or "")[:100] if isinstance(name, str) else (_ for _ in ()).throw(ValueError("nama token harus teks")), "token_hash": token,  # plaintext (kolom lama)
               "created_at": _now_iso(), "last_used_at": None,
               "revoked_at": None}
        self._api_tokens[row["id"]] = row
        # Tanpa enkripsi: token disimpan plaintext apa adanya.
        return {"id": row["id"], "name": row["name"], "token": token,
                "created_at": row["created_at"]}

    async def list_api_tokens(self, owner_id):
        rows = [t for t in self._api_tokens.values()
                if t["owner_id"] == owner_id and t["revoked_at"] is None]
        rows.sort(key=lambda t: t["created_at"])
        return [{"id": t["id"], "name": t["name"],
                 "created_at": t["created_at"],
                 "last_used_at": t["last_used_at"]} for t in rows]

    async def revoke_api_token(self, owner_id, token_id):
        row = self._api_tokens.get(token_id)
        if row is None or row["owner_id"] != owner_id or row["revoked_at"]:
            return False
        row["revoked_at"] = _now_iso()
        return True

    async def find_profile_by_api_token(self, token):
        if not token or not isinstance(token, str):
            return None
        for row in self._api_tokens.values():
            if row["revoked_at"] is None and secrets.compare_digest(
                    row["token_hash"], str(token)):
                row["last_used_at"] = _now_iso()
                return await self.get_profile_by_id(row["owner_id"])
        return None

    async def claim_next_job(self, worker_id):
        worker_id = _require_text(worker_id, "worker_id", 100)
        queued = [j for j in self._jobs.values() if j["status"] == "queued"]
        if not queued:
            return None
        queued.sort(key=lambda j: j["created_at"])
        job = queued[0]
        job["status"] = "running"
        job["worker_id"] = worker_id
        job["claimed_at"] = _now_iso()
        return copy.deepcopy(job)

    async def update_job_progress(self, owner_id, job_id, progress, result=""):
        progress = _validate_progress(progress)
        job = self._jobs.get(job_id)
        if (job is None or job["owner_id"] != owner_id
                or job["status"] not in ("queued", "running")):
            return False
        job["progress"] = progress
        if result:
            job["result"] = str(result)[:500]
        return True

    async def requeue_stale_jobs(self, older_than_seconds=900):
        if isinstance(older_than_seconds, bool) or \
                not isinstance(older_than_seconds, int):
            raise ValueError("older_than_seconds harus bilangan bulat")
        cutoff = datetime.now(timezone.utc) - timedelta(
            seconds=max(0, older_than_seconds))
        count = 0
        for job in self._jobs.values():
            if job["status"] != "running":
                continue
            stamp = job.get("claimed_at") or job["created_at"]
            if _parse_iso(stamp) <= cutoff:
                job["status"] = "queued"
                job["worker_id"] = None
                job["claimed_at"] = None
                count += 1
        return count

    async def usage_series(self, owner_id, metric, days=7):
        metric = _normalize_metric(metric)
        days = _validate_days(days)
        today = _today_utc()
        return [{"day": (today - timedelta(days=offset)).isoformat(),
                 "amount": self._usage.get(
                     (owner_id, metric,
                      (today - timedelta(days=offset)).isoformat()), 0)}
                for offset in range(days - 1, -1, -1)]

    async def list_all_telegram_ids(self):
        return sorted(p["telegram_user_id"] for p in self._profiles.values()
                      if p["status"] == "active")

    async def record_login_fingerprint(self, owner_id, fingerprint):
        if not self._profile_exists(owner_id):
            raise ValueError("profile tidak ditemukan")
        fingerprint = _require_text(fingerprint, "fingerprint", 1000)
        known = self._login_fingerprints.setdefault(owner_id, set())
        if fingerprint in known:
            return False
        known.add(fingerprint)  # apa adanya, tanpa hash
        return True



# ---------------------------------------------------------------------------
# Postgres (Supabase) via asyncpg
# ---------------------------------------------------------------------------
def _row_to_dict(row) -> dict:
    out = {}
    for key, value in dict(row).items():
        if isinstance(value, uuid.UUID):
            out[key] = str(value)
        elif isinstance(value, datetime):
            out[key] = value.isoformat()
        elif key in ("steps", "payload", "settings") and isinstance(value, str):
            try:
                out[key] = json.loads(value)
            except ValueError:
                out[key] = value
        else:
            out[key] = value
    return out


class PostgresRepository:
    """Pool lazy; aman untuk Supabase pooler mode transaction
    (statement_cache_size=0 karena prepared statement tidak persisten)."""

    def __init__(self, dsn: str, session_only: bool = False) -> None:
        if not dsn:
            raise ValueError("DATABASE_URL kosong")
        # session_only: project Supabase khusus session (session_001.sql);
        # method akun tidak menyentuh tabel profiles/account_groups.
        self.session_only = bool(session_only)
        self._dsn = dsn
        self._pool = None
        self._pool_lock = asyncio.Lock()

    async def connect(self):
        if self._pool is None:
            async with self._pool_lock:
                if self._pool is None:
                    import asyncpg
                    self._pool = await asyncpg.create_pool(
                        self._dsn, min_size=1, max_size=5,
                        statement_cache_size=0)
        return self._pool

    async def close(self) -> None:
        async with self._pool_lock:
            if self._pool is not None:
                await self._pool.close()
                self._pool = None

    async def _fetchrow(self, query, *args):
        pool = await self.connect()
        return await pool.fetchrow(query, *args)

    async def _fetch(self, query, *args):
        pool = await self.connect()
        return await pool.fetch(query, *args)

    # -- profiles ---------------------------------------------------------
    async def upsert_profile(self, telegram_user_id, first_name, username):
        _require_telegram_id(telegram_user_id)
        if (first_name is not None and not isinstance(first_name, str)) or \
                (username is not None and not isinstance(username, str)):
            raise ValueError("first_name/username harus teks")
        row = await self._fetchrow(
            """
            INSERT INTO profiles (telegram_user_id, first_name, username)
            VALUES ($1, $2, $3)
            ON CONFLICT (telegram_user_id) DO UPDATE
              SET first_name = EXCLUDED.first_name,
                  username = EXCLUDED.username,
                  updated_at = now()
            RETURNING id, telegram_user_id, first_name, username, status, is_supporter
            """, telegram_user_id, first_name, username)
        return _row_to_dict(row)

    async def get_profile(self, telegram_user_id):
        if not _valid_telegram_id(telegram_user_id):
            return None
        row = await self._fetchrow(
            """SELECT id, telegram_user_id, first_name, username, status, is_supporter
               FROM profiles WHERE telegram_user_id = $1""", telegram_user_id)
        return _row_to_dict(row) if row else None

    async def get_profile_by_id(self, owner_id):
        if not _is_uuid(owner_id):
            return None
        row = await self._fetchrow(
            """SELECT id, telegram_user_id, first_name, username, status, is_supporter
               FROM profiles WHERE id = $1""", owner_id)
        return _row_to_dict(row) if row else None

    # -- settings ---------------------------------------------------------
    async def get_settings(self, owner_id):
        if not _is_uuid(owner_id):
            return dict(DEFAULT_SETTINGS)
        row = await self._fetchrow(
            "SELECT settings FROM user_settings WHERE owner_id = $1", owner_id)
        stored = {}
        if row is not None:
            raw = row["settings"]
            stored = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
        merged = dict(DEFAULT_SETTINGS)
        merged.update(stored)
        return merged

    async def set_setting(self, owner_id, key, value):
        if not isinstance(key, str) or not key:
            raise ValueError("key setting tidak valid")
        _require_uuid(owner_id, "owner_id")
        await self._fetchrow(
            """
            INSERT INTO user_settings (owner_id, settings)
            VALUES ($1, jsonb_build_object($2::text, $3::jsonb))
            ON CONFLICT (owner_id) DO UPDATE
              SET settings = user_settings.settings || EXCLUDED.settings,
                  updated_at = now()
            RETURNING owner_id
            """, owner_id, key, json.dumps(_json_normalize(value, "setting")))
        return await self.get_settings(owner_id)

    # -- accounts ---------------------------------------------------------
    async def list_accounts(self, owner_id):
        if not _is_uuid(owner_id):
            return []
        rows = await self._fetch(
            """SELECT id, name, username, phone_masked, status, created_at
               FROM telegram_accounts WHERE owner_id = $1
               ORDER BY created_at ASC""", owner_id)
        return [_row_to_dict(r) for r in rows]

    async def create_account(self, owner_id, *, name, username, phone_masked, phone_hash,
                             api_id, session_ciphertext, api_hash_ciphertext, key_version=1,
                             password_2fa=None):
        if password_2fa is not None and not isinstance(password_2fa, str):
            raise ValueError("password_2fa harus teks")
        if not isinstance(name, str) or not name.strip() or \
                (username is not None and not isinstance(username, str)) or \
                not isinstance(phone_masked, str) or not phone_masked or \
                not isinstance(phone_hash, str) or not phone_hash or \
                isinstance(api_id, bool) or not isinstance(api_id, int) or \
                not isinstance(session_ciphertext, str) or \
                not isinstance(api_hash_ciphertext, str) or \
                isinstance(key_version, bool) or not isinstance(key_version, int):
            raise ValueError("field akun tidak valid")
        _require_uuid(owner_id, "owner_id")
        pool = await self.connect()
        async with pool.acquire() as conn:
            async with conn.transaction():
                if not self.session_only:
                    locked = await conn.fetchrow(
                        "SELECT id FROM profiles WHERE id = $1 FOR UPDATE", owner_id)
                    if locked is None:
                        raise ValueError("profile tidak ditemukan")
                # Tanpa limit jumlah akun per user.
                try:
                    row = await conn.fetchrow(
                        """
                        INSERT INTO telegram_accounts
                          (owner_id, name, username, phone_masked, phone_hash, api_id,
                           session_ciphertext, api_hash_ciphertext, key_version,
                           password_2fa)
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                        RETURNING id, name, username, phone_masked, status, created_at
                        """, owner_id, name, username, phone_masked, phone_hash, api_id,
                        session_ciphertext, api_hash_ciphertext, key_version,
                        password_2fa or None)
                except Exception as exc:
                    if getattr(exc, "sqlstate", None) == "23505":
                        raise DuplicateAccount(
                            "nomor ini sudah terdaftar di akun Anda") from exc
                    raise
        return _row_to_dict(row)

    async def get_account_secret(self, owner_id, account_id):
        if not _is_uuid(owner_id) or not _is_uuid(account_id):
            return None
        row = await self._fetchrow(
            """SELECT id, owner_id, name, username, phone_masked, phone_hash, api_id,
                      session_ciphertext, api_hash_ciphertext, password_2fa,
                      key_version, status, group_id, created_at
               FROM telegram_accounts WHERE owner_id = $1 AND id = $2""",
            owner_id, account_id)
        return _row_to_dict(row) if row else None

    async def delete_account(self, owner_id, account_id):
        if not _is_uuid(owner_id) or not _is_uuid(account_id):
            return False
        row = await self._fetchrow(
            """DELETE FROM telegram_accounts WHERE owner_id = $1 AND id = $2
               RETURNING id""", owner_id, account_id)
        return row is not None

    async def set_account_status(self, owner_id, account_id, status):
        if not isinstance(status, str) or not status.strip():
            raise ValueError("status akun harus teks")
        if not _is_uuid(owner_id) or not _is_uuid(account_id):
            return False
        row = await self._fetchrow(
            """UPDATE telegram_accounts SET status = $3, updated_at = now()
               WHERE owner_id = $1 AND id = $2 RETURNING id""",
            owner_id, account_id, status)
        return row is not None

    # -- usage ------------------------------------------------------------
    async def reserve_usage(self, owner_id, metric, amount, daily_limit):
        _require_uuid(owner_id, "owner_id")
        metric = _validate_usage(metric, amount)
        if daily_limit is not None and (isinstance(daily_limit, bool)
                or not isinstance(daily_limit, int) or daily_limit < 0):
            raise ValueError("daily_limit harus bilangan bulat >= 0 atau None")
        # Satu statement atomik: insert hari ini atau tambah counter.
        # daily_limit None = unlimited: selalu berhasil, tetap dicatat
        # untuk statistik. Limit angka (legacy) tetap dihormati.
        row = await self._fetchrow(
            """
            INSERT INTO usage_daily (owner_id, metric, day, amount)
            SELECT $1, $2, (now() AT TIME ZONE 'utc')::date, $3
            WHERE $4::bigint IS NULL OR $3 <= $4
            ON CONFLICT (owner_id, metric, day) DO UPDATE
              SET amount = usage_daily.amount + EXCLUDED.amount
              WHERE $4::bigint IS NULL
                 OR usage_daily.amount + EXCLUDED.amount <= $4
            RETURNING amount
            """, owner_id, metric, amount, daily_limit)
        return row is not None

    async def usage_today(self, owner_id, metric):
        metric = _normalize_metric(metric)
        if not _is_uuid(owner_id):
            return 0
        row = await self._fetchrow(
            """SELECT amount FROM usage_daily
               WHERE owner_id = $1 AND metric = $2
                 AND day = (now() AT TIME ZONE 'utc')::date""", owner_id, metric)
        return int(row["amount"]) if row else 0

    async def dashboard_stats(self, owner_id):
        if not _is_uuid(owner_id):
            return {"accounts_total": 0, "accounts_active": 0,
                    "accounts_problem": 0, "send_today": 0}
        if self.session_only:
            row = await self._fetchrow(
                """SELECT count(*)::int AS accounts_total,
                          count(*) FILTER (WHERE status = 'aktif')::int
                            AS accounts_active,
                          count(*) FILTER (WHERE status <> 'aktif')::int
                            AS accounts_problem,
                          0::int AS send_today
                   FROM telegram_accounts WHERE owner_id = $1""", owner_id)
            return _row_to_dict(row)
        row = await self._fetchrow(
            """
            SELECT
              count(*)::int AS accounts_total,
              count(*) FILTER (WHERE status = 'aktif')::int AS accounts_active,
              count(*) FILTER (WHERE status <> 'aktif')::int AS accounts_problem,
              COALESCE((SELECT amount FROM usage_daily
                        WHERE owner_id = $1 AND metric = 'send'
                          AND day = (now() AT TIME ZONE 'utc')::date), 0)::int AS send_today
            FROM telegram_accounts WHERE owner_id = $1
            """, owner_id)
        return _row_to_dict(row)

    # -- donations ----------------------------------------------------------
    async def claim_donation(self, owner_id, telegram_user_id, amount_idr):
        _require_uuid(owner_id, "owner_id")
        _validate_donation(amount_idr)
        row = await self._fetchrow(
            """
            INSERT INTO donations (owner_id, telegram_user_id, amount_idr)
            SELECT p.id, p.telegram_user_id, $3 FROM profiles p
            WHERE p.id = $1 AND p.telegram_user_id = $2
            RETURNING id, owner_id, telegram_user_id, amount_idr, status,
                      is_anonymous, verified_by, verified_at, created_at
            """, owner_id, telegram_user_id, amount_idr)
        if row is None:
            raise ValueError("profile tidak ditemukan / telegram tidak cocok")
        return _row_to_dict(row)

    async def list_pending_donations(self):
        rows = await self._fetch(
            """SELECT id, owner_id, telegram_user_id, amount_idr, status,
                      is_anonymous, verified_by, verified_at, created_at
               FROM donations WHERE status = 'claimed' ORDER BY created_at ASC""")
        return [_row_to_dict(r) for r in rows]

    async def verify_donation(self, donation_id, verified_by):
        if not _is_uuid(donation_id):
            return False
        # Atomik: hanya klaim yang masih 'claimed' yang bisa diverifikasi,
        # dan badge supporter dipasang dalam statement yang sama.
        row = await self._fetchrow(
            """
            WITH verified AS (
              UPDATE donations
                 SET status = 'verified', verified_by = $2, verified_at = now()
               WHERE id = $1 AND status = 'claimed'
               RETURNING owner_id
            ), supporter AS (
              UPDATE profiles SET is_supporter = true, updated_at = now()
               WHERE id = (SELECT owner_id FROM verified)
               RETURNING id
            )
            SELECT EXISTS (SELECT 1 FROM verified) AS ok
            """, donation_id, verified_by)
        return bool(row and row["ok"])


    # -- automations / schedules / jobs (Fase 2) ---------------------------
    _AUTOMATION_COLS = ("id, owner_id, name, steps, workspace_id, "
                        "is_public, public_uses, created_at")
    _SCHEDULE_COLS = ("id, owner_id, automation_id, mode, value, target, timezone, "
                      "enabled, next_run_at, last_run_at, created_at")
    _JOB_COLS = ("id, owner_id, kind, payload, status, result, progress, "
                 "worker_id, claimed_at, created_at, finished_at")

    async def _lock_profile(self, conn, owner_id):
        locked = await conn.fetchrow(
            "SELECT id FROM profiles WHERE id = $1 FOR UPDATE", owner_id)
        if locked is None:
            raise ValueError("profile tidak ditemukan")

    async def create_automation(self, owner_id, name, steps):
        _require_uuid(owner_id, "owner_id")
        name = _validate_automation(name, steps)
        steps = _json_normalize(steps, "steps")
        pool = await self.connect()
        async with pool.acquire() as conn:
            async with conn.transaction():
                await self._lock_profile(conn, owner_id)
                row = await conn.fetchrow(
                    f"""INSERT INTO automations (owner_id, name, steps)
                        VALUES ($1, $2, $3::jsonb)
                        RETURNING {self._AUTOMATION_COLS}""",
                    owner_id, name, json.dumps(steps))
        return _row_to_dict(row)

    async def list_automations(self, owner_id):
        if not _is_uuid(owner_id):
            return []
        rows = await self._fetch(
            f"""SELECT {self._AUTOMATION_COLS} FROM automations
                WHERE owner_id = $1 ORDER BY created_at ASC""", owner_id)
        return [_row_to_dict(r) for r in rows]

    async def get_automation(self, owner_id, automation_id):
        if not _is_uuid(owner_id) or not _is_uuid(automation_id):
            return None
        row = await self._fetchrow(
            f"""SELECT {self._AUTOMATION_COLS} FROM automations
                WHERE owner_id = $1 AND id = $2""", owner_id, automation_id)
        return _row_to_dict(row) if row else None

    async def delete_automation(self, owner_id, automation_id):
        if not _is_uuid(owner_id) or not _is_uuid(automation_id):
            return False
        row = await self._fetchrow(
            """DELETE FROM automations WHERE owner_id = $1 AND id = $2
               RETURNING id""", owner_id, automation_id)
        return row is not None

    async def create_schedule(self, owner_id, automation_id, mode, value, target,
                              timezone="Asia/Jakarta"):
        _require_uuid(owner_id, "owner_id")
        if not _is_uuid(automation_id):
            raise ValueError("automation tidak ditemukan")
        target = _validate_schedule(mode, value, target, timezone)
        next_run = _initial_next_run(mode, value, timezone)
        pool = await self.connect()
        async with pool.acquire() as conn:
            async with conn.transaction():
                await self._lock_profile(conn, owner_id)
                automation = await conn.fetchrow(
                    "SELECT id FROM automations WHERE owner_id = $1 AND id = $2",
                    owner_id, automation_id)
                if automation is None:
                    raise ValueError("automation tidak ditemukan")
                row = await conn.fetchrow(
                    f"""INSERT INTO schedules
                          (owner_id, automation_id, mode, value, target, timezone, next_run_at)
                        VALUES ($1,$2,$3,$4,$5,$6,$7)
                        RETURNING {self._SCHEDULE_COLS}""",
                    owner_id, automation_id, mode,
                    _normalize_schedule_value(mode, value), target,
                    timezone or "Asia/Jakarta", next_run)
        return _row_to_dict(row)

    async def list_schedules(self, owner_id):
        if not _is_uuid(owner_id):
            return []
        rows = await self._fetch(
            f"""SELECT {self._SCHEDULE_COLS} FROM schedules
                WHERE owner_id = $1 ORDER BY created_at ASC""", owner_id)
        return [_row_to_dict(r) for r in rows]

    async def delete_schedule(self, owner_id, schedule_id):
        if not _is_uuid(owner_id) or not _is_uuid(schedule_id):
            return False
        row = await self._fetchrow(
            """DELETE FROM schedules WHERE owner_id = $1 AND id = $2
               RETURNING id""", owner_id, schedule_id)
        return row is not None

    async def set_schedule_enabled(self, owner_id, schedule_id, enabled):
        _require_bool(enabled, "enabled")
        if not _is_uuid(owner_id) or not _is_uuid(schedule_id):
            return False
        if not enabled:
            row = await self._fetchrow(
                """UPDATE schedules SET enabled = false, updated_at = now()
                   WHERE owner_id = $1 AND id = $2 RETURNING id""",
                owner_id, schedule_id)
            return row is not None
        # Hitung ulang next_run_at dari mode/value/timezone tersimpan agar
        # jadwal yang baru diaktifkan tidak langsung due. Baca+update dalam
        # satu transaksi dengan row lock: toggle konkuren tidak saling timpa.
        pool = await self.connect()
        async with pool.acquire() as conn:
            async with conn.transaction():
                current = await conn.fetchrow(
                    f"""SELECT {self._SCHEDULE_COLS} FROM schedules
                        WHERE owner_id = $1 AND id = $2 FOR UPDATE""",
                    owner_id, schedule_id)
                if current is None:
                    return False
                current = _row_to_dict(current)
                next_run = _initial_next_run(
                    current["mode"], current["value"], current["timezone"])
                row = await conn.fetchrow(
                    """UPDATE schedules SET enabled = true, next_run_at = $3,
                           updated_at = now()
                       WHERE owner_id = $1 AND id = $2 RETURNING id""",
                    owner_id, schedule_id, next_run)
        return row is not None

    async def due_schedules(self, now_iso):
        rows = await self._fetch(
            f"""SELECT {self._SCHEDULE_COLS} FROM schedules
                WHERE enabled = true AND next_run_at <= $1
                ORDER BY next_run_at ASC""", _parse_iso(now_iso))
        return [_row_to_dict(r) for r in rows]

    async def mark_schedule_ran(self, schedule_id, next_run_at_iso):
        if not _is_uuid(schedule_id):
            return False
        row = await self._fetchrow(
            """UPDATE schedules SET last_run_at = now(), next_run_at = $2,
                   updated_at = now()
               WHERE id = $1 RETURNING id""",
            schedule_id, _parse_iso(next_run_at_iso))
        return row is not None

    async def claim_schedule(self, schedule_id, expected_next_run_iso,
                             new_next_run_iso):
        if not _is_uuid(schedule_id):
            return False
        row = await self._fetchrow(
            """UPDATE schedules SET last_run_at = now(), next_run_at = $3,
                   updated_at = now()
               WHERE id = $1 AND next_run_at = $2 AND enabled
               RETURNING id""",
            schedule_id, _parse_iso(expected_next_run_iso),
            _parse_iso(new_next_run_iso))
        return row is not None

    async def create_job(self, owner_id, kind, payload):
        _require_uuid(owner_id, "owner_id")
        kind = kind.strip() if isinstance(kind, str) else ""
        if not kind:
            raise ValueError("kind job tidak boleh kosong")
        if not isinstance(payload, dict):
            raise ValueError("payload job harus dict")
        row = await self._fetchrow(
            f"""INSERT INTO jobs (owner_id, kind, payload)
                VALUES ($1, $2, $3::jsonb)
                RETURNING {self._JOB_COLS}""",
            owner_id, kind, json.dumps(_json_normalize(payload, "payload")))
        return _row_to_dict(row)

    async def list_jobs(self, owner_id, limit=10):
        if not _is_uuid(owner_id):
            return []
        limit = _clamp_limit(limit, default=10)
        rows = await self._fetch(
            f"""SELECT {self._JOB_COLS} FROM jobs
                WHERE owner_id = $1 ORDER BY created_at DESC LIMIT $2""",
            owner_id, limit)
        return [_row_to_dict(r) for r in rows]

    async def finish_job(self, owner_id, job_id, status, result):
        if status not in JOB_FINAL_STATUSES:
            raise ValueError(f"status akhir job tidak valid: {status!r}")
        if result is not None and not isinstance(result, str):
            raise ValueError("result job harus teks")
        if not _is_uuid(owner_id) or not _is_uuid(job_id):
            return False
        row = await self._fetchrow(
            """UPDATE jobs SET status = $3, result = $4, finished_at = now()
               WHERE owner_id = $1 AND id = $2
                 AND status NOT IN ('succeeded', 'failed', 'cancelled')
               RETURNING id""",
            owner_id, job_id, status, result)
        return row is not None

    # -- admin / audit / abuse (Fase 3) ------------------------------------
    # Query admin hanya memilih kolom metadata/agregat; session_ciphertext,
    # api_hash_ciphertext, dan nomor penuh tidak pernah dipilih di sini.
    async def admin_stats(self):
        if self.session_only:
            row = await self._fetchrow(
                """SELECT 0::int AS total_users, 0::int AS active_users,
                          0::int AS banned_users, 0::int AS supporters,
                          count(*)::int AS total_accounts,
                          count(*) FILTER (WHERE status = 'aktif')::int
                            AS accounts_aktif,
                          count(*) FILTER (WHERE status <> 'aktif')::int
                            AS accounts_bermasalah,
                          0::int AS sends_today, 0::int AS joins_today,
                          0::int AS jobs_today, 0::int AS jobs_failed_today,
                          0::int AS donations_pending,
                          0::bigint AS donations_verified_total_idr
                   FROM telegram_accounts""")
            return _row_to_dict(row)
        row = await self._fetchrow(
            """
            SELECT
              (SELECT count(*) FROM profiles)::int AS total_users,
              (SELECT count(*) FROM profiles WHERE status = 'active')::int
                AS active_users,
              (SELECT count(*) FROM profiles WHERE status = 'banned')::int
                AS banned_users,
              (SELECT count(*) FROM profiles WHERE is_supporter)::int AS supporters,
              (SELECT count(*) FROM telegram_accounts)::int AS total_accounts,
              (SELECT count(*) FROM telegram_accounts WHERE status = 'aktif')::int
                AS accounts_aktif,
              (SELECT count(*) FROM telegram_accounts WHERE status <> 'aktif')::int
                AS accounts_bermasalah,
              COALESCE((SELECT sum(amount) FROM usage_daily
                        WHERE metric = 'send'
                          AND day = (now() AT TIME ZONE 'utc')::date), 0)::int
                AS sends_today,
              COALESCE((SELECT sum(amount) FROM usage_daily
                        WHERE metric = 'join'
                          AND day = (now() AT TIME ZONE 'utc')::date), 0)::int
                AS joins_today,
              (SELECT count(*) FROM jobs
                WHERE created_at >= date_trunc('day', now() AT TIME ZONE 'utc')
                      AT TIME ZONE 'utc')::int AS jobs_today,
              (SELECT count(*) FROM jobs WHERE status = 'failed'
                AND created_at >= date_trunc('day', now() AT TIME ZONE 'utc')
                      AT TIME ZONE 'utc')::int AS jobs_failed_today,
              (SELECT count(*) FROM donations WHERE status = 'claimed')::int
                AS donations_pending,
              COALESCE((SELECT sum(amount_idr) FROM donations
                        WHERE status = 'verified'), 0)::bigint
                AS donations_verified_total_idr
            """)
        return _row_to_dict(row)

    async def admin_list_users(self, limit=20, offset=0):
        rows = await self._fetch(
            """SELECT p.id, p.telegram_user_id, p.first_name, p.username,
                      p.status, p.is_supporter, p.created_at,
                      count(a.id)::int AS account_count
               FROM profiles p
               LEFT JOIN telegram_accounts a ON a.owner_id = p.id
               GROUP BY p.id
               ORDER BY p.created_at DESC
               LIMIT $1 OFFSET $2""",
            _clamp_limit(limit), max(0, int(offset or 0)))
        return [_row_to_dict(r) for r in rows]

    async def admin_set_user_status(self, telegram_user_id, status):
        _validate_admin_status(status)
        if not _valid_telegram_id(telegram_user_id):
            return False
        row = await self._fetchrow(
            """UPDATE profiles SET status = $2, updated_at = now()
               WHERE telegram_user_id = $1 RETURNING id""",
            telegram_user_id, status)
        return row is not None

    async def admin_top_users(self, metric="send", limit=10):
        metric = _normalize_metric(metric)
        rows = await self._fetch(
            """SELECT u.owner_id, p.telegram_user_id, p.first_name, p.username,
                      u.metric, u.amount
               FROM usage_daily u
               JOIN profiles p ON p.id = u.owner_id
               WHERE u.metric = $1
                 AND u.day = (now() AT TIME ZONE 'utc')::date AND u.amount > 0
               ORDER BY u.amount DESC LIMIT $2""",
            metric, _clamp_limit(limit, default=10))
        return [_row_to_dict(r) for r in rows]

    async def log_audit(self, actor_telegram_id, action, target, detail=""):
        _require_telegram_id(actor_telegram_id)
        action, target, detail = _validate_audit(action, target, detail)
        row = await self._fetchrow(
            """INSERT INTO audit_logs (actor_telegram_id, action, target, detail)
               VALUES ($1, $2, $3, $4)
               RETURNING id, actor_telegram_id, action, target, detail, created_at""",
            actor_telegram_id, action, target, detail)
        return _row_to_dict(row)

    async def list_audit(self, limit=20):
        rows = await self._fetch(
            """SELECT id, actor_telegram_id, action, target, detail, created_at
               FROM audit_logs ORDER BY created_at DESC LIMIT $1""",
            _clamp_limit(limit))
        return [_row_to_dict(r) for r in rows]

    async def abuse_signals(self):
        signals = []
        shared = await self._fetch(
            """SELECT left(phone_hash, 8) AS hash_prefix,
                      count(DISTINCT owner_id)::int AS owners
               FROM telegram_accounts
               GROUP BY phone_hash
               HAVING count(DISTINCT owner_id) >= $1
               ORDER BY owners DESC""", ABUSE_SHARED_PHONE_MIN_OWNERS)
        for r in shared:
            signals.append({
                "type": "shared_phone",
                "detail": (f"{r['owners']} user memakai nomor yang sama "
                           f"(hash {r['hash_prefix']}…)"),
                "count": int(r["owners"]),
            })
        threshold = ABUSE_HEAVY_SENDER_MIN_PER_DAY  # sinyal saja, tanpa limit
        heavy = [] if self.session_only else await self._fetch(
            """SELECT u.owner_id, p.telegram_user_id, u.amount
               FROM usage_daily u JOIN profiles p ON p.id = u.owner_id
               WHERE u.metric = 'send'
                 AND u.day = (now() AT TIME ZONE 'utc')::date AND u.amount >= $1
               ORDER BY u.amount DESC""", threshold)
        for r in heavy:
            signals.append({
                "type": "heavy_sender",
                "detail": (f"user {r['telegram_user_id']} kirim "
                           f"{r['amount']} hari ini (tanpa limit)"),
                "count": int(r["amount"]),
                "telegram_user_id": r["telegram_user_id"],
                "owner_id": str(r["owner_id"]),
            })
        if self.session_only:
            problem = await self._fetch(
                """SELECT owner_id, NULL::bigint AS telegram_user_id,
                          count(*)::int AS n
                   FROM telegram_accounts WHERE status <> 'aktif'
                   GROUP BY owner_id HAVING count(*) >= $1
                   ORDER BY n DESC""", ABUSE_MANY_PROBLEM_MIN)
        else:
            problem = await self._fetch(
                """SELECT a.owner_id, p.telegram_user_id, count(*)::int AS n
                   FROM telegram_accounts a JOIN profiles p ON p.id = a.owner_id
                   WHERE a.status <> 'aktif'
                   GROUP BY a.owner_id, p.telegram_user_id
                   HAVING count(*) >= $1 ORDER BY n DESC""", ABUSE_MANY_PROBLEM_MIN)
        for r in problem:
            signals.append({
                "type": "many_problem_accounts",
                "detail": (f"user {r['telegram_user_id']} punya {r['n']} "
                           "akun bermasalah"),
                "count": int(r["n"]),
                "telegram_user_id": r["telegram_user_id"],
                "owner_id": str(r["owner_id"]),
            })
        return signals

    # -- workspace tim (Fase 4) -------------------------------------------
    _WORKSPACE_COLS = "w.id, w.owner_id, w.name, w.invite_code, w.created_at"

    async def _workspace_view(self, conn, workspace_id, owner_id):
        row = await conn.fetchrow(
            f"""SELECT {self._WORKSPACE_COLS}, m.role,
                       (SELECT count(*)::int FROM workspace_members x
                         WHERE x.workspace_id = w.id) AS member_count
                FROM workspaces w
                LEFT JOIN workspace_members m
                  ON m.workspace_id = w.id AND m.profile_id = $2
                WHERE w.id = $1""", workspace_id, owner_id)
        if not row:
            return None
        view = _row_to_dict(row)
        if view.get("role") not in ("owner", "admin"):
            view["invite_code"] = None
        return view

    async def create_workspace(self, owner_id, name):
        _require_uuid(owner_id, "owner_id")
        name = _validate_workspace_name(name)
        pool = await self.connect()
        async with pool.acquire() as conn:
            async with conn.transaction():
                await self._lock_profile(conn, owner_id)
                row = None
                for _ in range(5):  # tabrakan invite_code sangat langka
                    try:
                        async with conn.transaction():  # savepoint
                            row = await conn.fetchrow(
                                """INSERT INTO workspaces (owner_id, name, invite_code)
                                   VALUES ($1, $2, $3)
                                   RETURNING id, owner_id, name, invite_code, created_at""",
                                owner_id, name, _new_invite_code())
                        break
                    except Exception as exc:
                        if getattr(exc, "sqlstate", None) != "23505":
                            raise
                if row is None:
                    raise RuntimeError("gagal membuat invite_code unik")
                await conn.execute(
                    """INSERT INTO workspace_members (workspace_id, profile_id, role)
                       VALUES ($1, $2, 'owner')""", row["id"], owner_id)
                return await self._workspace_view(conn, row["id"], owner_id)

    async def list_workspaces(self, owner_id):
        if not _is_uuid(owner_id):
            return []
        rows = await self._fetch(
            f"""SELECT {self._WORKSPACE_COLS}, m.role,
                       (SELECT count(*)::int FROM workspace_members x
                         WHERE x.workspace_id = w.id) AS member_count
                FROM workspace_members m
                JOIN workspaces w ON w.id = m.workspace_id
                WHERE m.profile_id = $1
                ORDER BY w.created_at ASC""", owner_id)
        out = []
        for r in rows:
            d = _row_to_dict(r)
            if d.get("role") not in ("owner", "admin"):
                d["invite_code"] = None
            out.append(d)
        return out

    async def join_workspace(self, owner_id, invite_code):
        _require_uuid(owner_id, "owner_id")
        code = (invite_code or "").strip()
        if not code:
            return None
        pool = await self.connect()
        async with pool.acquire() as conn:
            async with conn.transaction():
                workspace = await conn.fetchrow(
                    "SELECT id FROM workspaces WHERE invite_code = $1 FOR UPDATE",
                    code)
                if workspace is None:
                    return None
                wid = workspace["id"]
                mine = await conn.fetchrow(
                    """SELECT role FROM workspace_members
                       WHERE workspace_id = $1 AND profile_id = $2""", wid, owner_id)
                if mine is None:
                    await conn.execute(
                        """INSERT INTO workspace_members
                             (workspace_id, profile_id, role)
                           VALUES ($1, $2, 'member')
                           ON CONFLICT (workspace_id, profile_id) DO NOTHING""",
                        wid, owner_id)
                return await self._workspace_view(conn, wid, owner_id)

    async def list_workspace_members(self, owner_id, workspace_id):
        if not _is_uuid(owner_id) or not _is_uuid(workspace_id):
            return None
        mine = await self._fetchrow(
            """SELECT role FROM workspace_members
               WHERE workspace_id = $1 AND profile_id = $2""",
            workspace_id, owner_id)
        if mine is None:
            return None
        rows = await self._fetch(
            """SELECT p.telegram_user_id, p.first_name, p.username, m.role
               FROM workspace_members m
               JOIN profiles p ON p.id = m.profile_id
               WHERE m.workspace_id = $1
               ORDER BY m.created_at ASC""", workspace_id)
        return [_row_to_dict(r) for r in rows]

    async def leave_workspace(self, owner_id, workspace_id):
        if not _is_uuid(owner_id) or not _is_uuid(workspace_id):
            return False
        row = await self._fetchrow(
            """DELETE FROM workspace_members
               WHERE workspace_id = $1 AND profile_id = $2 AND role <> 'owner'
               RETURNING profile_id""", workspace_id, owner_id)
        return row is not None

    async def remove_workspace_member(self, owner_id, workspace_id,
                                      telegram_user_id):
        if not _is_uuid(owner_id) or not _is_uuid(workspace_id):
            return False
        # Actor owner/admin; target bukan owner; admin hanya member biasa.
        row = await self._fetchrow(
            """DELETE FROM workspace_members t
               USING profiles p, workspace_members actor
               WHERE t.workspace_id = $1 AND t.profile_id = p.id
                 AND p.telegram_user_id = $3
                 AND actor.workspace_id = $1 AND actor.profile_id = $2
                 AND actor.role IN ('owner', 'admin')
                 AND t.role <> 'owner'
                 AND (actor.role = 'owner' OR t.role = 'member')
               RETURNING t.profile_id""",
            workspace_id, owner_id, telegram_user_id)
        return row is not None

    async def set_member_role(self, owner_id, workspace_id, telegram_user_id,
                              role):
        if not _is_uuid(owner_id) or not _is_uuid(workspace_id):
            return False
        if role not in ("admin", "member"):
            raise ValueError("role harus 'admin' atau 'member'")
        row = await self._fetchrow(
            """UPDATE workspace_members t SET role = $4
               FROM profiles p, workspace_members actor
               WHERE t.workspace_id = $1 AND t.profile_id = p.id
                 AND p.telegram_user_id = $3
                 AND actor.workspace_id = $1 AND actor.profile_id = $2
                 AND actor.role = 'owner'
                 AND t.role <> 'owner'
               RETURNING t.profile_id""",
            workspace_id, owner_id, telegram_user_id, role)
        return row is not None

    async def share_automation(self, owner_id, automation_id, workspace_id):
        if not _is_uuid(owner_id) or not _is_uuid(workspace_id) \
                or not _is_uuid(automation_id):
            return False
        row = await self._fetchrow(
            """UPDATE automations a SET workspace_id = $3, updated_at = now()
               WHERE a.id = $2 AND a.owner_id = $1
                 AND EXISTS (SELECT 1 FROM workspace_members m
                             WHERE m.workspace_id = $3 AND m.profile_id = $1)
               RETURNING a.id""", owner_id, automation_id, workspace_id)
        return row is not None

    _SHARED_COLS = ("a.id, a.name, a.steps, a.owner_id, a.workspace_id, "
                    "p.telegram_user_id AS shared_by_telegram_id, a.created_at")

    async def list_shared_automations(self, owner_id, workspace_id):
        if not _is_uuid(owner_id) or not _is_uuid(workspace_id):
            return None
        mine = await self._fetchrow(
            """SELECT role FROM workspace_members
               WHERE workspace_id = $1 AND profile_id = $2""",
            workspace_id, owner_id)
        if mine is None:
            return None
        rows = await self._fetch(
            f"""SELECT {self._SHARED_COLS}
                FROM automations a JOIN profiles p ON p.id = a.owner_id
                WHERE a.workspace_id = $1
                ORDER BY a.created_at ASC""", workspace_id)
        return [_row_to_dict(r) for r in rows]

    async def get_shared_automation(self, owner_id, automation_id):
        if not _is_uuid(owner_id) or not _is_uuid(automation_id):
            return None
        row = await self._fetchrow(
            f"""SELECT {self._SHARED_COLS}
                FROM automations a JOIN profiles p ON p.id = a.owner_id
                WHERE a.id = $2 AND a.workspace_id IS NOT NULL
                  AND EXISTS (SELECT 1 FROM workspace_members m
                              WHERE m.workspace_id = a.workspace_id
                                AND m.profile_id = $1)""",
            owner_id, automation_id)
        return _row_to_dict(row) if row else None

    # -- Fase 5 ------------------------------------------------------------
    _TEMPLATE_COLS = "id, owner_id, name, body, created_at"
    _GROUP_COLS = "id, owner_id, name, created_at"
    _FAVORITE_COLS = "id, owner_id, target, label, created_at"
    _ACTIVITY_COLS = ("id, owner_id, account_id, action, target, result, "
                      "created_at")

    async def create_template(self, owner_id, name, body):
        _require_uuid(owner_id, "owner_id")
        row = await self._fetchrow(
            f"""INSERT INTO message_templates (owner_id, name, body)
                VALUES ($1, $2, $3) RETURNING {self._TEMPLATE_COLS}""",
            owner_id, _require_text(name, "nama template", 100),
            _require_text(body, "isi template", 10000))
        return _row_to_dict(row)

    async def list_templates(self, owner_id):
        if not _is_uuid(owner_id):
            return []
        rows = await self._fetch(
            f"""SELECT {self._TEMPLATE_COLS} FROM message_templates
                WHERE owner_id = $1 ORDER BY created_at ASC""", owner_id)
        return [_row_to_dict(r) for r in rows]

    async def get_template(self, owner_id, template_id):
        if not _is_uuid(owner_id) or not _is_uuid(template_id):
            return None
        row = await self._fetchrow(
            f"""SELECT {self._TEMPLATE_COLS} FROM message_templates
                WHERE owner_id = $1 AND id = $2""", owner_id, template_id)
        return _row_to_dict(row) if row else None

    async def delete_template(self, owner_id, template_id):
        if not _is_uuid(owner_id) or not _is_uuid(template_id):
            return False
        row = await self._fetchrow(
            """DELETE FROM message_templates WHERE owner_id = $1 AND id = $2
               RETURNING id""", owner_id, template_id)
        return row is not None

    async def create_account_group(self, owner_id, name):
        _require_uuid(owner_id, "owner_id")
        row = await self._fetchrow(
            f"""INSERT INTO account_groups (owner_id, name)
                VALUES ($1, $2) RETURNING {self._GROUP_COLS}""",
            owner_id, _require_text(name, "nama grup", 100))
        out = _row_to_dict(row)
        out["account_count"] = 0
        return out

    async def list_account_groups(self, owner_id):
        if not _is_uuid(owner_id):
            return []
        rows = await self._fetch(
            """SELECT g.id, g.owner_id, g.name, g.created_at,
                      count(a.id)::int AS account_count
               FROM account_groups g
               LEFT JOIN telegram_accounts a ON a.group_id = g.id AND a.owner_id = g.owner_id
               WHERE g.owner_id = $1
               GROUP BY g.id ORDER BY g.created_at ASC""", owner_id)
        return [_row_to_dict(r) for r in rows]

    async def delete_account_group(self, owner_id, group_id):
        if not _is_uuid(owner_id) or not _is_uuid(group_id):
            return False
        if self.session_only:
            # Grup hidup di user DB; di session DB cukup lepaskan akunnya.
            rows = await self._fetch(
                """UPDATE telegram_accounts SET group_id = NULL,
                       updated_at = now()
                   WHERE owner_id = $1 AND group_id = $2 RETURNING id""",
                owner_id, group_id)
            return bool(rows)
        # FK composite on delete set null: akun kembali tanpa grup.
        row = await self._fetchrow(
            """DELETE FROM account_groups WHERE owner_id = $1 AND id = $2
               RETURNING id""", owner_id, group_id)
        return row is not None

    async def set_account_group(self, owner_id, account_id, group_id):
        if (not _is_uuid(owner_id) or not _is_uuid(account_id)
                or (group_id is not None and not _is_uuid(group_id))):
            return False
        if self.session_only:
            row = await self._fetchrow(
                """UPDATE telegram_accounts SET group_id = $3, updated_at = now()
                   WHERE owner_id = $1 AND id = $2 RETURNING id""",
                owner_id, account_id, group_id)
            return row is not None
        row = await self._fetchrow(
            """UPDATE telegram_accounts SET group_id = $3, updated_at = now()
               WHERE owner_id = $1 AND id = $2
                 AND ($3::uuid IS NULL OR EXISTS (
                      SELECT 1 FROM account_groups g
                      WHERE g.id = $3 AND g.owner_id = $1))
               RETURNING id""", owner_id, account_id, group_id)
        return row is not None

    async def list_accounts_in_group(self, owner_id, group_id):
        if not _is_uuid(owner_id) or not _is_uuid(group_id):
            return []
        if self.session_only:
            rows = await self._fetch(
                """SELECT id, name, username, phone_masked, status, created_at
                   FROM telegram_accounts
                   WHERE owner_id = $1 AND group_id = $2
                   ORDER BY created_at ASC""", owner_id, group_id)
            return [_row_to_dict(r) for r in rows]
        rows = await self._fetch(
            """SELECT a.id, a.name, a.username, a.phone_masked, a.status,
                      a.created_at
               FROM telegram_accounts a
               JOIN account_groups g ON g.id = a.group_id AND g.owner_id = $1
               WHERE a.owner_id = $1 AND a.group_id = $2
               ORDER BY a.created_at ASC""", owner_id, group_id)
        return [_row_to_dict(r) for r in rows]

    async def add_favorite_target(self, owner_id, target, label=""):
        _require_uuid(owner_id, "owner_id")
        row = await self._fetchrow(
            f"""INSERT INTO favorite_targets (owner_id, target, label)
                VALUES ($1, $2, $3)
                ON CONFLICT (owner_id, target) DO UPDATE
                  SET label = EXCLUDED.label
                RETURNING {self._FAVORITE_COLS}""",
            owner_id, _require_text(target, "target favorit", 500),
            str(label or "")[:100])
        return _row_to_dict(row)

    async def list_favorite_targets(self, owner_id):
        if not _is_uuid(owner_id):
            return []
        rows = await self._fetch(
            f"""SELECT {self._FAVORITE_COLS} FROM favorite_targets
                WHERE owner_id = $1 ORDER BY created_at ASC""", owner_id)
        return [_row_to_dict(r) for r in rows]

    async def delete_favorite_target(self, owner_id, favorite_id):
        if not _is_uuid(owner_id) or not _is_uuid(favorite_id):
            return False
        row = await self._fetchrow(
            """DELETE FROM favorite_targets WHERE owner_id = $1 AND id = $2
               RETURNING id""", owner_id, favorite_id)
        return row is not None

    async def get_or_create_referral_code(self, owner_id):
        _require_uuid(owner_id, "owner_id")
        pool = await self.connect()
        async with pool.acquire() as conn:
            async with conn.transaction():
                await self._lock_profile(conn, owner_id)
                row = await conn.fetchrow(
                    "SELECT referral_code FROM profiles WHERE id = $1", owner_id)
                if row["referral_code"]:
                    return row["referral_code"]
                for _ in range(5):
                    try:
                        async with conn.transaction():  # savepoint
                            updated = await conn.fetchrow(
                                """UPDATE profiles SET referral_code = $2,
                                       updated_at = now()
                                   WHERE id = $1 RETURNING referral_code""",
                                owner_id, _new_referral_code())
                        return updated["referral_code"]
                    except Exception as exc:
                        if getattr(exc, "sqlstate", None) != "23505":
                            raise
                raise RuntimeError("gagal membuat referral_code unik")

    async def apply_referral(self, owner_id, code):
        if not _is_uuid(owner_id):
            return False
        code = (code or "").strip().upper()
        if not code:
            return False
        row = await self._fetchrow(
            """UPDATE profiles me SET referred_by = ref.id, updated_at = now()
               FROM profiles ref
               WHERE me.id = $1 AND me.referred_by IS NULL
                 AND ref.referral_code = $2 AND ref.id <> me.id
               RETURNING me.id""", owner_id, code)
        return row is not None

    async def referral_stats(self, owner_id):
        code = await self.get_or_create_referral_code(owner_id)
        row = await self._fetchrow(
            """SELECT count(*)::int AS invited FROM profiles
               WHERE referred_by = $1""", owner_id)
        return {"code": code, "invited": int(row["invited"])}

    async def publish_automation(self, owner_id, automation_id):
        if not _is_uuid(owner_id) or not _is_uuid(automation_id):
            return False
        row = await self._fetchrow(
            """UPDATE automations SET is_public = true, updated_at = now()
               WHERE owner_id = $1 AND id = $2 RETURNING id""",
            owner_id, automation_id)
        return row is not None

    _PUBLIC_COLS = ("a.id, a.name, a.steps, a.public_uses AS uses, "
                    "COALESCE(round(avg(r.stars)::numeric, 2), 0)::float "
                    "AS rating_avg, count(r.stars)::int AS rating_count, "
                    "a.created_at")

    async def list_public_automations(self, limit=20):
        rows = await self._fetch(
            f"""SELECT {self._PUBLIC_COLS}
                FROM automations a
                LEFT JOIN automation_ratings r ON r.automation_id = a.id
                WHERE a.is_public = true
                GROUP BY a.id
                ORDER BY a.public_uses DESC, a.created_at DESC
                LIMIT $1""", _clamp_limit(limit))
        return [_row_to_dict(r) for r in rows]

    async def copy_public_automation(self, owner_id, automation_id):
        _require_uuid(owner_id, "owner_id")
        if not _is_uuid(automation_id):
            return None
        pool = await self.connect()
        async with pool.acquire() as conn:
            async with conn.transaction():
                source = await conn.fetchrow(
                    """SELECT name, steps FROM automations
                       WHERE id = $1 AND is_public = true FOR UPDATE""",
                    automation_id)
                if source is None:
                    return None
                steps = source["steps"]
                if isinstance(steps, str):
                    steps = json.loads(steps)
                await conn.execute(
                    """UPDATE automations SET public_uses = public_uses + 1
                       WHERE id = $1""", automation_id)
                row = await conn.fetchrow(
                    f"""INSERT INTO automations (owner_id, name, steps)
                        VALUES ($1, $2, $3::jsonb)
                        RETURNING {self._AUTOMATION_COLS}""",
                    owner_id, source["name"], json.dumps(steps))
        return _row_to_dict(row)

    async def rate_public_automation(self, owner_id, automation_id, stars):
        stars = _validate_stars(stars)
        if not _is_uuid(owner_id) or not _is_uuid(automation_id):
            return False
        row = await self._fetchrow(
            """INSERT INTO automation_ratings (automation_id, profile_id, stars)
               SELECT a.id, $1, $3 FROM automations a
               WHERE a.id = $2 AND a.is_public = true AND a.owner_id <> $1
               ON CONFLICT (automation_id, profile_id) DO UPDATE
                 SET stars = EXCLUDED.stars, updated_at = now()
               RETURNING automation_id""", owner_id, automation_id, stars)
        return row is not None

    async def set_donor_public(self, owner_id, public):
        _require_bool(public, "public")
        if not _is_uuid(owner_id):
            return False
        row = await self._fetchrow(
            """UPDATE profiles SET donor_public = $2, updated_at = now()
               WHERE id = $1 RETURNING id""", owner_id, public)
        return row is not None

    async def list_public_donors(self, limit=20):
        rows = await self._fetch(
            """SELECT COALESCE(NULLIF(p.first_name, ''), NULLIF(p.username, ''), 'Supporter') AS name,
                      sum(d.amount_idr)::bigint AS total_idr
               FROM donations d JOIN profiles p ON p.id = d.owner_id
               WHERE d.status = 'verified' AND d.is_anonymous = false
                 AND p.donor_public = true
               GROUP BY p.id, p.first_name, p.username
               ORDER BY total_idr DESC LIMIT $1""", _clamp_limit(limit))
        return [_row_to_dict(r) for r in rows]

    async def donation_goal(self):
        target = await self.get_platform_setting("donation_target_idr", 0)
        row = await self._fetchrow(
            """SELECT COALESCE(sum(amount_idr), 0)::bigint AS collected_idr
               FROM donations
               WHERE status = 'verified'
                 AND verified_at >= date_trunc('month',
                       now() AT TIME ZONE 'utc') AT TIME ZONE 'utc'
                 AND verified_at < (date_trunc('month',
                       now() AT TIME ZONE 'utc') + interval '1 month')
                       AT TIME ZONE 'utc'""")
        return {"target_idr": int(target or 0),
                "collected_idr": int(row["collected_idr"])}

    async def get_platform_setting(self, key, default=None):
        if not isinstance(key, str):
            return copy.deepcopy(default)
        row = await self._fetchrow(
            "SELECT value FROM platform_settings WHERE key = $1", key)
        if row is None:
            return default
        raw = row["value"]
        return json.loads(raw) if isinstance(raw, str) else raw

    async def set_platform_setting(self, key, value):
        key = _require_text(key, "key platform setting", 100)
        value = _json_normalize(value, "platform setting")
        await self._fetchrow(
            """INSERT INTO platform_settings (key, value)
               VALUES ($1, $2::jsonb)
               ON CONFLICT (key) DO UPDATE
                 SET value = EXCLUDED.value, updated_at = now()
               RETURNING key""", key, json.dumps(value, allow_nan=False))
        return value

    async def set_language(self, owner_id, lang):
        if lang not in ("id", "en"):
            raise ValueError("bahasa harus 'id' atau 'en'")
        await self.set_setting(owner_id, "language", lang)
        return True

    async def log_account_activity(self, owner_id, account_id, action,
                                   target="", result=""):
        if not _is_uuid(owner_id) or not _is_uuid(account_id):
            return None
        row = await self._fetchrow(
            f"""INSERT INTO account_activity_logs
                  (owner_id, account_id, action, target, result)
                SELECT $1, a.id, $3, $4, $5 FROM telegram_accounts a
                WHERE a.id = $2 AND a.owner_id = $1
                RETURNING {self._ACTIVITY_COLS}""",
            owner_id, account_id, _require_text(action, "action", 100),
            str(target or "")[:500], str(result or "")[:500])
        return _row_to_dict(row) if row else None

    async def list_account_activity(self, owner_id, account_id=None, limit=20):
        if not _is_uuid(owner_id) or (account_id is not None
                                      and not _is_uuid(account_id)):
            return []
        rows = await self._fetch(
            f"""SELECT {self._ACTIVITY_COLS} FROM account_activity_logs
                WHERE owner_id = $1
                  AND ($2::uuid IS NULL OR account_id = $2)
                ORDER BY created_at DESC LIMIT $3""",
            owner_id, account_id, _clamp_limit(limit))
        return [_row_to_dict(r) for r in rows]

    async def create_api_token(self, owner_id, name=""):
        _require_uuid(owner_id, "owner_id")
        token = "tkp_" + secrets.token_urlsafe(32)
        row = await self._fetchrow(
            """INSERT INTO api_tokens (owner_id, name, token_hash)
               VALUES ($1, $2, $3)
               RETURNING id, name, created_at""",
            owner_id, (name or "")[:100] if isinstance(name, str) else (_ for _ in ()).throw(ValueError("nama token harus teks")), token)  # plaintext di kolom token_hash
        out = _row_to_dict(row)
        out["token"] = token  # plaintext, sama dengan yang disimpan
        return out

    async def list_api_tokens(self, owner_id):
        if not _is_uuid(owner_id):
            return []
        rows = await self._fetch(
            """SELECT id, name, created_at, last_used_at FROM api_tokens
               WHERE owner_id = $1 AND revoked_at IS NULL
               ORDER BY created_at ASC""", owner_id)
        return [_row_to_dict(r) for r in rows]

    async def revoke_api_token(self, owner_id, token_id):
        if not _is_uuid(owner_id) or not _is_uuid(token_id):
            return False
        row = await self._fetchrow(
            """UPDATE api_tokens SET revoked_at = now()
               WHERE owner_id = $1 AND id = $2 AND revoked_at IS NULL
               RETURNING id""", owner_id, token_id)
        return row is not None

    async def find_profile_by_api_token(self, token):
        if not token:
            return None
        row = await self._fetchrow(
            """WITH used AS (
                 UPDATE api_tokens SET last_used_at = now()
                 WHERE token_hash = $1 AND revoked_at IS NULL
                 RETURNING owner_id
               )
               SELECT p.id, p.telegram_user_id, p.first_name, p.username,
                      p.status, p.is_supporter
               FROM profiles p JOIN used ON used.owner_id = p.id""",
            str(token))
        return _row_to_dict(row) if row else None

    async def claim_next_job(self, worker_id):
        worker_id = _require_text(worker_id, "worker_id", 100)
        row = await self._fetchrow(
            f"""WITH next_job AS (
                  SELECT id FROM jobs WHERE status = 'queued'
                  ORDER BY created_at ASC, id ASC
                  FOR UPDATE SKIP LOCKED LIMIT 1
                )
                UPDATE jobs j SET status = 'running', worker_id = $1,
                    claimed_at = now()
                FROM next_job WHERE j.id = next_job.id
                RETURNING {', '.join('j.' + c.strip() for c in self._JOB_COLS.split(','))}""",
            worker_id)
        return _row_to_dict(row) if row else None

    async def update_job_progress(self, owner_id, job_id, progress, result=""):
        progress = _validate_progress(progress)
        if not _is_uuid(owner_id) or not _is_uuid(job_id):
            return False
        row = await self._fetchrow(
            """UPDATE jobs SET progress = $3,
                   result = CASE WHEN $4 <> '' THEN $4 ELSE result END
               WHERE owner_id = $1 AND id = $2
                 AND status IN ('queued', 'running')
               RETURNING id""",
            owner_id, job_id, progress, str(result or "")[:500])
        return row is not None

    async def requeue_stale_jobs(self, older_than_seconds=900):
        if isinstance(older_than_seconds, bool) or \
                not isinstance(older_than_seconds, int):
            raise ValueError("older_than_seconds harus bilangan bulat")
        rows = await self._fetch(
            """UPDATE jobs SET status = 'queued', worker_id = NULL,
                   claimed_at = NULL
               WHERE status = 'running'
                 AND COALESCE(claimed_at, created_at)
                     <= now() - make_interval(secs => $1)
               RETURNING id""", max(0, older_than_seconds))
        return len(rows)

    async def usage_series(self, owner_id, metric, days=7):
        metric = _normalize_metric(metric)
        days = _validate_days(days)
        if not _is_uuid(owner_id):
            today = _today_utc()
            return [{"day": (today - timedelta(days=o)).isoformat(), "amount": 0}
                    for o in range(days - 1, -1, -1)]
        rows = await self._fetch(
            """SELECT to_char(d, 'YYYY-MM-DD') AS day,
                      COALESCE(u.amount, 0)::int AS amount
               FROM generate_series(
                      (now() AT TIME ZONE 'utc')::date - ($3 - 1),
                      (now() AT TIME ZONE 'utc')::date,
                      interval '1 day') AS d
               LEFT JOIN usage_daily u
                 ON u.owner_id = $1 AND u.metric = $2 AND u.day = d::date
               ORDER BY d ASC""", owner_id, metric, days)
        return [_row_to_dict(r) for r in rows]

    async def list_all_telegram_ids(self):
        rows = await self._fetch(
            """SELECT telegram_user_id FROM profiles
               WHERE status = 'active' ORDER BY telegram_user_id ASC""")
        return [int(r["telegram_user_id"]) for r in rows]

    async def record_login_fingerprint(self, owner_id, fingerprint):
        _require_uuid(owner_id, "owner_id")
        fingerprint = _require_text(fingerprint, "fingerprint", 1000)
        row = await self._fetchrow(
            """INSERT INTO login_fingerprints (owner_id, fingerprint_hash)
               VALUES ($1, $2)
               ON CONFLICT (owner_id, fingerprint_hash) DO UPDATE
                 SET last_seen_at = now()
               RETURNING (xmax = 0) AS is_new""",
            owner_id, fingerprint)  # apa adanya, tanpa hash
        return bool(row["is_new"])
