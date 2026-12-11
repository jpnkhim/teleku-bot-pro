"""Migrasi server TeleKu Pro: backup penuh + restore re-sharding.

Backup SELURUH data (semua user DB + semua session DB; mode tunggal,
multi, maupun split) ke satu dict/file JSON, lalu restore ke server lain
dengan jumlah shard boleh berbeda: profile di-shard ulang dari hash
telegram_user_id, baris milik user mengikuti shard pemiliknya, session
ke session shard dari hash owner_id (sama seperti DualRepository).

PERINGATAN KERAS: file ini berisi session + api_hash + password_2fa PLAINTEXT — siapa pun yang memegang file ini bisa memakai SEMUA akun. Simpan privat, jangan dibagikan/di-upload publik.

Bekerja untuk PostgresRepository (query tabel via pool) dan
InMemoryRepository (dict internal) agar testable offline.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import tempfile
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid5, NAMESPACE_URL

from .dualrepo import session_shard_index_for
from .multirepo import shard_index_for

BACKUP_FORMAT = "teleku-full-backup"
BACKUP_VERSION = 1

# Tabel user DB (urutan FK induk -> anak untuk restore).
USER_TABLES = [
    "profiles",
    "account_groups",
    "workspaces",
    "workspace_members",
    "automations",
    "schedules",
    "jobs",
    "user_settings",
    "usage_daily",
    "donations",
    "activity_logs",
    "message_templates",
    "favorite_targets",
    "automation_ratings",
    "platform_settings",
    "api_tokens",
    "login_fingerprints",
    "audit_logs",
    "account_activity_logs",
]
# telegram_accounts: di user DB pada mode tunggal; session_accounts:
# gabungan telegram_accounts dari pool session pada mode split.
ACCOUNT_TABLES = ["telegram_accounts", "session_accounts"]
ALL_TABLES = USER_TABLES + ACCOUNT_TABLES

COLUMNS = {
    "profiles": ["id", "telegram_user_id", "first_name", "username",
                 "status", "is_supporter", "referral_code", "referred_by",
                 "donor_public", "created_at", "updated_at"],
    "telegram_accounts": ["id", "owner_id", "group_id", "name", "username",
                          "phone_masked", "phone_hash", "api_id",
                          "session_ciphertext", "api_hash_ciphertext", "password_2fa",
                          "key_version", "status", "created_at", "updated_at"],
    "user_settings": ["owner_id", "settings", "updated_at"],
    "usage_daily": ["owner_id", "metric", "day", "amount"],
    "donations": ["id", "owner_id", "telegram_user_id", "amount_idr",
                  "status", "is_anonymous", "note", "verified_by",
                  "verified_at", "created_at"],
    "activity_logs": ["id", "owner_id", "action", "detail", "created_at"],
    "automations": ["id", "owner_id", "name", "steps", "workspace_id",
                    "is_public", "public_uses", "created_at", "updated_at"],
    "schedules": ["id", "owner_id", "automation_id", "mode", "value",
                  "target", "timezone", "enabled", "next_run_at",
                  "last_run_at", "created_at", "updated_at"],
    "jobs": ["id", "owner_id", "kind", "payload", "status", "result",
             "progress", "worker_id", "claimed_at", "created_at",
             "finished_at"],
    "audit_logs": ["id", "actor_telegram_id", "action", "target", "detail",
                   "created_at"],
    "workspaces": ["id", "owner_id", "name", "invite_code", "created_at",
                   "updated_at"],
    "workspace_members": ["workspace_id", "profile_id", "role", "created_at"],
    "message_templates": ["id", "owner_id", "name", "body", "created_at",
                          "updated_at"],
    "account_groups": ["id", "owner_id", "name", "created_at"],
    "favorite_targets": ["id", "owner_id", "target", "label", "created_at"],
    "automation_ratings": ["automation_id", "profile_id", "stars",
                           "created_at", "updated_at"],
    "platform_settings": ["key", "value", "updated_at"],
    "account_activity_logs": ["id", "owner_id", "account_id", "action",
                              "target", "result", "created_at"],
    "api_tokens": ["id", "owner_id", "name", "token_hash", "created_at",
                   "last_used_at", "revoked_at"],
    "login_fingerprints": ["owner_id", "fingerprint_hash", "first_seen_at",
                           "last_seen_at"],
}
COLUMNS["session_accounts"] = COLUMNS["telegram_accounts"]

CONFLICT_KEYS = {
    "profiles": ("id",),
    "telegram_accounts": ("id",),
    "session_accounts": ("id",),
    "user_settings": ("owner_id",),
    "usage_daily": ("owner_id", "metric", "day"),
    "donations": ("id",),
    "activity_logs": ("id",),
    "automations": ("id",),
    "schedules": ("id",),
    "jobs": ("id",),
    "audit_logs": ("id",),
    "workspaces": ("id",),
    "workspace_members": ("workspace_id", "profile_id"),
    "message_templates": ("id",),
    "account_groups": ("id",),
    "favorite_targets": ("id",),
    "automation_ratings": ("automation_id", "profile_id"),
    "platform_settings": ("key",),
    "account_activity_logs": ("id",),
    "api_tokens": ("id",),
    "login_fingerprints": ("owner_id", "fingerprint_hash"),
}

_UUID_COLS = {"id", "owner_id", "automation_id", "workspace_id",
              "profile_id", "account_id", "group_id", "referred_by"}
_JSON_COLS = {"settings", "steps", "payload", "detail", "value"}
_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")
_ROLE_RANK = {"member": 0, "admin": 1, "owner": 2}


# ------------------------------------------------------------------ util
def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _serialize(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {str(k): _serialize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serialize(v) for v in value]
    return str(value)


def _row(table: str, raw: dict) -> dict:
    """Baris kanonik: hanya kolom dikenal, JSON-safe."""
    return {c: _serialize(raw.get(c)) for c in COLUMNS[table]
            if raw.get(c) is not None or c in raw}


def _checksum(tables: dict) -> str:
    payload = json.dumps(tables, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _is_inmemory(repo) -> bool:
    return hasattr(repo, "_profiles") and hasattr(repo, "_accounts")


def _is_postgres(repo) -> bool:
    return hasattr(repo, "connect") and hasattr(repo, "_dsn")


# ------------------------------------------------------- collect: InMemory
def _collect_inmemory(repo) -> dict[str, list[dict]]:
    tables: dict[str, list[dict]] = {t: [] for t in USER_TABLES}
    tables["telegram_accounts"] = []
    for profile in repo._profiles.values():
        row = dict(profile)
        row["created_at"] = repo._profile_created.get(profile["id"])
        row["updated_at"] = row["created_at"]
        row["referral_code"] = repo._referral_codes.get(profile["id"])
        row["referred_by"] = repo._referred_by.get(profile["id"])
        row["donor_public"] = profile["id"] in repo._donor_public
        tables["profiles"].append(_row("profiles", row))
    for owner_id, settings in repo._settings.items():
        tables["user_settings"].append(_row("user_settings", {
            "owner_id": owner_id, "settings": copy.deepcopy(settings),
            "updated_at": _now_iso()}))
    for (owner_id, metric, day), amount in repo._usage.items():
        tables["usage_daily"].append(_row("usage_daily", {
            "owner_id": owner_id, "metric": metric, "day": day,
            "amount": amount}))
    simple = [
        ("telegram_accounts", repo._accounts), ("donations", repo._donations),
        ("automations", repo._automations), ("schedules", repo._schedules),
        ("jobs", repo._jobs), ("workspaces", repo._workspaces),
        ("message_templates", repo._templates),
        ("account_groups", repo._account_groups),
        ("favorite_targets", repo._favorite_targets),
        ("api_tokens", repo._api_tokens),
    ]
    for table, store in simple:
        for raw in store.values():
            row = dict(raw)
            row.setdefault("updated_at", row.get("created_at"))
            tables[table].append(_row(table, row))
    for member in repo._workspace_members.values():
        tables["workspace_members"].append(
            _row("workspace_members", dict(member)))
    for (automation_id, profile_id), stars in repo._automation_ratings.items():
        tables["automation_ratings"].append(_row("automation_ratings", {
            "automation_id": automation_id, "profile_id": profile_id,
            "stars": stars, "created_at": _now_iso(),
            "updated_at": _now_iso()}))
    for key, value in repo._platform_settings.items():
        tables["platform_settings"].append(_row("platform_settings", {
            "key": key, "value": copy.deepcopy(value),
            "updated_at": _now_iso()}))
    for owner_id, hashes in repo._login_fingerprints.items():
        for fingerprint in hashes:
            tables["login_fingerprints"].append(_row("login_fingerprints", {
                "owner_id": owner_id, "fingerprint_hash": fingerprint,
                "first_seen_at": _now_iso(), "last_seen_at": _now_iso()}))
    for raw in repo._audit:
        tables["audit_logs"].append(_row("audit_logs", dict(raw)))
    for raw in repo._account_activity:
        tables["account_activity_logs"].append(
            _row("account_activity_logs", dict(raw)))
    return tables


async def _collect_postgres(repo, wanted: list[str]) -> dict[str, list[dict]]:
    pool = await repo.connect()
    tables: dict[str, list[dict]] = {}
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="repeatable_read",
                                    readonly=True):
            for table in wanted:
                exists = await conn.fetchval(
                    "SELECT to_regclass($1)", f"public.{table}")
                if not exists:
                    tables[table] = []
                    continue
                rows = await conn.fetch(f'SELECT * FROM "{table}"')
                tables[table] = [_row(table, dict(r)) for r in rows]
    return tables


async def _collect_repo(repo, wanted: list[str]) -> dict[str, list[dict]]:
    if _is_inmemory(repo):
        all_tables = _collect_inmemory(repo)
        return {t: all_tables.get(t, []) for t in wanted}
    if _is_postgres(repo):
        return await _collect_postgres(repo, wanted)
    raise TypeError(
        f"repository tidak didukung untuk backup: {type(repo).__name__}")


def _dedup_rows(table: str, rows: list[dict]) -> list[dict]:
    keys = CONFLICT_KEYS[table]
    seen: dict[tuple, dict] = {}
    for row in rows:
        seen[tuple(str(row.get(k)) for k in keys)] = row
    return list(seen.values())


async def collect_full_backup(user_repos: list,
                              session_repos: list | None = None) -> dict:
    """Backup penuh semua pool -> dict format teleku-full-backup v1.

    Profil bayangan (shadow) lintas shard digabung ke profil kanonik
    shard rumah; semua owner_id/profile_id di-remap ke id kanonik.
    """
    if not user_repos:
        raise ValueError("collect_full_backup butuh minimal 1 user repo")
    session_repos = list(session_repos or [])
    per_shard = [await _collect_repo(r, USER_TABLES + ["telegram_accounts"])
                 for r in user_repos]

    # -- profil kanonik + peta shadow -> kanonik ---------------------------
    canonical: dict[int, dict] = {}
    id_map: dict[str, str] = {}
    source_shards: dict[str, int] = {}
    for shard, tables in enumerate(per_shard):
        for profile in tables["profiles"]:
            tid = profile.get("telegram_user_id")
            if tid is None:
                continue
            home = shard_index_for(tid, len(user_repos))
            current = canonical.get(tid)
            if current is None or shard == home:
                merged = dict(profile)
                if current is not None:
                    merged["is_supporter"] = bool(
                        current.get("is_supporter")
                        or profile.get("is_supporter"))
                    merged["donor_public"] = bool(
                        current.get("donor_public")
                        or profile.get("donor_public"))
                    merged["referral_code"] = (
                        profile.get("referral_code")
                        or current.get("referral_code"))
                    merged["referred_by"] = (
                        profile.get("referred_by")
                        or current.get("referred_by"))
                canonical[tid] = merged
                source_shards[str(tid)] = shard
            else:
                current["is_supporter"] = bool(
                    current.get("is_supporter")
                    or profile.get("is_supporter"))
                current["donor_public"] = bool(
                    current.get("donor_public")
                    or profile.get("donor_public"))
                current["referral_code"] = (
                    current.get("referral_code")
                    or profile.get("referral_code"))
                current["referred_by"] = (
                    current.get("referred_by")
                    or profile.get("referred_by"))
    for shard, tables in enumerate(per_shard):
        for profile in tables["profiles"]:
            tid = profile.get("telegram_user_id")
            if tid in canonical and profile.get("id"):
                id_map[str(profile["id"])] = str(canonical[tid]["id"])

    def remap(value):
        return id_map.get(str(value), value) if value else value

    tables: dict[str, list[dict]] = {t: [] for t in ALL_TABLES}
    tables["profiles"] = list(canonical.values())
    for profile in tables["profiles"]:
        if profile.get("referred_by"):
            profile["referred_by"] = remap(profile["referred_by"])

    settings_by_owner: dict[str, dict] = {}
    usage_by_key: dict[tuple, dict] = {}
    platform: dict[str, dict] = {}
    members: dict[tuple, dict] = {}
    for shard, shard_tables in enumerate(per_shard):
        for table in USER_TABLES + ["telegram_accounts"]:
            if table in ("profiles", "user_settings", "usage_daily",
                         "platform_settings", "workspace_members"):
                continue
            for raw in shard_tables.get(table, []):
                row = dict(raw)
                for col in ("owner_id", "profile_id"):
                    if row.get(col):
                        row[col] = remap(row[col])
                tables[table].append(row)
        for raw in shard_tables.get("user_settings", []):
            owner = remap(raw.get("owner_id"))
            merged = settings_by_owner.setdefault(owner, {})
            for key, value in (raw.get("settings") or {}).items():
                if key == "_referral_applied":
                    merged[key] = bool(merged.get(key) or value)
                elif shard == shard_index_for(
                        _tid_of(canonical, owner) or 0, len(user_repos)) \
                        or key not in merged:
                    merged[key] = value
        for raw in shard_tables.get("usage_daily", []):
            row = dict(raw)
            row["owner_id"] = remap(row.get("owner_id"))
            key = (row["owner_id"], row.get("metric"), str(row.get("day")))
            if key in usage_by_key:
                usage_by_key[key]["amount"] = (
                    int(usage_by_key[key].get("amount") or 0)
                    + int(row.get("amount") or 0))
            else:
                usage_by_key[key] = row
        for raw in shard_tables.get("platform_settings", []):
            # Shard 0 menang (di sana pengaturan platform dibaca).
            if raw.get("key") not in platform or shard == 0:
                platform[raw.get("key")] = dict(raw)
        for raw in shard_tables.get("workspace_members", []):
            row = dict(raw)
            row["profile_id"] = remap(row.get("profile_id"))
            key = (row.get("workspace_id"), row.get("profile_id"))
            current = members.get(key)
            if current is None or _ROLE_RANK.get(row.get("role"), 0) > \
                    _ROLE_RANK.get(current.get("role"), 0):
                members[key] = row
    tables["user_settings"] = [
        {"owner_id": owner, "settings": settings, "updated_at": _now_iso()}
        for owner, settings in settings_by_owner.items()]
    tables["usage_daily"] = list(usage_by_key.values())
    tables["platform_settings"] = list(platform.values())
    tables["workspace_members"] = list(members.values())

    # -- session pool -------------------------------------------------------
    session_accounts: list[dict] = []
    for repo in session_repos:
        # Log per akun pada mode split bisa tinggal di pool session
        # (fallback DualRepository); ambil sekalian agar tidak hilang.
        shard_tables = await _collect_repo(
            repo, ["telegram_accounts", "account_activity_logs"])
        for raw in shard_tables.get("telegram_accounts", []):
            row = dict(raw)
            if row.get("owner_id"):
                row["owner_id"] = remap(row["owner_id"])
            session_accounts.append(row)
        for raw in shard_tables.get("account_activity_logs", []):
            row = dict(raw)
            if row.get("owner_id"):
                row["owner_id"] = remap(row["owner_id"])
            tables["account_activity_logs"].append(row)
    if session_repos:
        # Akun yang nyangkut di user DB ikut pool session.
        session_accounts.extend(tables["telegram_accounts"])
        tables["telegram_accounts"] = []
    tables["session_accounts"] = _dedup_rows(
        "session_accounts", session_accounts)
    for table in ALL_TABLES:
        if table not in ("profiles", "session_accounts"):
            tables[table] = _dedup_rows(table, tables[table])
        tables[table].sort(key=lambda r: json.dumps(
            r, sort_keys=True, default=str))

    counts = {t: len(tables[t]) for t in ALL_TABLES}
    manifest = {
        "created_at": _now_iso(),
        "user_shards": len(user_repos),
        "session_shards": len(session_repos),
        "counts": counts,
        "checksum": _checksum(tables),
        "source_shards": source_shards,
        "note": "PERINGATAN KERAS: file ini berisi session + api_hash + password_2fa PLAINTEXT — siapa pun yang memegang file ini bisa memakai SEMUA akun. Simpan privat, jangan dibagikan/di-upload publik.",
    }
    return {"format": BACKUP_FORMAT, "version": BACKUP_VERSION,
            "manifest": manifest, "tables": tables}


def _tid_of(canonical: dict, owner_id):
    for tid, profile in canonical.items():
        if str(profile.get("id")) == str(owner_id):
            return tid
    return None


# ---------------------------------------------------------------- validate
def validate_full_backup(data) -> dict:
    """Validasi format+checksum+counts. Return manifest."""
    if not isinstance(data, dict) or data.get("format") != BACKUP_FORMAT:
        raise ValueError("file bukan backup penuh TeleKu (format tidak cocok)")
    if data.get("version") != BACKUP_VERSION:
        raise ValueError(f"versi backup tidak didukung: {data.get('version')!r}")
    manifest = data.get("manifest")
    tables = data.get("tables")
    if not isinstance(manifest, dict) or not isinstance(tables, dict):
        raise ValueError("backup tidak punya manifest/tables")
    for table, rows in tables.items():
        if table not in ALL_TABLES:
            raise ValueError(f"tabel tidak dikenal di backup: {table!r}")
        if not isinstance(rows, list) or \
                not all(isinstance(r, dict) for r in rows):
            raise ValueError(f"isi tabel {table} harus list of object")
        seen_keys = set()
        seen_tids = set()
        for row in rows:
            for col in row:
                if not _IDENT.match(str(col)) or col not in COLUMNS[table]:
                    raise ValueError(f"nama kolom tidak valid: {col!r}")
            if "vault_key" in row:
                raise ValueError("backup mengandung vault_key (tidak dikenal)")
            missing = [k for k in CONFLICT_KEYS[table] if row.get(k) is None]
            if missing:
                raise ValueError(
                    f"baris {table} tanpa {', '.join(missing)}")
            key = tuple(str(row.get(k)) for k in CONFLICT_KEYS[table])
            if key in seen_keys:
                raise ValueError(f"baris {table} duplikat: {key}")
            seen_keys.add(key)
            if table == "profiles":
                tid = row.get("telegram_user_id")
                if not isinstance(tid, int) or isinstance(tid, bool) or tid <= 0:
                    raise ValueError("telegram_user_id profil tidak valid")
                if tid in seen_tids:
                    raise ValueError("profil telegram_user_id duplikat")
                seen_tids.add(tid)
    counts = manifest.get("counts") or {}
    if not isinstance(counts, dict):
        raise ValueError("manifest counts harus objek")
    for table in ALL_TABLES:
        actual = len(tables.get(table, []))
        declared = counts.get(table, 0)
        if not isinstance(declared, int) or isinstance(declared, bool) \
                or declared != actual:
            raise ValueError(
                f"counts {table} tidak cocok: manifest "
                f"{counts.get(table)} vs isi {actual}")
    if manifest.get("checksum") != _checksum(
            {t: tables.get(t, []) for t in ALL_TABLES}):
        raise ValueError("checksum backup tidak cocok (file rusak/diubah)")
    return manifest


# ------------------------------------------------------------------- file
def write_backup_file(data: dict, path) -> Path:
    """Tulis atomik (tmp + replace), mode 0600 sebisa mungkin."""
    validate_full_backup(data)
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(out.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, out)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return out


def read_backup_file(path) -> dict:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    validate_full_backup(data)
    return data


# ----------------------------------------------------------------- restore
def _shadow_profile_id(shard: int, telegram_user_id: int) -> str:
    return str(uuid5(NAMESPACE_URL,
                     f"teleku-shadow:{shard}:{telegram_user_id}"))


async def _existing_profiles(user_repos) -> dict[int, str]:
    """telegram_user_id -> id profil yang sudah ada di target (shard rumah)."""
    found: dict[int, str] = {}
    for shard, repo in enumerate(user_repos):
        if _is_inmemory(repo):
            for tid, profile in repo._profiles.items():
                if shard_index_for(tid, len(user_repos)) == shard:
                    found[tid] = str(profile["id"])
        elif _is_postgres(repo):
            pool = await repo.connect()
            async with pool.acquire() as conn:
                if await conn.fetchval(
                        "SELECT to_regclass('public.profiles')"):
                    for row in await conn.fetch(
                            "SELECT id, telegram_user_id FROM profiles"):
                        tid = row["telegram_user_id"]
                        if shard_index_for(tid, len(user_repos)) == shard:
                            found[tid] = str(row["id"])
    return found


def _plan_restore(data, user_repos, session_repos, existing):
    """Rencana tulis: list (pool, shard, table, row) + report dry-run."""
    tables = {t: copy.deepcopy(data["tables"].get(t, []))
              for t in ALL_TABLES}
    n_user = len(user_repos)
    n_session = len(session_repos or [])
    profiles = tables["profiles"]
    tid_by_owner: dict[str, int] = {}
    owner_remap: dict[str, str] = {}
    for profile in profiles:
        tid = profile.get("telegram_user_id")
        tid_by_owner[str(profile.get("id"))] = tid
        if tid in existing:
            owner_remap[str(profile["id"])] = existing[tid]

    def owner(value):
        return owner_remap.get(str(value), value) if value else value

    def home_shard(owner_id):
        tid = tid_by_owner.get(str(owner_id))
        if tid is None:
            return None
        return shard_index_for(tid, n_user)

    def profile_id_in_shard(owner_id, shard):
        """Id profil pemilik di shard tujuan (shadow bila bukan rumah)."""
        tid = tid_by_owner.get(str(owner_id))
        if tid is None:
            return owner(owner_id)
        if shard_index_for(tid, n_user) == shard:
            return owner(owner_id)
        return _shadow_profile_id(shard, tid)

    plan: list[tuple[str, int, str, dict]] = []
    skipped: dict[str, int] = {}
    shadows: dict[tuple[int, int], dict] = {}

    def need_shadow(owner_id, shard):
        tid = tid_by_owner.get(str(owner_id))
        if tid is None or shard_index_for(tid, n_user) == shard:
            return
        if (shard, tid) not in shadows:
            base = next(p for p in profiles
                        if p.get("telegram_user_id") == tid)
            shadow = dict(base)
            shadow["id"] = _shadow_profile_id(shard, tid)
            shadow["referral_code"] = None
            shadow["referred_by"] = None
            shadows[(shard, tid)] = shadow

    def add(pool, shard, table, row):
        plan.append((pool, shard, table, row))

    def skip(table):
        skipped[table] = skipped.get(table, 0) + 1

    # Profil kanonik ke shard rumahnya.
    for profile in profiles:
        row = dict(profile)
        row["id"] = owner(row["id"])
        if row.get("referred_by"):
            ref_tid = tid_by_owner.get(str(row["referred_by"]))
            # FK referred_by hanya valid bila pengundang di shard sama;
            # lintas shard -> null-kan agar profil tidak gagal restore.
            if ref_tid is None or shard_index_for(ref_tid, n_user) != \
                    shard_index_for(row["telegram_user_id"], n_user):
                row["referred_by"] = None
            else:
                row["referred_by"] = owner(row["referred_by"])
        add("user", shard_index_for(row["telegram_user_id"], n_user),
            "profiles", row)

    workspace_shard: dict[str, int] = {}
    for ws in tables["workspaces"]:
        shard = home_shard(ws.get("owner_id"))
        if shard is None:
            skip("workspaces")
            continue
        workspace_shard[str(ws["id"])] = shard
    automation_shard: dict[str, int] = {}
    for auto in tables["automations"]:
        ws_id = auto.get("workspace_id")
        if ws_id and str(ws_id) in workspace_shard:
            automation_shard[str(auto["id"])] = workspace_shard[str(ws_id)]
        else:
            shard = home_shard(auto.get("owner_id"))
            if shard is not None:
                automation_shard[str(auto["id"])] = shard

    for table in USER_TABLES:
        if table in ("profiles", "account_activity_logs"):
            continue
        for raw in tables[table]:
            row = dict(raw)
            if table == "platform_settings" or table == "audit_logs":
                add("user", 0, table, row)
                continue
            if table == "workspaces":
                shard = workspace_shard.get(str(row["id"]))
                if shard is None:
                    continue
                row["owner_id"] = profile_id_in_shard(row["owner_id"], shard)
                need_shadow(raw["owner_id"], shard)
                add("user", shard, table, row)
                continue
            if table == "workspace_members":
                shard = workspace_shard.get(str(row.get("workspace_id")))
                if shard is None or str(row.get("profile_id")) \
                        not in tid_by_owner:
                    skip(table)
                    continue
                need_shadow(row["profile_id"], shard)
                row["profile_id"] = profile_id_in_shard(
                    row["profile_id"], shard)
                add("user", shard, table, row)
                continue
            if table == "automations":
                shard = automation_shard.get(str(row["id"]))
                if shard is None:
                    skip(table)
                    continue
                need_shadow(row["owner_id"], shard)
                row["owner_id"] = profile_id_in_shard(row["owner_id"], shard)
                if row.get("workspace_id") and \
                        str(row["workspace_id"]) not in workspace_shard:
                    row["workspace_id"] = None
                add("user", shard, table, row)
                continue
            if table == "schedules":
                shard = automation_shard.get(str(row.get("automation_id")))
                if shard is None:
                    shard = home_shard(row.get("owner_id"))
                if shard is None:
                    skip(table)
                    continue
                need_shadow(row["owner_id"], shard)
                row["owner_id"] = profile_id_in_shard(row["owner_id"], shard)
                add("user", shard, table, row)
                continue
            if table == "automation_ratings":
                shard = automation_shard.get(str(row.get("automation_id")))
                if shard is None or str(row.get("profile_id")) \
                        not in tid_by_owner:
                    skip(table)
                    continue
                need_shadow(row["profile_id"], shard)
                row["profile_id"] = profile_id_in_shard(
                    row["profile_id"], shard)
                add("user", shard, table, row)
                continue
            # Tabel milik user biasa: mengikuti shard rumah pemilik.
            owner_id = row.get("owner_id")
            if owner_id is None:
                if table in ("donations", "activity_logs"):
                    tid = row.get("telegram_user_id")
                    shard = shard_index_for(tid, n_user) if tid else 0
                    add("user", shard, table, row)
                else:
                    skip(table)
                continue
            shard = home_shard(owner_id)
            if shard is None:
                skip(table)
                continue
            row["owner_id"] = owner(owner_id)
            add("user", shard, table, row)

    # Akun/session.
    accounts = tables["telegram_accounts"] + tables["session_accounts"]
    for raw in accounts:
        row = dict(raw)
        if str(row.get("owner_id")) not in tid_by_owner:
            skip("session_accounts")
            continue
        row["owner_id"] = owner(row["owner_id"])
        if n_session:
            shard = session_shard_index_for(row["owner_id"], n_session)
            add("session", shard, "telegram_accounts", row)
        else:
            add("user", home_shard(raw["owner_id"]),
                "telegram_accounts", row)

    # Log per akun: pool session bila split (FK akun ada di sana secara
    # logis), selain itu shard rumah user.
    for raw in tables["account_activity_logs"]:
        row = dict(raw)
        if str(row.get("owner_id")) not in tid_by_owner:
            skip("account_activity_logs")
            continue
        row["owner_id"] = owner(row["owner_id"])
        if n_session:
            shard = session_shard_index_for(row["owner_id"], n_session)
            add("session", shard, "account_activity_logs", row)
        else:
            add("user", home_shard(raw["owner_id"]),
                "account_activity_logs", row)

    # Shadow profile ditulis sebelum baris yang membutuhkannya.
    shadow_plan = [("user", shard, "profiles", row)
                   for (shard, _tid), row in sorted(shadows.items())]
    order = {t: i for i, t in enumerate(
        ["profiles"] + USER_TABLES + ["telegram_accounts",
                                      "account_activity_logs"])}
    plan = shadow_plan + plan
    plan.sort(key=lambda item: order.get(item[2], 99))
    return plan, skipped, len(shadows)


def _report(plan, skipped, shadow_count, dry_run):
    counts: dict[str, int] = {}
    user_shards: dict[str, dict[str, int]] = {}
    session_shards: dict[str, dict[str, int]] = {}
    for pool, shard, table, _row_ in plan:
        key = "session_accounts" if pool == "session" and \
            table == "telegram_accounts" else table
        counts[key] = counts.get(key, 0) + 1
        bucket = user_shards if pool == "user" else session_shards
        per = bucket.setdefault(str(shard), {})
        per[key] = per.get(key, 0) + 1
    return {
        "dry_run": dry_run,
        "counts": counts,
        "user_shards": user_shards,
        "session_shards": session_shards,
        "shadow_profiles": shadow_count,
        "skipped": skipped,
    }


def _restore_inmemory(repo, table: str, row: dict) -> None:
    row = copy.deepcopy(row)
    if table == "profiles":
        tid = row["telegram_user_id"]
        existing = repo._profiles.get(tid)
        if existing is not None and existing["id"] != row["id"]:
            # Profil bayangan/kanonik lain untuk user sama: pertahankan
            # baris yang ada, gabung flag.
            existing["is_supporter"] = bool(
                existing.get("is_supporter") or row.get("is_supporter"))
            return
        profile = {k: row.get(k) for k in (
            "id", "telegram_user_id", "first_name", "username", "status",
            "is_supporter")}
        repo._profiles[tid] = profile
        repo._profile_created[row["id"]] = row.get("created_at") or _now_iso()
        if row.get("referral_code"):
            repo._referral_codes[row["id"]] = row["referral_code"]
        if row.get("referred_by"):
            repo._referred_by[row["id"]] = row["referred_by"]
        if row.get("donor_public"):
            repo._donor_public.add(row["id"])
        return
    if table == "user_settings":
        repo._settings[row["owner_id"]] = copy.deepcopy(
            row.get("settings") or {})
        return
    if table == "usage_daily":
        repo._usage[(row["owner_id"], row["metric"], str(row["day"]))] = \
            int(row.get("amount") or 0)
        return
    if table == "workspace_members":
        repo._workspace_members[(row["workspace_id"], row["profile_id"])] = row
        return
    if table == "automation_ratings":
        repo._automation_ratings[(row["automation_id"], row["profile_id"])] = \
            int(row["stars"])
        return
    if table == "platform_settings":
        repo._platform_settings[row["key"]] = copy.deepcopy(row.get("value"))
        return
    if table == "login_fingerprints":
        repo._login_fingerprints.setdefault(row["owner_id"], set()).add(
            row["fingerprint_hash"])
        return
    if table == "audit_logs":
        repo._audit = [r for r in repo._audit if r.get("id") != row.get("id")]
        repo._audit.append(row)
        return
    if table == "account_activity_logs":
        repo._account_activity = [
            r for r in repo._account_activity if r.get("id") != row.get("id")]
        repo._account_activity.append(row)
        return
    if table == "activity_logs":
        return False  # InMemory tidak menyimpan activity_logs generik
    store = {
        "telegram_accounts": repo._accounts,
        "donations": repo._donations,
        "automations": repo._automations,
        "schedules": repo._schedules,
        "jobs": repo._jobs,
        "workspaces": repo._workspaces,
        "message_templates": repo._templates,
        "account_groups": repo._account_groups,
        "favorite_targets": repo._favorite_targets,
        "api_tokens": repo._api_tokens,
    }[table]
    store[row["id"]] = row


def _convert_pg(column: str, value):
    if value is None:
        return None
    if column in _JSON_COLS:
        return json.dumps(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    if column in _UUID_COLS and isinstance(value, str):
        return UUID(value)
    if column == "day" and isinstance(value, str):
        return date.fromisoformat(value)
    if column.endswith("_at") and isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value


def _build_upsert(table: str, row: dict):
    columns = [c for c in COLUMNS[table] if c in row]
    placeholders, params = [], []
    for i, col in enumerate(columns, start=1):
        cast = "::jsonb" if col in _JSON_COLS else ""
        placeholders.append(f"${i}{cast}")
        params.append(_convert_pg(col, row[col]))
    keys = CONFLICT_KEYS[table]
    updates = [c for c in columns if c not in keys]
    cols_sql = ", ".join(f'"{c}"' for c in columns)
    sql = (f'INSERT INTO "{table}" ({cols_sql}) '
           f"VALUES ({', '.join(placeholders)}) "
           f"ON CONFLICT ({', '.join(keys)}) ")
    if updates:
        sql += "DO UPDATE SET " + ", ".join(
            f'"{c}" = EXCLUDED."{c}"' for c in updates)
    else:
        sql += "DO NOTHING"
    return sql, params


async def _restore_postgres(repo, items, skipped):
    """items: list (table,row) satu shard; transaksi + savepoint per baris."""
    pool = await repo.connect()
    async with pool.acquire() as conn:
        existing_tables = {}
        for table in {t for t, _ in items}:
            existing_tables[table] = bool(await conn.fetchval(
                "SELECT to_regclass($1)", f"public.{table}"))
        async with conn.transaction():
            for table, row in items:
                if not existing_tables.get(table):
                    skipped[table] = skipped.get(table, 0) + 1
                    continue
                sql, params = _build_upsert(table, row)
                try:
                    async with conn.transaction():  # savepoint
                        await conn.execute(sql, *params)
                except Exception:
                    # Konflik unik sekunder (invite/referral/token/dll):
                    # baris dilewati, restore lain tetap jalan.
                    skipped[table] = skipped.get(table, 0) + 1


async def restore_full_backup(data, user_repos, session_repos=None, *,
                              dry_run: bool = False) -> dict:
    """Restore backup penuh dengan re-sharding. Idempotent (upsert).

    dry_run: hanya hitung rencana per shard, tidak menulis apa pun.
    Return report counts per tabel/shard + skipped.
    """
    validate_full_backup(data)
    if not user_repos:
        raise ValueError("restore_full_backup butuh minimal 1 user repo")
    session_repos = list(session_repos or [])
    existing = {} if dry_run else await _existing_profiles(user_repos)
    plan, skipped, shadow_count = _plan_restore(
        data, user_repos, session_repos, existing)
    report = _report(plan, skipped, shadow_count, dry_run)
    if dry_run:
        return report

    by_target: dict[tuple[str, int], list] = {}
    for pool, shard, table, row in plan:
        by_target.setdefault((pool, shard), []).append((table, row))
    for (pool, shard), items in sorted(by_target.items()):
        repo = user_repos[shard] if pool == "user" \
            else session_repos[shard]
        if _is_inmemory(repo):
            for table, row in items:
                if _restore_inmemory(repo, table, row) is False:
                    skipped[table] = skipped.get(table, 0) + 1
        elif _is_postgres(repo):
            await _restore_postgres(repo, items, skipped)
        else:
            raise TypeError(
                f"repository tidak didukung untuk restore: "
                f"{type(repo).__name__}")
    report["skipped"] = skipped
    for table, n in skipped.items():
        key = "session_accounts" if table == "telegram_accounts" \
            and session_repos else table
        if key in report["counts"]:
            report["counts"][key] = max(0, report["counts"][key] - n)
    return report
