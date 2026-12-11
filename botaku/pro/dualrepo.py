"""Split database TeleKu Pro: pool user DB + pool session DB.

Data user (profil, automation, jadwal, job, workspace, template, donasi,
grup akun, log aktivitas, dll) tinggal di ``user_repo`` — boleh
``MultiRepository`` berisi N project Supabase. Akun Telegram
(``telegram_accounts``: session/api_hash/password_2fa plaintext) di pool
session berisi M project Supabase, M bebas tidak harus sama dengan N
(mis. 5 user DB + 5 session DB).

Routing session berbasis kapasitas: akun PERTAMA seorang user masuk
session shard dengan jumlah akun paling sedikit di bawah kapasitas
(``DB_CAPACITY_PER_SHARD``); akun berikutnya mengikuti shard akun yang
sudah ada (dicari dari akun existing, termasuk penempatan hash lama),
jadi semua akun satu user utuh di satu session shard. Bila semua shard
penuh, tetap dipakai yang paling sedikit. owner_id yang disimpan di
session DB adalah uuid mentah tanpa prefix shard user.

Urutan URL user/session DB tidak boleh diubah sembarangan: indeks
shard user tertanam di owner_id layer aplikasi.
"""
from __future__ import annotations

import asyncio
import hashlib
import re

_PREFIX_RE = re.compile(r"^s(\d+):(.+)$", re.DOTALL)
_SHARED_HASH_RE = re.compile(r"hash\s+([0-9a-fA-F]+)")


def raw_owner_id(owner_id) -> str:
    """Lepas prefix shard user ``s{idx}:`` -> uuid mentah."""
    text = str(owner_id or "")
    match = _PREFIX_RE.match(text)
    return match.group(2) if match else text


def session_shard_index_for(owner_id, shard_count: int) -> int:
    """Hash lama: hanya penempatan restore migrasi; akun baru tidak lagi
    ditempatkan dengan hash (lihat penempatan kapasitas)."""
    if shard_count < 1:
        raise ValueError("jumlah session DB minimal 1")
    digest = hashlib.sha256(raw_owner_id(owner_id).encode()).digest()
    return int.from_bytes(digest[:8], "big") % shard_count


