from __future__ import annotations
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, KeyboardButton
from .config import (
    MAIN_MENU_BUTTONS as _CONF_MAIN_MENU_BUTTONS,
    SUBMENU_KIRIM as _CONF_SUBMENU_KIRIM,
    SUBMENU_AKUN as _CONF_SUBMENU_AKUN,
    SUBMENU_EXPORT,
    SUBMENU_SETTINGS,
    SUBMENU_AUTOMATION,
    SUBMENU_SCHEDULE,
    SCH_MODE_BUTTONS,
    AUTO_STEP_MENU_BUTTONS,
    AUTO_LOOP_BUTTONS,
    AUTO_RUN_AKUN_SCOPE_BUTTONS,
    CANCEL_BUTTON,
    AKUN_SCOPE_BUTTONS,
    CANCEL_REPEAT_BUTTONS,
    CANCEL_SENDING_BUTTONS,
    SETTINGS_MENU_BUTTONS as _CONF_SETTINGS_MENU_BUTTONS,
    RESET_STATUS_BUTTONS as _CONF_RESET_STATUS_BUTTONS,
    SELESAI_BUTTONS as _CONF_SELESAI_BUTTONS,
    CONFIRM_BUTTONS as _CONF_CONFIRM_BUTTONS,
    DEFAULT_SETTINGS as _CONF_DEFAULT_SETTINGS,
)

# Constants for backward compatibility
MAIN_MENU_BUTTONS = [
    ["📨 Kirim Pesan", "👤 Kelola Akun"],
    ["👥 Gabung Grup", "📦 Import & Export"],
    ["🤖 Automation", "🛠️ Tools & Pengaturan"],
    ["❓ Bantuan"]
]
SUBMENU_KIRIM = [["⚡ Kirim Cepat", "📤 Kirim Pesan"], ["📄 Kirim File TXT"], ["🔐 Ambil Pesan OTP", "🔁 Ulangi Aksi Terakhir"], ["🔙 Kembali"]]
SUBMENU_AKUN = []
CONFIRM_BUTTONS = [["✅ Ya, lanjutkan"], ["🔙 Kembali ke Menu Utama"]]
SELESAI_BUTTONS = [["🔀 Acak & Kirim Ulang"], ["🔙 Kembali ke Menu Utama"]]

SETTINGS_MENU_BUTTONS = [
    ["1️⃣ Default OTP", "2️⃣ Delay Kirim Pesan"],
    ["3️⃣ Delay Join Grup", "4️⃣ Interval Progres"],
    ["5️⃣ Batch Paralel"],
    ["6️⃣ Auto: Batch Paralel", "7️⃣ Auto: Delay antar Akun"],
    ["🔙 Kembali ke Menu Utama"],
]

RESET_STATUS_BUTTONS = [
    ["1️⃣ Reset Semua"],
    ["2️⃣ Timeout & Flood", "3️⃣ Dibatasi"],
    ["4️⃣ Expired", "5️⃣ Terblokir"],
    ["6️⃣ Nomor Tertentu"],
    ["🔙 Kembali ke Menu Utama"],
]

DEFAULT_SETTINGS = {
    "otp_default": 5,
    "kirim_delay": 2,
    "join_delay": 3,
    "progress_step": 5,
    "parallel_batch": 3,
    "auto_parallel_batch": 0,
    "auto_account_delay": 0,
}

def _make_keyboard(buttons):
    """Helper fallback converting 2D string matrix to InlineKeyboardMarkup."""
    rows = []
    for row in buttons:
        btn_row = []
        for text in row:
            if "Kembali" in text or "Batal" in text:
                cb = "sub_back_main"
            else:
                cb = f"menu_opt:{text}"
            btn_row.append(InlineKeyboardButton(text, callback_data=cb))
        rows.append(btn_row)
    return InlineKeyboardMarkup(rows)

def get_categories_inline_keyboard():
    """Membuat keyboard inline untuk kategori menu utama."""
    keyboard = [
        [InlineKeyboardButton("📨 Kirim Pesan", callback_data="cat_kirim"),
         InlineKeyboardButton("👤 Kelola Akun", callback_data="cat_akun")],
        [InlineKeyboardButton("👥 Gabung Grup", callback_data="cat_join"),
         InlineKeyboardButton("📦 Import & Export", callback_data="cat_export")],
        [InlineKeyboardButton("🤖 Automation", callback_data="cat_automation"),
         InlineKeyboardButton("🛠️ Tools & Pengaturan", callback_data="cat_settings")],
        [InlineKeyboardButton("❓ Bantuan", callback_data="cat_help")]
    ]
    return InlineKeyboardMarkup(keyboard)

