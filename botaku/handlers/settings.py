from __future__ import annotations
import asyncio
import logging
from ..keyboards import *
from ..keyboards import _make_keyboard, get_submenu_settings_inline_keyboard, get_settings_menu_keyboard
from ..database import client, db, collection, log_collection, db_find, db_find_one
from ..telegram_client import *
from ..ux import *
from ..states import *
from ..config import ADMIN_USER_IDS, BOT_TOKEN, MONGO_URL, DEFAULT_SETTINGS, SETTINGS_MENU_BUTTONS
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes
from .common import *

logger = logging.getLogger("telekubot")

def get_user_settings(context: "ContextTypes.DEFAULT_TYPE"):
    settings = context.user_data.get("settings") or {}
    merged = dict(DEFAULT_SETTINGS)
    merged.update(settings)
    return merged

def set_user_settings(context: "ContextTypes.DEFAULT_TYPE", key: str, value):
    settings = context.user_data.get("settings") or {}
    settings[key] = value
    context.user_data["settings"] = settings

async def bot_settings_menu(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    """Menampilkan menu pengaturan bot secara interaktif."""
    settings = get_user_settings(context)
    auto_batch = settings.get("auto_parallel_batch", 0)
    auto_batch_label = "SEMUA serentak" if auto_batch == 0 else f"{auto_batch} akun/batch"
    text = (
        "⚙️ *PENGATURAN BOT*\n\n"
        f"1️⃣ Default jumlah OTP: *{settings['otp_default']}*\n"
        f"2️⃣ Delay kirim pesan: *{settings['kirim_delay']} detik*\n"
        f"3️⃣ Delay join grup: *{settings['join_delay']} detik*\n"
        f"4️⃣ Interval progres: *{settings['progress_step']} akun*\n"
        f"5️⃣ Batch paralel: *{settings['parallel_batch']} akun/batch*\n"
        f"6️⃣ Auto — batch paralel: *{auto_batch_label}*\n"
        f"7️⃣ Auto — delay antar akun: *{settings.get('auto_account_delay', 0)} detik*\n\n"
        "Pilih nomor pengaturan yang ingin diubah:"
    )
    
    if update.callback_query:
        await safe_edit_query_message(
            update.callback_query,
            text,
            reply_markup=get_settings_menu_keyboard(),
            parse_mode="Markdown",
            context=context
        )
    elif update.message:
        await update.message.reply_text(
            text,
            reply_markup=get_settings_menu_keyboard(),
            parse_mode="Markdown",
        )
    return STATE_SETTINGS_MENU

async def bot_settings_choice(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    pesan = (update.message.text or "").strip() if update.message else ""
    if not pesan and update.callback_query:
        data = update.callback_query.data or ""
        pesan = data.split(":", 1)[1] if ":" in data else data

    if pesan.startswith("🔙") or pesan == "sub_back_main":
        return await handle_cancel(update, context)

    # Map tombol / slug -> nomor pilihan 1-7
    pilihan = None
    for n in ("1", "2", "3", "4", "5", "6", "7"):
        if pesan.startswith(n) or pesan == n:
            pilihan = n
            break

    if pilihan is None:
        msg = "❌ Pilihan tidak valid. Gunakan tombol di bawah:"
        if update.callback_query:
            await safe_edit_query_message(update.callback_query, msg, reply_markup=get_settings_menu_keyboard(), context=context)
        elif update.message:
            await update.message.reply_text(msg, reply_markup=get_settings_menu_keyboard())
        return STATE_SETTINGS_MENU

    context.user_data["settings_choice"] = pilihan
    labels = {
        "1": "Default OTP (1-20)",
        "2": "Delay kirim pesan dalam detik (0-30)",
        "3": "Delay join grup dalam detik (0-60)",
        "4": "Interval progres per-akun (1-50)",
        "5": "Batch paralel pengiriman akun (1-20)",
        "6": "Automation batch paralel (0 untuk semua serentak, atau 1-50)",
        "7": "Automation delay antar akun dalam detik (0-300)"
    }
    
    prompt = f"⚙️ *UBAH PENGATURAN #{pilihan}*\n\n{labels.get(pilihan, '')}\n\nMasukkan nilai baru (angka):"
    
    if update.callback_query:
        await safe_edit_query_message(update.callback_query, prompt, reply_markup=get_cancel_keyboard(), parse_mode="Markdown", context=context)
    elif update.message:
        await update.message.reply_text(prompt, reply_markup=get_cancel_keyboard(), parse_mode="Markdown")
        
    return STATE_SETTINGS_VALUE

async def bot_settings_value(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    pesan = (update.message.text or "").strip() if update.message else ""
    if pesan.startswith("🔙"):
        return await handle_cancel(update, context)

    pilihan = context.user_data.get("settings_choice")
    if pilihan not in {"1", "2", "3", "4", "5", "6", "7"}:
        await bot_send_main_menu(update, context, "⚠️ Pengaturan tidak valid. Silakan ulangi.")
        return STATE_MAIN_MENU

    if not pesan.isdigit():
        if update.message:
            await update.message.reply_text(
                "❌ Input harus berupa angka. Masukkan nilai lagi:",
                reply_markup=get_cancel_keyboard(),
            )
        return STATE_SETTINGS_VALUE

    value = int(pesan)
    if pilihan == "1":
        if value < 1 or value > 20:
            if update.message: await update.message.reply_text("⚠️ Nilai harus antara 1-20. Masukkan lagi:", reply_markup=get_cancel_keyboard())
            return STATE_SETTINGS_VALUE
        set_user_settings(context, "otp_default", value)
    elif pilihan == "2":
        if value < 0 or value > 30:
            if update.message: await update.message.reply_text("⚠️ Nilai harus antara 0-30. Masukkan lagi:", reply_markup=get_cancel_keyboard())
            return STATE_SETTINGS_VALUE
        set_user_settings(context, "kirim_delay", value)
    elif pilihan == "3":
        if value < 0 or value > 60:
            if update.message: await update.message.reply_text("⚠️ Nilai harus antara 0-60. Masukkan lagi:", reply_markup=get_cancel_keyboard())
            return STATE_SETTINGS_VALUE
        set_user_settings(context, "join_delay", value)
    elif pilihan == "4":
        if value < 1 or value > 50:
            if update.message: await update.message.reply_text("⚠️ Nilai harus antara 1-50. Masukkan lagi:", reply_markup=get_cancel_keyboard())
            return STATE_SETTINGS_VALUE
        set_user_settings(context, "progress_step", value)
    elif pilihan == "5":
        if value < 1 or value > 20:
            if update.message: await update.message.reply_text("⚠️ Nilai harus antara 1-20. Masukkan lagi:", reply_markup=get_cancel_keyboard())
            return STATE_SETTINGS_VALUE
        set_user_settings(context, "parallel_batch", value)
    elif pilihan == "6":
        if value < 0 or value > 50:
            if update.message: await update.message.reply_text("⚠️ Nilai harus 0 (semua serentak) atau 1-50. Masukkan lagi:", reply_markup=get_cancel_keyboard())
            return STATE_SETTINGS_VALUE
        set_user_settings(context, "auto_parallel_batch", value)
    elif pilihan == "7":
        if value < 0 or value > 300:
            if update.message: await update.message.reply_text("⚠️ Nilai harus 0-300 detik. Masukkan lagi:", reply_markup=get_cancel_keyboard())
            return STATE_SETTINGS_VALUE
        set_user_settings(context, "auto_account_delay", value)

    context.user_data.pop("settings_choice", None)
    await bot_send_main_menu(
        update,
        context,
        f"✅ *Pengaturan #{pilihan} berhasil diperbarui menjadi {value}!*",
    )
    return STATE_MAIN_MENU

async def bot_btnid_target(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    """Handler input target untuk Ambil ID Button."""
    pesan = (update.message.text or "").strip() if update.message else ""

    if pesan.startswith("🔙"):
        return await handle_cancel(update, context)

    if not pesan:
        if update.message:
            await update.message.reply_text(
                "❌ Target tidak boleh kosong. Masukkan username atau chat ID:",
                reply_markup=get_cancel_keyboard(),
                parse_mode="Markdown",
            )
        return STATE_BTNID_TARGET

    if pesan.isdigit() or (pesan.startswith("-") and pesan[1:].isdigit()):
        target = int(pesan)
    else:
        target = pesan.lstrip("@")

    context.user_data["btnid_target"] = target

    if update.message:
        await update.message.reply_text(
            "📊 Berapa *jumlah pesan* yang ingin dipindai? (1-50, default: 10)\n\n"
            "Semakin banyak pesan, semakin besar kemungkinan menemukan inline button.",
            reply_markup=get_cancel_keyboard(),
            parse_mode="Markdown",
        )
    return STATE_BTNID_JUMLAH

async def bot_btnid_jumlah(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    """Handler input jumlah pesan dan eksekusi pengambilan button ID."""
    pesan = (update.message.text or "").strip() if update.message else ""

    if pesan.startswith("🔙"):
        return await handle_cancel(update, context)

    if not pesan:
        jumlah = 10
    else:
        try:
            jumlah = int(pesan)
        except ValueError:
            if update.message:
                await update.message.reply_text(
                    "❌ Input harus berupa angka. Masukkan jumlah pesan (1-50):",
                    reply_markup=get_cancel_keyboard(),
                    parse_mode="Markdown",
                )
            return STATE_BTNID_JUMLAH

        if jumlah < 1 or jumlah > 50:
            if update.message:
                await update.message.reply_text(
                    "⚠️ Jumlah harus antara 1-50. Masukkan lagi:",
                    reply_markup=get_cancel_keyboard(),
                    parse_mode="Markdown",
                )
            return STATE_BTNID_JUMLAH

    akun = context.user_data.get("btnid_selected_akun")
    target = context.user_data.get("btnid_target")

    if not akun or target is None:
        await bot_send_main_menu(update, context, "⚠️ Data tidak lengkap. Silakan ulangi.")
        return STATE_MAIN_MENU

    if update.message:
        await update.message.reply_text("⏳ Memindai pesan untuk inline button... Mohon tunggu.")

    results, error = await ambil_inline_buttons_text(
        akun["api_id"],
        akun["api_hash"],
        akun["string_sesi"],
        target,
        jumlah,
    )

    if error:
        await bot_send_main_menu(update, context, error)
        return STATE_MAIN_MENU

    chat_id = update.effective_chat.id

    header = (
        f"🔘 *HASIL SCAN INLINE BUTTON*\n\n"
        f"🎯 Target: `{target}`\n"
        f"📊 Pesan dipindai: {jumlah}\n"
        f"📋 Pesan dengan button: {len(results)}\n"
    )
    if context.bot:
        await context.bot.send_message(chat_id=chat_id, text=header, parse_mode="Markdown")

    for msg_info in results:
        msg_text_preview = shorten_text(msg_info["text"], 80)
        pesan_header = (
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📨 *Pesan ID:* `{msg_info['msg_id']}`\n"
            f"📅 *Tanggal:* `{msg_info['date']}`\n"
            f"💬 *Preview:* {msg_text_preview}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
        )
        if context.bot:
            await context.bot.send_message(chat_id=chat_id, text=pesan_header, parse_mode="Markdown")

        for btn in msg_info["rows"]:
            header_parts = [f"🔲 *Button [{btn['row']},{btn['col']}]*"]
            header_parts.append(f"📝 Teks: `{btn['text']}`")
            if btn["url"]:
                header_parts.append(f"🔗 URL: {btn['url']}")
            if not btn["callback_data"]:
                header_parts.append("🆔 Callback Data: _(tidak ada — tombol URL)_")

            if context.bot:
                try:
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text="\n".join(header_parts),
                        parse_mode="Markdown",
                        disable_web_page_preview=True,
                    )
                except Exception:
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text="\n".join(header_parts),
                        disable_web_page_preview=True,
                    )

                if btn["callback_data"]:
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=btn["callback_data"],
                        disable_web_page_preview=True,
                    )

    await bot_send_main_menu(
        update,
        context,
        f"✅ Selesai! Ditemukan *{sum(len(m['rows']) for m in results)}* button dari *{len(results)}* pesan.",
    )
    return STATE_MAIN_MENU

async def q_bot_settings_choice(update, context): return await bot_inline_opt_bridge(update, context, bot_settings_choice)
