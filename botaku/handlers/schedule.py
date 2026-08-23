from __future__ import annotations
from datetime import datetime, timezone
import uuid as _uuid
import asyncio
import logging
from ..keyboards import *
from ..keyboards import _make_keyboard, get_sch_mode_keyboard, get_submenu_schedule_inline_keyboard
from ..database import client, db, collection, log_collection, schedule_collection
from ..telegram_client import *
from ..ux import *
from ..states import *
from ..config import ADMIN_USER_IDS, BOT_TOKEN, MONGO_URL, SCH_VALID_MODES
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes
from .common import *
from ..automation.engine import automation_list, automation_get
from ..automation.scheduler import schedule_save, schedule_list, schedule_delete, schedule_toggle, _parse_hhmm, _sch_ask_target

logger = logging.getLogger("telekubot")

def format_schedule_preview(sch: dict) -> str:
    st = sch.get("schedule_type")
    sv = sch.get("schedule_value")
    en = "🟢 ON" if sch.get("enabled", True) else "🔴 OFF"
    auto_name = sch.get("automation_name") or sch.get("automation_id", "Unknown")
    tgt = sch.get("target", "N/A")
    scope = sch.get("akun_scope", "all")
    if st == "daily":
        mode_str = f"Harian pukul `{sv}` UTC"
    else:
        mode_str = f"Setiap `{sv}` detik"
    return (
        f"{en} *{auto_name}*\n"
        f"   ⏱️ {mode_str}\n"
        f"   🎯 Target: `@{tgt}` | 👥 Scope: `{scope}`\n"
        f"   🕒 Next: `{str(sch.get('next_run_at', 'N/A'))[:19]}`"
    )

async def q_bot_sch_mode(update, context): return await bot_inline_opt_bridge(update, context, bot_sch_mode)
async def q_bot_sch_confirm(update, context): return await bot_inline_opt_bridge(update, context, bot_sch_confirm)
async def q_bot_sch_toggle_pilih(update, context): return await bot_inline_opt_bridge(update, context, bot_sch_toggle_pilih)
async def q_bot_sch_delete_pilih(update, context): return await bot_inline_opt_bridge(update, context, bot_sch_delete_pilih)