def get_main_menu_keyboard():
    """Membuat keyboard utama untuk bot Telegram (Pure Inline)."""
    return get_categories_inline_keyboard()

def get_submenu_kirim_inline_keyboard():
    keyboard = [
        [InlineKeyboardButton("⚡ Kirim Cepat", callback_data="sub_kirim_cepat"),
         InlineKeyboardButton("📤 Kirim Pesan", callback_data="sub_kirim_pesan")],
        [InlineKeyboardButton("📄 Kirim File TXT", callback_data="sub_kirim_file")],
        [InlineKeyboardButton("🔐 Ambil Pesan OTP", callback_data="sub_kirim_otp"),
         InlineKeyboardButton("🔁 Ulangi Aksi Terakhir", callback_data="sub_kirim_repeat")],
        [InlineKeyboardButton("🔙 Kembali", callback_data="sub_back_main")]
    ]
    return InlineKeyboardMarkup(keyboard)

def get_submenu_kirim_keyboard():
    return get_submenu_kirim_inline_keyboard()

def get_submenu_akun_inline_keyboard():
    keyboard = [
        [InlineKeyboardButton("➕ Tambah Akun Login", callback_data="sub_akun_add_login"),
         InlineKeyboardButton("➕ Tambah Akun Manual", callback_data="sub_akun_add_manual")],
        [InlineKeyboardButton("📋 Lihat Semua Akun", callback_data="sub_akun_list"),
         InlineKeyboardButton("ℹ️ Info Akun", callback_data="sub_akun_info")],
        [InlineKeyboardButton("📊 Status Akun", callback_data="sub_akun_status"),
         InlineKeyboardButton("🧪 Test Akun", callback_data="sub_akun_test")],
        [InlineKeyboardButton("🗑️ Hapus Akun", callback_data="sub_akun_delete"),
         InlineKeyboardButton("🔄 Reset Status", callback_data="sub_akun_reset")],
        [InlineKeyboardButton("🏷️ Kelola Tag", callback_data="sub_akun_tags"),
         InlineKeyboardButton("🔎 Cari Akun", callback_data="sub_akun_search")],
        [InlineKeyboardButton("🔙 Kembali", callback_data="sub_back_main")]
    ]
    return InlineKeyboardMarkup(keyboard)

def get_submenu_akun_keyboard():
    return get_submenu_akun_inline_keyboard()

def get_submenu_export_inline_keyboard():
    keyboard = [
        [InlineKeyboardButton("📥 Export JSON", callback_data="sub_export_json"),
         InlineKeyboardButton("🧾 Export Ringkasan", callback_data="sub_export_ringkasan")],
        [InlineKeyboardButton("⬆️ Import JSON", callback_data="sub_import_json")],
        [InlineKeyboardButton("🔙 Kembali", callback_data="sub_back_main")]
    ]
    return InlineKeyboardMarkup(keyboard)

def get_submenu_export_keyboard():
    return get_submenu_export_inline_keyboard()

def get_submenu_settings_inline_keyboard():
    keyboard = [
        [InlineKeyboardButton("⚙️ Pengaturan", callback_data="sub_settings_opt"),
         InlineKeyboardButton("🔍 Test Database", callback_data="sub_settings_testdb")],
        [InlineKeyboardButton("🔘 Ambil ID Button", callback_data="sub_settings_btnid")],
        [InlineKeyboardButton("🔙 Kembali", callback_data="sub_back_main")]
    ]
    return InlineKeyboardMarkup(keyboard)

def get_submenu_settings_keyboard():
    return get_submenu_settings_inline_keyboard()

def get_submenu_automation_inline_keyboard():
    keyboard = [
        [InlineKeyboardButton("➕ Buat Automation", callback_data="sub_auto_create"),
         InlineKeyboardButton("📋 Daftar Automation", callback_data="sub_auto_list")],
        [InlineKeyboardButton("▶️ Jalankan Automation", callback_data="sub_auto_run"),
         InlineKeyboardButton("⏹️ Stop Automation", callback_data="sub_auto_stop")],
        [InlineKeyboardButton("🗑️ Hapus Automation", callback_data="sub_auto_delete"),
         InlineKeyboardButton("📅 Jadwal", callback_data="sub_auto_schedule")],
        [InlineKeyboardButton("🔙 Kembali", callback_data="sub_back_main")]
    ]
    return InlineKeyboardMarkup(keyboard)

def get_submenu_automation_keyboard():
    return get_submenu_automation_inline_keyboard()

