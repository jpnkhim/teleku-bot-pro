"""TeleKu Pro Fase 1 handlers: multi-user, semua fitur gratis, donasi QRIS.

Satu Application PTB terpisah dari legacy. Setiap user hanya mengakses data
miliknya sendiri: semua panggilan repository selalu memakai owner_id dari
profile hasil upsert user yang sedang berinteraksi (tidak pernah dari input
callback/teks user).

Tanpa enkripsi (keputusan Mudin): session, api_hash, nomor telepon, dan
password 2FA disimpan PLAINTEXT apa adanya di database session. Siapa pun
yang mengakses database/file backup bisa memakai semua akun termasuk
2FA-nya — jaga akses database baik-baik.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import re

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update, WebAppInfo
from telegram.ext import (
    ApplicationBuilder,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    TypeHandler,
    filters,
)

try:  # None = tanpa limit untuk semua user
    from .config import MAX_ACCOUNTS, MAX_SEND_PER_DAY
except Exception:  # pragma: no cover - fallback unlimited
    MAX_ACCOUNTS = None
    MAX_SEND_PER_DAY = None

try:
    from .repository import DuplicateAccount, QuotaExceeded
except Exception:  # pragma: no cover
    class DuplicateAccount(Exception):
        pass

    class QuotaExceeded(Exception):
        pass

def normalize_phone(phone: str) -> str:
    """Nomor penuh ternormalisasi (+digit); disimpan plaintext, tanpa hash."""
    s = re.sub(r"[\s\-\.\(\)]", "", str(phone or "").strip())
    digits = re.sub(r"\D", "", s)
    return ("+" + digits) if digits else s


def phone_hash(phone: str, pepper=None) -> str:
    """Kompatibilitas nama kolom: isinya nomor ternormalisasi plaintext."""
    return normalize_phone(phone)


def _safe_int(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _safe_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _phone_from_input(text: str) -> str:
    """08xx (format lokal ID) -> +628xx; selain itu +digit apa adanya."""
    digits = re.sub(r"\D", "", str(text or ""))
    if digits.startswith("0"):
        digits = "62" + digits[1:]
    return "+" + digits


def mask_phone(phone: str) -> str:
    """Kompatibilitas nama lama: nomor ditampilkan PENUH milik sendiri."""
    return normalize_phone(phone)


try:
    from . import otp_login, services
except Exception:  # pragma: no cover - modul fase 2 agent lain
    otp_login = None
    services = None

try:  # modul fase 5 (agent paralel); defensif bila belum ada
    from . import exporter as exporter_mod
    from . import healthcheck as healthcheck_mod
    from . import i18n as i18n_mod
    from . import notify as notify_mod
    from . import qris as qris_mod
    from . import templates as templates_mod
except Exception:  # pragma: no cover
    exporter_mod = healthcheck_mod = i18n_mod = None
    notify_mod = qris_mod = templates_mod = None

try:  # modul migrasi server (agent paralel); defensif bila belum ada
    from . import migration as migration_mod
except Exception:  # pragma: no cover
    migration_mod = None

try:
    from . import antiabuse
except Exception:  # pragma: no cover - fallback bila modul fase 3 belum ada
    import time as _time
    from collections import defaultdict as _dd, deque as _dq

    class _FallbackAntiAbuse:
        ACTION_LIMITS = {}  # tanpa limit aksi untuk semua user

        class RateLimiter:
            def __init__(self):
                self._hits = _dd(_dq)

            def allow(self, key, limit=None, window_seconds=None, now=None):
                return True, 0  # unlimited: tidak pernah menolak

            def reset(self, key=None):
                if key is None:
                    self._hits.clear()
                else:
                    self._hits.pop(key, None)

        @staticmethod
        def check(limiter, telegram_user_id, action):
            return True, 0  # unlimited: selalu boleh

        @staticmethod
        def looks_like_spam(text):
            text = str(text or "")
            signals = []
            if len(re.findall(r"https?://|t\.me/", text)) > 5:
                signals.append("banyak link")
            if len(re.findall(r"@\w+", text)) > 10:
                signals.append("banyak mention")
            letters = [c for c in text if c.isalpha()]
            if len(text) > 50 and letters and \
                    sum(c.isupper() for c in letters) / len(letters) > 0.8:
                signals.append("huruf kapital berlebihan")
            if re.search(r"(.)\1{20,}", text):
                signals.append("karakter berulang berlebihan")
            return signals

    antiabuse = _FallbackAntiAbuse

logger = logging.getLogger("teleku.pro.handlers")

BANNED_STATUSES = {"banned", "suspended"}
ACTIVE_STATUSES = {"active", "aktif"}  # repository memakai "aktif"
DELAY_RANGE = (0, 30)
BATCH_RANGE = (1, 10)
DONATION_RANGE = (1_000, 10_000_000)
MIGRATION_SEND_LIMIT_BYTES = 45 * 1024 * 1024  # di atas ini simpan di server
MIGRATION_UPLOAD_LIMIT_BYTES = 20 * 1024 * 1024  # batas download Bot API




def _cfg(config, *names, default=None):
    for name in names:
        value = getattr(config, name, None)
        if value not in (None, ""):
            return value
    return default


async def validate_session(api_id, api_hash, session_string):
    """Validasi string session via Telethon get_me. Monkeypatchable di test.

    Return dict {name, username, phone} bila session valid & terotorisasi,
    None bila tidak valid. Raise bila Telethon tidak tersedia/gagal connect
    dengan cara yang tidak bisa dibedakan dari session invalid -> caller
    memperlakukannya sebagai gagal validasi.
    """
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    client = TelegramClient(StringSession(session_string), int(api_id), str(api_hash))
    try:
        await asyncio.wait_for(client.connect(), timeout=15)
        if not await asyncio.wait_for(client.is_user_authorized(), timeout=15):
            return None
        me = await asyncio.wait_for(client.get_me(), timeout=15)
        if me is None:
            return None
        name = " ".join(x for x in [me.first_name, me.last_name] if x).strip()
        return {
            "name": name or (me.username or "Akun Telegram"),
            "username": me.username or "",
            "phone": f"+{me.phone}" if getattr(me, "phone", None) else "",
        }
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def send_via_account(api_id, api_hash, session_string, target, text):
    """Kirim 1 pesan dari 1 akun via Telethon. Monkeypatchable di test."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    client = TelegramClient(StringSession(session_string), int(api_id), str(api_hash))
    try:
        await asyncio.wait_for(client.connect(), timeout=15)
        if not await asyncio.wait_for(client.is_user_authorized(), timeout=15):
            raise RuntimeError("session tidak terotorisasi")
        entity_target = int(target) if re.fullmatch(r"-?\d+", str(target).strip()) else target
        await asyncio.wait_for(client.send_message(entity_target, text), timeout=30)
        return True
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


def main_keyboard(is_owner: bool = False, webapp_url: str | None = None) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton("🏠 Dashboard", callback_data="pro:dashboard"),
         InlineKeyboardButton("👤 Akun Saya", callback_data="pro:accounts")],
        [InlineKeyboardButton("📨 Kirim", callback_data="pro:send"),
         InlineKeyboardButton("📄 Kirim File TXT", callback_data="pro:txt")],
        [InlineKeyboardButton("👥 Gabung Grup", callback_data="pro:join"),
         InlineKeyboardButton("🤖 Automation", callback_data="pro:auto")],
        [InlineKeyboardButton("📅 Jadwal", callback_data="pro:sch"),
         InlineKeyboardButton("🧾 Aktivitas", callback_data="pro:activity")],
        [InlineKeyboardButton("⚙️ Pengaturan", callback_data="pro:settings"),
         InlineKeyboardButton("💙 Donasi", callback_data="pro:donate")],
        [InlineKeyboardButton("🧑‍🤝‍🧑 Tim", callback_data="pro:team"),
         InlineKeyboardButton("❓ Bantuan", callback_data="pro:help")],
        [InlineKeyboardButton("📝 Template", callback_data="pro:tpl"),
         InlineKeyboardButton("🗂 Grup Akun", callback_data="pro:grp")],
        [InlineKeyboardButton("⭐ Target Favorit", callback_data="pro:fav"),
         InlineKeyboardButton("🖼 Galeri", callback_data="pro:gal")],
        [InlineKeyboardButton("🎁 Referral", callback_data="pro:ref"),
         InlineKeyboardButton("💙 Donatur", callback_data="pro:donors")],
        [InlineKeyboardButton("📈 Statistik", callback_data="pro:stats"),
         InlineKeyboardButton("🌐 Bahasa", callback_data="pro:lang")],
        [InlineKeyboardButton("🔑 API Token", callback_data="pro:apitoken"),
         InlineKeyboardButton("📦 Export/Import", callback_data="pro:export")],
    ]
    if webapp_url:
        rows.append([InlineKeyboardButton(
            "📱 Dashboard", web_app=WebAppInfo(url=str(webapp_url)))])
    if is_owner:
        rows.append([InlineKeyboardButton("🛠 Admin", callback_data="pro:admin")])
    return InlineKeyboardMarkup(rows)


def _back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔙 Menu Utama", callback_data="pro:dashboard")],
    ])


def _cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("❌ Batal", callback_data="pro:cancel")],
    ])


