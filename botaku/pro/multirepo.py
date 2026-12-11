"""Multi-Supabase sharding untuk TeleKu Pro (penempatan kapasitas).

User lama tetap di shard asalnya: shard rumah dicari dari profil yang
sudah ada (termasuk penempatan hash lama). User BARU ditempatkan ke
shard dengan jumlah profil paling sedikit yang masih di bawah kapasitas
(``DB_CAPACITY_PER_SHARD``, default 10000); bila semua shard penuh,
tetap dipakai yang paling sedikit — user tidak pernah ditolak. Seluruh
data user tinggal di satu shard rumah. Di layer aplikasi owner_id
diberi prefix ``s{idx}:`` agar routing pasti (prefix dilepas sebelum
query shard, dipasang lagi di hasil).

Data lintas shard (workspace tim, galeri publik, referral) dicari ke
semua shard; profil bayangan (shadow, ditandai setting
``_shadow_profile``) dibuat di shard tujuan bila perlu agar FK
workspace_members/automation_ratings terpenuhi, dan tidak pernah
dianggap shard rumah selama profil rumah asli ada. Akun/session TIDAK
pernah pindah shard. Urutan URL shard tidak boleh diubah sembarangan:
indeks shard tertanam di owner_id.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import re

_PREFIX_RE = re.compile(r"^s(\d+):(.+)$", re.DOTALL)


def shard_index_for(telegram_user_id: int, shard_count: int) -> int:
    """Hash lama: hanya untuk mengenali shard rumah user lama (pra-
    kapasitas) dan penempatan restore migrasi; user baru tidak lagi
    ditempatkan dengan hash."""
    digest = hashlib.sha256(str(int(telegram_user_id)).encode()).digest()
    return int.from_bytes(digest[:8], "big") % shard_count


DEFAULT_CAPACITY = 10000


def _valid_capacity(capacity) -> int:
    if capacity is None:
        return DEFAULT_CAPACITY
    if isinstance(capacity, bool) or not isinstance(capacity, int) \
            or capacity < 0:
        raise ValueError("kapasitas shard harus bilangan bulat >= 0")
    return capacity


def pick_shard(counts: list, capacity: int) -> int:
    """Isi berurutan: shard pertama yang belum mencapai kapasitas;
    database berikutnya baru dipakai setelah yang sebelumnya mau penuh.
    Bila semua penuh, yang paling sedikit (tidak menolak user baru)."""
    for idx, count in enumerate(counts):
        if count < capacity:
            return idx
    return min((count, idx) for idx, count in enumerate(counts))[1]


class MultiRepository:
    """Bungkus list repository per shard dengan interface yang sama."""

    def __init__(self, repos: list, capacity: int = DEFAULT_CAPACITY) -> None:
        if not repos:
            raise ValueError("MultiRepository butuh minimal 1 shard")
        self.repos = list(repos)
        self.capacity = _valid_capacity(capacity)
        self._claim_cursor = 0
        self._claim_lock = asyncio.Lock()
        self._home_cache: dict[int, int] = {}  # telegram_user_id -> shard
        self._place_lock = asyncio.Lock()

    # -- prefix helpers ----------------------------------------------------
    def _prefix(self, idx: int, raw_id) -> str:
        return f"s{idx}:{raw_id}"

    def _parse(self, owner_id: str) -> tuple[int, str]:
        match = _PREFIX_RE.match(str(owner_id or ""))
        if match and int(match.group(1)) < len(self.repos):
            return int(match.group(1)), match.group(2)
        raise ValueError(f"owner_id tanpa prefix shard valid: {owner_id!r}")

    def _try_parse(self, owner_id) -> tuple[int, str] | None:
        try:
            return self._parse(owner_id)
        except ValueError:
            return None

    def _tag(self, idx: int, obj):
        """Prefix owner_id/id profil level atas saja; dict bersarang
        adalah data user (steps/payload/settings), jangan dikorupsi."""
        if isinstance(obj, list):
            return [self._tag(idx, item) for item in obj]
        if isinstance(obj, dict):
            out = dict(obj)
            is_profile = "telegram_user_id" in obj and "first_name" in obj
            for key in ("owner_id", "id"):
                if key == "id" and not is_profile:
                    continue
                value = out.get(key)
                if isinstance(value, str) and value \
                        and not _PREFIX_RE.match(value):
                    out[key] = self._prefix(idx, value)
            return out
        return obj

    @staticmethod
    def _limit(limit, default=20, maximum=100):
        if isinstance(limit, bool) or not isinstance(limit, int):
            return max(1, min(default, maximum))
        return max(1, min(limit, maximum))

    @staticmethod
    def _offset(offset):
        if isinstance(offset, bool) or not isinstance(offset, int):
            return 0
        return max(0, offset)

    async def _route(self, owner_id, method, *args, **kwargs):
        idx, raw = self._parse(owner_id)
        result = await getattr(self.repos[idx], method)(raw, *args, **kwargs)
        return self._tag(idx, result)

    async def _home_profile(self, owner_id):
        idx, raw = self._parse(owner_id)
        return idx, await self.repos[idx].get_profile_by_id(raw)

    async def _shadow_id(self, idx, telegram_user_id, profile=None,
                         create=False):
        """Id profil user di shard idx (shadow bila bukan shard rumah)."""
        existing = await self.repos[idx].get_profile(telegram_user_id)
        if existing:
            return existing["id"]
        if not create:
            return None
        created = await self.repos[idx].upsert_profile(
            telegram_user_id,
            (profile or {}).get("first_name"),
            (profile or {}).get("username"))
        try:  # tandai bayangan agar tidak dikira shard rumah
            await self.repos[idx].set_setting(
                created["id"], "_shadow_profile", True)
        except Exception:
            pass
        return created["id"]

    # -- lifecycle ----------------------------------------------------------
    async def connect(self):
        connected = []
        for idx, repo in enumerate(self.repos):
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
                    f"shard {idx} gagal connect ({type(exc).__name__}); "
                    "periksa DATABASE_URLS dan migration di project itu"
                ) from None
        return self

    async def close(self):
        for repo in self.repos:
            try:
                close = getattr(repo, "close", None)
                if close is not None:
                    await close()
            except Exception:
                pass

    # -- profil: penempatan kapasitas ---------------------------------------
    async def _is_shadow(self, idx, raw_id) -> bool:
        try:
            settings = await self.repos[idx].get_settings(raw_id)
        except Exception:
            return False
        return bool((settings or {}).get("_shadow_profile"))

    async def _find_home(self, telegram_user_id):
        """(shard_idx, profil) rumah user lama, atau None bila user baru.

        Kandidat = semua shard yang punya profil user ini. Shadow
        bertanda disisihkan selama ada profil asli; sisa kandidat lama
        tanpa tanda (pra-kapasitas) diputuskan hash lama; terakhir
        indeks terkecil."""
        cached = self._home_cache.get(telegram_user_id)
        if cached is not None and cached < len(self.repos):
            profile = await self.repos[cached].get_profile(telegram_user_id)
            if profile:
                return cached, profile
            self._home_cache.pop(telegram_user_id, None)
        candidates = []
        for idx, repo in enumerate(self.repos):
            profile = await repo.get_profile(telegram_user_id)
            if profile:
                candidates.append((idx, profile))
        if not candidates:
            return None
        if len(candidates) > 1:
            asli = [(idx, prof) for idx, prof in candidates
                    if not await self._is_shadow(idx, prof["id"])]
            pool = asli or candidates
            hash_idx = shard_index_for(telegram_user_id, len(self.repos))
            chosen = next((c for c in pool if c[0] == hash_idx), pool[0])
        else:
            chosen = candidates[0]
        self._home_cache[telegram_user_id] = chosen[0]
        return chosen

    async def _profile_counts(self) -> list:
        counts = []
        for repo in self.repos:
            stats = await repo.admin_stats()
            counts.append(int(stats.get("total_users") or 0))
        return counts

    async def upsert_profile(self, telegram_user_id, first_name, username):
        cached = self._home_cache.get(telegram_user_id)
        if cached is not None and cached < len(self.repos):
            profile = await self.repos[cached].upsert_profile(
                telegram_user_id, first_name, username)
            return self._tag(cached, profile)
        # Lock agar dua user baru bersamaan tidak membaca hitungan yang
        # sama lalu menumpuk di shard yang sama melewati kapasitas.
        async with self._place_lock:
            home = await self._find_home(telegram_user_id)
            if home is not None:
                idx = home[0]  # user lama: tetap di shard asal
            else:
                idx = pick_shard(await self._profile_counts(), self.capacity)
            profile = await self.repos[idx].upsert_profile(
                telegram_user_id, first_name, username)
            if home is not None and await self._is_shadow(idx, profile["id"]):
                # Hanya shadow yang ada: shard ini jadi rumah, lepas tanda.
                try:
                    await self.repos[idx].set_setting(
                        profile["id"], "_shadow_profile", False)
                except Exception:
                    pass
            self._home_cache[telegram_user_id] = idx
            return self._tag(idx, profile)

    async def get_profile(self, telegram_user_id):
        home = await self._find_home(telegram_user_id)
        if home is None:
            return None
        return self._tag(home[0], home[1])

    async def get_profile_by_id(self, owner_id):
        parsed = self._try_parse(owner_id)
        if parsed:
            idx, raw = parsed
            profile = await self.repos[idx].get_profile_by_id(raw)
            return self._tag(idx, profile) if profile else None
        for idx, repo in enumerate(self.repos):
            profile = await repo.get_profile_by_id(owner_id)
            if profile:
                return self._tag(idx, profile)
        return None

    # -- owner-scoped generik ----------------------------------------------
    async def get_settings(self, owner_id):
        return await self._route(owner_id, "get_settings")

    async def set_setting(self, owner_id, key, value):
        if not isinstance(key, str) or key.startswith("_"):
            raise ValueError("key setting tidak valid")
        return await self._route(owner_id, "set_setting", key, value)

    async def list_accounts(self, owner_id):
        return await self._route(owner_id, "list_accounts")

    async def create_account(self, owner_id, **kwargs):
        return await self._route(owner_id, "create_account", **kwargs)

    async def get_account_secret(self, owner_id, account_id):
        return await self._route(owner_id, "get_account_secret", account_id)

    async def delete_account(self, owner_id, account_id):
        return await self._route(owner_id, "delete_account", account_id)

    async def set_account_status(self, owner_id, account_id, status):
        return await self._route(owner_id, "set_account_status",
                                 account_id, status)

    async def reserve_usage(self, owner_id, metric, amount, daily_limit):
        return await self._route(owner_id, "reserve_usage",
                                 metric, amount, daily_limit)

    async def usage_today(self, owner_id, metric):
        return await self._route(owner_id, "usage_today", metric)

    async def dashboard_stats(self, owner_id):
        return await self._route(owner_id, "dashboard_stats")

    async def claim_donation(self, owner_id, telegram_user_id, amount_idr):
        return await self._route(owner_id, "claim_donation",
                                 telegram_user_id, amount_idr)

    async def create_automation(self, owner_id, name, steps):
        return await self._route(owner_id, "create_automation", name, steps)

    async def list_automations(self, owner_id):
        return await self._route(owner_id, "list_automations")

    async def get_automation(self, owner_id, automation_id):
        return await self._route(owner_id, "get_automation", automation_id)

    async def delete_automation(self, owner_id, automation_id):
        return await self._route(owner_id, "delete_automation", automation_id)

    async def create_schedule(self, owner_id, automation_id, mode, value,
                              target, timezone="Asia/Jakarta"):
        return await self._route(owner_id, "create_schedule", automation_id,
                                 mode, value, target, timezone)

    async def list_schedules(self, owner_id):
        return await self._route(owner_id, "list_schedules")

    async def delete_schedule(self, owner_id, schedule_id):
        return await self._route(owner_id, "delete_schedule", schedule_id)

    async def set_schedule_enabled(self, owner_id, schedule_id, enabled):
        return await self._route(owner_id, "set_schedule_enabled",
                                 schedule_id, enabled)

    async def create_job(self, owner_id, kind, payload):
        return await self._route(owner_id, "create_job", kind, payload)

    async def list_jobs(self, owner_id, limit=10):
        return await self._route(owner_id, "list_jobs", limit)

    async def finish_job(self, owner_id, job_id, status, result):
        return await self._route(owner_id, "finish_job", job_id, status, result)

    async def update_job_progress(self, owner_id, job_id, progress, result=""):
        return await self._route(owner_id, "update_job_progress",
                                 job_id, progress, result)

    async def create_template(self, owner_id, name, body):
        return await self._route(owner_id, "create_template", name, body)

    async def list_templates(self, owner_id):
        return await self._route(owner_id, "list_templates")

    async def get_template(self, owner_id, template_id):
        return await self._route(owner_id, "get_template", template_id)

    async def delete_template(self, owner_id, template_id):
        return await self._route(owner_id, "delete_template", template_id)

    async def create_account_group(self, owner_id, name):
        return await self._route(owner_id, "create_account_group", name)

    async def list_account_groups(self, owner_id):
        return await self._route(owner_id, "list_account_groups")

    async def delete_account_group(self, owner_id, group_id):
        return await self._route(owner_id, "delete_account_group", group_id)

    async def set_account_group(self, owner_id, account_id, group_id):
        return await self._route(owner_id, "set_account_group",
                                 account_id, group_id)

    async def list_accounts_in_group(self, owner_id, group_id):
        return await self._route(owner_id, "list_accounts_in_group", group_id)

    async def add_favorite_target(self, owner_id, target, label=""):
        return await self._route(owner_id, "add_favorite_target", target, label)

    async def list_favorite_targets(self, owner_id):
        return await self._route(owner_id, "list_favorite_targets")

    async def delete_favorite_target(self, owner_id, favorite_id):
        return await self._route(owner_id, "delete_favorite_target", favorite_id)

    async def get_or_create_referral_code(self, owner_id):
        return await self._route(owner_id, "get_or_create_referral_code")

    async def referral_stats(self, owner_id):
        return await self._route(owner_id, "referral_stats")

    async def publish_automation(self, owner_id, automation_id):
        return await self._route(owner_id, "publish_automation", automation_id)

    async def set_donor_public(self, owner_id, public):
        return await self._route(owner_id, "set_donor_public", public)

    async def set_language(self, owner_id, lang):
        return await self._route(owner_id, "set_language", lang)

    async def log_account_activity(self, owner_id, account_id, action,
                                   target="", result=""):
        return await self._route(owner_id, "log_account_activity",
                                 account_id, action, target, result)

    async def list_account_activity(self, owner_id, account_id=None, limit=20):
        return await self._route(owner_id, "list_account_activity",
                                 account_id, limit)

    async def create_api_token(self, owner_id, name=""):
        return await self._route(owner_id, "create_api_token", name)

    async def list_api_tokens(self, owner_id):
        return await self._route(owner_id, "list_api_tokens")

    async def revoke_api_token(self, owner_id, token_id):
        return await self._route(owner_id, "revoke_api_token", token_id)

    async def usage_series(self, owner_id, metric, days=7):
        return await self._route(owner_id, "usage_series", metric, days)

    async def record_login_fingerprint(self, owner_id, fingerprint):
        return await self._route(owner_id, "record_login_fingerprint",
                                 fingerprint)

    async def create_workspace(self, owner_id, name):
        return await self._route(owner_id, "create_workspace", name)

    # -- lintas shard: referral ---------------------------------------------
    async def apply_referral(self, owner_id, code):
        idx, raw = self._parse(owner_id)
        settings = await self.repos[idx].get_settings(raw)
        if settings.get("_referral_applied"):
            return False
        profile = await self.repos[idx].get_profile_by_id(raw)
        order = [idx] + [i for i in range(len(self.repos)) if i != idx]
        for shard in order:
            if shard == idx:
                shadow = raw
            else:
                if not profile:
                    break
                shadow = await self._shadow_id(
                    shard, profile["telegram_user_id"], profile, create=True)
            if await self.repos[shard].apply_referral(shadow, code):
                await self.repos[idx].set_setting(
                    raw, "_referral_applied", True)
                return True
        return False

    # -- lintas shard: workspace ---------------------------------------------
    async def _workspace_candidates(self, owner_id):
        """(shard_idx, profile_id_di_shard_itu) untuk semua shard."""
        idx, raw = self._parse(owner_id)
        profile = await self.repos[idx].get_profile_by_id(raw)
        out = [(idx, raw)]
        if profile:
            for shard in range(len(self.repos)):
                if shard == idx:
                    continue
                shadow = await self._shadow_id(
                    shard, profile["telegram_user_id"])
                if shadow:
                    out.append((shard, shadow))
        return idx, profile, out

    async def list_workspaces(self, owner_id):
        _, _, candidates = await self._workspace_candidates(owner_id)
        rows = []
        for shard, pid in candidates:
            for ws in await self.repos[shard].list_workspaces(pid):
                rows.append(self._tag(shard, ws))
        rows.sort(key=lambda w: str(w.get("created_at") or ""))
        return rows

    async def join_workspace(self, owner_id, invite_code):
        idx, profile = await self._home_profile(owner_id)
        _, raw = self._parse(owner_id)
        order = [idx] + [i for i in range(len(self.repos)) if i != idx]
        for shard in order:
            if shard == idx:
                pid = raw
            else:
                if not profile:
                    break
                pid = await self._shadow_id(
                    shard, profile["telegram_user_id"], profile, create=True)
            ws = await self.repos[shard].join_workspace(pid, invite_code)
            if ws:
                return self._tag(shard, ws)
        return None

    async def _ws_search(self, owner_id, method, *args):
        _, _, candidates = await self._workspace_candidates(owner_id)
        for shard, pid in candidates:
            result = await getattr(self.repos[shard], method)(pid, *args)
            if result is not None and result is not False:
                return self._tag(shard, result)
        return None

    async def list_workspace_members(self, owner_id, workspace_id):
        return await self._ws_search(owner_id, "list_workspace_members",
                                     workspace_id)

    async def leave_workspace(self, owner_id, workspace_id):
        return bool(await self._ws_search(owner_id, "leave_workspace",
                                          workspace_id))

    async def remove_workspace_member(self, owner_id, workspace_id,
                                      telegram_user_id):
        return bool(await self._ws_search(
            owner_id, "remove_workspace_member", workspace_id,
            telegram_user_id))

    async def set_member_role(self, owner_id, workspace_id, telegram_user_id,
                              role):
        if role not in ("admin", "member"):
            raise ValueError("role harus 'admin' atau 'member'")
        return bool(await self._ws_search(
            owner_id, "set_member_role", workspace_id, telegram_user_id, role))

    async def list_shared_automations(self, owner_id, workspace_id):
        return await self._ws_search(owner_id, "list_shared_automations",
                                     workspace_id)

    async def get_shared_automation(self, owner_id, automation_id):
        return await self._ws_search(owner_id, "get_shared_automation",
                                     automation_id)

    async def share_automation(self, owner_id, automation_id, workspace_id):
        idx, raw = self._parse(owner_id)
        if await self.repos[idx].share_automation(
                raw, automation_id, workspace_id):
            return True
        # Workspace di shard lain: salin template ke shard itu (atas nama
        # shadow pemilik) lalu share salinannya. Akun tidak ikut.
        automation = await self.repos[idx].get_automation(raw, automation_id)
        if not automation:
            return False
        profile = await self.repos[idx].get_profile_by_id(raw)
        if not profile:
            return False
        for shard in range(len(self.repos)):
            if shard == idx:
                continue
            shadow = await self._shadow_id(
                shard, profile["telegram_user_id"], profile, create=True)
            members = await self.repos[shard].list_workspace_members(
                shadow, workspace_id)
            if members is None:
                continue
            copied = await self.repos[shard].create_automation(
                shadow, automation["name"], copy.deepcopy(automation["steps"]))
            return await self.repos[shard].share_automation(
                shadow, copied["id"], workspace_id)
        return False

    # -- lintas shard: galeri publik ------------------------------------------
    async def list_public_automations(self, limit=20):
        rows = []
        for shard, repo in enumerate(self.repos):
            for row in await repo.list_public_automations(limit):
                row = dict(row)
                row["id"] = self._prefix(shard, row["id"])
                rows.append(row)
        rows.sort(key=lambda r: (r.get("uses", 0),
                                 str(r.get("created_at") or "")),
                  reverse=True)
        return rows[:self._limit(limit)]

    def _public_source(self, automation_id):
        parsed = self._try_parse(automation_id)
        if parsed:
            return parsed
        return None, automation_id

    async def copy_public_automation(self, owner_id, automation_id):
        idx, raw = self._parse(owner_id)
        shard, raw_auto = self._public_source(automation_id)
        if shard is None or shard == idx:
            return self._tag(idx, await self.repos[idx].copy_public_automation(
                raw, raw_auto))
        profile = await self.repos[idx].get_profile_by_id(raw)
        if not profile:
            return None
        shadow = await self._shadow_id(
            shard, profile["telegram_user_id"], profile, create=True)
        stray = await self.repos[shard].copy_public_automation(
            shadow, raw_auto)  # menaikkan uses di shard sumber
        if not stray:
            return None
        await self.repos[shard].delete_automation(shadow, stray["id"])
        created = await self.repos[idx].create_automation(
            raw, stray["name"], copy.deepcopy(stray["steps"]))
        return self._tag(idx, created)

    async def rate_public_automation(self, owner_id, automation_id, stars):
        idx, raw = self._parse(owner_id)
        shard, raw_auto = self._public_source(automation_id)
        if shard is None or shard == idx:
            return await self.repos[idx].rate_public_automation(
                raw, raw_auto, stars)
        profile = await self.repos[idx].get_profile_by_id(raw)
        if not profile:
            return False
        shadow = await self._shadow_id(
            shard, profile["telegram_user_id"], profile, create=True)
        return await self.repos[shard].rate_public_automation(
            shadow, raw_auto, stars)

    # -- global / agregasi -----------------------------------------------------
    async def _all_users_dedup(self):
        """Semua user unik per telegram_user_id; entri shard rumah menang,
        supporter = ada di shard mana pun (shadow tidak menggelembungkan)."""
        by_tid: dict[int, dict] = {}
        source: dict[int, tuple] = {}  # tid -> (shard, raw_id, is_shadow)
        for shard, repo in enumerate(self.repos):
            offset = 0
            while True:
                page = await repo.admin_list_users(limit=100, offset=offset)
                if not page:
                    break
                for row in page:
                    tid = row["telegram_user_id"]
                    tagged = self._tag(shard, row)
                    current = by_tid.get(tid)
                    if current is None:
                        by_tid[tid] = tagged
                        source[tid] = (shard, row["id"], None)
                    else:
                        if row.get("is_supporter"):
                            current["is_supporter"] = True
                        # Entri shard rumah menang atas shadow; kandidat
                        # lama tanpa tanda diputuskan hash lama.
                        cur_shard, cur_id, cur_shadow = source[tid]
                        if cur_shadow is None:
                            cur_shadow = await self._is_shadow(
                                cur_shard, cur_id)
                        new_shadow = await self._is_shadow(shard, row["id"])
                        hash_idx = shard_index_for(tid, len(self.repos))
                        replace = (
                            (cur_shadow and not new_shadow)
                            or (cur_shadow == new_shadow
                                and shard == hash_idx
                                and cur_shard != hash_idx))
                        if replace:
                            keep_supporter = current["is_supporter"]
                            by_tid[tid] = tagged
                            by_tid[tid]["is_supporter"] = keep_supporter
                            source[tid] = (shard, row["id"], new_shadow)
                        else:
                            source[tid] = (cur_shard, cur_id, cur_shadow)
                if len(page) < 100:
                    break
                offset += 100
        return by_tid

    async def admin_stats(self):
        totals: dict[str, int] = {}
        for repo in self.repos:
            for key, value in (await repo.admin_stats()).items():
                totals[key] = totals.get(key, 0) + int(value or 0)
        users = await self._all_users_dedup()
        totals["total_users"] = len(users)
        totals["active_users"] = sum(
            1 for u in users.values() if u.get("status") == "active")
        totals["banned_users"] = sum(
            1 for u in users.values() if u.get("status") == "banned")
        totals["supporters"] = sum(
            1 for u in users.values() if u.get("is_supporter"))
        return totals

    async def admin_list_users(self, limit=20, offset=0):
        users = list((await self._all_users_dedup()).values())
        users.sort(key=lambda u: str(u.get("created_at") or ""), reverse=True)
        offset = self._offset(offset)
        limit = self._limit(limit)
        return users[offset:offset + limit]

    async def admin_set_user_status(self, telegram_user_id, status):
        if status not in ("active", "suspended", "banned"):
            raise ValueError("status tidak valid")
        found = False
        for repo in self.repos:
            if await repo.admin_set_user_status(telegram_user_id, status):
                found = True
        return found

    async def admin_top_users(self, metric="send", limit=10):
        by_tid: dict[int, dict] = {}
        for shard, repo in enumerate(self.repos):
            for row in await repo.admin_top_users(metric, limit=100):
                tid = row["telegram_user_id"]
                if tid in by_tid:
                    by_tid[tid]["amount"] += row["amount"]
                else:
                    by_tid[tid] = self._tag(shard, row)
        rows = sorted(by_tid.values(), key=lambda r: r["amount"],
                      reverse=True)
        return rows[:self._limit(limit, default=10)]

    async def log_audit(self, actor_telegram_id, action, target, detail=""):
        return await self.repos[0].log_audit(
            actor_telegram_id, action, target, detail)

    async def list_audit(self, limit=20):
        rows = []
        for repo in self.repos:
            rows.extend(await repo.list_audit(limit))
        rows.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
        return rows[:self._limit(limit)]

    async def abuse_signals(self):
        rows = []
        for shard, repo in enumerate(self.repos):
            rows.extend(self._tag(shard, await repo.abuse_signals()))
        return rows

    async def list_pending_donations(self):
        rows = []
        for shard, repo in enumerate(self.repos):
            rows.extend(self._tag(shard, await repo.list_pending_donations()))
        rows.sort(key=lambda r: str(r.get("created_at") or ""))
        return rows

    async def verify_donation(self, donation_id, verified_by):
        for repo in self.repos:
            if await repo.verify_donation(donation_id, verified_by):
                return True
        return False

    async def due_schedules(self, now_iso):
        rows = []
        for shard, repo in enumerate(self.repos):
            rows.extend(self._tag(shard, await repo.due_schedules(now_iso)))
        rows.sort(key=lambda r: str(r.get("next_run_at") or ""))
        return rows

    async def claim_schedule(self, schedule_id, expected_next_run_iso,
                             new_next_run_iso):
        for repo in self.repos:
            claim = getattr(repo, "claim_schedule", None)
            if claim is not None and await claim(
                    schedule_id, expected_next_run_iso, new_next_run_iso):
                return True
        return False

    async def mark_schedule_ran(self, schedule_id, next_run_at_iso):
        for repo in self.repos:
            if await repo.mark_schedule_ran(schedule_id, next_run_at_iso):
                return True
        return False

    async def claim_next_job(self, worker_id):
        async with self._claim_lock:
            count = len(self.repos)
            for step in range(count):
                shard = (self._claim_cursor + step) % count
                job = await self.repos[shard].claim_next_job(worker_id)
                if job:
                    self._claim_cursor = (shard + 1) % count
                    return self._tag(shard, job)
            return None

    async def requeue_stale_jobs(self, older_than_seconds=900):
        total = 0
        for repo in self.repos:
            total += await repo.requeue_stale_jobs(older_than_seconds)
        return total

    async def list_public_donors(self, limit=20):
        rows = []
        for repo in self.repos:
            rows.extend(await repo.list_public_donors(limit))
        rows.sort(key=lambda r: r.get("total_idr", 0), reverse=True)
        return rows[:self._limit(limit)]

    async def donation_goal(self):
        target = 0
        collected = 0
        for shard, repo in enumerate(self.repos):
            goal = await repo.donation_goal()
            collected += int(goal.get("collected_idr") or 0)
            if shard == 0:
                target = int(goal.get("target_idr") or 0)
        return {"target_idr": target, "collected_idr": collected}

    async def get_platform_setting(self, key, default=None):
        return await self.repos[0].get_platform_setting(key, default)

    async def set_platform_setting(self, key, value):
        return await self.repos[0].set_platform_setting(key, value)

    async def list_all_telegram_ids(self):
        # Status shard rumah menang: shadow aktif tidak menghidupkan
        # user banned/suspended untuk broadcast.
        users = await self._all_users_dedup()
        return sorted(tid for tid, u in users.items()
                      if u.get("status") == "active")

    async def find_profile_by_api_token(self, token):
        for shard, repo in enumerate(self.repos):
            profile = await repo.find_profile_by_api_token(token)
            if profile:
                return self._tag(shard, profile)
        return None