def get_submenu_schedule_inline_keyboard():
    keyboard = [
        [InlineKeyboardButton("➕ Buat Jadwal", callback_data="sub_sch_create"),
         InlineKeyboardButton("📋 Daftar Jadwal", callback_data="sub_sch_list")],
        [InlineKeyboardButton("🔀 Toggle ON/OFF", callback_data="sub_sch_toggle"),
         InlineKeyboardButton("🗑️ Hapus Jadwal", callback_data="sub_sch_delete")],
        [InlineKeyboardButton("🔙 Kembali", callback_data="sub_back_automation")]
    ]
    return InlineKeyboardMarkup(keyboard)

def get_submenu_schedule_keyboard():
    return get_submenu_schedule_inline_keyboard()

def get_paginated_accounts_keyboard(akun_list, action, page=0, limit=5, show_search=True):
    """Membuat keyboard inline dengan paginasi + tombol cari untuk daftar akun."""
    total = len(akun_list)
    start_idx = page * limit
    end_idx = min(start_idx + limit, total)
    
    page_akun = akun_list[start_idx:end_idx]
    
    buttons = []
    for idx, akun in enumerate(page_akun, start_idx + 1):
        nomor = akun.get("nomor_telepon", "N/A")
        name = akun.get("name", "N/A")
        status = akun.get("status", "aktif")
        
        status_icon = "🟢" if status == "aktif" else "🔴" if status in ("terblokir", "expired") else "🟡"
        label = f"{status_icon} {idx}. {nomor} ({name[:12]})"
        buttons.append([InlineKeyboardButton(label, callback_data=f"acc_act:{action}:{nomor}")])
        
    nav_buttons = []
    if page > 0:
        nav_buttons.append(InlineKeyboardButton("◀️ Prev", callback_data=f"acc_page:{action}:{page-1}"))
    
    total_pages = (total + limit - 1) // limit if total > 0 else 1
    if total_pages > 1:
        nav_buttons.append(InlineKeyboardButton(f"📄 {page+1}/{total_pages}", callback_data="acc_page_nop"))
        
    if end_idx < total:
        nav_buttons.append(InlineKeyboardButton("Next ▶️", callback_data=f"acc_page:{action}:{page+1}"))
        
    if nav_buttons:
        buttons.append(nav_buttons)

    if show_search:
        buttons.append([
            InlineKeyboardButton("🔎 Cari Akun", callback_data=f"acc_search:{action}"),
        ])

    back_callback = "sub_back_main"
    back_label = "🔙 Kembali ke Menu Utama"
    
    if action == "otp":
        back_callback = "sub_back_kirim"
        back_label = "🔙 Kembali ke Menu Kirim"
    elif action in ("list", "info", "test", "delete", "tags"):
        back_callback = "sub_back_akun"
        back_label = "🔙 Kembali ke Kelola Akun"
    elif action == "btnid":
        back_callback = "sub_back_settings"
        back_label = "🔙 Kembali ke Pengaturan"
        
    buttons.append([InlineKeyboardButton(back_label, callback_data=back_callback)])
    return InlineKeyboardMarkup(buttons)

def get_cancel_keyboard():
    """Membuat keyboard inline dengan tombol cancel / kembali ke menu utama."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔙 Kembali ke Menu Utama", callback_data="sub_back_main")]
    ])

def get_confirm_keyboard():
    """Membuat keyboard inline untuk konfirmasi."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Ya, lanjutkan", callback_data="menu_opt:ya")],
        [InlineKeyboardButton("🔙 Kembali ke Menu Utama", callback_data="sub_back_main")]
    ])

def get_selesai_keyboard():
    """Membuat keyboard inline untuk selesai pengiriman."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔀 Acak & Kirim Ulang", callback_data="menu_opt:acak")],
        [InlineKeyboardButton("🔙 Kembali ke Menu Utama", callback_data="sub_back_main")]
    ])

def get_cancel_repeat_keyboard():
    """Membuat keyboard inline untuk repeat."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔙 Kembali ke Menu Utama", callback_data="sub_back_main")]
    ])

def get_cancel_sending_keyboard():
    """Membuat keyboard inline untuk pembatalan pengiriman."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔙 Batal Kirim", callback_data="sub_back_kirim")],
        [InlineKeyboardButton("🔙 Kembali ke Menu Utama", callback_data="sub_back_main")]
    ])

def get_sch_mode_keyboard():
    """Membuat keyboard inline untuk mode jadwal."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⏱️ Interval (detik)", callback_data="menu_opt:interval")],
        [InlineKeyboardButton("📅 Harian (jam tertentu)", callback_data="menu_opt:daily")],
        [InlineKeyboardButton("🔙 Kembali ke Menu Utama", callback_data="sub_back_main")]
    ])