class ProHandlers:
    """Semua handler Fase 1; dipisah dari build agar mudah di-test offline."""

    def __init__(self, config, repo, vault):
        self.config = config
        self.repo = repo
        self.vault = vault
        owners = _cfg(config, "owner_user_ids", "owner_ids", "admin_user_ids", default=()) or ()
        self.owner_user_ids = {int(x) for x in owners}
        self.qris_image_path = _cfg(config, "qris_image_path", "qris_path")
        self.webapp_url = _cfg(config, "webapp_url") or None
        try:
            self.rate_limiter = antiabuse.RateLimiter()
        except Exception:  # pragma: no cover
            self.rate_limiter = None

    # ------------------------------------------------------------------ util
    async def _profile(self, update: Update) -> dict:
        user = update.effective_user
        profile = await self.repo.upsert_profile(
            user.id, getattr(user, "first_name", "") or "", getattr(user, "username", "") or ""
        )
        return profile

    async def _reply(self, update, context, text, keyboard=None):
        query = getattr(update, "callback_query", None)
        if query is not None and getattr(query, "message", None) is not None:
            try:
                return await query.edit_message_text(text, reply_markup=keyboard)
            except Exception:
                pass
        chat = update.effective_chat
        return await context.bot.send_message(
            chat_id=chat.id, text=text, reply_markup=keyboard
        )

    @staticmethod
    def _set_state(context, state, **data):
        context.user_data["pro_state"] = state
        context.user_data["pro_data"] = data

    @staticmethod
    def _clear_state(context):
        context.user_data.pop("pro_state", None)
        context.user_data.pop("pro_data", None)

    def _is_owner(self, update) -> bool:
        user = getattr(update, "effective_user", None)
        return bool(user and user.id in self.owner_user_ids)

    def _main_kb(self, update):
        return main_keyboard(is_owner=self._is_owner(update), webapp_url=self.webapp_url)

    async def _require_owner(self, update, context) -> bool:
        if self._is_owner(update):
            return True
        await self._reply(update, context,
                          "⛔ Tidak berwenang. Panel admin hanya untuk pengelola bot.",
                          _back_keyboard())
        return False

    async def _check_rate(self, update, context, action: str) -> bool:
        """Selalu True: semua user tanpa limit aksi."""
        return True

    @staticmethod
    def _spam_warning(text) -> str:
        try:
            signals = antiabuse.looks_like_spam(text) if antiabuse else []
        except Exception:
            signals = []
        if not signals:
            return ""
        return ("\n\n⚠️ Peringatan: pesan ini terdeteksi mirip spam ("
                + ", ".join(str(x) for x in signals)
                + "). Mengirim spam bisa membuat akunmu dibatasi Telegram. "
                  "Kamu tetap bisa melanjutkan bila ini memang pesan sah.")

    # ----------------------------------------------------------------- guard
    async def guard(self, update: Update, context):
        user = update.effective_user
        if user is None:
            raise ApplicationHandlerStop
        profile = await self._profile(update)
        context.user_data["pro_profile"] = profile
        if not self._is_owner(update):
            maint = await self._repo_maybe("get_platform_setting", "maintenance_mode")
            if maint in (True, 1, "1", "on", "true", "True"):
                msg = await self._repo_maybe(
                    "get_platform_setting", "maintenance_message") or \
                    "🛠 Bot sedang maintenance. Coba lagi nanti ya."
                query = getattr(update, "callback_query", None)
                try:
                    if query is not None:
                        await query.answer(str(msg)[:190], show_alert=True)
                    elif update.effective_chat is not None:
                        await context.bot.send_message(
                            chat_id=update.effective_chat.id, text=str(msg))
                except Exception:
                    pass
                raise ApplicationHandlerStop
        if not self._is_owner(update) and \
                str(profile.get("status", "active")).lower() in BANNED_STATUSES:
            query = getattr(update, "callback_query", None)
            try:
                if query is not None:
                    await query.answer("⛔ Akses ditolak.", show_alert=True)
                elif update.effective_chat is not None:
                    await context.bot.send_message(
                        chat_id=update.effective_chat.id,
                        text="⛔ Akses ditolak. Hubungi pengelola bot.",
                    )
            except Exception:
                pass
            raise ApplicationHandlerStop

    # ------------------------------------------------------------- dashboard
    async def _dashboard_text(self, profile) -> str:
        stats = await self.repo.dashboard_stats(profile["id"])
        badge = " 💙 Supporter" if profile.get("is_supporter") else ""
        name = profile.get("first_name") or "Pengguna"
        return (
            f"👋 Halo, {name}!{badge}\n"
            "Selamat datang di TeleKu Pro — semua fitur gratis, tanpa limit.\n\n"
            f"👤 Akun: {stats.get('accounts_total', 0)} (tanpa limit) "
            f"(aktif {stats.get('accounts_active', 0)}, "
            f"bermasalah {stats.get('accounts_problem', 0)})\n"
            f"📨 Terkirim hari ini: {stats.get('send_today', 0)} (tanpa limit)\n\n"
            "Pilih menu di bawah ini."
        )

    async def start(self, update: Update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        self._clear_state(context)
        notes = []
        args = getattr(context, "args", None)
        if isinstance(args, (list, tuple)) and args and str(args[0]).startswith("ref_"):
            code = str(args[0])[4:].strip()
            if code and await self._repo_maybe(
                    "apply_referral", profile["id"], code, default=False):
                notes.append("🎁 Referral tercatat. Terima kasih sudah bergabung!")
        # login fingerprint baru -> alert (bukan saat start pertama di proses ini)
        user = update.effective_user
        fp = hashlib.sha256(
            f"{user.id}:{getattr(user, 'username', '')}:"
            f"{getattr(user, 'language_code', '')}".encode()).hexdigest()
        is_new = await self._repo_maybe(
            "record_login_fingerprint", profile["id"], fp, default=False)
        if is_new and context.user_data.get("pro_seen_start"):
            await self._notify(context, user.id,
                               "🔐 Login baru terdeteksi di akun TeleKu-mu. "
                               "Bila ini bukan kamu, hubungi pengelola bot.")
        context.user_data["pro_seen_start"] = True
        welcome = await self._repo_maybe("get_platform_setting", "welcome_message")
        text = await self._dashboard_text(profile)
        if welcome:
            text = f"{welcome}\n\n{text}"
        if notes:
            text += "\n\n" + "\n".join(notes)
        await self._reply(update, context, text, self._main_kb(update))

    async def dashboard(self, update: Update, context):
        await self.start(update, context)

    async def help(self, update: Update, context):
        text = (
            "❓ Bantuan TeleKu Pro\n\n"
            "• 👤 Akun Saya — tambah/lihat/test/hapus akun Telegram milikmu.\n"
            "• 📨 Kirim — kirim pesan dari akun aktifmu sendiri, dengan "
            "preview & konfirmasi sebelum terkirim.\n"
            "• 📄 Kirim File TXT — 1 baris 1 pesan, round-robin akunmu.\n"
            "• 👥 Gabung Grup — join grup/channel dengan jeda aman.\n"
            "• 🤖 Automation & 📅 Jadwal — script & jadwal otomatis.\n"
            "• 🧾 Aktivitas — riwayat proses terakhirmu.\n"
            "• 🧑‍🤝‍🧑 Tim — workspace berbagi template automation; akun "
            "tidak pernah dibagi, menjalankan template memakai akunmu sendiri.\n"
            "• ⚙️ Pengaturan — delay & batch pengiriman (tersimpan permanen).\n"
            "• 📝 Template, 🗂 Grup Akun, ⭐ Target Favorit — kirim lebih cepat.\n"
            "• 🖼 Galeri — salin template automation publik. 🎁 Referral — undang teman.\n"
            "• 📈 Statistik, 🌐 Bahasa, 🔑 API Token, 📦 Export/Import data.\n"
            "• 💙 Donasi — semua fitur gratis tanpa limit; donasi QRIS sukarela untuk "
            "biaya server, tanpa perbedaan fitur.\n\n"
            "Data tiap user terisolasi: kamu hanya bisa mengakses akunmu "
            "sendiri. ⚠️ Session, nomor & password 2FA disimpan PLAINTEXT tanpa "
            "enkripsi — siapa pun yang mengakses database bisa memakai "
            "akunmu termasuk 2FA-nya. "
            "Ketik /batal untuk "
            "membatalkan proses yang sedang berjalan."
        )
        await self._reply(update, context, text, _back_keyboard())

    async def cancel(self, update: Update, context):
        self._clear_state(context)
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        await self._reply(update, context, await self._dashboard_text(profile), self._main_kb(update))

    # ----------------------------------------------------------------- akun
    async def accounts_menu(self, update: Update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        accounts = await self.repo.list_accounts(profile["id"])
        lines = [f"👤 Akun Saya ({len(accounts)}, tanpa limit)", ""]
        rows = []
        if not accounts:
            lines.append("Belum ada akun. Tambahkan akun Telegram pertamamu.")
        for acc in accounts[:25]:
            icon = "✅" if acc.get("status") in ACTIVE_STATUSES else "⚠️"
            uname = f" @{acc['username']}" if acc.get("username") else ""
            lines.append(
                f"{icon} {acc.get('name') or 'Akun'}{uname}\n"
                f"   {acc.get('phone_masked') or '-'} · {acc.get('status') or '-'}"
            )
            rows.append([
                InlineKeyboardButton("🧪 Test", callback_data=f"pro:acc_test:{acc['id']}"),
                InlineKeyboardButton("🗑 Hapus", callback_data=f"pro:acc_del:{acc['id']}"),
            ])
        if len(accounts) > 25:
            lines.append(f"\n…dan {len(accounts) - 25} akun lain "
                         "(kelola lewat Mini App / dashboard).")
        rows.append([InlineKeyboardButton("➕ Tambah Akun Manual", callback_data="pro:acc_add"),
                     InlineKeyboardButton("🔐 Tambah via OTP", callback_data="pro:acc_otp")])
        rows.append([InlineKeyboardButton("🩺 Cek Kesehatan Akun", callback_data="pro:health"),
                     InlineKeyboardButton("🧾 Log per Akun", callback_data="pro:act_log")])
        rows.append([InlineKeyboardButton("🔙 Menu Utama", callback_data="pro:dashboard")])
        await self._reply(update, context, "\n".join(lines), InlineKeyboardMarkup(rows))

    async def account_add_start(self, update: Update, context):
        if not await self._check_rate(update, context, "add_account"):
            return
        self._set_state(context, "add_api_id")
        await self._reply(
            update, context,
            "➕ Tambah Akun (manual)\n\n"
            "⚠️ Session, API hash, nomor & password 2FA (bila diisi) disimpan "
            "PLAINTEXT tanpa enkripsi. Siapa pun yang mengakses database "
            "bisa memakai akun ini termasuk 2FA-nya.\n"
            "Langkah 1/5 — masukkan API ID (angka dari my.telegram.org):",
            _cancel_keyboard(),
        )

    async def _account_add_finish(self, update, context, profile, data, session_string,
                                  password_2fa=None):
        api_id, api_hash, phone = data["api_id"], data["api_hash"], data["phone"]
        try:
            info = await validate_session(api_id, api_hash, session_string)
        except Exception:
            info = None
        if not info:
            self._clear_state(context)
            await self._reply(
                update, context,
                "❌ Session tidak valid / tidak terotorisasi. Akun tidak disimpan. "
                "Coba lagi dari menu Akun Saya.",
                _back_keyboard(),
            )
            return
        # Nomor asli dari session menang atas input user: cegah nomor
        # salah tampil & duplikat akun sama dengan nomor ketik berbeda.
        phone = info.get("phone") or phone
        phash = normalize_phone(phone)
        try:
            acc = await self.repo.create_account(
                profile["id"],
                name=info.get("name") or "Akun Telegram",
                username=info.get("username") or "",
                phone_masked=mask_phone(phone),
                phone_hash=phash,
                api_id=int(api_id),
                session_ciphertext=session_string,
                api_hash_ciphertext=api_hash,
                password_2fa=password_2fa or None,
            )
        except DuplicateAccount:
            self._clear_state(context)
            await self._reply(
                update, context,
                "⚠️ Nomor ini sudah terdaftar di akunmu. Tidak disimpan ulang.",
                _back_keyboard(),
            )
            return
        except QuotaExceeded:
            self._clear_state(context)
            await self._reply(
                update, context,
"⚠️ Akun belum bisa disimpan. Coba lagi sebentar lagi.",
                _back_keyboard(),
            )
            return
        self._clear_state(context)
        await self._reply(
            update, context,
            f"✅ Akun tersimpan (plaintext, tanpa enkripsi): {acc.get('name') or info.get('name')} "
            f"({mask_phone(phone)})."
            + (" Password 2FA ikut tersimpan plaintext di database session."
               if password_2fa else ""),
            self._main_kb(update),
        )

    async def account_delete_confirm(self, update: Update, context, account_id: str):
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🗑 Ya, hapus", callback_data=f"pro:acc_delok:{account_id}"),
             InlineKeyboardButton("Batal", callback_data="pro:accounts")],
        ])
        await self._reply(
            update, context,
            "Hapus akun ini beserta session & password 2FA plaintext-nya? "
            "Tindakan ini tidak bisa dibatalkan.",
            keyboard,
        )

    async def account_delete(self, update: Update, context, account_id: str):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        ok = await self.repo.delete_account(profile["id"], account_id)
        text = "✅ Akun dihapus." if ok else "⚠️ Akun tidak ditemukan."
        await self._reply(update, context, text, _back_keyboard())

    async def account_test(self, update: Update, context, account_id: str):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        secret = await self.repo.get_account_secret(profile["id"], account_id)
        if not secret:
            await self._reply(update, context, "⚠️ Akun tidak ditemukan.", _back_keyboard())
            return
        try:
            session_string = secret["session_ciphertext"]  # plaintext
            api_hash = secret["api_hash_ciphertext"]  # plaintext
            info = await validate_session(secret["api_id"], api_hash, session_string)
        except Exception:
            # Gangguan jaringan/Telegram != session mati: status jangan diubah.
            await self._reply(update, context,
                              "⚠️ Test gagal karena gangguan koneksi. "
                              "Status akun tidak diubah, coba lagi nanti.",
                              _back_keyboard())
            return
        status = "aktif" if info else "bermasalah"
        await self.repo.set_account_status(profile["id"], account_id, status)
        text = (
            f"✅ Akun sehat: {info.get('name') or ''} @{info.get('username') or '-'}"
            if info else
            "⚠️ Akun bermasalah: session tidak valid/expired. Login ulang diperlukan."
        )
        await self._reply(update, context, text, _back_keyboard())

    # ---------------------------------------------------------------- kirim
    async def send_start(self, update: Update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        accounts = [a for a in await self.repo.list_accounts(profile["id"])
                    if a.get("status") in ACTIVE_STATUSES]
        if not accounts:
            await self._reply(
                update, context,
                "⚠️ Belum ada akun aktif. Tambahkan/test akun dulu di menu Akun Saya.",
                _back_keyboard(),
            )
            return
        self._set_state(context, "send_target")
        favs = await self._repo_maybe(
            "list_favorite_targets", profile["id"], default=[]) or []
        rows = [[InlineKeyboardButton(
            f"⭐ {f.get('label') or f.get('target')}",
            callback_data=f"pro:send_fav:{f['id']}")] for f in favs[:10]]
        rows.append([InlineKeyboardButton("❌ Batal", callback_data="pro:cancel")])
        await self._reply(
            update, context,
            f"📨 Kirim Pesan\n{len(accounts)} akun aktifmu akan dipakai.\n\n"
            "Masukkan target (@username, username, atau chat ID)"
            + (" atau pilih target favorit:" if favs else ":"),
            InlineKeyboardMarkup(rows),
        )

    async def _send_execute(self, update, context, profile, target, text, group_id=None):
        if not await self._check_rate(update, context, "send"):
            return
        if group_id:
            in_group = await self._repo_maybe(
                "list_accounts_in_group", profile["id"], group_id, default=[]) or []
            accounts = [a for a in in_group if a.get("status") in ACTIVE_STATUSES]
        else:
            accounts = [a for a in await self.repo.list_accounts(profile["id"])
                        if a.get("status") in ACTIVE_STATUSES]
        if not accounts:
            await self._reply(update, context, "⚠️ Tidak ada akun aktif.", _back_keyboard())
            return
        reserved = await self.repo.reserve_usage(
            profile["id"], "send", len(accounts), MAX_SEND_PER_DAY
        )
        if not reserved:
            await self._reply(
                update, context,
                "⚠️ Pengiriman belum bisa diproses. Coba lagi sebentar lagi.",
                _back_keyboard(),
            )
            return
        settings = await self.repo.get_settings(profile["id"])
        delay = max(DELAY_RANGE[0], min(DELAY_RANGE[1],
                                        _safe_int(settings.get("kirim_delay", 2), 2)))
        batch = max(BATCH_RANGE[0], min(BATCH_RANGE[1],
                                        _safe_int(settings.get("parallel_batch", 3), 3)))

        async def _one(acc):
            secret = await self.repo.get_account_secret(profile["id"], acc["id"])
            if not secret:
                return False
            try:
                session_string = secret["session_ciphertext"]  # plaintext
                api_hash = secret["api_hash_ciphertext"]  # plaintext
                return bool(await send_via_account(
                    secret["api_id"], api_hash, session_string, target, text
                ))
            except Exception:
                logger.warning("kirim gagal account=%s", acc.get("id"))
                return False

        sukses = gagal = 0
        for i in range(0, len(accounts), batch):
            chunk = accounts[i:i + batch]
            results = await asyncio.gather(*[_one(a) for a in chunk])
            sukses += sum(1 for r in results if r)
            gagal += sum(1 for r in results if not r)
            for acc, ok in zip(chunk, results):
                await self._repo_maybe(
                    "log_account_activity", profile["id"], acc.get("id"),
                    "send", str(target), "sukses" if ok else "gagal")
            if delay and i + batch < len(accounts):
                await asyncio.sleep(delay)
        await self._job_notify(context, profile,
                               {"kind": "send", "status": "failed" if gagal else "succeeded"},
                               {"sukses": sukses, "gagal": gagal})
        await self._reply(
            update, context,
            f"📨 Selesai. Berhasil: {sukses} · Gagal: {gagal} · Target: {target}",
            self._main_kb(update),
        )

    # ------------------------------------------------------------ pengaturan
    async def settings_menu(self, update: Update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        settings = await self.repo.get_settings(profile["id"])
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("✏️ Delay kirim", callback_data="pro:set:delay"),
             InlineKeyboardButton("✏️ Batch paralel", callback_data="pro:set:batch")],
            [InlineKeyboardButton("🔙 Menu Utama", callback_data="pro:dashboard")],
        ])
        await self._reply(
            update, context,
            "⚙️ Pengaturan (tersimpan permanen)\n\n"
            f"• Delay antar batch: {settings.get('kirim_delay', 2)} detik\n"
            f"• Batch paralel: {settings.get('parallel_batch', 3)} akun",
            keyboard,
        )

    # ---------------------------------------------------------------- donasi
    async def donate_menu(self, update: Update, context):
        text = (
            "💙 Dukung TeleKu\n\n"
            "Semua fitur TeleKu gratis untuk semua orang. Kalau bot ini "
            "membantumu, kamu bisa traktir server lewat QRIS — berapa pun, "
            "sukarela. Semua fitur gratis tanpa limit untuk semua orang; "
            "donasi murni apresiasi. "
            "Terima kasih!"
        )
        goal = await self._repo_maybe("donation_goal", default=None)
        if goal and _safe_int(goal.get("target_idr")) > 0:
            text += (f"\n\n🎯 Target server: Rp{int(goal.get('collected_idr') or 0):,} "
                     f"dari Rp{_safe_int(goal.get('target_idr')):,}.")
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Saya Sudah Donasi", callback_data="pro:donate_claim"),
             InlineKeyboardButton("💙 Donatur", callback_data="pro:donors")],
            [InlineKeyboardButton("🔙 Menu Utama", callback_data="pro:dashboard")],
        ])
        if self.qris_image_path and os.path.exists(str(self.qris_image_path)):
            try:
                with open(self.qris_image_path, "rb") as fh:
                    await context.bot.send_photo(
                        chat_id=update.effective_chat.id, photo=fh,
                        caption=text, reply_markup=keyboard,
                    )
                return
            except Exception:
                logger.warning("gagal kirim foto QRIS", exc_info=True)
        await self._reply(update, context, text + "\n\n(QRIS belum dikonfigurasi pengelola.)", keyboard)

    async def donate_claim_start(self, update: Update, context):
        if not await self._check_rate(update, context, "donation_claim"):
            return
        self._set_state(context, "donate_amount")
        await self._reply(
            update, context,
            "Masukkan nominal donasi (Rp, contoh: 10000):",
            _cancel_keyboard(),
        )

    async def donations_pending(self, update: Update, context):
        user = update.effective_user
        if user.id not in self.owner_user_ids:
            await self._reply(update, context, "⛔ Hanya pengelola bot.", _back_keyboard())
            return
        pending = await self.repo.list_pending_donations()
        if not pending:
            await self._reply(update, context, "Tidak ada klaim donasi menunggu verifikasi.", _back_keyboard())
            return
        lines = ["💙 Klaim donasi menunggu verifikasi:", ""]
        rows = []
        for d in pending:
            lines.append(
                f"• Rp{int(d.get('amount_idr') or 0):,} dari user {d.get('telegram_user_id')}"
            )
            rows.append([InlineKeyboardButton(
                f"✅ Verifikasi Rp{int(d.get('amount_idr') or 0):,}",
                callback_data=f"pro:don_verify:{d['id']}",
            )])
        rows.append([InlineKeyboardButton("🔙 Menu Utama", callback_data="pro:dashboard")])
        await self._reply(update, context, "\n".join(lines), InlineKeyboardMarkup(rows))

    async def donation_verify(self, update: Update, context, donation_id: str):
        user = update.effective_user
        if user.id not in self.owner_user_ids:
            await self._reply(update, context, "⛔ Hanya pengelola bot.", _back_keyboard())
            return
        ok = await self.repo.verify_donation(donation_id, user.id)
        text = "✅ Donasi terverifikasi, badge Supporter aktif." if ok else "⚠️ Donasi tidak ditemukan/sudah diproses."
        await self._reply(update, context, text, _back_keyboard())

    # ---------------------------------------------------------- fase 2 util
    async def _run_with_job(self, context, profile, kind, payload, coro):
        job = None
        create_job = getattr(self.repo, "create_job", None)
        if create_job is not None:
            try:
                job = await create_job(profile["id"], kind, payload)
            except Exception:
                job = None
        try:
            result = await coro
        except Exception as exc:
            if job is not None:
                try:
                    await self.repo.finish_job(profile["id"], job["id"], "failed", str(exc)[:300])
                except Exception:
                    pass
            if context is not None:
                await self._job_notify(context, profile,
                                       {"kind": kind, "status": "failed"},
                                       {"sukses": 0, "gagal": 1, "error": str(exc)[:200]})
            raise
        gagal = int(result.get("gagal") or 0) if isinstance(result, dict) else 0
        status = "failed" if gagal else "succeeded"
        if job is not None:
            try:
                await self.repo.finish_job(
                    profile["id"], job["id"], status,
                    f"sukses={result.get('sukses', '-')} gagal={result.get('gagal', '-')}",
                )
            except Exception:
                pass
        if context is not None and isinstance(result, dict):
            await self._job_notify(context, profile, {"kind": kind, "status": status}, result)
        return result

    @staticmethod
    def _svc():
        if services is None:
            raise RuntimeError("services belum tersedia")
        return services

    # ------------------------------------------------------------- gabung
    async def join_start(self, update, context):
        self._set_state(context, "join_targets")
        await self._reply(
            update, context,
            "👥 Gabung Grup/Channel\n\n"
            "Kirim target, satu per baris (maks 50 per proses, bisa diulang):\n"
            "@username, t.me/username, atau link invite t.me/+xxxx.\n"
            "Akun aktifmu akan bergabung dengan jeda aman, tanpa limit harian.",
            _cancel_keyboard(),
        )

    async def _join_confirm(self, update, context, targets, invalid):
        self._set_state(context, "join_confirm", targets=targets)
        preview = "\n".join(f"• {t.get('display') or t.get('value')}" for t in targets[:10])
        extra = f"\n…dan {len(targets) - 10} target lain" if len(targets) > 10 else ""
        inv = f"\n⚠️ {len(invalid)} baris tidak valid diabaikan." if invalid else ""
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Ya, gabung", callback_data="pro:join_ok"),
             InlineKeyboardButton("❌ Batal", callback_data="pro:cancel")],
        ])
        await self._reply(
            update, context,
            f"👥 Konfirmasi gabung {len(targets)} target:\n{preview}{extra}{inv}",
            keyboard,
        )

    async def join_execute(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        targets = (context.user_data.get("pro_data") or {}).get("targets") or []
        if targets and not await self._check_rate(update, context, "join"):
            return
        self._clear_state(context)
        if not targets:
            await self._reply(update, context, "⚠️ Data target hilang, ulangi.", _back_keyboard())
            return
        try:
            result = await self._run_with_job(
                context, profile, "join", {"targets": [t.get("display") for t in targets]},
                self._svc().run_join(self.repo, self.vault, profile, targets),
            )
        except Exception:
            logger.warning("run_join gagal", exc_info=True)
            await self._reply(update, context, "❌ Proses gabung gagal. Coba lagi nanti.", _back_keyboard())
            return
        detail = "\n".join(result.get("detail") or [])[:1500]
        await self._reply(
            update, context,
            f"👥 Selesai. Berhasil: {result.get('sukses', 0)} · "
            f"Gagal: {result.get('gagal', 0)} · Total aksi: {result.get('total', 0)}"
            + (f"\n\n{detail}" if detail else ""),
            self._main_kb(update),
        )

    # ----------------------------------------------------------- kirim txt
    async def txt_start(self, update, context):
        self._set_state(context, "txt_target")
        await self._reply(
            update, context,
            "📄 Kirim File TXT\nSetiap baris = 1 pesan, dikirim round-robin "
            "dari akun aktifmu.\n\nMasukkan target (@username/chat ID):",
            _cancel_keyboard(),
        )

    async def document_input(self, update, context):
        try:
            await self._document_input_inner(update, context)
        except Exception:
            logger.warning("document_input gagal", exc_info=True)
            self._clear_state(context)
            try:
                await self._reply(update, context,
                                  "⚠️ File gagal diproses. Ulangi dari menu.",
                                  _back_keyboard())
            except Exception:
                pass

    async def _document_input_inner(self, update, context):
        state = context.user_data.get("pro_state")
        data = context.user_data.get("pro_data") or {}
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        if state == "admin_mig_upload":
            await self.admin_migration_restore_upload(update, context)
            return
        if state == "import_upload":
            doc = update.message.document if update.message else None
            if doc is None or not (doc.file_name or "").lower().endswith(".json"):
                await self._reply(update, context, "❌ File harus .json. Upload lagi:",
                                  _cancel_keyboard())
                return
            if (doc.file_size or 0) > 2 * 1024 * 1024:
                await self._reply(update, context, "❌ Ukuran file maks 2 MB.",
                                  _cancel_keyboard())
                return
            try:
                tg_file = await doc.get_file()
                raw = bytes(await tg_file.download_as_bytearray())
                if len(raw) > 2 * 1024 * 1024:
                    raise ValueError("file terlalu besar")
                payload = json.loads(raw.decode("utf-8"))
                if exporter_mod is None:
                    raise RuntimeError("exporter belum tersedia")
                result = await exporter_mod.import_user_data(
                    self.repo, profile["id"], payload)
            except Exception:
                logger.warning("import gagal", exc_info=True)
                self._clear_state(context)
                await self._reply(update, context,
                                  "❌ Import gagal. Pastikan file export TeleKu valid.",
                                  _back_keyboard())
                return
            self._clear_state(context)
            counts = result.get("counts", result) if isinstance(result, dict) else {}
            await self._reply(update, context,
                              f"📦 Import selesai: {counts}", self._main_kb(update))
            return
        if state != "txt_upload":
            await self._reply(update, context, "⚠️ File diterima di luar alur. Buka menu Kirim File TXT dulu.", _back_keyboard())
            return
        doc = update.message.document if update.message else None
        if doc is None or not (doc.file_name or "").lower().endswith(".txt"):
            await self._reply(update, context, "❌ File harus .txt. Upload lagi:", _cancel_keyboard())
            return
        if (doc.file_size or 0) > 2 * 1024 * 1024:
            await self._reply(update, context, "❌ Ukuran file maks 2 MB. Upload lagi:", _cancel_keyboard())
            return
        try:
            tg_file = await doc.get_file()
            raw = bytes(await tg_file.download_as_bytearray())
            if len(raw) > 2 * 1024 * 1024:
                await self._reply(update, context,
                                  "❌ Ukuran file maks 2 MB. Upload lagi:",
                                  _cancel_keyboard())
                return
            lines = self._svc().parse_txt_lines(raw)
        except ValueError as exc:
            await self._reply(update, context, f"❌ {exc} Upload lagi:", _cancel_keyboard())
            return
        except Exception:
            logger.warning("download txt gagal", exc_info=True)
            await self._reply(update, context, "❌ Gagal membaca file. Upload lagi:", _cancel_keyboard())
            return
        self._set_state(context, "txt_confirm", target=data.get("target"), lines=lines)
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Ya, kirim", callback_data="pro:txt_ok"),
             InlineKeyboardButton("❌ Batal", callback_data="pro:cancel")],
        ])
        preview = "\n".join(f"• {ln[:60]}" for ln in lines[:3])
        await self._reply(
            update, context,
            f"📄 Konfirmasi kirim {len(lines)} pesan ke {data.get('target')}:\n{preview}"
            + self._spam_warning("\n".join(lines)),
            keyboard,
        )

    async def txt_execute(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        data = context.user_data.get("pro_data") or {}
        target, lines = data.get("target"), data.get("lines") or []
        if target and lines and not await self._check_rate(update, context, "send"):
            return
        self._clear_state(context)
        if not target or not lines:
            await self._reply(update, context, "⚠️ Data file hilang, ulangi.", _back_keyboard())
            return
        try:
            result = await self._run_with_job(
                context, profile, "send_txt", {"target": target, "lines": len(lines)},
                self._svc().run_send_txt(self.repo, self.vault, profile, target, lines),
            )
        except Exception:
            logger.warning("run_send_txt gagal", exc_info=True)
            await self._reply(update, context, "❌ Kirim file gagal. Coba lagi nanti.", _back_keyboard())
            return
        await self._reply(
            update, context,
            f"📄 Selesai. Berhasil: {result.get('sukses', 0)} · "
            f"Gagal: {result.get('gagal', 0)} · Total: {result.get('total', 0)}",
            self._main_kb(update),
        )

    # ----------------------------------------------------------- automation
    async def automation_menu(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        autos = await self.repo.list_automations(profile["id"])
        lines = [f"🤖 Automation ({len(autos)}, tanpa limit)", ""]
        rows = []
        if not autos:
            lines.append("Belum ada automation. Buat yang pertama.")
        for a in autos[:25]:
            lines.append(f"• {a.get('name')} ({len(a.get('steps') or [])} step)")
            rows.append([
                InlineKeyboardButton("▶️ Jalankan", callback_data=f"pro:auto_run:{a['id']}"),
                InlineKeyboardButton("🗑 Hapus", callback_data=f"pro:auto_del:{a['id']}"),
            ])
        rows.append([InlineKeyboardButton("➕ Buat Automation", callback_data="pro:auto_new")])
        rows.append([InlineKeyboardButton("🔙 Menu Utama", callback_data="pro:dashboard")])
        await self._reply(update, context, "\n".join(lines), InlineKeyboardMarkup(rows))

    async def _auto_step_menu(self, update, context, name, steps):
        self._set_state(context, "auto_steps", name=name, steps=steps)
        desc = "\n".join(
            f"{i}. {s.get('type')}: {str(s.get('text') or s.get('seconds') or '')[:40]}"
            for i, s in enumerate(steps, 1)
        ) or "(belum ada step)"
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("✉️ Step Kirim Teks", callback_data="pro:auto_step_text"),
             InlineKeyboardButton("⏱ Step Delay", callback_data="pro:auto_step_delay")],
            [InlineKeyboardButton("💾 Simpan Automation", callback_data="pro:auto_save")],
            [InlineKeyboardButton("❌ Batal", callback_data="pro:cancel")],
        ])
        await self._reply(update, context, f"🤖 {name}\n\nStep:\n{desc}", keyboard)

    async def automation_save(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        data = context.user_data.get("pro_data") or {}
        name, steps = data.get("name"), data.get("steps") or []
        if not name or not steps:
            await self._reply(update, context, "⚠️ Tambahkan minimal 1 step dulu.", _cancel_keyboard())
            return
        try:
            await self.repo.create_automation(profile["id"], name, steps)
        except QuotaExceeded:
            self._clear_state(context)
            await self._reply(update, context, "⚠️ Automation belum bisa disimpan. Coba lagi sebentar lagi.", _back_keyboard())
            return
        except ValueError as exc:
            await self._reply(update, context, f"❌ {exc}", _cancel_keyboard())
            return
        self._clear_state(context)
        await self.automation_menu(update, context)

    async def automation_delete(self, update, context, automation_id):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        ok = await self.repo.delete_automation(profile["id"], automation_id)
        if not ok:
            await self._reply(update, context, "⚠️ Automation tidak ditemukan.", _back_keyboard())
            return
        await self.automation_menu(update, context)

    async def automation_run_execute(self, update, context, profile, automation_id, target, loop_count):
        if not await self._check_rate(update, context, "automation_run"):
            return
        automation = await self.repo.get_automation(profile["id"], automation_id)
        if not automation:
            await self._reply(update, context, "⚠️ Automation tidak ditemukan.", _back_keyboard())
            return
        try:
            result = await self._run_with_job(
                context, profile, "automation",
                {"automation_id": automation_id, "target": target, "loop": loop_count},
                self._svc().run_automation(
                    self.repo, self.vault, profile, automation, target,
                    loop_count=loop_count,
                ),
            )
        except Exception:
            logger.warning("run_automation gagal", exc_info=True)
            await self._reply(update, context, "❌ Automation gagal dijalankan.", _back_keyboard())
            return
        log = "\n".join(result.get("log") or [])[:1200]
        await self._reply(
            update, context,
            f"🤖 Selesai {result.get('loops', loop_count)} loop. "
            f"Berhasil: {result.get('sukses', 0)} · Gagal: {result.get('gagal', 0)}"
            + (f"\n\n{log}" if log else ""),
            self._main_kb(update),
        )

    # ------------------------------------------------------------------ tim
    # Workspace berbagi TEMPLATE automation saja. Akun Telegram tidak pernah
    # dibagi: menjalankan automation bersama memakai akun penjalan sendiri.
    async def _my_workspace(self, profile, workspace_id):
        for ws in await self.repo.list_workspaces(profile["id"]):
            if str(ws.get("id")) == str(workspace_id):
                return ws
        return None

    async def team_menu(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        if not hasattr(self.repo, "list_workspaces"):
            await self._reply(update, context, "⚠️ Fitur Tim belum tersedia.", _back_keyboard())
            return
        workspaces = await self.repo.list_workspaces(profile["id"])
        lines = [f"🧑‍🤝‍🧑 Tim / Workspace ({len(workspaces)})", "",
                 "Workspace berbagi template automation saja — akunmu tidak "
                 "pernah dibagi ke anggota lain.", ""]
        rows = []
        if not workspaces:
            lines.append("Belum ikut workspace mana pun.")
        for ws in workspaces:
            lines.append(f"• {ws.get('name')} — peranmu: {ws.get('role', 'member')}, "
                         f"{ws.get('member_count', '?')} anggota")
            rows.append([InlineKeyboardButton(
                f"🧑‍🤝‍🧑 {str(ws.get('name'))[:40]}",
                callback_data=f"pro:team_ws:{ws['id']}")])
        rows.append([
            InlineKeyboardButton("➕ Buat Workspace", callback_data="pro:team_new"),
            InlineKeyboardButton("🔑 Gabung via Kode", callback_data="pro:team_join"),
        ])
        rows.append([InlineKeyboardButton("🔙 Menu Utama", callback_data="pro:dashboard")])
        await self._reply(update, context, "\n".join(lines), InlineKeyboardMarkup(rows))

    async def team_detail(self, update, context, workspace_id):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        ws = await self._my_workspace(profile, workspace_id)
        if not ws:
            await self._reply(update, context, "⚠️ Workspace tidak ditemukan / kamu bukan anggota.", _back_keyboard())
            return
        role = str(ws.get("role") or "member")
        lines = [f"🧑‍🤝‍🧑 {ws.get('name')}", "",
                 f"Peranmu: {role}",
                 f"Anggota: {ws.get('member_count', '?')}"]
        if role in {"owner", "admin"} and ws.get("invite_code"):
            lines.append(f"Kode undangan: {ws['invite_code']}")
        rows = [
            [InlineKeyboardButton("👥 Anggota", callback_data=f"pro:team_members:{workspace_id}"),
             InlineKeyboardButton("🤖 Automation Bersama", callback_data=f"pro:team_shared:{workspace_id}")],
            [InlineKeyboardButton("📤 Bagikan Automation Saya", callback_data=f"pro:team_share:{workspace_id}")],
        ]
        if role != "owner":
            rows.append([InlineKeyboardButton("🚪 Keluar Workspace", callback_data=f"pro:team_leave:{workspace_id}")])
        rows.append([InlineKeyboardButton("🔙 Tim", callback_data="pro:team")])
        await self._reply(update, context, "\n".join(lines), InlineKeyboardMarkup(rows))

    async def team_members(self, update, context, workspace_id):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        ws = await self._my_workspace(profile, workspace_id)
        members = await self.repo.list_workspace_members(profile["id"], workspace_id)
        if members is None or not ws:
            await self._reply(update, context, "⚠️ Kamu bukan anggota workspace ini.", _back_keyboard())
            return
        my_role = str(ws.get("role") or "member")
        lines = [f"👥 Anggota {ws.get('name')}", ""]
        rows = []
        for m in members[:30]:
            name = m.get("first_name") or m.get("username") or m.get("telegram_user_id")
            lines.append(f"• {name} — {m.get('role')}")
            tg = m.get("telegram_user_id")
            if str(m.get("role")) == "owner" or tg == update.effective_user.id:
                continue
            row = []
            if my_role == "owner":
                new_role = "member" if m.get("role") == "admin" else "admin"
                row.append(InlineKeyboardButton(
                    f"⬆️ Jadikan {new_role}" if new_role == "admin" else "⬇️ Jadikan member",
                    callback_data=f"pro:team_role:{workspace_id}:{tg}:{new_role}"))
            if my_role in {"owner", "admin"}:
                row.append(InlineKeyboardButton(
                    "🗑 Keluarkan", callback_data=f"pro:team_remove:{workspace_id}:{tg}"))
            if row:
                rows.append(row)
        rows.append([InlineKeyboardButton("🔙 Workspace", callback_data=f"pro:team_ws:{workspace_id}")])
        await self._reply(update, context, "\n".join(lines), InlineKeyboardMarkup(rows))

    async def team_share_choose(self, update, context, workspace_id):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        if not await self._my_workspace(profile, workspace_id):
            await self._reply(update, context, "⚠️ Kamu bukan anggota workspace ini.", _back_keyboard())
            return
        autos = await self.repo.list_automations(profile["id"])
        if not autos:
            await self._reply(update, context, "⚠️ Buat automation dulu di menu Automation.", _back_keyboard())
            return
        rows = [[InlineKeyboardButton(f"📤 {a.get('name')}",
                                       callback_data=f"pro:team_sharedo:{workspace_id}:{a['id']}")]
                for a in autos[:25]]
        rows.append([InlineKeyboardButton("❌ Batal", callback_data=f"pro:team_ws:{workspace_id}")])
        await self._reply(update, context,
                          "📤 Pilih automation milikmu untuk dibagikan sebagai template ke tim:",
                          InlineKeyboardMarkup(rows))

    async def team_share_execute(self, update, context, workspace_id, automation_id):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        ok = await self.repo.share_automation(profile["id"], automation_id, workspace_id)
        if not ok:
            await self._reply(update, context,
                              "⚠️ Gagal membagikan. Pastikan automation milikmu dan kamu anggota workspace.",
                              _back_keyboard())
            return
        await self.team_shared(update, context, workspace_id)

    async def team_shared(self, update, context, workspace_id):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        shared = await self.repo.list_shared_automations(profile["id"], workspace_id)
        if shared is None:
            await self._reply(update, context, "⚠️ Kamu bukan anggota workspace ini.", _back_keyboard())
            return
        lines = ["🤖 Automation Bersama", "",
                 "Menjalankan template memakai akun milikmu sendiri, tanpa limit.", ""]
        rows = []
        if not shared:
            lines.append("Belum ada automation yang dibagikan.")
        for a in shared[:25]:
            lines.append(f"• {a.get('name')} ({len(a.get('steps') or [])} step, "
                         f"dari {a.get('shared_by_telegram_id', '-')})")
            rows.append([InlineKeyboardButton(
                f"▶️ Jalankan {str(a.get('name'))[:30]}",
                callback_data=f"pro:team_run:{a['id']}")])
        rows.append([InlineKeyboardButton("🔙 Workspace", callback_data=f"pro:team_ws:{workspace_id}")])
        await self._reply(update, context, "\n".join(lines), InlineKeyboardMarkup(rows))

    async def shared_run_execute(self, update, context, profile, automation_id, target, loop_count):
        """Jalankan template bersama dengan akun PENJALAN (profile sesi)."""
        if not await self._check_rate(update, context, "automation_run"):
            return
        automation = await self.repo.get_shared_automation(profile["id"], automation_id)
        if not automation:
            await self._reply(update, context,
                              "⚠️ Automation bersama tidak ditemukan / kamu bukan anggota workspace-nya.",
                              _back_keyboard())
            return
        try:
            result = await self._run_with_job(
                context, profile, "automation",
                {"automation_id": automation_id, "target": target,
                 "loop": loop_count, "shared": True},
                self._svc().run_automation(
                    self.repo, self.vault, profile, automation, target,
                    loop_count=loop_count,
                ),
            )
        except Exception:
            logger.warning("run shared automation gagal", exc_info=True)
            await self._reply(update, context, "❌ Automation bersama gagal dijalankan.", _back_keyboard())
            return
        log = "\n".join(result.get("log") or [])[:1200]
        await self._reply(
            update, context,
            f"🤖 Selesai {result.get('loops', loop_count)} loop (akunmu sendiri). "
            f"Berhasil: {result.get('sukses', 0)} · Gagal: {result.get('gagal', 0)}"
            + (f"\n\n{log}" if log else ""),
            self._main_kb(update),
        )

    async def team_leave_confirm(self, update, context, workspace_id):
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Ya, keluar", callback_data=f"pro:team_leaveok:{workspace_id}"),
             InlineKeyboardButton("❌ Batal", callback_data=f"pro:team_ws:{workspace_id}")],
        ])
        await self._reply(update, context, "🚪 Keluar dari workspace ini?", keyboard)

    async def team_leave_execute(self, update, context, workspace_id):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        ok = await self.repo.leave_workspace(profile["id"], workspace_id)
        if not ok:
            await self._reply(update, context,
                              "⚠️ Tidak bisa keluar (pemilik workspace tidak bisa keluar).",
                              _back_keyboard())
            return
        await self.team_menu(update, context)

    async def team_remove_confirm(self, update, context, workspace_id, telegram_user_id):
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Ya, keluarkan",
                                  callback_data=f"pro:team_removeok:{workspace_id}:{telegram_user_id}"),
             InlineKeyboardButton("❌ Batal", callback_data=f"pro:team_members:{workspace_id}")],
        ])
        await self._reply(update, context, f"🗑 Keluarkan anggota {telegram_user_id} dari workspace?", keyboard)

    async def team_remove_execute(self, update, context, workspace_id, telegram_user_id):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        try:
            tg = int(telegram_user_id)
        except (TypeError, ValueError):
            tg = telegram_user_id
        ok = await self.repo.remove_workspace_member(profile["id"], workspace_id, tg)
        if not ok:
            await self._reply(update, context,
                              "⚠️ Gagal mengeluarkan (perlu peran owner/admin; pemilik tidak bisa dikeluarkan).",
                              _back_keyboard())
            return
        await self.team_members(update, context, workspace_id)

    async def team_role_execute(self, update, context, workspace_id, telegram_user_id, role):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        if role not in {"admin", "member"}:
            await self._reply(update, context, "⚠️ Peran tidak valid.", _back_keyboard())
            return
        try:
            tg = int(telegram_user_id)
        except (TypeError, ValueError):
            tg = telegram_user_id
        ok = await self.repo.set_member_role(profile["id"], workspace_id, tg, role)
        if not ok:
            await self._reply(update, context,
                              "⚠️ Gagal mengubah peran (hanya pemilik workspace).", _back_keyboard())
            return
        await self.team_members(update, context, workspace_id)

    # --------------------------------------------------------------- jadwal
    async def schedule_menu(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        schedules = await self.repo.list_schedules(profile["id"])
        lines = [f"📅 Jadwal ({len(schedules)}, tanpa limit)", ""]
        rows = []
        if not schedules:
            lines.append("Belum ada jadwal.")
        for s in schedules[:25]:
            state = "🟢 ON" if s.get("enabled") else "⚪ OFF"
            lines.append(
                f"{state} {s.get('mode')} {s.get('value')} → {s.get('target')} "
                f"({s.get('timezone') or 'Asia/Jakarta'})"
            )
            rows.append([
                InlineKeyboardButton(
                    "⏸ Matikan" if s.get("enabled") else "▶️ Nyalakan",
                    callback_data=f"pro:sch_tog:{s['id']}:{'0' if s.get('enabled') else '1'}",
                ),
                InlineKeyboardButton("🗑 Hapus", callback_data=f"pro:sch_del:{s['id']}"),
            ])
        rows.append([InlineKeyboardButton("➕ Buat Jadwal", callback_data="pro:sch_new")])
        rows.append([InlineKeyboardButton("🔙 Menu Utama", callback_data="pro:dashboard")])
        await self._reply(update, context, "\n".join(lines), InlineKeyboardMarkup(rows))

    async def schedule_new_choose(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        autos = await self.repo.list_automations(profile["id"])
        if not autos:
            await self._reply(update, context,
                              "⚠️ Buat automation dulu di menu Automation.", _back_keyboard())
            return
        rows = [[InlineKeyboardButton(f"🤖 {a.get('name')}",
                                       callback_data=f"pro:sch_new:{a['id']}")] for a in autos[:25]]
        rows.append([InlineKeyboardButton("❌ Batal", callback_data="pro:cancel")])
        await self._reply(update, context, "📅 Pilih automation untuk dijadwalkan:",
                          InlineKeyboardMarkup(rows))

    async def schedule_toggle(self, update, context, schedule_id, enabled):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        ok = await self.repo.set_schedule_enabled(profile["id"], schedule_id, enabled)
        if not ok:
            await self._reply(update, context, "⚠️ Jadwal tidak ditemukan.", _back_keyboard())
            return
        await self.schedule_menu(update, context)

    async def schedule_delete(self, update, context, schedule_id):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        ok = await self.repo.delete_schedule(profile["id"], schedule_id)
        if not ok:
            await self._reply(update, context, "⚠️ Jadwal tidak ditemukan.", _back_keyboard())
            return
        await self.schedule_menu(update, context)

    # ------------------------------------------------------------ aktivitas
    async def activity_menu(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        jobs = await self.repo.list_jobs(profile["id"], limit=10)
        lines = ["🧾 Aktivitas Terakhir", ""]
        if not jobs:
            lines.append("Belum ada aktivitas.")
        for j in jobs:
            lines.append(
                f"• {j.get('kind')} — {j.get('status')} "
                f"({str(j.get('created_at') or '')[:16]})"
                + (f"\n  {str(j.get('result'))[:80]}" if j.get("result") else "")
            )
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("📈 Statistik 7 Hari", callback_data="pro:stats"),
             InlineKeyboardButton("🧾 Log per Akun", callback_data="pro:act_log")],
            [InlineKeyboardButton("🔙 Menu Utama", callback_data="pro:dashboard")],
        ])
        await self._reply(update, context, "\n".join(lines), keyboard)

    # ------------------------------------------------------------- OTP login
    async def otp_add_start(self, update, context):
        if not await self._check_rate(update, context, "add_account"):
            return
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Saya paham, lanjut", callback_data="pro:otp_consent")],
            [InlineKeyboardButton("❌ Batal", callback_data="pro:cancel")],
        ])
        await self._reply(
            update, context,
            "🔐 Tambah Akun via OTP\n\n"
            "Hanya tambahkan akun Telegram milikmu sendiri. Kode OTP tidak "
            "disimpan dan pesan berisi kode/password langsung dihapus. "
            "⚠️ Session hasil login & password 2FA (bila akun memakainya) "
            "disimpan PLAINTEXT tanpa enkripsi di database session — "
            "siapa pun yang mengakses database bisa memakai akun ini "
            "termasuk 2FA-nya.",
            keyboard,
        )

    async def _otp_save_account(self, update, context, profile, data, result,
                                password_2fa=None):
        if not result.get("session_string"):
            self._clear_state(context)
            await self._reply(update, context,
                              "❌ Login berhasil tapi session gagal diambil. "
                              "Ulangi login OTP.", _back_keyboard())
            return
        me = result.get("me") or {}
        phone = me.get("phone") or data["phone"]
        phash = normalize_phone(phone)
        try:
            acc = await self.repo.create_account(
                profile["id"],
                name=me.get("name") or "Akun Telegram",
                username=me.get("username") or "",
                phone_masked=mask_phone(phone),
                phone_hash=phash,
                api_id=int(data["api_id"]),
                session_ciphertext=result["session_string"],
                api_hash_ciphertext=data["api_hash"],
                password_2fa=password_2fa or None,
            )
        except DuplicateAccount:
            self._clear_state(context)
            await self._reply(update, context, "⚠️ Nomor ini sudah terdaftar di akunmu.", _back_keyboard())
            return
        except QuotaExceeded:
            self._clear_state(context)
            await self._reply(update, context,
                              "⚠️ Akun belum bisa disimpan. Coba lagi sebentar lagi.", _back_keyboard())
            return
        self._clear_state(context)
        await self._reply(
            update, context,
            f"✅ Akun tersimpan (plaintext, tanpa enkripsi): {acc.get('name')} ({mask_phone(phone)})."
            + (" Password 2FA ikut tersimpan plaintext di database session."
               if password_2fa else ""),
            self._main_kb(update),
        )


    # ------------------------------------------------------------- fase 5
    async def _repo_maybe(self, name, *args, default=None, **kwargs):
        fn = getattr(self.repo, name, None)
        if fn is None:
            return default
        try:
            return await fn(*args, **kwargs)
        except Exception:
            logger.warning("repo %s gagal", name, exc_info=True)
            return default

    async def _notify(self, context, telegram_id, text):
        try:
            if notify_mod is not None:
                await notify_mod.notify_user(context.bot, telegram_id, text)
            else:
                await context.bot.send_message(chat_id=telegram_id, text=text)
        except Exception:
            pass  # notifikasi tidak boleh menggagalkan proses utama

    async def _job_notify(self, context, profile, job, result):
        tg = profile.get("telegram_user_id")
        if not tg:
            return
        if notify_mod is not None:
            try:
                text = notify_mod.format_job_notification(job, result)
            except Exception:
                text = None
        else:
            text = None
        if not text:
            icon = "✅" if str(job.get("status")) not in {"failed", "gagal"} else "❌"
            text = (f"{icon} Proses {job.get('kind')} selesai. "
                    f"Berhasil: {result.get('sukses', '-')} · "
                    f"Gagal: {result.get('gagal', '-')}")
        await self._notify(context, tg, text)

    def _render(self, body, profile, target=""):
        ctx = {"nama": profile.get("first_name") or "",
               "username": profile.get("username") or "", "target": target}
        if templates_mod is not None:
            try:
                return templates_mod.render_template(body, ctx)
            except Exception:
                pass
        out = str(body or "")
        for k, v in ctx.items():
            out = out.replace("{" + k + "}", str(v))
        return out

    # -- kirim: template/grup/target favorit
    async def _send_after_target(self, update, context, profile, target):
        tpls = await self._repo_maybe("list_templates", profile["id"], default=[]) or []
        if not tpls:
            self._set_state(context, "send_message", target=target)
            await self._reply(update, context, "Masukkan isi pesan:", _cancel_keyboard())
            return
        self._set_state(context, "send_choose_template", target=target)
        rows = [[InlineKeyboardButton(f"📝 {t.get('name')}",
                                       callback_data=f"pro:send_tpl:{t['id']}")]
                for t in tpls[:10]]
        rows.append([InlineKeyboardButton("✏️ Ketik Manual", callback_data="pro:send_manual")])
        rows.append([InlineKeyboardButton("❌ Batal", callback_data="pro:cancel")])
        await self._reply(update, context,
                          f"Target: {target}\nPilih template atau ketik manual:",
                          InlineKeyboardMarkup(rows))

    async def _send_maybe_group(self, update, context, profile, target, text):
        groups = await self._repo_maybe(
            "list_account_groups", profile["id"], default=[]) or []
        if not groups:
            await self._send_preview(update, context, profile, target, text)
            return
        self._set_state(context, "send_choose_group", target=target, text=text)
        rows = [[InlineKeyboardButton("👥 Semua Akun Aktif", callback_data="pro:send_grp:all")]]
        rows += [[InlineKeyboardButton(f"🗂 {g.get('name')}",
                                        callback_data=f"pro:send_grp:{g['id']}")]
                 for g in groups[:10]]
        rows.append([InlineKeyboardButton("❌ Batal", callback_data="pro:cancel")])
        await self._reply(update, context, "Kirim dari grup akun mana?",
                          InlineKeyboardMarkup(rows))

    async def _send_preview(self, update, context, profile, target, text, group_id=None):
        if group_id:
            accs = await self._repo_maybe(
                "list_accounts_in_group", profile["id"], group_id, default=[]) or []
        else:
            accs = await self.repo.list_accounts(profile["id"])
        accounts = [a for a in accs if a.get("status") in ACTIVE_STATUSES]
        used = await self.repo.usage_today(profile["id"], "send")
        self._set_state(context, "send_confirm", target=target, text=text,
                        group_id=group_id)
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Ya, kirim", callback_data="pro:send_ok"),
             InlineKeyboardButton("❌ Batal", callback_data="pro:cancel")],
        ])
        await self._reply(
            update, context,
            "📨 Konfirmasi kirim\n\n"
            f"Target: {target}\nDari: {len(accounts)} akun aktifmu\n"
            f"Terkirim hari ini: {used} (tanpa limit)\n\n"
            f"Pesan:\n{text[:500]}" + self._spam_warning(text), keyboard)

    # -- template
    async def templates_menu(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        tpls = await self._repo_maybe("list_templates", profile["id"], default=[]) or []
        lines = ["📝 Template Pesan", "",
                 "Variabel: {nama} {username} {tanggal} {waktu} {target}", ""]
        rows = []
        if not tpls:
            lines.append("Belum ada template.")
        for t in tpls[:25]:
            lines.append(f"• {t.get('name')}: {str(t.get('body') or '')[:60]}")
            rows.append([InlineKeyboardButton(
                f"🗑 {t.get('name')}", callback_data=f"pro:tpl_del:{t['id']}")])
        rows.append([InlineKeyboardButton("➕ Buat Template", callback_data="pro:tpl_new")])
        rows.append([InlineKeyboardButton("🔙 Menu Utama", callback_data="pro:dashboard")])
        await self._reply(update, context, "\n".join(lines), InlineKeyboardMarkup(rows))

    # -- grup akun
    async def groups_menu(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        groups = await self._repo_maybe(
            "list_account_groups", profile["id"], default=[]) or []
        lines = ["🗂 Grup Akun", ""]
        rows = []
        if not groups:
            lines.append("Belum ada grup. Buat grup untuk mengelompokkan akun.")
        for g in groups[:25]:
            lines.append(f"• {g.get('name')}")
            rows.append([
                InlineKeyboardButton(f"🗂 {g.get('name')}",
                                     callback_data=f"pro:grp_view:{g['id']}"),
                InlineKeyboardButton("🗑 Hapus", callback_data=f"pro:grp_del:{g['id']}")])
        rows.append([InlineKeyboardButton("➕ Buat Grup", callback_data="pro:grp_new")])
        rows.append([InlineKeyboardButton("🔙 Menu Utama", callback_data="pro:dashboard")])
        await self._reply(update, context, "\n".join(lines), InlineKeyboardMarkup(rows))

    async def group_detail(self, update, context, group_id):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        members = await self._repo_maybe(
            "list_accounts_in_group", profile["id"], group_id, default=None)
        if members is None:
            await self._reply(update, context, "⚠️ Grup tidak ditemukan.", _back_keyboard())
            return
        member_ids = {a["id"] for a in members}
        accounts = await self.repo.list_accounts(profile["id"])
        lines = [f"🗂 Anggota grup ({len(members)})", ""]
        rows = []
        for a in accounts[:30]:
            inside = a["id"] in member_ids
            lines.append(f"{'✅' if inside else '⚪'} {a.get('name')} "
                         f"{a.get('phone_masked') or ''}")
            if inside:
                rows.append([InlineKeyboardButton(
                    f"➖ Keluarkan {a.get('name')}",
                    callback_data=f"pro:grp_rm:{group_id}:{a['id']}")])
            else:
                rows.append([InlineKeyboardButton(
                    f"➕ Masukkan {a.get('name')}",
                    callback_data=f"pro:grp_add:{group_id}:{a['id']}")])
        rows.append([InlineKeyboardButton("🔙 Grup Akun", callback_data="pro:grp")])
        await self._reply(update, context, "\n".join(lines), InlineKeyboardMarkup(rows))

    # -- target favorit
    async def favorites_menu(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        favs = await self._repo_maybe(
            "list_favorite_targets", profile["id"], default=[]) or []
        lines = ["⭐ Target Favorit", ""]
        rows = []
        if not favs:
            lines.append("Belum ada target favorit.")
        for f in favs[:25]:
            lines.append(f"• {f.get('label') or f.get('target')} ({f.get('target')})")
            rows.append([InlineKeyboardButton(
                f"🗑 {f.get('label') or f.get('target')}",
                callback_data=f"pro:fav_del:{f['id']}")])
        rows.append([InlineKeyboardButton("➕ Tambah Target", callback_data="pro:fav_new")])
        rows.append([InlineKeyboardButton("🔙 Menu Utama", callback_data="pro:dashboard")])
        await self._reply(update, context, "\n".join(lines), InlineKeyboardMarkup(rows))

    # -- galeri
    async def gallery_menu(self, update, context):
        items = await self._repo_maybe(
            "list_public_automations", 20, default=[]) or []
        lines = ["🖼 Galeri Template Publik", ""]
        rows = []
        if not items:
            lines.append("Belum ada template publik. Publikasikan automation-mu!")
        for a in items:
            lines.append(
                f"• {a.get('name')} ({len(a.get('steps') or [])} step) · "
                f"dipakai {a.get('uses', 0)}× · "
                f"⭐ {_safe_float(a.get('rating_avg')):.1f} ({a.get('rating_count', 0)})")
            rows.append([InlineKeyboardButton(
                f"📥 Salin {a.get('name')}", callback_data=f"pro:gal_copy:{a['id']}")])
            rows.append([InlineKeyboardButton(
                f"{'⭐' * n}", callback_data=f"pro:gal_rate:{a['id']}:{n}")
                for n in range(1, 6)])
        rows.append([InlineKeyboardButton("📤 Publikasikan Automation Saya",
                                          callback_data="pro:gal_pub")])
        rows.append([InlineKeyboardButton("🔙 Menu Utama", callback_data="pro:dashboard")])
        await self._reply(update, context, "\n".join(lines), InlineKeyboardMarkup(rows))

    async def gallery_publish_choose(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        autos = await self.repo.list_automations(profile["id"])
        if not autos:
            await self._reply(update, context,
                              "⚠️ Buat automation dulu di menu Automation.", _back_keyboard())
            return
        rows = [[InlineKeyboardButton(f"📤 {a.get('name')}",
                                       callback_data=f"pro:gal_pubdo:{a['id']}")]
                for a in autos[:25]]
        rows.append([InlineKeyboardButton("❌ Batal", callback_data="pro:gal")])
        await self._reply(update, context, "Pilih automation untuk dipublikasikan:",
                          InlineKeyboardMarkup(rows))

    # -- referral / donatur / bahasa / statistik
    async def referral_menu(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        code = await self._repo_maybe("get_or_create_referral_code", profile["id"])
        stats = await self._repo_maybe("referral_stats", profile["id"], default={}) or {}
        code = code or stats.get("code") or "-"
        bot_name = getattr(context.bot, "username", None)
        link = (f"https://t.me/{bot_name}?start=ref_{code}"
                if isinstance(bot_name, str) and bot_name else f"/start ref_{code}")
        await self._reply(
            update, context,
            "🎁 Referral\n\nUndang teman memakai TeleKu Pro (gratis, tanpa limit):\n"
            f"{link}\n\nKode kamu: {code}\n"
            f"Teman bergabung: {stats.get('invited', 0)}",
            _back_keyboard())

    async def donors_menu(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        donors = await self._repo_maybe("list_public_donors", 20, default=[]) or []
        goal = await self._repo_maybe("donation_goal", default=None) or {}
        lines = ["💙 Donatur TeleKu", ""]
        if _safe_int(goal.get("target_idr")) > 0:
            lines.append(f"🎯 Target: Rp{int(goal.get('collected_idr') or 0):,} "
                         f"dari Rp{_safe_int(goal.get('target_idr')):,}")
            lines.append("")
        if not donors:
            lines.append("Belum ada donatur yang tampil publik.")
        for d in donors:
            lines.append(f"• {d.get('name') or 'Anonim'} — Rp{int(d.get('total_idr') or 0):,}")
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("👀 Tampilkan Nama Saya", callback_data="pro:don_public:1"),
             InlineKeyboardButton("🙈 Sembunyikan", callback_data="pro:don_public:0")],
            [InlineKeyboardButton("💙 Donasi", callback_data="pro:donate")],
            [InlineKeyboardButton("🔙 Menu Utama", callback_data="pro:dashboard")],
        ])
        await self._reply(update, context, "\n".join(lines), keyboard)

    async def language_menu(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        settings = await self.repo.get_settings(profile["id"])
        lang = settings.get("language") or "id"
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🇮🇩 Bahasa Indonesia", callback_data="pro:lang_set:id"),
             InlineKeyboardButton("🇬🇧 English", callback_data="pro:lang_set:en")],
            [InlineKeyboardButton("🔙 Menu Utama", callback_data="pro:dashboard")],
        ])
        await self._reply(update, context,
                          f"🌐 Bahasa / Language\nSaat ini: {lang}", keyboard)

    async def stats_menu(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        lines = ["📈 Statistik 7 Hari Terakhir", ""]
        for metric, label in (("send", "📨 Kirim"), ("join", "👥 Join")):
            series = await self._repo_maybe(
                "usage_series", profile["id"], metric, 7, default=[]) or []
            lines.append(label)
            peak = max([_safe_int(x.get("amount")) for x in series] or [0]) or 1
            for x in series:
                amt = _safe_int(x.get("amount"))
                bar = "█" * max(0, round(amt / peak * 12))
                lines.append(f"{str(x.get('day'))[:10]} {bar} {amt}")
            if not series:
                lines.append("(belum ada data)")
            lines.append("")
        await self._reply(update, context, "\n".join(lines), _back_keyboard())

    async def account_log_menu(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        entries = await self._repo_maybe(
            "list_account_activity", profile["id"], None, 20, default=[]) or []
        lines = ["🧾 Log Aktivitas per Akun", ""]
        if not entries:
            lines.append("Belum ada log.")
        for e in entries:
            lines.append(f"• {str(e.get('created_at') or '')[:16]} "
                         f"{e.get('action')} → {e.get('target')} : {e.get('result')}")
        await self._reply(update, context, "\n".join(lines), _back_keyboard())

    async def health_menu(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        if healthcheck_mod is None:
            await self._reply(update, context, "🩺 Cek kesehatan belum tersedia.",
                              _back_keyboard())
            return
        try:
            result = await healthcheck_mod.check_accounts(self.repo, self.vault, profile)
        except Exception:
            logger.warning("healthcheck gagal", exc_info=True)
            await self._reply(update, context, "❌ Cek kesehatan gagal.", _back_keyboard())
            return
        detail = "\n".join(result.get("detail") or [])[:1500]
        await self._reply(
            update, context,
            f"🩺 Kesehatan Akun\nDicek: {result.get('checked', 0)} · "
            f"Aktif: {result.get('aktif', 0)} · "
            f"Bermasalah: {result.get('bermasalah', 0)}"
            + (f"\n\n{detail}" if detail else ""), _back_keyboard())

    # -- API token
    async def api_token_menu(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        tokens = await self._repo_maybe("list_api_tokens", profile["id"], default=[]) or []
        lines = ["🔑 API Token Pribadi", "",
                 "Pakai header X-API-Token untuk trigger automation via webhook.", ""]
        rows = []
        if not tokens:
            lines.append("Belum ada token.")
        for t in tokens[:25]:
            lines.append(f"• {t.get('name')} (dibuat {str(t.get('created_at') or '')[:10]})")
            rows.append([InlineKeyboardButton(
                f"🗑 Cabut {t.get('name')}", callback_data=f"pro:apitoken_del:{t['id']}")])
        rows.append([InlineKeyboardButton("➕ Buat Token", callback_data="pro:apitoken_new")])
        rows.append([InlineKeyboardButton("🔙 Menu Utama", callback_data="pro:dashboard")])
        await self._reply(update, context, "\n".join(lines), InlineKeyboardMarkup(rows))

    # -- export/import
    async def export_menu(self, update, context):
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("📥 Export Data Saya", callback_data="pro:export_do")],
            [InlineKeyboardButton("📤 Import Data", callback_data="pro:import_do")],
            [InlineKeyboardButton("🔙 Menu Utama", callback_data="pro:dashboard")],
        ])
        await self._reply(
            update, context,
            "📦 Export/Import\n\nExport berisi template, automation, jadwal, "
            "target favorit, grup, dan pengaturan — TANPA session/secret.",
            keyboard)

    async def export_execute(self, update, context):
        profile = context.user_data.get("pro_profile") or await self._profile(update)
        if exporter_mod is None:
            await self._reply(update, context, "📦 Export belum tersedia.", _back_keyboard())
            return
        try:
            data = await exporter_mod.export_user_data(self.repo, profile["id"])
            raw = json.dumps(data, ensure_ascii=False, indent=2, default=str).encode()
            await context.bot.send_document(
                chat_id=update.effective_chat.id,
                document=io.BytesIO(raw), filename="teleku-export.json",
                caption="📦 Data TeleKu Pro kamu (tanpa session/secret).")
        except Exception:
            logger.warning("export gagal", exc_info=True)
            await self._reply(update, context, "❌ Export gagal.", _back_keyboard())

    # -- admin fase 5
    async def _audit(self, update, action, target, detail=""):
        await self._repo_maybe("log_audit", update.effective_user.id,
                               action, str(target), detail)

    async def admin_maintenance_menu(self, update, context):
        if not await self._require_owner(update, context):
            return
        cur = await self._repo_maybe("get_platform_setting", "maintenance_mode")
        on = cur in (True, 1, "1", "on", "true", "True")
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🛠 Nyalakan Maintenance",
                                  callback_data="pro:admin_maint_set:1"),
             InlineKeyboardButton("✅ Matikan", callback_data="pro:admin_maint_set:0")],
            [InlineKeyboardButton("✏️ Pesan Maintenance",
                                  callback_data="pro:admin_maint_msg")],
            [InlineKeyboardButton("🔙 Panel Admin", callback_data="pro:admin")],
        ])
        await self._reply(update, context,
                          f"🛠 Maintenance: {'ON' if on else 'OFF'}\n"
                          "Saat ON, non-owner ditolak dengan pesan maintenance.",
                          keyboard)

    async def admin_broadcast_execute(self, update, context, text):
        if not await self._require_owner(update, context):
            return
        if not str(text or "").strip():
            await self._reply(update, context,
                              "⚠️ Pesan broadcast kosong, dibatalkan.",
                              self._admin_back_keyboard())
            return
        ids = await self._repo_maybe("list_all_telegram_ids", default=[]) or []
        ok = gagal = 0
        for i, tg in enumerate(ids):
            try:
                await context.bot.send_message(chat_id=int(tg), text=text)
                ok += 1
            except Exception as exc:
                retry_after = getattr(exc, "retry_after", None)
                if retry_after:
                    await asyncio.sleep(min(int(retry_after) + 1, 120))
                    try:
                        await context.bot.send_message(chat_id=int(tg), text=text)
                        ok += 1
                        continue
                    except Exception:
                        pass
                gagal += 1
            if (i + 1) % 25 == 0:
                await asyncio.sleep(1)  # bertahap, hindari flood limit bot
        await self._audit(update, "broadcast", "all", f"ok={ok} gagal={gagal}")
        await self._reply(update, context,
                          f"📣 Broadcast selesai. Terkirim: {ok} · Gagal: {gagal}",
                          self._admin_back_keyboard())


    # ------------------------------------------------ migrasi/backup server
    def _migration_repos(self):
        """(user_repos, session_repos|None) dari repo Dual/Multi/single."""
        def expand(obj):
            if obj is None:
                return []
            if isinstance(obj, (list, tuple)):
                return list(obj)
            inner = getattr(obj, "repos", None)  # MultiRepository
            if isinstance(inner, (list, tuple)) and inner:
                return list(inner)
            return [obj]

        repo = self.repo
        user = None
        for attr in ("user_repos", "user_repositories", "user_repo", "_user_repo"):
            if getattr(repo, attr, None) is not None:
                user = expand(getattr(repo, attr))
                break
        session = None
        for attr in ("session_repos", "session_repositories",
                     "session_repo", "_session_repo"):
            if getattr(repo, attr, None) is not None:
                session = expand(getattr(repo, attr))
                break
        if user or session:
            return (user or [repo]), (session or None)
        return expand(repo), None

    @staticmethod
    def _manifest_text(manifest) -> str:
        manifest = manifest if isinstance(manifest, dict) else {}
        counts = manifest.get("counts") or {}
        lines = [
            f"🕒 Dibuat: {manifest.get('created_at', '-')}",
            f"🗄 User DB: {manifest.get('user_shards', '-')} shard · "
            f"Session DB: {manifest.get('session_shards', '-')} shard",
        ]
        if isinstance(counts, dict) and counts:
            lines.append("📋 Isi per tabel:")
            for table in sorted(counts):
                lines.append(f"• {table}: {counts[table]}")
        checksum = str(manifest.get("checksum") or "")
        if checksum:
            lines.append(f"🔐 Checksum: {checksum[:16]}…")
        return "\n".join(lines)

    @staticmethod
    def _report_text(report) -> str:
        if not isinstance(report, dict):
            return str(report)
        lines = []
        for key in sorted(report):
            value = report[key]
            if isinstance(value, dict):
                inner = ", ".join(f"{k}={v}" for k, v in sorted(value.items())
                                  if not isinstance(v, (dict, list)))
                lines.append(f"• {key}: {inner}" if inner else f"• {key}: {value}")
            elif not isinstance(value, list):
                lines.append(f"• {key}: {value}")
        return "\n".join(lines) or "-"

    async def admin_migration_menu(self, update, context):
        if not await self._require_owner(update, context):
            return
        user_repos, session_repos = self._migration_repos()
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("💾 Buat Backup Penuh",
                                  callback_data="pro:admin_mig_backup")],
            [InlineKeyboardButton("♻️ Restore dari File Backup",
                                  callback_data="pro:admin_mig_restore")],
            [InlineKeyboardButton("🔙 Panel Admin", callback_data="pro:admin")],
        ])
        await self._reply(
            update, context,
            "🧳 Migrasi/Backup Server\n\n"
            f"Pool saat ini: {len(user_repos)} user DB"
            + (f" + {len(session_repos)} session DB" if session_repos
               else " (session menyatu)") + ".\n\n"
            "Backup penuh berisi SEMUA user + session & password 2FA PLAINTEXT. "
            "Restore bisa ke server dengan jumlah shard berbeda "
            "(re-sharding otomatis).\n\n"
            "⚠️ PERINGATAN KERAS: file backup berisi session & password 2FA "
            "PLAINTEXT — siapa pun yang memegang file ini bisa memakai "
            "SEMUA akun termasuk 2FA-nya. "
            "Simpan sangat aman, jangan pernah bagikan.",
            keyboard)

    async def admin_migration_backup(self, update, context):
        if not await self._require_owner(update, context):
            return
        if migration_mod is None:
            await self._reply(update, context,
                              "🧳 Modul migrasi belum tersedia.",
                              self._admin_back_keyboard())
            return
        user_repos, session_repos = self._migration_repos()
        try:
            data = await migration_mod.collect_full_backup(user_repos, session_repos)
            manifest = migration_mod.validate_full_backup(data)
            raw = json.dumps(data, ensure_ascii=False, default=str).encode()
        except Exception:
            logger.warning("backup penuh gagal", exc_info=True)
            await self._reply(update, context,
                              "❌ Backup penuh gagal. Cek log server.",
                              self._admin_back_keyboard())
            return
        counts = (manifest or {}).get("counts") or {}
        await self._audit(update, "backup_full", "server",
                          f"bytes={len(raw)} tables={len(counts)}")
        stamp = re.sub(r"\D", "", str((manifest or {}).get("created_at") or ""))[:14]
        filename = f"teleku-full-backup{'-' + stamp if stamp else ''}.json"
        caption = ("⚠️ Backup penuh TeleKu Pro berisi session & password 2FA "
                   "PLAINTEXT — file ini = akses penuh semua akun termasuk "
                   "2FA-nya. Simpan sangat aman!")
        if len(raw) <= MIGRATION_SEND_LIMIT_BYTES:
            try:
                await context.bot.send_document(
                    chat_id=update.effective_chat.id,
                    document=io.BytesIO(raw), filename=filename,
                    caption=caption)
            except Exception:
                logger.warning("kirim file backup gagal", exc_info=True)
                await self._reply(update, context,
                                  "❌ File backup gagal dikirim.",
                                  self._admin_back_keyboard())
                return
            await self._reply(
                update, context,
                "💾 Backup penuh selesai.\n" + self._manifest_text(manifest),
                self._admin_back_keyboard())
            return
        # >45MB: simpan di server, beri tahu path-nya
        backup_dir = os.environ.get("TELEKU_BACKUP_DIR") or "backups"
        path = os.path.join(backup_dir, filename)
        try:
            os.makedirs(backup_dir, exist_ok=True)
            write = getattr(migration_mod, "write_backup_file", None)
            if write is not None:
                write(data, path)
            else:  # pragma: no cover - fallback
                with open(path, "wb") as fh:
                    fh.write(raw)
                os.chmod(path, 0o600)
        except Exception:
            logger.warning("simpan file backup di server gagal", exc_info=True)
            await self._reply(update, context,
                              "❌ Backup terlalu besar dan gagal disimpan di server.",
                              self._admin_back_keyboard())
            return
        await self._reply(
            update, context,
            f"💾 Backup penuh selesai ({len(raw) / 1024 / 1024:.1f} MB, "
            "terlalu besar untuk dikirim via Telegram).\n"
            f"📁 Tersimpan di server: {path}\n"
            + self._manifest_text(manifest),
            self._admin_back_keyboard())

    async def admin_migration_restore_upload(self, update, context):
        """Terima file backup, tampilkan manifest + rencana, minta MIGRASI."""
        if not await self._require_owner(update, context):
            self._clear_state(context)
            return
        doc = update.message.document if update.message else None
        if doc is None or not (doc.file_name or "").lower().endswith(".json"):
            await self._reply(update, context,
                              "❌ File harus .json. Upload lagi:",
                              _cancel_keyboard())
            return
        if (doc.file_size or 0) > MIGRATION_UPLOAD_LIMIT_BYTES:
            self._clear_state(context)
            await self._reply(
                update, context,
                "❌ File melebihi 20 MB (batas download bot). Untuk file "
                "besar pakai script: python scripts/migrate_server.py "
                "import --in <file>",
                self._admin_back_keyboard())
            return
        if migration_mod is None:
            self._clear_state(context)
            await self._reply(update, context,
                              "🧳 Modul migrasi belum tersedia.",
                              self._admin_back_keyboard())
            return
        try:
            tg_file = await doc.get_file()
            raw = bytes(await tg_file.download_as_bytearray())
            if len(raw) > MIGRATION_UPLOAD_LIMIT_BYTES:
                raise ValueError("file terlalu besar")
            data = json.loads(raw.decode("utf-8"))
            manifest = migration_mod.validate_full_backup(data)
            user_repos, session_repos = self._migration_repos()
            plan = await migration_mod.restore_full_backup(
                data, user_repos, session_repos, dry_run=True)
        except Exception:
            logger.warning("validasi file backup gagal", exc_info=True)
            self._clear_state(context)
            await self._reply(
                update, context,
                "❌ File backup tidak valid (format/checksum/rencana restore). "
                "Restore dibatalkan, tidak ada data ditulis.",
                self._admin_back_keyboard())
            return
        await self._audit(update, "restore_upload", "server",
                          f"bytes={len(raw)}")
        self._set_state(context, "admin_mig_confirm", backup=data)
        await self._reply(
            update, context,
            "♻️ File backup valid.\n" + self._manifest_text(manifest)
            + "\n\n📝 Rencana restore (dry-run, belum ditulis):\n"
            + self._report_text(plan)
            + "\n\n⚠️ Restore menulis/menimpa data server ini (upsert, "
              "aman diulang). File ini berisi session & password 2FA plaintext.\n\n"
              "Ketik MIGRASI untuk melanjutkan, "
              "atau /batal untuk membatalkan.",
            _cancel_keyboard())

    async def admin_migration_restore_execute(self, update, context, data):
        if not await self._require_owner(update, context):
            return
        if migration_mod is None or not isinstance(data, dict):
            await self._reply(update, context,
                              "⚠️ Data backup hilang, ulangi dari menu Migrasi.",
                              self._admin_back_keyboard())
            return
        user_repos, session_repos = self._migration_repos()
        try:
            report = await migration_mod.restore_full_backup(
                data, user_repos, session_repos, dry_run=False)
        except Exception:
            logger.warning("restore penuh gagal", exc_info=True)
            await self._audit(update, "restore_full", "server", "gagal")
            await self._reply(update, context,
                              "❌ Restore gagal di tengah jalan. Restore "
                              "bersifat upsert — perbaiki penyebabnya lalu "
                              "ulangi file yang sama.",
                              self._admin_back_keyboard())
            return
        await self._audit(update, "restore_full", "server", "sukses")
        await self._reply(
            update, context,
            "♻️ Restore/migrasi selesai.\n" + self._report_text(report)
            + "\n\nRestart bot bila perlu, lalu smoke test /start "
              "sebagai owner + satu user lain.",
            self._admin_back_keyboard())

    # ---------------------------------------------------------- admin panel
    @staticmethod
    def _admin_back_keyboard() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Panel Admin", callback_data="pro:admin")],
            [InlineKeyboardButton("🏠 Menu Utama", callback_data="pro:dashboard")],
        ])

    async def admin_panel(self, update, context):
        if not await self._require_owner(update, context):
            return
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("📊 Statistik", callback_data="pro:admin_stats"),
             InlineKeyboardButton("👥 User Terbaru", callback_data="pro:admin_users")],
            [InlineKeyboardButton("🏆 Top Pengguna", callback_data="pro:admin_top"),
             InlineKeyboardButton("🚨 Sinyal Abuse", callback_data="pro:admin_abuse")],
            [InlineKeyboardButton("💙 Donasi Pending", callback_data="pro:admin_donasi"),
             InlineKeyboardButton("🧾 Audit Log", callback_data="pro:admin_audit")],
            [InlineKeyboardButton("📣 Broadcast", callback_data="pro:admin_broadcast"),
             InlineKeyboardButton("🛠 Maintenance", callback_data="pro:admin_maint")],
            [InlineKeyboardButton("👋 Pesan Sambutan", callback_data="pro:admin_welcome"),
             InlineKeyboardButton("🎯 Target Donasi", callback_data="pro:admin_goal")],
            [InlineKeyboardButton("🧳 Migrasi/Backup Server",
                                  callback_data="pro:admin_migration")],
            [InlineKeyboardButton("🏠 Menu Utama", callback_data="pro:dashboard")],
        ])
        await self._reply(
            update, context,
            "🛠 Panel Admin TeleKu Pro\n\n"
            "Panel ini hanya menampilkan metadata agregat. ⚠️ Tapi "
            "session/API hash/nomor/password 2FA tersimpan PLAINTEXT di "
            "database — akses database = akses penuh semua akun termasuk "
            "2FA-nya.",
            keyboard,
        )

    async def admin_stats(self, update, context):
        if not await self._require_owner(update, context):
            return
        st = await self.repo.admin_stats()
        text = (
            "📊 Statistik TeleKu Pro\n\n"
            f"👥 User: {st.get('total_users', 0)} "
            f"(aktif {st.get('active_users', 0)}, "
            f"banned {st.get('banned_users', 0)}, "
            f"supporter {st.get('supporters', 0)})\n"
            f"👤 Akun Telegram: {st.get('total_accounts', 0)} "
            f"(aktif {st.get('accounts_aktif', 0)}, "
            f"bermasalah {st.get('accounts_bermasalah', 0)})\n"
            f"📨 Kirim hari ini: {st.get('sends_today', 0)}\n"
            f"👥 Join hari ini: {st.get('joins_today', 0)}\n"
            f"🧾 Job hari ini: {st.get('jobs_today', 0)} "
            f"(gagal {st.get('jobs_failed_today', 0)})\n"
            f"💙 Donasi pending: {st.get('donations_pending', 0)} · "
            f"terverifikasi total Rp{_safe_int(st.get('donations_verified_total_idr')):,}"
        )
        await self._reply(update, context, text, self._admin_back_keyboard())

    async def admin_users(self, update, context, offset: int = 0):
        if not await self._require_owner(update, context):
            return
        users = await self.repo.admin_list_users(limit=20, offset=offset)
        lines = [f"👥 User Terbaru (offset {offset})", ""]
        rows = []
        if not users:
            lines.append("Belum ada user.")
        for u in users:
            tg_id = u.get("telegram_user_id")
            badge = " 💙" if u.get("is_supporter") else ""
            uname = f" @{u['username']}" if u.get("username") else ""
            lines.append(
                f"• {u.get('first_name') or 'User'}{uname}{badge} "
                f"[{u.get('status') or 'active'}] id={tg_id} "
                f"akun={u.get('account_count', 0)} "
                f"sejak {str(u.get('created_at') or '')[:10]}"
            )
            if tg_id in self.owner_user_ids:
                continue
            if str(u.get("status") or "").lower() in BANNED_STATUSES:
                rows.append([InlineKeyboardButton(
                    f"✅ Unban {tg_id}", callback_data=f"pro:admin_unban:{tg_id}")])
            else:
                rows.append([InlineKeyboardButton(
                    f"🚫 Ban {tg_id}", callback_data=f"pro:admin_ban:{tg_id}")])
        nav = []
        if offset > 0:
            nav.append(InlineKeyboardButton(
                "⬅️ Sebelumnya",
                callback_data=f"pro:admin_users:{max(0, offset - 20)}"))
        if len(users) == 20:
            nav.append(InlineKeyboardButton(
                "➡️ Berikutnya", callback_data=f"pro:admin_users:{offset + 20}"))
        if nav:
            rows.append(nav)
        rows.append([InlineKeyboardButton("🔙 Panel Admin", callback_data="pro:admin")])
        await self._reply(update, context, "\n".join(lines), InlineKeyboardMarkup(rows))

    async def admin_top(self, update, context):
        if not await self._require_owner(update, context):
            return
        rows_data = await self.repo.admin_top_users(metric="send", limit=10)
        lines = ["🏆 Top Pengguna (kirim hari ini)", ""]
        if not rows_data:
            lines.append("Belum ada penggunaan hari ini.")
        for i, u in enumerate(rows_data, 1):
            amount = (u.get("amount") if u.get("amount") is not None else
                      u.get("usage", u.get("count", u.get("total", 0))))
            uname = f" @{u['username']}" if u.get("username") else ""
            lines.append(
                f"{i}. {u.get('first_name') or 'User'}{uname} "
                f"id={u.get('telegram_user_id')} — {amount} kirim"
            )
        await self._reply(update, context, "\n".join(lines), self._admin_back_keyboard())

    async def admin_abuse(self, update, context):
        if not await self._require_owner(update, context):
            return
        signals = await self.repo.abuse_signals()
        lines = ["🚨 Sinyal Abuse", ""]
        if not signals:
            lines.append("Tidak ada sinyal abuse saat ini. ✅")
        for sig in signals:
            lines.append(
                f"• {sig.get('type')}: {sig.get('detail')} "
                f"(jumlah {sig.get('count', '-')})"
            )
        await self._reply(update, context, "\n".join(lines), self._admin_back_keyboard())

    async def admin_audit(self, update, context):
        if not await self._require_owner(update, context):
            return
        entries = await self.repo.list_audit(limit=20)
        lines = ["🧾 Audit Log", ""]
        if not entries:
            lines.append("Belum ada catatan audit.")
        for e in entries:
            lines.append(
                f"• {str(e.get('created_at') or '')[:16]} "
                f"{e.get('actor_telegram_id')} {e.get('action')} "
                f"→ {e.get('target')}"
                + (f" ({e.get('detail')})" if e.get("detail") else "")
            )
        await self._reply(update, context, "\n".join(lines), self._admin_back_keyboard())

    async def admin_ban_confirm(self, update, context, telegram_user_id: str,
                                unban: bool = False):
        if not await self._require_owner(update, context):
            return
        action = "unban" if unban else "ban"
        verb = "Aktifkan kembali" if unban else "Ban"
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"✅ Ya, {action}",
                                  callback_data=f"pro:admin_{action}ok:{telegram_user_id}"),
             InlineKeyboardButton("❌ Batal", callback_data="pro:admin_users")],
        ])
        await self._reply(
            update, context,
            f"{verb} user {telegram_user_id}? "
            + ("User bisa memakai bot lagi." if unban else
               "User tidak bisa memakai bot sampai di-unban."),
            keyboard,
        )

    async def admin_ban_execute(self, update, context, telegram_user_id: str,
                                unban: bool = False):
        if not await self._require_owner(update, context):
            return
        try:
            target_id = int(telegram_user_id)
        except (TypeError, ValueError):
            await self._reply(update, context, "⚠️ ID user tidak valid.",
                              self._admin_back_keyboard())
            return
        if not unban and target_id in self.owner_user_ids:
            await self._reply(update, context, "⛔ Pengelola bot tidak bisa di-ban.",
                              self._admin_back_keyboard())
            return
        status = "active" if unban else "banned"
        ok = await self.repo.admin_set_user_status(target_id, status)
        if not ok:
            await self._reply(update, context, "⚠️ User tidak ditemukan.",
                              self._admin_back_keyboard())
            return
        action = "unban_user" if unban else "ban_user"
        try:
            await self.repo.log_audit(update.effective_user.id, action,
                                      str(target_id), f"status={status}")
        except Exception:
            logger.warning("log_audit gagal action=%s", action, exc_info=True)
        await self._reply(
            update, context,
            f"✅ User {target_id} {'di-unban (aktif lagi)' if unban else 'di-ban'}. "
            "Tindakan tercatat di audit log.",
            self._admin_back_keyboard(),
        )

    # -------------------------------------------------------------- callback
    async def callback(self, update: Update, context):
        try:
            await self._callback_dispatch(update, context)
        except Exception:
            # Callback rusak/dimodifikasi (ID hilang, angka invalid, dsb.)
            # atau error alur: jangan crash, jangan bocorkan detail.
            logger.warning("callback gagal", exc_info=True)
            self._clear_state(context)
            try:
                await self._reply(update, context,
                                  "⚠️ Aksi tidak valid / gagal diproses. "
                                  "Ulangi dari menu utama.", _back_keyboard())
            except Exception:
                pass

    async def _callback_dispatch(self, update: Update, context):
        query = update.callback_query
        try:
            await query.answer()
        except Exception:
            pass
        data = (query.data or "").removeprefix("pro:")
        if data == "admin":
            await self.admin_panel(update, context)
        elif data == "admin_stats":
            await self.admin_stats(update, context)
        elif data == "admin_users":
            await self.admin_users(update, context)
        elif data.startswith("admin_users:"):
            try:
                offset = max(0, int(data.split(":", 1)[1]))
            except ValueError:
                offset = 0
            await self.admin_users(update, context, offset=offset)
        elif data == "admin_top":
            await self.admin_top(update, context)
        elif data == "admin_abuse":
            await self.admin_abuse(update, context)
        elif data == "admin_audit":
            await self.admin_audit(update, context)
        elif data == "admin_donasi":
            await self.donations_pending(update, context)
        elif data.startswith("admin_banok:"):
            await self.admin_ban_execute(update, context, data.split(":", 1)[1])
        elif data.startswith("admin_unbanok:"):
            await self.admin_ban_execute(update, context, data.split(":", 1)[1],
                                         unban=True)
        elif data.startswith("admin_ban:"):
            await self.admin_ban_confirm(update, context, data.split(":", 1)[1])
        elif data.startswith("admin_unban:"):
            await self.admin_ban_confirm(update, context, data.split(":", 1)[1],
                                         unban=True)
        elif data == "dashboard":
            await self.dashboard(update, context)
        elif data == "accounts":
            await self.accounts_menu(update, context)
        elif data == "acc_add":
            await self.account_add_start(update, context)
        elif data.startswith("acc_delok:"):
            await self.account_delete(update, context, data.split(":", 1)[1])
        elif data.startswith("acc_del:"):
            await self.account_delete_confirm(update, context, data.split(":", 1)[1])
        elif data.startswith("acc_test:"):
            await self.account_test(update, context, data.split(":", 1)[1])
        elif data == "send":
            await self.send_start(update, context)
        elif data == "send_ok":
            pending = context.user_data.get("pro_data") or {}
            profile = context.user_data.get("pro_profile") or await self._profile(update)
            target, text = pending.get("target"), pending.get("text")
            self._clear_state(context)
            if target and text:
                await self._send_execute(update, context, profile, target, text,
                                         group_id=pending.get("group_id"))
            else:
                await self._reply(update, context, "⚠️ Data kirim hilang, ulangi dari menu Kirim.", _back_keyboard())
        elif data == "join":
            await self.join_start(update, context)
        elif data == "join_ok":
            await self.join_execute(update, context)
        elif data == "txt":
            await self.txt_start(update, context)
        elif data == "txt_ok":
            await self.txt_execute(update, context)
        elif data == "auto":
            await self.automation_menu(update, context)
        elif data == "auto_new":
            self._set_state(context, "auto_name")
            await self._reply(update, context, "🤖 Nama automation baru:", _cancel_keyboard())
        elif data == "auto_step_text":
            data_d = context.user_data.get("pro_data") or {}
            self._set_state(context, "auto_step_text", name=data_d.get("name"),
                            steps=data_d.get("steps") or [])
            await self._reply(update, context, "✉️ Isi teks step kirim pesan:", _cancel_keyboard())
        elif data == "auto_step_delay":
            data_d = context.user_data.get("pro_data") or {}
            self._set_state(context, "auto_step_delay", name=data_d.get("name"),
                            steps=data_d.get("steps") or [])
            await self._reply(update, context, "⏱ Delay berapa detik (1-600)?", _cancel_keyboard())
        elif data == "auto_save":
            await self.automation_save(update, context)
        elif data.startswith("auto_del:"):
            await self.automation_delete(update, context, data.split(":", 1)[1])
        elif data.startswith("auto_run:"):
            self._set_state(context, "auto_run_target",
                            automation_id=data.split(":", 1)[1])
            await self._reply(update, context,
                              "▶️ Target automation (@username/chat ID):", _cancel_keyboard())
        elif data == "team":
            await self.team_menu(update, context)
        elif data == "team_new":
            self._set_state(context, "team_new_name")
            await self._reply(update, context, "🧑‍🤝‍🧑 Nama workspace baru:", _cancel_keyboard())
        elif data == "team_join":
            self._set_state(context, "team_join_code")
            await self._reply(update, context, "🔑 Masukkan kode undangan workspace:", _cancel_keyboard())
        elif data.startswith("team_sharedo:"):
            _, ws_id, auto_id = data.split(":", 2)
            await self.team_share_execute(update, context, ws_id, auto_id)
        elif data.startswith("team_share:"):
            await self.team_share_choose(update, context, data.split(":", 1)[1])
        elif data.startswith("team_shared:"):
            await self.team_shared(update, context, data.split(":", 1)[1])
        elif data.startswith("team_members:"):
            await self.team_members(update, context, data.split(":", 1)[1])
        elif data.startswith("team_leaveok:"):
            await self.team_leave_execute(update, context, data.split(":", 1)[1])
        elif data.startswith("team_leave:"):
            await self.team_leave_confirm(update, context, data.split(":", 1)[1])
        elif data.startswith("team_removeok:"):
            _, ws_id, tg = data.split(":", 2)
            await self.team_remove_execute(update, context, ws_id, tg)
        elif data.startswith("team_remove:"):
            _, ws_id, tg = data.split(":", 2)
            await self.team_remove_confirm(update, context, ws_id, tg)
        elif data.startswith("team_role:"):
            _, ws_id, tg, role = data.split(":", 3)
            await self.team_role_execute(update, context, ws_id, tg, role)
        elif data.startswith("team_run:"):
            self._set_state(context, "team_run_target",
                            automation_id=data.split(":", 1)[1])
            await self._reply(update, context,
                              "▶️ Target automation bersama (@username/chat ID). "
                              "Dijalankan dengan akunmu sendiri:", _cancel_keyboard())
        elif data.startswith("team_ws:"):
            await self.team_detail(update, context, data.split(":", 1)[1])
        elif data == "sch":
            await self.schedule_menu(update, context)
        elif data == "sch_new":
            await self.schedule_new_choose(update, context)
        elif data.startswith("sch_new:"):
            auto_id = data.split(":", 1)[1]
            self._set_state(context, "sch_mode", automation_id=auto_id)
            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton("📅 Harian (HH:MM)", callback_data="pro:sch_mode:daily"),
                 InlineKeyboardButton("⏱ Interval (detik)", callback_data="pro:sch_mode:interval")],
                [InlineKeyboardButton("❌ Batal", callback_data="pro:cancel")],
            ])
            await self._reply(update, context, "📅 Mode jadwal:", keyboard)
        elif data.startswith("sch_mode:"):
            mode = data.split(":", 1)[1]
            data_d = context.user_data.get("pro_data") or {}
            self._set_state(context, "sch_value",
                            automation_id=data_d.get("automation_id"), mode=mode)
            prompt = ("Jam harian HH:MM (Asia/Jakarta), contoh 09:30:" if mode == "daily"
                      else "Interval detik (min 60), contoh 3600:")
            await self._reply(update, context, prompt, _cancel_keyboard())
        elif data.startswith("sch_tog:"):
            parts = data.split(":")
            await self.schedule_toggle(update, context, parts[1], parts[2] == "1")
        elif data.startswith("sch_del:"):
            await self.schedule_delete(update, context, data.split(":", 1)[1])
        elif data == "activity":
            await self.activity_menu(update, context)
        elif data == "acc_otp":
            await self.otp_add_start(update, context)
        elif data == "add_pw_skip":
            d = context.user_data.get("pro_data") or {}
            if context.user_data.get("pro_state") == "add_password_2fa" \
                    and d.get("session_string"):
                profile = context.user_data.get("pro_profile") or await self._profile(update)
                await self._account_add_finish(update, context, profile, d,
                                               d["session_string"],
                                               password_2fa=None)
            else:
                await self.accounts_menu(update, context)
        elif data == "otp_consent":
            self._set_state(context, "otp_api_id")
            await self._reply(update, context,
                              "Langkah 1/4 — masukkan API ID (angka dari my.telegram.org):",
                              _cancel_keyboard())
        elif data == "settings":
            await self.settings_menu(update, context)
        elif data == "set:delay":
            self._set_state(context, "set_delay")
            await self._reply(update, context,
                              f"Masukkan delay antar batch ({DELAY_RANGE[0]}-{DELAY_RANGE[1]} detik):",
                              _cancel_keyboard())
        elif data == "set:batch":
            self._set_state(context, "set_batch")
            await self._reply(update, context,
                              f"Masukkan batch paralel ({BATCH_RANGE[0]}-{BATCH_RANGE[1]} akun):",
                              _cancel_keyboard())
        elif data == "donate":
            await self.donate_menu(update, context)
        elif data == "donate_claim":
            await self.donate_claim_start(update, context)
        elif data.startswith("don_verify:"):
            await self.donation_verify(update, context, data.split(":", 1)[1])
        elif data == "tpl":
            await self.templates_menu(update, context)
        elif data == "tpl_new":
            self._set_state(context, "tpl_name")
            await self._reply(update, context, "📝 Nama template:", _cancel_keyboard())
        elif data.startswith("tpl_del:"):
            profile = context.user_data.get("pro_profile") or await self._profile(update)
            await self._repo_maybe("delete_template", profile["id"],
                                   data.split(":", 1)[1], default=False)
            await self.templates_menu(update, context)
        elif data == "grp":
            await self.groups_menu(update, context)
        elif data == "grp_new":
            self._set_state(context, "grp_name")
            await self._reply(update, context, "🗂 Nama grup akun:", _cancel_keyboard())
        elif data.startswith("grp_view:"):
            await self.group_detail(update, context, data.split(":", 1)[1])
        elif data.startswith("grp_del:"):
            profile = context.user_data.get("pro_profile") or await self._profile(update)
            await self._repo_maybe("delete_account_group", profile["id"],
                                   data.split(":", 1)[1], default=False)
            await self.groups_menu(update, context)
        elif data.startswith("grp_add:"):
            _, gid, aid = data.split(":", 2)
            profile = context.user_data.get("pro_profile") or await self._profile(update)
            await self._repo_maybe("set_account_group", profile["id"], aid, gid,
                                   default=False)
            await self.group_detail(update, context, gid)
        elif data.startswith("grp_rm:"):
            _, gid, aid = data.split(":", 2)
            profile = context.user_data.get("pro_profile") or await self._profile(update)
            await self._repo_maybe("set_account_group", profile["id"], aid, None,
                                   default=False)
            await self.group_detail(update, context, gid)
        elif data == "fav":
            await self.favorites_menu(update, context)
        elif data == "fav_new":
            self._set_state(context, "fav_new")
            await self._reply(update, context,
                              "⭐ Target favorit (@username/chat ID), "
                              "boleh tambah label: @grup | Grup Promo",
                              _cancel_keyboard())
        elif data.startswith("fav_del:"):
            profile = context.user_data.get("pro_profile") or await self._profile(update)
            await self._repo_maybe("delete_favorite_target", profile["id"],
                                   data.split(":", 1)[1], default=False)
            await self.favorites_menu(update, context)
        elif data.startswith("send_fav:"):
            profile = context.user_data.get("pro_profile") or await self._profile(update)
            favs = await self._repo_maybe(
                "list_favorite_targets", profile["id"], default=[]) or []
            fav = next((f for f in favs if str(f.get("id")) == data.split(":", 1)[1]), None)
            if not fav:
                await self._reply(update, context, "⚠️ Target favorit tidak ditemukan.",
                                  _back_keyboard())
            else:
                await self._send_after_target(update, context, profile, fav.get("target"))
        elif data == "send_manual":
            target = (context.user_data.get("pro_data") or {}).get("target")
            self._set_state(context, "send_message", target=target)
            await self._reply(update, context, "Masukkan isi pesan:", _cancel_keyboard())
        elif data.startswith("send_tpl:"):
            profile = context.user_data.get("pro_profile") or await self._profile(update)
            target = (context.user_data.get("pro_data") or {}).get("target")
            tpl = await self._repo_maybe("get_template", profile["id"],
                                         data.split(":", 1)[1], default=None)
            if not tpl or not target:
                await self._reply(update, context, "⚠️ Template/target tidak ditemukan.",
                                  _back_keyboard())
            else:
                text = self._render(tpl.get("body"), profile, target)
                await self._send_maybe_group(update, context, profile, target, text)
        elif data.startswith("send_grp:"):
            profile = context.user_data.get("pro_profile") or await self._profile(update)
            d = context.user_data.get("pro_data") or {}
            gid = data.split(":", 1)[1]
            await self._send_preview(update, context, profile, d.get("target"),
                                     d.get("text"), None if gid == "all" else gid)
        elif data == "gal":
            await self.gallery_menu(update, context)
        elif data == "gal_pub":
            await self.gallery_publish_choose(update, context)
        elif data.startswith("gal_pubdo:"):
            profile = context.user_data.get("pro_profile") or await self._profile(update)
            ok = await self._repo_maybe("publish_automation", profile["id"],
                                        data.split(":", 1)[1], default=False)
            await self._reply(update, context,
                              "🖼 Automation dipublikasikan ke galeri." if ok
                              else "⚠️ Gagal mempublikasikan.", _back_keyboard())
        elif data.startswith("gal_copy:"):
            profile = context.user_data.get("pro_profile") or await self._profile(update)
            copied = await self._repo_maybe("copy_public_automation", profile["id"],
                                            data.split(":", 1)[1], default=None)
            await self._reply(update, context,
                              f"📥 Template disalin: {copied.get('name')}" if copied
                              else "⚠️ Template tidak ditemukan.", _back_keyboard())
        elif data.startswith("gal_rate:"):
            _, aid, stars = data.split(":", 2)
            profile = context.user_data.get("pro_profile") or await self._profile(update)
            ok = await self._repo_maybe("rate_public_automation", profile["id"], aid,
                                        int(stars), default=False)
            await self._reply(update, context,
                              f"⭐ Terima kasih, rating {stars} tercatat." if ok
                              else "⚠️ Rating gagal.", _back_keyboard())
        elif data == "ref":
            await self.referral_menu(update, context)
        elif data == "donors":
            await self.donors_menu(update, context)
        elif data.startswith("don_public:"):
            profile = context.user_data.get("pro_profile") or await self._profile(update)
            public = data.split(":", 1)[1] == "1"
            await self._repo_maybe("set_donor_public", profile["id"], public,
                                   default=False)
            await self._reply(update, context,
                              "👀 Nama kamu tampil di daftar donatur." if public
                              else "🙈 Nama kamu disembunyikan dari daftar donatur.",
                              _back_keyboard())
        elif data == "lang":
            await self.language_menu(update, context)
        elif data.startswith("lang_set:"):
            profile = context.user_data.get("pro_profile") or await self._profile(update)
            lang = data.split(":", 1)[1]
            await self._repo_maybe("set_language", profile["id"], lang, default=False)
            await self._reply(update, context,
                              "🌐 Language set to English." if lang == "en"
                              else "🌐 Bahasa diatur ke Indonesia.", _back_keyboard())
        elif data == "stats":
            await self.stats_menu(update, context)
        elif data == "act_log":
            await self.account_log_menu(update, context)
        elif data == "health":
            await self.health_menu(update, context)
        elif data == "apitoken":
            await self.api_token_menu(update, context)
        elif data == "apitoken_new":
            self._set_state(context, "apitoken_name")
            await self._reply(update, context, "🔑 Nama token (contoh: webhook-saya):",
                              _cancel_keyboard())
        elif data.startswith("apitoken_del:"):
            profile = context.user_data.get("pro_profile") or await self._profile(update)
            await self._repo_maybe("revoke_api_token", profile["id"],
                                   data.split(":", 1)[1], default=False)
            await self.api_token_menu(update, context)
        elif data == "export":
            await self.export_menu(update, context)
        elif data == "export_do":
            await self.export_execute(update, context)
        elif data == "import_do":
            self._set_state(context, "import_upload")
            await self._reply(update, context,
                              "📤 Upload file teleku-export.json:", _cancel_keyboard())
        elif data == "admin_broadcast":
            if await self._require_owner(update, context):
                self._set_state(context, "admin_broadcast_text")
                await self._reply(update, context,
                                  "📣 Isi pesan broadcast ke semua user:",
                                  _cancel_keyboard())
        elif data == "admin_broadcast_ok":
            text_bc = (context.user_data.get("pro_data") or {}).get("text") or ""
            self._clear_state(context)
            await self.admin_broadcast_execute(update, context, text_bc)
        elif data == "admin_maint":
            await self.admin_maintenance_menu(update, context)
        elif data.startswith("admin_maint_set:"):
            if await self._require_owner(update, context):
                on = data.split(":", 1)[1] == "1"
                await self._repo_maybe("set_platform_setting", "maintenance_mode",
                                       "1" if on else "0")
                await self._audit(update, "maintenance", "on" if on else "off")
                await self.admin_maintenance_menu(update, context)
        elif data == "admin_maint_msg":
            if await self._require_owner(update, context):
                self._set_state(context, "admin_maint_msg")
                await self._reply(update, context, "✏️ Pesan maintenance:", _cancel_keyboard())
        elif data == "admin_welcome":
            if await self._require_owner(update, context):
                self._set_state(context, "admin_welcome_text")
                await self._reply(update, context,
                                  "👋 Pesan sambutan baru (kirim - untuk menghapus):",
                                  _cancel_keyboard())
        elif data == "admin_migration":
            await self.admin_migration_menu(update, context)
        elif data == "admin_mig_backup":
            await self.admin_migration_backup(update, context)
        elif data == "admin_mig_restore":
            if await self._require_owner(update, context):
                self._set_state(context, "admin_mig_upload")
                await self._reply(
                    update, context,
                    "♻️ Upload file backup penuh (.json, maks 20 MB via bot; "
                    "file lebih besar pakai scripts/migrate_server.py):",
                    _cancel_keyboard())
        elif data == "admin_goal":
            if await self._require_owner(update, context):
                self._set_state(context, "admin_goal_amount")
                await self._reply(update, context,
                                  "🎯 Target donasi (Rp, contoh 500000):", _cancel_keyboard())
        elif data == "help":
            await self.help(update, context)
        elif data == "cancel":
            await self.cancel(update, context)
        else:
            await self.dashboard(update, context)

    # ------------------------------------------------------------------ teks
    async def text_input(self, update: Update, context):
        try:
            await self._text_input_inner(update, context)
        except Exception:
            # State basi/rusak (mis. data langkah sebelumnya hilang) atau
            # error alur: bersihkan state user ini saja, minta ulangi.
            logger.warning("text_input gagal", exc_info=True)
            self._clear_state(context)
            try:
                await self._reply(update, context,
                                  "⚠️ Proses terganggu. Ulangi dari menu utama.",
                                  _back_keyboard())
            except Exception:
                pass

    async def _text_input_inner(self, update: Update, context):
        message = update.message
        raw_text = (message.text or "") if message else ""
        text = raw_text.strip()
        state = context.user_data.get("pro_state")
        if state in ("otp_password", "add_password_2fa"):
            text = raw_text  # password boleh ber-spasi / persis "batal"
        data = context.user_data.get("pro_data") or {}
        profile = context.user_data.get("pro_profile") or await self._profile(update)

        if state not in ("otp_password", "add_password_2fa") \
                and text.lower() in {"/batal", "batal"}:
            await self.cancel(update, context)
            return
        if not state:
            await self._reply(update, context, await self._dashboard_text(profile), self._main_kb(update))
            return

        if state == "add_api_id":
            if not text.isdigit() or len(text) < 5:
                await self._reply(update, context, "❌ API ID harus angka. Masukkan lagi:", _cancel_keyboard())
                return
            self._set_state(context, "add_api_hash", api_id=text)
            await self._reply(update, context, "Langkah 2/5 — masukkan API Hash:", _cancel_keyboard())
        elif state == "add_api_hash":
            await self._delete_sensitive(message)
            if len(text) < 16:
                await self._reply(update, context, "❌ API Hash tidak valid. Masukkan lagi:", _cancel_keyboard())
                return
            self._set_state(context, "add_phone", api_id=data["api_id"], api_hash=text)
            await self._reply(update, context,
                              "Langkah 3/5 — masukkan nomor telepon akun (+62...):",
                              _cancel_keyboard())
        elif state == "add_phone":
            digits = re.sub(r"\D", "", text)
            if not (7 <= len(digits) <= 15):
                await self._reply(update, context, "❌ Nomor tidak valid. Masukkan lagi (+62...):", _cancel_keyboard())
                return
            phone = _phone_from_input(text)
            self._set_state(context, "add_session", api_id=data["api_id"],
                            api_hash=data["api_hash"], phone=phone)
            await self._reply(
                update, context,
                "Langkah 4/5 — tempel string session akun ini.\n"
                "Pesanmu akan langsung dihapus; session disimpan PLAINTEXT tanpa enkripsi.",
                _cancel_keyboard(),
            )
        elif state == "add_session":
            await self._delete_sensitive(message)
            if len(text) < 20:
                await self._reply(update, context, "❌ String session terlalu pendek. Tempel lagi:", _cancel_keyboard())
                return
            self._set_state(context, "add_password_2fa", api_id=data["api_id"],
                            api_hash=data["api_hash"], phone=data["phone"],
                            session_string=text)
            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton("⏭ Lewati", callback_data="pro:add_pw_skip")],
                [InlineKeyboardButton("❌ Batal", callback_data="pro:cancel")],
            ])
            await self._reply(
                update, context,
                "Langkah 5/5 (opsional) — password 2FA akun ini.\n"
                "Kirim passwordnya bila akun memakai verifikasi dua langkah, "
                "atau tekan Lewati. ⚠️ Password yang dikirim disimpan "
                "PLAINTEXT tanpa enkripsi di database session; pesanmu "
                "langsung dihapus.",
                keyboard,
            )
        elif state == "add_password_2fa":
            await self._delete_sensitive(message)
            if not text.strip():
                await self._reply(update, context,
                                  "Kirim password 2FA, atau tekan Lewati:",
                                  InlineKeyboardMarkup([[
                                      InlineKeyboardButton(
                                          "⏭ Lewati",
                                          callback_data="pro:add_pw_skip")]]))
                return
            await self._account_add_finish(update, context, profile, data,
                                           data["session_string"],
                                           password_2fa=text)
        elif state == "send_target":
            target = text.lstrip("@") if not re.fullmatch(r"-?\d+", text) else text
            if not re.fullmatch(r"[A-Za-z0-9_]{3,64}|-?\d+", target):
                await self._reply(update, context, "❌ Target tidak valid. Masukkan @username/chat ID:", _cancel_keyboard())
                return
            await self._send_after_target(update, context, profile, target)
        elif state == "send_message":
            if not text:
                await self._reply(update, context, "❌ Pesan kosong. Masukkan isi pesan:", _cancel_keyboard())
                return
            await self._send_maybe_group(update, context, profile, data["target"], text)
        elif state in {"set_delay", "set_batch"}:
            key = "kirim_delay" if state == "set_delay" else "parallel_batch"
            lo, hi = DELAY_RANGE if state == "set_delay" else BATCH_RANGE
            if not text.isdigit() or not (lo <= int(text) <= hi):
                await self._reply(update, context, f"❌ Masukkan angka {lo}-{hi}:", _cancel_keyboard())
                return
            await self.repo.set_setting(profile["id"], key, int(text))
            self._clear_state(context)
            await self.settings_menu(update, context)
        elif state == "donate_amount":
            amount = int(re.sub(r"\D", "", text) or 0)
            if not (DONATION_RANGE[0] <= amount <= DONATION_RANGE[1]):
                await self._reply(
                    update, context,
                    f"❌ Nominal harus Rp{DONATION_RANGE[0]:,}-Rp{DONATION_RANGE[1]:,}. Masukkan lagi:",
                    _cancel_keyboard(),
                )
                return
            await self.repo.claim_donation(profile["id"], update.effective_user.id, amount)
            self._clear_state(context)
            payload = _cfg(self.config, "qris_payload", "qris_static_payload")
            if payload and qris_mod is not None:
                try:
                    dyn = qris_mod.make_dynamic_qris(str(payload), amount)
                    await self._reply(update, context,
                                      f"Payload QRIS dinamis Rp{amount:,}:\n{dyn}",
                                      _back_keyboard())
                except Exception:
                    pass
            await self._reply(
                update, context,
                f"💙 Terima kasih! Klaim donasi Rp{amount:,} tercatat dan "
                "menunggu verifikasi pengelola. Badge Supporter aktif setelah terverifikasi.",
                self._main_kb(update),
            )
        elif state == "join_targets":
            try:
                valid, invalid = self._svc().parse_join_targets(text)
            except Exception:
                valid, invalid = [], [text]
            if not valid:
                await self._reply(update, context,
                                  "❌ Tidak ada target valid. Kirim @username/t.me/... per baris:",
                                  _cancel_keyboard())
                return
            await self._join_confirm(update, context, valid, invalid)
        elif state == "txt_target":
            target = text.lstrip("@") if not re.fullmatch(r"-?\d+", text) else text
            if not re.fullmatch(r"[A-Za-z0-9_]{3,64}|-?\d+", target):
                await self._reply(update, context, "❌ Target tidak valid. Masukkan @username/chat ID:", _cancel_keyboard())
                return
            self._set_state(context, "txt_upload", target=target)
            await self._reply(update, context,
                              "📄 Upload file .txt (maks 2 MB, 5.000 baris):",
                              _cancel_keyboard())
        elif state == "auto_name":
            if not (1 <= len(text) <= 60):
                await self._reply(update, context, "❌ Nama 1-60 karakter. Masukkan lagi:", _cancel_keyboard())
                return
            await self._auto_step_menu(update, context, text, [])
        elif state == "auto_step_text":
            if not text:
                await self._reply(update, context, "❌ Teks kosong. Masukkan lagi:", _cancel_keyboard())
                return
            steps = (data.get("steps") or []) + [{"type": "send_message", "text": text}]
            if len(steps) > 50:
                await self._reply(update, context, "⚠️ Maks 50 step.", _cancel_keyboard())
                return
            await self._auto_step_menu(update, context, data.get("name"), steps)
        elif state == "auto_step_delay":
            if not text.isdigit() or not (1 <= int(text) <= 600):
                await self._reply(update, context, "❌ Delay harus 1-600 detik:", _cancel_keyboard())
                return
            steps = (data.get("steps") or []) + [{"type": "delay", "seconds": int(text)}]
            if len(steps) > 50:
                await self._reply(update, context, "⚠️ Maks 50 step.", _cancel_keyboard())
                return
            await self._auto_step_menu(update, context, data.get("name"), steps)
        elif state == "auto_run_target":
            target = text.lstrip("@") if not re.fullmatch(r"-?\d+", text) else text
            if not re.fullmatch(r"[A-Za-z0-9_]{3,64}|-?\d+", target):
                await self._reply(update, context, "❌ Target tidak valid:", _cancel_keyboard())
                return
            self._set_state(context, "auto_run_loop",
                            automation_id=data.get("automation_id"), target=target)
            await self._reply(update, context, "🔁 Berapa kali loop? (1-100)", _cancel_keyboard())
        elif state == "auto_run_loop":
            if not text.isdigit() or not (1 <= int(text) <= 100):
                await self._reply(update, context, "❌ Loop harus 1-100:", _cancel_keyboard())
                return
            automation_id, target = data.get("automation_id"), data.get("target")
            self._clear_state(context)
            await self.automation_run_execute(
                update, context, profile, automation_id, target, int(text))
        elif state == "team_new_name":
            if not (1 <= len(text) <= 60):
                await self._reply(update, context, "❌ Nama 1-60 karakter. Masukkan lagi:", _cancel_keyboard())
                return
            try:
                ws = await self.repo.create_workspace(profile["id"], text)
            except QuotaExceeded:
                self._clear_state(context)
                await self._reply(update, context, "⚠️ Workspace belum bisa dibuat. Coba lagi sebentar lagi.", _back_keyboard())
                return
            except ValueError as exc:
                await self._reply(update, context, f"❌ {exc}", _cancel_keyboard())
                return
            self._clear_state(context)
            await self._reply(
                update, context,
                f"🧑‍🤝‍🧑 Workspace {ws.get('name')} dibuat.\n"
                f"Kode undangan: {ws.get('invite_code')}\n"
                "Bagikan kode ini ke anggota timmu.",
                InlineKeyboardMarkup([[InlineKeyboardButton(
                    "🧑‍🤝‍🧑 Buka Workspace", callback_data=f"pro:team_ws:{ws['id']}")]]),
            )
        elif state == "team_join_code":
            try:
                ws = await self.repo.join_workspace(profile["id"], text.strip())
            except QuotaExceeded:
                ws = None
            self._clear_state(context)
            if not ws:
                await self._reply(update, context, "❌ Kode undangan salah.", _back_keyboard())
                return
            await self._reply(
                update, context,
                f"✅ Bergabung ke workspace {ws.get('name')}.",
                InlineKeyboardMarkup([[InlineKeyboardButton(
                    "🧑‍🤝‍🧑 Buka Workspace", callback_data=f"pro:team_ws:{ws['id']}")]]),
            )
        elif state == "team_run_target":
            target = text.lstrip("@") if not re.fullmatch(r"-?\d+", text) else text
            if not re.fullmatch(r"[A-Za-z0-9_]{3,64}|-?\d+", target):
                await self._reply(update, context, "❌ Target tidak valid:", _cancel_keyboard())
                return
            self._set_state(context, "team_run_loop",
                            automation_id=data.get("automation_id"), target=target)
            await self._reply(update, context, "🔁 Berapa kali loop? (1-100)", _cancel_keyboard())
        elif state == "team_run_loop":
            if not text.isdigit() or not (1 <= int(text) <= 100):
                await self._reply(update, context, "❌ Loop harus 1-100:", _cancel_keyboard())
                return
            automation_id, target = data.get("automation_id"), data.get("target")
            self._clear_state(context)
            await self.shared_run_execute(
                update, context, profile, automation_id, target, int(text))
        elif state == "sch_value":
            mode = data.get("mode")
            valid = (bool(re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", text)) if mode == "daily"
                     else text.isdigit() and 60 <= int(text) <= 30 * 24 * 3600)
            if not valid:
                await self._reply(update, context,
                                  "❌ Format salah. " + ("HH:MM contoh 09:30:" if mode == "daily"
                                                          else "Interval min 60 detik:"),
                                  _cancel_keyboard())
                return
            self._set_state(context, "sch_target", automation_id=data.get("automation_id"),
                            mode=mode, value=text if mode == "daily" else int(text))
            await self._reply(update, context, "🎯 Target jadwal (@username/chat ID):",
                              _cancel_keyboard())
        elif state == "sch_target":
            target = text.lstrip("@") if not re.fullmatch(r"-?\d+", text) else text
            if not re.fullmatch(r"[A-Za-z0-9_]{3,64}|-?\d+", target):
                await self._reply(update, context, "❌ Target tidak valid:", _cancel_keyboard())
                return
            try:
                await self.repo.create_schedule(
                    profile["id"], data.get("automation_id"), data.get("mode"),
                    data.get("value"), target)
            except QuotaExceeded:
                self._clear_state(context)
                await self._reply(update, context, "⚠️ Jadwal belum bisa disimpan. Coba lagi sebentar lagi.", _back_keyboard())
                return
            except ValueError as exc:
                self._clear_state(context)
                await self._reply(update, context, f"❌ {exc}", _back_keyboard())
                return
            self._clear_state(context)
            await self.schedule_menu(update, context)
        elif state == "otp_api_id":
            if not text.isdigit() or len(text) < 5:
                await self._reply(update, context, "❌ API ID harus angka. Masukkan lagi:", _cancel_keyboard())
                return
            self._set_state(context, "otp_api_hash", api_id=text)
            await self._reply(update, context, "Langkah 2/4 — masukkan API Hash:", _cancel_keyboard())
        elif state == "otp_api_hash":
            await self._delete_sensitive(message)
            if len(text) < 16:
                await self._reply(update, context, "❌ API Hash tidak valid. Masukkan lagi:", _cancel_keyboard())
                return
            self._set_state(context, "otp_phone", api_id=data["api_id"], api_hash=text)
            await self._reply(update, context,
                              "Langkah 3/4 — nomor telepon akunmu (+62...):", _cancel_keyboard())
        elif state == "otp_phone":
            digits = re.sub(r"\D", "", text)
            if not (7 <= len(digits) <= 15):
                await self._reply(update, context, "❌ Nomor tidak valid (+62...):", _cancel_keyboard())
                return
            phone = _phone_from_input(text)
            if otp_login is None:
                self._clear_state(context)
                await self._reply(update, context, "❌ Login OTP belum tersedia.", _back_keyboard())
                return
            try:
                sent = await otp_login.request_code(data["api_id"], data["api_hash"], phone)
            except Exception as exc:
                logger.warning("request_code gagal", exc_info=True)
                self._clear_state(context)
                wait = getattr(exc, "seconds", None) or getattr(exc, "wait", None)
                if type(exc).__name__ == "FloodWaitError" and wait:
                    msg = (f"⌛ Telegram membatasi permintaan kode. "
                           f"Tunggu ±{int(wait)} detik lalu coba lagi.")
                elif type(exc).__name__ in ("PhoneNumberInvalidError",
                                            "PhoneNumberBannedError"):
                    msg = "❌ Nomor tidak valid/diblokir Telegram."
                elif type(exc).__name__ in ("ApiIdInvalidError",
                                            "ApiIdPublishedFloodError"):
                    msg = "❌ API ID/Hash tidak valid."
                else:
                    msg = "❌ Gagal mengirim kode OTP. Periksa nomor/API, coba lagi."
                await self._reply(update, context, msg, _back_keyboard())
                return
            session = otp_login.OtpLoginSession()
            try:
                session.start(data["api_id"], data["api_hash"], phone)
                session.set_code_hash(sent["phone_code_hash"], sent["session_string"])
            except Exception:
                pass
            self._set_state(context, "otp_code", api_id=data["api_id"],
                            api_hash=data["api_hash"], phone=phone,
                            phone_code_hash=sent["phone_code_hash"],
                            session_string=sent["session_string"], otp_session=session)
            await self._reply(
                update, context,
                "Langkah 4/4 — kode OTP terkirim ke Telegram akunmu. "
                "Masukkan kodenya (pesanmu langsung dihapus):",
                _cancel_keyboard(),
            )
        elif state == "otp_code":
            await self._delete_sensitive(message)
            code = re.sub(r"\D", "", text)
            if not code:
                await self._reply(update, context,
                                  "❌ Masukkan kode OTP (angka):",
                                  _cancel_keyboard())
                return
            session = data.get("otp_session")
            if session is not None and getattr(session, "expired", lambda: False)():
                self._clear_state(context)
                await self._reply(update, context, "⌛ Sesi login kedaluwarsa. Ulangi dari Akun Saya.", _back_keyboard())
                return
            try:
                result = await otp_login.confirm_code(
                    data["api_id"], data["api_hash"], data["phone"], code,
                    data["phone_code_hash"], data["session_string"])
            except Exception:
                # Gangguan jaringan/FloodWait bukan kode salah: jangan
                # hitung percobaan, user boleh coba lagi.
                logger.warning("confirm_code gangguan", exc_info=True)
                await self._reply(update, context,
                                  "⚠️ Gangguan koneksi saat verifikasi. "
                                  "Masukkan kode lagi:",
                                  _cancel_keyboard())
                return
            status = result.get("status")
            if status == "ok":
                await self._otp_save_account(update, context, profile, data, result)
            elif status == "need_password":
                self._set_state(context, "otp_password", api_id=data["api_id"],
                                api_hash=data["api_hash"], phone=data["phone"],
                                session_string=result.get("session_string") or data["session_string"],
                                otp_session=session)
                await self._reply(update, context,
                                  "🔐 Akun memakai 2FA. Masukkan password Telegram. "
                                  "⚠️ Password yang berhasil akan disimpan "
                                  "PLAINTEXT di database session; pesanmu "
                                  "langsung dihapus:",
                                  _cancel_keyboard())
            elif status == "expired":
                self._clear_state(context)
                await self._reply(update, context, "⌛ Kode kedaluwarsa. Ulangi login OTP.", _back_keyboard())
            else:
                attempts = data.get("attempts", 0) + 1
                if attempts >= 3:
                    self._clear_state(context)
                    await self._reply(update, context,
                                      "❌ Kode salah 3×. Sesi dibatalkan demi keamanan.",
                                      _back_keyboard())
                    return
                self._set_state(context, "otp_code", **{**data, "attempts": attempts})
                await self._reply(update, context,
                                  f"❌ Kode salah ({attempts}/3). Masukkan lagi:",
                                  _cancel_keyboard())
        elif state == "otp_password":
            await self._delete_sensitive(message)
            session = data.get("otp_session")
            if session is not None and getattr(session, "expired", lambda: False)():
                self._clear_state(context)
                await self._reply(update, context, "⌛ Sesi login kedaluwarsa. Ulangi dari Akun Saya.", _back_keyboard())
                return
            if not text:
                await self._reply(update, context,
                                  "❌ Masukkan password 2FA:", _cancel_keyboard())
                return
            try:
                result = await otp_login.confirm_password(
                    data["api_id"], data["api_hash"], text, data["session_string"])
            except Exception:
                logger.warning("confirm_password gangguan", exc_info=True)
                await self._reply(update, context,
                                  "⚠️ Gangguan koneksi saat verifikasi. "
                                  "Masukkan password lagi:",
                                  _cancel_keyboard())
                return
            if result.get("status") == "ok":
                await self._otp_save_account(update, context, profile, data, result,
                                             password_2fa=text)
            else:
                attempts = data.get("attempts", 0) + 1
                if attempts >= 3:
                    self._clear_state(context)
                    await self._reply(update, context,
                                      "❌ Password salah 3×. Sesi dibatalkan demi keamanan.",
                                      _back_keyboard())
                    return
                self._set_state(context, "otp_password", **{**data, "attempts": attempts})
                await self._reply(update, context,
                                  f"❌ Password salah ({attempts}/3). Masukkan lagi:",
                                  _cancel_keyboard())
        elif state == "tpl_name":
            if not (1 <= len(text) <= 60):
                await self._reply(update, context, "❌ Nama 1-60 karakter:", _cancel_keyboard())
                return
            self._set_state(context, "tpl_body", name=text)
            await self._reply(update, context,
                              "📝 Isi template. Variabel: {nama} {username} "
                              "{tanggal} {waktu} {target}", _cancel_keyboard())
        elif state == "tpl_body":
            if not text:
                await self._reply(update, context, "❌ Isi kosong:", _cancel_keyboard())
                return
            tpl = await self._repo_maybe("create_template", profile["id"],
                                         data.get("name"), text, default=None)
            self._clear_state(context)
            await self._reply(update, context,
                              f"📝 Template tersimpan: {data.get('name')}" if tpl
                              else "⚠️ Template gagal disimpan.", _back_keyboard())
        elif state == "grp_name":
            if not (1 <= len(text) <= 60):
                await self._reply(update, context, "❌ Nama 1-60 karakter:", _cancel_keyboard())
                return
            grp = await self._repo_maybe("create_account_group", profile["id"], text,
                                         default=None)
            self._clear_state(context)
            await self._reply(update, context,
                              f"🗂 Grup dibuat: {text}" if grp else "⚠️ Grup gagal dibuat.",
                              _back_keyboard())
        elif state == "fav_new":
            raw_target, _, label = text.partition("|")
            target = raw_target.strip().lstrip("@")
            if not re.fullmatch(r"[A-Za-z0-9_]{3,64}|-?\d+", target):
                await self._reply(update, context, "❌ Target tidak valid:", _cancel_keyboard())
                return
            fav = await self._repo_maybe("add_favorite_target", profile["id"], target,
                                         label.strip(), default=None)
            self._clear_state(context)
            await self._reply(update, context,
                              f"⭐ Target favorit ditambah: {target}" if fav
                              else "⚠️ Gagal menambah target.", _back_keyboard())
        elif state == "apitoken_name":
            if not (1 <= len(text) <= 60):
                await self._reply(update, context, "❌ Nama 1-60 karakter:", _cancel_keyboard())
                return
            created = await self._repo_maybe("create_api_token", profile["id"], text,
                                             default=None)
            self._clear_state(context)
            if not created or not created.get("token"):
                await self._reply(update, context, "⚠️ Token gagal dibuat.", _back_keyboard())
                return
            await self._reply(
                update, context,
                "🔑 API Token dibuat. Simpan sekarang — hanya ditampilkan SEKALI:\n\n"
                f"{created['token']}\n\n"
                "Pakai header X-API-Token. Jangan bagikan ke siapa pun.",
                _back_keyboard())
        elif state == "admin_broadcast_text":
            if not self._is_owner(update):
                self._clear_state(context)
                await self._reply(update, context, "⛔ Tidak berwenang.", _back_keyboard())
                return
            if not text:
                await self._reply(update, context, "❌ Pesan kosong:", _cancel_keyboard())
                return
            self._set_state(context, "admin_broadcast_confirm", text=text)
            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton("📣 Ya, broadcast",
                                      callback_data="pro:admin_broadcast_ok"),
                 InlineKeyboardButton("❌ Batal", callback_data="pro:admin")],
            ])
            await self._reply(update, context,
                              f"📣 Konfirmasi broadcast ke semua user:\n\n{text[:1000]}",
                              keyboard)
        elif state == "admin_maint_msg":
            if not self._is_owner(update):
                self._clear_state(context)
                return
            await self._repo_maybe("set_platform_setting", "maintenance_message", text)
            await self._audit(update, "maintenance_message", "set")
            self._clear_state(context)
            await self.admin_maintenance_menu(update, context)
        elif state == "admin_welcome_text":
            if not self._is_owner(update):
                self._clear_state(context)
                return
            await self._repo_maybe("set_platform_setting", "welcome_message",
                                   "" if text == "-" else text)
            await self._audit(update, "welcome_message", "set")
            self._clear_state(context)
            await self._reply(update, context, "👋 Pesan sambutan diperbarui.",
                              self._admin_back_keyboard())
        elif state == "admin_mig_confirm":
            backup = data.get("backup")
            self._clear_state(context)
            if not self._is_owner(update):
                await self._reply(update, context, "⛔ Tidak berwenang.",
                                  _back_keyboard())
                return
            if text != "MIGRASI":
                await self._audit(update, "restore_cancel", "server")
                await self._reply(update, context,
                                  "♻️ Restore dibatalkan (konfirmasi tidak cocok).",
                                  self._admin_back_keyboard())
                return
            await self.admin_migration_restore_execute(update, context, backup)
        elif state == "admin_goal_amount":
            if not self._is_owner(update):
                self._clear_state(context)
                return
            amount = int(re.sub(r"\D", "", text) or 0)
            if amount <= 0:
                await self._reply(update, context, "❌ Nominal tidak valid:", _cancel_keyboard())
                return
            await self._repo_maybe("set_platform_setting", "donation_target_idr", amount)
            await self._audit(update, "donation_target", str(amount))
            self._clear_state(context)
            await self._reply(update, context,
                              f"🎯 Target donasi diatur Rp{amount:,}.",
                              self._admin_back_keyboard())
        else:
            self._clear_state(context)
            await self._reply(update, context, await self._dashboard_text(profile), self._main_kb(update))

    @staticmethod
    async def _delete_sensitive(message):
        try:
            await message.delete()
        except Exception:
            pass


def build_pro_application(config, repo, vault):
    """Bangun PTB Application TeleKu Pro (polling di main_pro.py)."""
    token = _cfg(config, "bot_token", "token", "telegram_bot_token")
    if not token:
        raise ValueError("bot token kosong di config")
    handlers = ProHandlers(config, repo, vault)
    app = ApplicationBuilder().token(str(token)).build()
    app.bot_data["pro_config"] = config
    app.bot_data["pro_repo"] = repo
    app.bot_data["pro_vault"] = vault
    app.bot_data["pro_handlers"] = handlers
    app.add_handler(TypeHandler(Update, handlers.guard), group=-2)
    app.add_handler(CommandHandler("start", handlers.start))
    app.add_handler(CommandHandler("help", handlers.help))
    app.add_handler(CommandHandler("batal", handlers.cancel))
    app.add_handler(CommandHandler("donasi_pending", handlers.donations_pending))
    app.add_handler(CommandHandler("admin", handlers.admin_panel))
    app.add_handler(CallbackQueryHandler(handlers.callback, pattern=r"^pro:"))
    app.add_handler(MessageHandler(filters.Document.ALL, handlers.document_input))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handlers.text_input))
    return app