class DualRepository:
    """Interface repository sama; akun ke pool session, sisanya pool user."""

    def __init__(self, user_repo, session_repos: list,
                 capacity: int = 10000) -> None:
        if user_repo is None:
            raise ValueError("DualRepository butuh user_repo")
        if not session_repos:
            raise ValueError("DualRepository butuh minimal 1 session DB")
        if capacity is None:
            capacity = 10000
        if isinstance(capacity, bool) or not isinstance(capacity, int) \
                or capacity < 0:
            raise ValueError("kapasitas shard harus bilangan bulat >= 0")
        self.user_repo = user_repo
        self.session_repos = list(session_repos)
        self.capacity = capacity
        self._owner_shard: dict[str, int] = {}  # raw owner_id -> shard
        self._place_lock = asyncio.Lock()

    def __getattr__(self, name):
        # Default delegasi ke pool user. __getattr__ hanya dipanggil bila
        # atribut tidak ditemukan di DualRepository sendiri.
        user_repo = self.__dict__.get("user_repo")
        if user_repo is None:
            raise AttributeError(name)
        return getattr(user_repo, name)

    # -- routing ------------------------------------------------------------
    async def _find_session_shard(self, owner_id):
        """Indeks session shard tempat akun user ini sudah ada, atau None
        bila user belum punya akun di shard mana pun."""
        raw = raw_owner_id(owner_id)
        cached = self._owner_shard.get(raw)
        if cached is not None and cached < len(self.session_repos):
            if await self.session_repos[cached].list_accounts(raw):
                return cached
            self._owner_shard.pop(raw, None)
        for idx, repo in enumerate(self.session_repos):
            if await repo.list_accounts(raw):
                self._owner_shard[raw] = idx
                return idx
        return None

    async def _session_repo(self, owner_id):
        """Repo session shard user ini; None bila belum punya akun."""
        idx = await self._find_session_shard(owner_id)
        return self.session_repos[idx] if idx is not None else None

    async def _account_counts(self) -> list:
        counts = []
        for repo in self.session_repos:
            stats = await repo.admin_stats()
            counts.append(int(stats.get("total_accounts") or 0))
        return counts

    def _pick_session_shard(self, counts: list) -> int:
        from .multirepo import pick_shard
        return pick_shard(counts, self.capacity)

    async def _require_profile(self, owner_id):
        get = getattr(self.user_repo, "get_profile_by_id", None)
        if get is None or await get(str(owner_id)) is None:
            raise ValueError("profile tidak ditemukan")

    # -- lifecycle ------------------------------------------------------------
    async def connect(self):
        connected = []  # (label, repo) untuk rollback
        try:
            connect = getattr(self.user_repo, "connect", None)
            if connect is not None:
                await connect()
            connected.append(self.user_repo)
        except Exception as exc:
            raise RuntimeError(
                f"pool user gagal connect ({type(exc).__name__}); "
                "periksa USER_DATABASE_URLS dan migration di project itu"
            ) from None
        for idx, repo in enumerate(self.session_repos):
            try:
                connect = getattr(repo, "connect", None)
                if connect is not None:
                    await connect()
                connected.append(repo)
            except Exception as exc:
                for done in connected:
                    try:
                        close = getattr(done, "close", None)
                        if close is not None:
                            await close()
                    except Exception:
                        pass
                raise RuntimeError(
                    f"pool session shard {idx} gagal connect "
                    f"({type(exc).__name__}); periksa SESSION_DATABASE_URLS "
                    "dan migration session di project itu"
                ) from None
        return self

    async def close(self):
        for repo in [self.user_repo, *self.session_repos]:
            try:
                close = getattr(repo, "close", None)
                if close is not None:
                    await close()
            except Exception:
                pass

    # -- akun: pool session ---------------------------------------------------
    async def list_accounts(self, owner_id):
        repo = await self._session_repo(owner_id)
        if repo is None:
            return []
        return await repo.list_accounts(raw_owner_id(owner_id))

    async def create_account(self, owner_id, **kwargs):
        await self._require_profile(owner_id)
        raw = raw_owner_id(owner_id)
        # Lock agar akun pertama banyak user bersamaan tidak membaca
        # hitungan yang sama lalu menumpuk di satu shard.
        async with self._place_lock:
            idx = await self._find_session_shard(owner_id)
            if idx is None:  # akun pertama: shard tersedikit di bawah cap
                idx = self._pick_session_shard(await self._account_counts())
            created = await self.session_repos[idx].create_account(
                raw, **kwargs)
            self._owner_shard[raw] = idx
            return created

    async def get_account_secret(self, owner_id, account_id):
        repo = await self._session_repo(owner_id)
        if repo is None:
            return None
        row = await repo.get_account_secret(raw_owner_id(owner_id), account_id)
        if row is not None and isinstance(row, dict):
            row = dict(row)
            row["owner_id"] = str(owner_id)  # konsisten dgn layer aplikasi
        return row

    async def delete_account(self, owner_id, account_id):
        # Log aktivitas di pool user ikut hilang lewat filter
        # list_account_activity (akun sudah tidak ada di pool session);
        # log yang tersimpan di pool session ter-cascade oleh repo session.
        repo = await self._session_repo(owner_id)
        if repo is None:
            return False
        deleted = await repo.delete_account(raw_owner_id(owner_id), account_id)
        if deleted and not await repo.list_accounts(raw_owner_id(owner_id)):
            # Akun terakhir hilang: penempatan berikutnya bebas memilih
            # shard tersedikit lagi.
            self._owner_shard.pop(raw_owner_id(owner_id), None)
        return deleted

    async def set_account_status(self, owner_id, account_id, status):
        repo = await self._session_repo(owner_id)
        if repo is None:
            return False
        return await repo.set_account_status(
            raw_owner_id(owner_id), account_id, status)

    # -- grup akun: definisi di pool user, keanggotaan di pool session -------
    async def create_account_group(self, owner_id, name):
        return await self.user_repo.create_account_group(owner_id, name)

    async def list_account_groups(self, owner_id):
        groups = await self.user_repo.list_account_groups(owner_id)
        counts: dict[str, int] = {}
        for account in await self.list_accounts(owner_id):
            secret = await self.get_account_secret(owner_id, account["id"])
            group_id = (secret or {}).get("group_id")
            if group_id:
                counts[group_id] = counts.get(group_id, 0) + 1
        return [{**group, "account_count": counts.get(group["id"], 0)}
                for group in groups]

    async def delete_account_group(self, owner_id, group_id):
        if not isinstance(group_id, str):
            return False
        repo = await self._session_repo(owner_id)
        members = await repo.list_accounts_in_group(
            raw_owner_id(owner_id), group_id) if repo is not None else []
        deleted = await self.user_repo.delete_account_group(owner_id, group_id)
        if not deleted and not members:
            return False
        # Retry membersihkan sisa yatim penghapusan sebelumnya.
        if repo is not None:
            for account in members:
                await repo.set_account_group(
                    raw_owner_id(owner_id), account["id"], None)
        return True

    async def set_account_group(self, owner_id, account_id, group_id):
        if group_id is not None and not isinstance(group_id, str):
            return False
        if group_id is not None:
            groups = await self.user_repo.list_account_groups(owner_id)
            if group_id not in {g["id"] for g in groups}:
                return False  # grup bukan milik user ini / tidak ada
        repo = await self._session_repo(owner_id)
        if repo is None:
            return False
        return await repo.set_account_group(
            raw_owner_id(owner_id), account_id, group_id)

    async def list_accounts_in_group(self, owner_id, group_id):
        if not isinstance(group_id, str):
            return []
        groups = await self.user_repo.list_account_groups(owner_id)
        if group_id not in {g["id"] for g in groups}:
            return []
        repo = await self._session_repo(owner_id)
        if repo is None:
            return []
        return await repo.list_accounts_in_group(
            raw_owner_id(owner_id), group_id)

    # -- log per akun: validasi akun di session, log di pool user -------------
    async def log_account_activity(self, owner_id, account_id, action,
                                   target="", result=""):
        secret = await self.get_account_secret(owner_id, account_id)
        if secret is None:
            return None  # akun bukan milik user ini / tidak ada
        row = await self.user_repo.log_account_activity(
            owner_id, account_id, action, target, result)
        if row is None:
            # Pool user menolak karena baris akun tidak ada di sana
            # (FK/check lama): simpan di pool session agar log tidak hilang.
            repo = await self._session_repo(owner_id)
            row = await repo.log_account_activity(
                raw_owner_id(owner_id), account_id, action, target, result) \
                if repo is not None else None
            if row is not None:
                row = dict(row)
                row["owner_id"] = str(owner_id)
        return row

    async def list_account_activity(self, owner_id, account_id=None, limit=20):
        if isinstance(limit, bool) or not isinstance(limit, int):
            limit = 20
        limit = max(1, min(limit, 100))
        accounts = await self.list_accounts(owner_id)
        live_ids = {a["id"] for a in accounts}
        if account_id is not None and account_id not in live_ids:
            return []  # akun orang lain / sudah dihapus: log ikut hilang
        rows = []
        seen = set()
        user_rows = await self.user_repo.list_account_activity(
            owner_id, account_id, 100)
        repo = await self._session_repo(owner_id)
        session_rows = await repo.list_account_activity(
            raw_owner_id(owner_id), account_id, 100) \
            if repo is not None else []
        for row in [*user_rows, *session_rows]:
            if row.get("account_id") not in live_ids:
                continue
            if row.get("id") is not None and row.get("id") in seen:
                continue
            if row.get("id") is not None:
                seen.add(row.get("id"))
            rows.append({**row, "owner_id": str(owner_id)})
        rows.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
        return rows[:limit]

    # -- gabungan user + session ----------------------------------------------
    async def dashboard_stats(self, owner_id):
        stats = dict(await self.user_repo.dashboard_stats(owner_id))
        accounts = await self.list_accounts(owner_id)
        active = sum(1 for a in accounts if a.get("status") == "aktif")
        stats["accounts_total"] = len(accounts)
        stats["accounts_active"] = active
        stats["accounts_problem"] = len(accounts) - active
        return stats

    async def admin_stats(self):
        stats = dict(await self.user_repo.admin_stats())
        total = aktif = bermasalah = 0
        for repo in self.session_repos:
            shard = await repo.admin_stats()
            total += int(shard.get("total_accounts") or 0)
            aktif += int(shard.get("accounts_aktif") or 0)
            bermasalah += int(shard.get("accounts_bermasalah") or 0)
        stats["total_accounts"] = total
        stats["accounts_aktif"] = aktif
        stats["accounts_bermasalah"] = bermasalah
        return stats

    async def admin_list_users(self, limit=20, offset=0):
        if isinstance(limit, bool) or not isinstance(limit, int):
            limit = 20
        if isinstance(offset, bool) or not isinstance(offset, int):
            offset = 0
        rows = await self.user_repo.admin_list_users(
            max(1, min(limit, 100)), max(0, offset))
        out = []
        for row in rows:
            accounts = await self.list_accounts(row["id"])
            out.append({**row, "account_count": len(accounts)})
        return out

    async def abuse_signals(self):
        signals = []
        # heavy_sender dari pool user (usage tinggal di sana).
        for signal in await self.user_repo.abuse_signals():
            if signal.get("type") == "heavy_sender":
                signals.append(signal)
        # shared_phone + many_problem_accounts dari pool session.
        shared: dict[str, int] = {}
        for repo in self.session_repos:
            for signal in await repo.abuse_signals():
                kind = signal.get("type")
                if kind == "shared_phone":
                    match = _SHARED_HASH_RE.search(str(signal.get("detail") or ""))
                    key = match.group(1).lower() if match else str(signal.get("detail"))
                    shared[key] = shared.get(key, 0) + int(signal.get("count") or 0)
                elif kind == "many_problem_accounts":
                    signals.append(await self._enrich_problem_signal(signal))
        for key, count in shared.items():
            if count >= 3:
                signals.append({
                    "type": "shared_phone",
                    "detail": f"{count} user memakai nomor yang sama "
                              f"(hash {key[:8]}…)",
                    "count": count,
                })
        return signals

    async def _enrich_problem_signal(self, signal):
        """Lengkapi sinyal akun bermasalah dgn identitas dari pool user."""
        out = dict(signal)
        raw = raw_owner_id(out.get("owner_id") or "")
        profile = None
        get = getattr(self.user_repo, "get_profile_by_id", None)
        if get is not None and raw:
            profile = await get(raw)
        if profile:
            out["owner_id"] = profile["id"]
            out["telegram_user_id"] = profile["telegram_user_id"]
            out["detail"] = (
                f"user {profile['telegram_user_id']} punya "
                f"{out.get('count')} akun bermasalah")
        return out
