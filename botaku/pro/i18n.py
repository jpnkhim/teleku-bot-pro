"""i18n TeleKu Pro Fase 5: Bahasa Indonesia (default) + English.

t(lang, key, **kw) — bahasa tak dikenal jatuh ke Indonesia, kunci yang
belum ada terjemahannya jatuh ke teks Indonesia, kunci tak dikenal
dikembalikan apa adanya. Placeholder {nama} diisi dari kw; yang tidak
diberikan dibiarkan, tidak error.
"""
from __future__ import annotations

import string

SUPPORTED_LANGUAGES = ("id", "en")
DEFAULT_LANGUAGE = "id"

_STRINGS: dict[str, dict[str, str]] = {
    "id": {
        # Menu utama
        "menu_dashboard": "🏠 Dashboard",
        "menu_accounts": "👤 Akun Saya",
        "menu_send": "📨 Kirim Pesan",
        "menu_send_txt": "📄 Kirim File TXT",
        "menu_join": "➕ Gabung Grup",
        "menu_automation": "🤖 Automation",
        "menu_schedule": "⏰ Jadwal",
        "menu_activity": "📋 Aktivitas",
        "menu_team": "🧑‍🤝‍🧑 Tim",
        "menu_templates": "📝 Template",
        "menu_account_groups": "🗂 Grup Akun",
        "menu_favorites": "⭐ Target Favorit",
        "menu_gallery": "🖼 Galeri",
        "menu_referral": "🎁 Referral",
        "menu_donors": "💖 Donatur",
        "menu_donation": "💝 Donasi",
        "menu_language": "🌐 Bahasa",
        "menu_api_token": "🔑 API Token",
        "menu_export_import": "⇅ Export/Import",
        "menu_stats": "📊 Statistik",
        "menu_settings": "⚙️ Pengaturan",
        "menu_help": "❓ Bantuan",
        "menu_admin": "🛠 Admin",
        "menu_webapp": "📱 Dashboard Web",
        "back": "⬅️ Kembali",
        "cancel": "❌ Batal",
        "confirm": "✅ Konfirmasi",
        "delete": "🗑 Hapus",
        "save": "💾 Simpan",
        # Dashboard
        "welcome": "Halo, {nama}! 👋",
        "dashboard_title": "🏠 Dashboard",
        "dashboard_accounts": "👤 Akun: {total}",
        "dashboard_active": "✅ Aktif: {count}",
        "dashboard_problem": "⚠️ Bermasalah: {count}",
        "dashboard_sent_today": "📨 Terkirim hari ini: {count}",
        "dashboard_joined_today": "➕ Gabung hari ini: {count}",
        "dashboard_unlimited": "Semua fitur gratis, tanpa limit.",
        "dashboard_supporter": "⭐ Supporter",
        "dashboard_no_accounts": "Belum ada akun. Tambahkan akun pertamamu di menu Akun Saya.",
        # Bantuan
        "help_title": "❓ Bantuan",
        "help_text": (
            "TeleKu Pro membantumu mengelola banyak akun Telegram sendiri.\n\n"
            "• Akun Saya — tambah akun manual atau via OTP\n"
            "• Kirim Pesan / File TXT — kirim memakai akun aktifmu\n"
            "• Gabung Grup — bergabung ke grup/channel tujuan\n"
            "• Automation & Jadwal — rangkaian aksi otomatis terjadwal\n"
            "• Template, Grup Akun, Target Favorit — biar kerja lebih cepat\n"
            "• Tim & Galeri — berbagi template automation (akun tidak pernah dibagi)\n\n"
            "Semua fitur gratis tanpa limit. Donasi QRIS sukarela untuk biaya server.\n"
            "Ketik /batal untuk membatalkan proses yang sedang berjalan."
        ),
        "language_choose": "Pilih bahasa:",
        "language_set": "Bahasa diatur ke {language}.",
        "maintenance": "🛠 Bot sedang maintenance. Coba lagi nanti ya.",
        "banned": "Akunmu dibatasi. Hubungi admin bila ini keliru.",
        "job_done": "✅ Selesai: {detail}",
        "job_failed": "❌ Gagal: {detail}",
    },
    "en": {
        "menu_dashboard": "🏠 Dashboard",
        "menu_accounts": "👤 My Accounts",
        "menu_send": "📨 Send Message",
        "menu_send_txt": "📄 Send TXT File",
        "menu_join": "➕ Join Groups",
        "menu_automation": "🤖 Automation",
        "menu_schedule": "⏰ Schedules",
        "menu_activity": "📋 Activity",
        "menu_team": "🧑‍🤝‍🧑 Team",
        "menu_templates": "📝 Templates",
        "menu_account_groups": "🗂 Account Groups",
        "menu_favorites": "⭐ Favorite Targets",
        "menu_gallery": "🖼 Gallery",
        "menu_referral": "🎁 Referral",
        "menu_donors": "💖 Donors",
        "menu_donation": "💝 Donate",
        "menu_language": "🌐 Language",
        "menu_api_token": "🔑 API Token",
        "menu_export_import": "⇅ Export/Import",
        "menu_stats": "📊 Statistics",
        "menu_settings": "⚙️ Settings",
        "menu_help": "❓ Help",
        "menu_admin": "🛠 Admin",
        "menu_webapp": "📱 Web Dashboard",
        "back": "⬅️ Back",
        "cancel": "❌ Cancel",
        "confirm": "✅ Confirm",
        "delete": "🗑 Delete",
        "save": "💾 Save",
        "welcome": "Hi, {nama}! 👋",
        "dashboard_title": "🏠 Dashboard",
        "dashboard_accounts": "👤 Accounts: {total}",
        "dashboard_active": "✅ Active: {count}",
        "dashboard_problem": "⚠️ Problem: {count}",
        "dashboard_sent_today": "📨 Sent today: {count}",
        "dashboard_joined_today": "➕ Joined today: {count}",
        "dashboard_unlimited": "All features free, no limits.",
        "dashboard_supporter": "⭐ Supporter",
        "dashboard_no_accounts": "No accounts yet. Add your first account in My Accounts.",
        "help_title": "❓ Help",
        "help_text": (
            "TeleKu Pro helps you manage your own Telegram accounts.\n\n"
            "• My Accounts — add accounts manually or via OTP\n"
            "• Send Message / TXT File — send using your active accounts\n"
            "• Join Groups — join target groups/channels\n"
            "• Automation & Schedules — scheduled automatic action sequences\n"
            "• Templates, Account Groups, Favorite Targets — work faster\n"
            "• Team & Gallery — share automation templates (accounts are never shared)\n\n"
            "All features are free with no limits. Voluntary QRIS donations cover server costs.\n"
            "Type /batal to cancel the current process."
        ),
        "language_choose": "Choose a language:",
        "language_set": "Language set to {language}.",
        "maintenance": "🛠 The bot is under maintenance. Please try again later.",
        "banned": "Your account is restricted. Contact the admin if this is a mistake.",
        "job_done": "✅ Done: {detail}",
        "job_failed": "❌ Failed: {detail}",
    },
}


class _SafeDict(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def normalize_language(lang: str | None) -> str:
    code = str(lang or "").strip().lower().replace("_", "-").split("-")[0]
    return code if code in SUPPORTED_LANGUAGES else DEFAULT_LANGUAGE


def t(lang: str | None, key: str, **kwargs) -> str:
    """Terjemahkan key; fallback bahasa Indonesia, lalu key itu sendiri."""
    code = normalize_language(lang)
    text = _STRINGS.get(code, {}).get(key)
    if text is None:
        text = _STRINGS[DEFAULT_LANGUAGE].get(key, key)
    if kwargs:
        text = string.Formatter().vformat(text, (), _SafeDict(kwargs))
    return text