def get_auto_step_menu_keyboard():
    """Membuat keyboard inline untuk pemilihan tipe step automation."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✉️ Kirim Pesan", callback_data="menu_opt:send_text"),
         InlineKeyboardButton("🔘 Klik Button Inline", callback_data="menu_opt:click_inline")],
        [InlineKeyboardButton("⏱️ Delay", callback_data="menu_opt:delay"),
         InlineKeyboardButton("🔄 Loop Langkah", callback_data="menu_opt:loop")],
        [InlineKeyboardButton("💾 Simpan Automation", callback_data="menu_opt:save")],
        [InlineKeyboardButton("🔙 Kembali ke Menu Utama", callback_data="sub_back_main")]
    ])

def get_auto_loop_keyboard():
    """Membuat keyboard inline untuk jumlah perulangan automation."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("1x (Tanpa Loop)", callback_data="menu_opt:loop_1"),
         InlineKeyboardButton("3x", callback_data="menu_opt:loop_3")],
        [InlineKeyboardButton("5x", callback_data="menu_opt:loop_5"),
         InlineKeyboardButton("10x", callback_data="menu_opt:loop_10")],
        [InlineKeyboardButton("🔙 Kembali ke Menu Utama", callback_data="sub_back_main")]
    ])

def get_auto_run_akun_scope_keyboard():
    """Membuat keyboard inline untuk scope akun saat run automation."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📋 Semua Akun", callback_data="menu_opt:all"),
         InlineKeyboardButton("🔢 Jumlah Tertentu", callback_data="menu_opt:count")],
        [InlineKeyboardButton("🏷️ Berdasarkan Tag", callback_data="menu_opt:tag")],
        [InlineKeyboardButton("🔙 Kembali ke Menu Utama", callback_data="sub_back_main")]
    ])

def get_akun_scope_keyboard():
    """Membuat keyboard inline untuk scope akun."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📋 Semua Akun", callback_data="menu_opt:all"),
         InlineKeyboardButton("🔢 Jumlah Tertentu", callback_data="menu_opt:count")],
        [InlineKeyboardButton("🏷️ Berdasarkan Tag", callback_data="menu_opt:tag")],
        [InlineKeyboardButton("🔙 Kembali ke Menu Utama", callback_data="sub_back_main")]
    ])

def get_settings_menu_keyboard():
    """Membuat keyboard inline untuk menu pengaturan."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("1️⃣ Default OTP", callback_data="menu_opt:1"),
         InlineKeyboardButton("2️⃣ Delay Kirim Pesan", callback_data="menu_opt:2")],
        [InlineKeyboardButton("3️⃣ Delay Join Grup", callback_data="menu_opt:3"),
         InlineKeyboardButton("4️⃣ Interval Progres", callback_data="menu_opt:4")],
        [InlineKeyboardButton("5️⃣ Batch Paralel", callback_data="menu_opt:5")],
        [InlineKeyboardButton("6️⃣ Auto: Batch Paralel", callback_data="menu_opt:6"),
         InlineKeyboardButton("7️⃣ Auto: Delay antar Akun", callback_data="menu_opt:7")],
        [InlineKeyboardButton("🔙 Kembali ke Menu Utama", callback_data="sub_back_main")]
    ])

def get_reset_status_keyboard():
    """Membuat keyboard inline untuk reset status akun."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("1️⃣ Reset Semua", callback_data="menu_opt:1")],
        [InlineKeyboardButton("2️⃣ Timeout & Flood", callback_data="menu_opt:2"),
         InlineKeyboardButton("3️⃣ Dibatasi", callback_data="menu_opt:3")],
        [InlineKeyboardButton("4️⃣ Expired", callback_data="menu_opt:4"),
         InlineKeyboardButton("5️⃣ Terblokir", callback_data="menu_opt:5")],
        [InlineKeyboardButton("6️⃣ Nomor Tertentu", callback_data="menu_opt:6")],
        [InlineKeyboardButton("🔙 Kembali ke Menu Utama", callback_data="sub_back_main")]
    ])

def get_automation_list_keyboard(items, action_prefix="aut_view"):
    """Membuat inline keyboard untuk daftar script automation."""
    buttons = []
    for a in items:
        name = a.get("name", "Unnamed")
        id_ = a.get("id", "")
        steps_count = len(a.get("steps", []))
        label = f"🤖 {name} ({steps_count} step)"
        buttons.append([InlineKeyboardButton(label, callback_data=f"{action_prefix}:{id_}")])
        
    if action_prefix == "aut_view":
        buttons.append([
            InlineKeyboardButton("➕ Buat Baru", callback_data="sub_auto_create"),
            InlineKeyboardButton("📅 Jadwal", callback_data="sub_auto_schedule")
        ])
    buttons.append([InlineKeyboardButton("🔙 Kembali ke Menu", callback_data="sub_back_automation")])
    return InlineKeyboardMarkup(buttons)