async def bot_sch_mulai_buat(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    user_id = update.effective_user.id
    items = automation_list(user_id)
    if not items:
        await bot_send_main_menu(
            update, context,
            "⚠️ Belum ada script automation yang tersimpan.\n"
            "Buat automation terlebih dahulu lewat menu *🤖 Automation ➡️ ➕ Buat Automation*."
        )
        return STATE_MAIN_MENU

    context.user_data["sch_auto_list"] = items
    buttons = []
    for idx, a in enumerate(items, 1):
        name = a.get("name", "Unnamed")
        id_ = a.get("id", "")
        steps_count = len(a.get("steps", []))
        buttons.append([InlineKeyboardButton(f"🤖 {idx}. {name} ({steps_count} step)", callback_data=f"sch_sel_auto:{id_}")])
        
    buttons.append([InlineKeyboardButton("🔙 Kembali ke Jadwal", callback_data="sub_auto_schedule")])
    
    msg_text = "📅 *BUAT JADWAL BARU*\n\nPilih script automation yang akan dijadwalkan:"
    if update.callback_query:
        await safe_edit_query_message(update.callback_query, msg_text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode="Markdown", context=context)
    elif update.message:
        await update.message.reply_text(msg_text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode="Markdown")
        
    return STATE_SCH_PILIH_AUTO

async def bot_sch_pilih_auto(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    pesan = (update.message.text or "").strip() if update.message else ""
    if not pesan and update.callback_query:
        pesan = update.callback_query.data or ""

    if pesan.startswith("🔙") or pesan == "sub_auto_schedule":
        return await handle_cancel(update, context)

    items = context.user_data.get("sch_auto_list", [])
    auto_pilihan = None

    if pesan.startswith("sch_sel_auto:"):
        auto_id = pesan.split(":", 1)[1]
        for a in items:
            if str(a.get("id")) == auto_id:
                auto_pilihan = a
                break
    elif pesan.isdigit():
        idx = int(pesan) - 1
        if 0 <= idx < len(items):
            auto_pilihan = items[idx]

    if not auto_pilihan:
        err = "❌ Pilihan tidak valid. Silakan pilih dari daftar:"
        if update.callback_query:
            await safe_edit_query_message(update.callback_query, err, context=context)
        elif update.message:
            await update.message.reply_text(err)
        return STATE_SCH_PILIH_AUTO

    context.user_data["sch_draft"] = {
        "automation_id": auto_pilihan["id"],
        "automation_name": auto_pilihan.get("name", "Unnamed"),
    }
    
    prompt = (
        f"📅 *JADWALKAN: '{auto_pilihan.get('name')}'*\n\n"
        f"Pilih tipe penjadwalan:\n"
        f"• *Interval*: Dijalankan berulang setiap N detik.\n"
        f"• *Harian*: Dijalankan setiap hari pada jam tertentu (HH:MM UTC)."
    )
    
    if update.callback_query:
        await safe_edit_query_message(update.callback_query, prompt, reply_markup=get_sch_mode_keyboard(), parse_mode="Markdown", context=context)
    elif update.message:
        await update.message.reply_text(prompt, reply_markup=get_sch_mode_keyboard(), parse_mode="Markdown")
        
    return STATE_SCH_MODE

async def bot_sch_mode(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    pesan = (update.message.text or "").strip() if update.message else ""
    if not pesan and update.callback_query:
        pesan = update.callback_query.data or ""

    if pesan.startswith("🔙") or pesan == "sub_back_main":
        return await handle_cancel(update, context)

    mode = None
    if "interval" in pesan.lower():
        mode = "interval"
    elif "daily" in pesan.lower() or "harian" in pesan.lower():
        mode = "daily"

    if mode not in SCH_VALID_MODES:
        err = "❌ Mode tidak valid. Pilih dari tombol di bawah:"
        if update.callback_query:
            await safe_edit_query_message(update.callback_query, err, reply_markup=get_sch_mode_keyboard(), context=context)
        elif update.message:
            await update.message.reply_text(err, reply_markup=get_sch_mode_keyboard())
        return STATE_SCH_MODE

    context.user_data["sch_draft"]["schedule_type"] = mode

    if mode == "interval":
        prompt = (
            "⏱️ *MODE INTERVAL*\n\n"
            "Masukkan interval waktu dalam detik (contoh: `3600` untuk 1 jam, `60` untuk 1 menit, min 10):"
        )
    else:
        prompt = (
            "📅 *MODE HARIAN*\n\n"
            "Masukkan jam eksekusi harian dalam format *HH:MM* UTC (contoh: `08:00` atau `21:30`):"
        )

    if update.callback_query:
        await safe_edit_query_message(update.callback_query, prompt, reply_markup=get_cancel_keyboard(), parse_mode="Markdown", context=context)
    elif update.message:
        await update.message.reply_text(prompt, reply_markup=get_cancel_keyboard(), parse_mode="Markdown")

    return STATE_SCH_TIME_VALUE

async def bot_sch_time_value(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    pesan = (update.message.text or "").strip() if update.message else ""
    if pesan.startswith("🔙"):
        return await handle_cancel(update, context)

    draft = context.user_data.get("sch_draft", {})
    st = draft.get("schedule_type")

    if st == "interval":
        if not pesan.isdigit():
            if update.message: await update.message.reply_text("❌ Harus berupa angka detik (contoh: 300). Coba lagi:", reply_markup=get_cancel_keyboard())
            return STATE_SCH_TIME_VALUE
        val = int(pesan)
        if val < 10:
            if update.message: await update.message.reply_text("❌ Minimal interval adalah 10 detik. Coba lagi:", reply_markup=get_cancel_keyboard())
            return STATE_SCH_TIME_VALUE
        draft["schedule_value"] = str(val)
    elif st == "daily":
        parsed = _parse_hhmm(pesan)
        if not parsed:
            if update.message: await update.message.reply_text("❌ Format waktu salah. Gunakan format HH:MM (contoh: 08:30). Coba lagi:", reply_markup=get_cancel_keyboard())
            return STATE_SCH_TIME_VALUE
        draft["schedule_value"] = parsed

    context.user_data["sch_draft"] = draft
    prompt = (
        "🔀 *JITTER / ACAK WAKTU (Opsional)*\n\n"
        "Masukkan variasi acak (jitter) dalam detik (0-3600).\n"
        "Masukkan `0` untuk tanpa jitter:"
    )
    if update.message:
        await update.message.reply_text(prompt, reply_markup=get_cancel_keyboard(), parse_mode="Markdown")
    return STATE_SCH_JITTER

async def bot_sch_jitter(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    pesan = (update.message.text or "").strip() if update.message else ""
    if pesan.startswith("🔙"):
        return await handle_cancel(update, context)

    if not pesan.isdigit():
        if update.message: await update.message.reply_text("❌ Input harus berupa angka. Masukkan 0 atau detik jitter:", reply_markup=get_cancel_keyboard())
        return STATE_SCH_JITTER

    jitter = int(pesan)
    if jitter < 0 or jitter > 3600:
        if update.message: await update.message.reply_text("❌ Jitter harus antara 0-3600 detik. Coba lagi:", reply_markup=get_cancel_keyboard())
        return STATE_SCH_JITTER

    context.user_data["sch_draft"]["jitter_sec"] = jitter
    return await _sch_ask_target(update, context)

async def bot_sch_target(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    pesan = (update.message.text or "").strip() if update.message else ""
    if pesan.startswith("🔙"):
        return await handle_cancel(update, context)

    target = pesan.lstrip("@")
    if not target:
        if update.message: await update.message.reply_text("❌ Target tidak boleh kosong. Masukkan username tujuan:", reply_markup=get_cancel_keyboard())
        return STATE_SCH_TARGET

    context.user_data["sch_draft"]["target"] = target
    context.user_data["sch_draft"]["akun_scope"] = "all"
    context.user_data["sch_draft"]["akun_value"] = ""

    preview = (
        f"📋 *KONFIRMASI PEMBUATAN JADWAL*\n\n"
        f"🤖 Automation: *{context.user_data['sch_draft'].get('automation_name')}*\n"
        f"⏱️ Tipe: *{context.user_data['sch_draft'].get('schedule_type')}*\n"
        f"🕒 Nilai Waktu: `{context.user_data['sch_draft'].get('schedule_value')}`\n"
        f"🔀 Jitter: `{context.user_data['sch_draft'].get('jitter_sec', 0)}s`\n"
        f"🎯 Target: `@{target}`\n\n"
        f"Simpan jadwal ini sekarang?"
    )
    if update.message:
        await update.message.reply_text(preview, reply_markup=get_confirm_keyboard(), parse_mode="Markdown")
    return STATE_SCH_CONFIRM

async def bot_sch_confirm(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    pesan = (update.message.text or "").strip() if update.message else ""
    if not pesan and update.callback_query:
        pesan = update.callback_query.data or ""

    if pesan.startswith("🔙") or pesan == "sub_back_main":
        return await handle_cancel(update, context)

    draft = context.user_data.get("sch_draft", {})
    user_id = update.effective_user.id
    ok, result = schedule_save(user_id, draft)

    context.user_data.pop("sch_draft", None)
    if ok:
        await bot_send_main_menu(update, context, f"✅ *Jadwal automation '{draft.get('automation_name')}' berhasil disimpan dan aktif!*")
    else:
        await bot_send_main_menu(update, context, f"❌ Gagal simpan jadwal: {result}")
    return STATE_MAIN_MENU

async def bot_sch_daftar(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    user_id = update.effective_user.id
    items = schedule_list(user_id)
    if not items:
        await bot_send_main_menu(update, context, "📋 Belum ada jadwal yang tersimpan.")
        return STATE_MAIN_MENU
    lines = [f"📋 *DAFTAR JADWAL AUTOMATION* (Total: {len(items)})\n"]
    for i, sch in enumerate(items, 1):
        lines.append(f"{i}. {format_schedule_preview(sch)}\n")
    await bot_send_main_menu(update, context, join_lines_truncate(lines))
    return STATE_MAIN_MENU

async def bot_sch_toggle_menu(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    user_id = update.effective_user.id
    items = schedule_list(user_id)
    if not items:
        await bot_send_main_menu(update, context, "📋 Belum ada jadwal untuk di-toggle.")
        return STATE_MAIN_MENU
    context.user_data["sch_toggle_list"] = items
    
    buttons = []
    for i, sch in enumerate(items, 1):
        status = "🟢 ON" if sch.get("enabled", True) else "🔴 OFF"
        name = sch.get("automation_name", "Unnamed")
        id_ = sch.get("id", "")
        buttons.append([InlineKeyboardButton(f"{status} {i}. {name[:16]}", callback_data=f"sch_tog_act:{id_}")])
        
    buttons.append([InlineKeyboardButton("🔙 Kembali ke Jadwal", callback_data="sub_auto_schedule")])
    
    msg_text = "🔀 *TOGGLE ON/OFF JADWAL*\n\nKlik tombol jadwal untuk membalik status ON ↔ OFF:"
    if update.callback_query:
        await safe_edit_query_message(update.callback_query, msg_text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode="Markdown", context=context)
    elif update.message:
        await update.message.reply_text(msg_text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode="Markdown")
        
    return STATE_SCH_TOGGLE_PILIH

async def bot_sch_toggle_pilih(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    pesan = (update.message.text or "").strip() if update.message else ""
    if not pesan and update.callback_query:
        pesan = update.callback_query.data or ""

    if pesan.startswith("🔙") or pesan == "sub_auto_schedule":
        return await handle_cancel(update, context)

    user_id = update.effective_user.id
    items = context.user_data.get("sch_toggle_list") or schedule_list(user_id)
    sch_pilihan = None

    if pesan.startswith("sch_tog_act:"):
        sch_id = pesan.split(":", 1)[1]
        for s in items:
            if str(s.get("id")) == sch_id:
                sch_pilihan = s
                break
    elif pesan.isdigit():
        idx = int(pesan) - 1
        if 0 <= idx < len(items):
            sch_pilihan = items[idx]

    if not sch_pilihan:
        if update.callback_query:
            await safe_edit_query_message(update.callback_query, "❌ Pilihan tidak valid.", context=context)
        return STATE_SCH_TOGGLE_PILIH

    ok, new_val = schedule_toggle(user_id, sch_pilihan["id"])
    if ok:
        status_str = "🟢 ON" if new_val else "🔴 OFF"
        return await bot_sch_toggle_menu(update, context)
    else:
        await bot_send_main_menu(update, context, "❌ Gagal toggle status jadwal.")
        return STATE_MAIN_MENU

async def bot_sch_delete_menu(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    user_id = update.effective_user.id
    items = schedule_list(user_id)
    if not items:
        await bot_send_main_menu(update, context, "📋 Belum ada jadwal untuk dihapus.")
        return STATE_MAIN_MENU
    context.user_data["sch_delete_list"] = items
    
    buttons = []
    for i, sch in enumerate(items, 1):
        status = "🟢" if sch.get("enabled", True) else "🔴"
        name = sch.get("automation_name", "Unnamed")
        id_ = sch.get("id", "")
        buttons.append([InlineKeyboardButton(f"🗑️ {i}. {status} {name[:16]}", callback_data=f"sch_del_conf:{id_}")])
        
    buttons.append([InlineKeyboardButton("🔙 Kembali ke Jadwal", callback_data="sub_auto_schedule")])
    
    msg_text = "🗑️ *HAPUS JADWAL AUTOMATION*\n\nPilih jadwal yang ingin dihapus:"
    if update.callback_query:
        await safe_edit_query_message(update.callback_query, msg_text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode="Markdown", context=context)
    elif update.message:
        await update.message.reply_text(msg_text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode="Markdown")
        
    return STATE_SCH_DELETE_PILIH

async def bot_sch_delete_pilih(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    pesan = (update.message.text or "").strip() if update.message else ""
    if not pesan and update.callback_query:
        pesan = update.callback_query.data or ""

    if pesan.startswith("🔙") or pesan == "sub_auto_schedule":
        return await handle_cancel(update, context)

    user_id = update.effective_user.id
    items = context.user_data.get("sch_delete_list") or schedule_list(user_id)
    sch_pilihan = None

    if pesan.startswith("sch_del_conf:"):
        sch_id = pesan.split(":", 1)[1]
        for s in items:
            if str(s.get("id")) == sch_id:
                sch_pilihan = s
                break
                
        if sch_pilihan:
            prompt = (
                f"⚠️ *KONFIRMASI HAPUS JADWAL*\n\n"
                f"Apakah Anda yakin ingin menghapus jadwal automation *'{sch_pilihan.get('automation_name')}'*?"
            )
            buttons = [
                [InlineKeyboardButton("🔥 Ya, Hapus!", callback_data=f"sch_del_exe:{sch_id}"),
                 InlineKeyboardButton("❌ Batal", callback_data="sub_sch_delete")]
            ]
            if update.callback_query:
                await safe_edit_query_message(update.callback_query, prompt, reply_markup=InlineKeyboardMarkup(buttons), parse_mode="Markdown", context=context)
            return STATE_SCH_DELETE_PILIH

    elif pesan.startswith("sch_del_exe:"):
        sch_id = pesan.split(":", 1)[1]
        ok = schedule_delete(user_id, sch_id)
        if ok:
            msg = "✅ *Jadwal automation berhasil dihapus!*"
        else:
            msg = "❌ Gagal menghapus jadwal."
        await bot_send_main_menu(update, context, msg)
        return STATE_MAIN_MENU

    elif pesan.isdigit():
        idx = int(pesan) - 1
        if 0 <= idx < len(items):
            sch_pilihan = items[idx]
            ok = schedule_delete(user_id, sch_pilihan["id"])
            if ok:
                await bot_send_main_menu(update, context, f"✅ Jadwal *{sch_pilihan.get('automation_name')}* berhasil dihapus.")
            else:
                await bot_send_main_menu(update, context, "❌ Gagal menghapus jadwal.")
            return STATE_MAIN_MENU

    return STATE_SCH_DELETE_PILIH
