from __future__ import annotations
import logging
import asyncio
import io
import json
import random
import uuid as _uuid
from datetime import datetime, timedelta
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, KeyboardButton, Update
from telegram.ext import ContextTypes, ConversationHandler
from ..config import ADMIN_USER_IDS
from ..keyboards import *
from ..states import *
from ..database import *
from ..telegram_client import *
from ..ux import *
from .. import other as _other_module
from ..other import *
from ..automation.engine import *
from ..automation.scheduler import *

logger = logging.getLogger('telekubot')

def is_admin(user_id: int) -> bool:
    """Check apakah user_id adalah admin. Jika ADMIN_USER_IDS kosong, izinkan user pertama."""
    if not ADMIN_USER_IDS:
        logger.info(f"⚠️ ADMIN_USER_IDS belum di-set. Menjadikan user {user_id} sebagai admin sesi ini secara otomatis.")
        ADMIN_USER_IDS.add(user_id)
        return True
    return user_id in ADMIN_USER_IDS

def admin_only(func):
    """Decorator untuk memastikan hanya admin yang bisa mengakses handler."""
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, *args, **kwargs):
        user = update.effective_user
        if not user or not is_admin(user.id):
            chat = update.effective_chat
            if chat:
                await context.bot.send_message(
                    chat_id=chat.id,
                    text="⛔️ Akses ditolak. Hanya admin yang dapat menggunakan bot ini.",
                    parse_mode="Markdown"
                )
            return ConversationHandler.END
        return await func(update, context, *args, **kwargs)
    return wrapper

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

class MessageProxy:
    """Proxy object untuk Message pada callback queries agar handler teks bisa membaca text & reply_text secara transparan."""
    def __init__(self, text: str = "", chat=None, from_user=None, message_id: int = 1, orig_message=None, bot=None):
        self.text = text
        self.chat = chat
        self.from_user = from_user
        self.message_id = message_id
        self._orig_message = orig_message
        self._bot = bot

    async def reply_text(self, text: str, *args, **kwargs):
        if self._orig_message:
            try:
                return await self._orig_message.reply_text(text, *args, **kwargs)
            except Exception:
                pass
        if self._bot and self.chat:
            return await self._bot.send_message(chat_id=self.chat.id, text=text, *args, **kwargs)
        raise RuntimeError("Tidak dapat membalas pesan tanpa bot atau orig_message")

    async def reply_document(self, document, *args, **kwargs):
        if self._orig_message:
            try:
                return await self._orig_message.reply_document(document=document, *args, **kwargs)
            except Exception:
                pass
        if self._bot and self.chat:
            return await self._bot.send_document(chat_id=self.chat.id, document=document, *args, **kwargs)
        raise RuntimeError("Tidak dapat mengirim dokumen tanpa bot atau orig_message")

    def __getattr__(self, name):
        if self._orig_message and hasattr(self._orig_message, name):
            return getattr(self._orig_message, name)
        raise AttributeError(f"MessageProxy object has no attribute '{name}'")

class UpdateProxy:
    """Proxy object untuk Update pada callback queries agar handler teks dapat menerima Update yang valid."""
    def __init__(self, update: Update, text: str, bot=None):
        self._update = update
        self.callback_query = update.callback_query
        self.effective_user = update.effective_user
        self.effective_chat = update.effective_chat
        query_msg = update.callback_query.message if update.callback_query else None
        chat = self.effective_chat or (query_msg.chat if query_msg else None)
        from_user = self.effective_user or (update.callback_query.from_user if update.callback_query else None)
        msg_id = query_msg.message_id if query_msg else 1
        bot_inst = bot
        if bot_inst is None:
            try:
                bot_inst = self._update.get_bot()
            except Exception:
                bot_inst = None
        self.message = MessageProxy(
            text=text,
            chat=chat,
            from_user=from_user,
            message_id=msg_id,
            orig_message=query_msg,
            bot=bot_inst
        )

    @property
    def effective_message(self):
        return self.message

    def __getattr__(self, name):
        return getattr(self._update, name)

OPTION_MAP = {
    "ya": "✅ Ya, lanjutkan",
    "yes": "✅ Ya, lanjutkan",
    "all": "📋 Semua Akun",
    "count": "🔢 Jumlah Tertentu",
    "tag": "🏷️ Berdasarkan Tag",
    "interval": "⏱️ Interval (detik)",
    "daily": "📅 Harian (jam tertentu)",
    "acak": "🔀 Acak & Kirim Ulang",
    "send_text": "✉️ Kirim Pesan",
    "click_inline": "🔘 Klik Button Inline",
    "delay": "⏱️ Delay",
    "loop": "🔄 Loop Langkah",
    "save": "💾 Simpan Automation",
    "loop_1": "1x (Tanpa Loop)",
    "loop_3": "3x",
    "loop_5": "5x",
    "loop_10": "10x",
}

async def bot_inline_opt_bridge(update: Update, context: ContextTypes.DEFAULT_TYPE, next_handler):
    """Jembatan untuk mensimulasikan klik tombol inline sebagai input teks tanpa memutasi objek frozen PTB."""
    query = update.callback_query
    try:
        if query:
            await query.answer()
    except Exception:
        pass
    data = (query.data if query else "") or ""
    if data == "sub_back_main":
        return await handle_cancel(update, context)
    slug = data.split(":", 1)[1] if ":" in data else data
    text = OPTION_MAP.get(slug, slug)
    
    proxy_update = UpdateProxy(update, text, bot=getattr(context, "bot", None))
    return await next_handler(proxy_update, context)

def get_main_menu_keyboard():
    """Membuat keyboard utama untuk bot Telegram (inline)."""
    return get_categories_inline_keyboard()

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

def shorten_text(value: str, max_len: int = 80):
    text = str(value or "").strip()
    text = " ".join(text.split())
    if len(text) <= max_len:
        return text
    if max_len <= 1:
        return text[:max_len]
    return text[: max_len - 1] + "…"

async def bot_send_main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str | None = None):
    """Helper kirim teks + keyboard utama atau sub-menu terakhir dengan inline keyboard interaktif."""
    chat = update.effective_chat
    if not chat:
        return
    chat_id = chat.id
    content = text or "Silakan pilih menu di bawah ini:"
    if len(content) > 3900:
        content = content[:3900] + "\n\n(⚠️ Dipotong karena terlalu panjang)"

    last_sub = context.user_data.get("last_submenu")
    
    if last_sub == "kirim":
        kb = get_submenu_kirim_inline_keyboard()
    elif last_sub == "akun":
        kb = get_submenu_akun_inline_keyboard()
    elif last_sub == "export":
        kb = get_submenu_export_inline_keyboard()
    elif last_sub == "settings":
        kb = get_submenu_settings_inline_keyboard()
    elif last_sub == "automation":
        kb = get_submenu_automation_inline_keyboard()
    elif last_sub == "schedule":
        kb = get_submenu_schedule_inline_keyboard()
    else:
        kb = get_categories_inline_keyboard()

    if update.callback_query:
        try:
            await safe_edit_query_message(update.callback_query, content, reply_markup=kb, parse_mode="Markdown", context=context)
            return
        except Exception as e:
            logger.warning(f"edit callback query di bot_send_main_menu gagal: {e}")

    last_menu_message_id = context.user_data.get("menu_message_id")
    if last_menu_message_id:
        try:
            await context.bot.edit_message_text(
                chat_id=chat_id,
                message_id=last_menu_message_id,
                text=content,
                reply_markup=kb,
                parse_mode="Markdown",
                disable_web_page_preview=True,
            )
            return
        except Exception:
            pass

    try:
        msg = await context.bot.send_message(
            chat_id=chat_id,
            text=content,
            reply_markup=kb,
            parse_mode="Markdown",
            disable_web_page_preview=True,
        )
        context.user_data["menu_message_id"] = msg.message_id
    except Exception:
        try:
            msg = await context.bot.send_message(
                chat_id=chat_id,
                text=content,
                reply_markup=kb,
                disable_web_page_preview=True,
            )
            context.user_data["menu_message_id"] = msg.message_id
        except Exception as e:
            logger.error(f"bot_send_main_menu failed: {e}")

async def handle_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handler untuk tombol batal — kembali ke sub-menu terakhir atau menu utama."""
    last_sub = context.user_data.get("last_submenu")
    if last_sub:
        label_map = {
            "kirim": "Kirim Pesan",
            "akun": "Kelola Akun",
            "export": "Import & Export",
            "settings": "Tools & Pengaturan",
            "automation": "Automation",
            "schedule": "Jadwal Automation",
        }
        label = label_map.get(last_sub, "menu")
        await bot_send_main_menu(update, context, f"🔙 Kembali ke menu {label}.")
    else:
        await bot_send_main_menu(update, context, "🔙 Kembali ke menu utama.")
    return STATE_MAIN_MENU

def get_cancel_sending_keyboard():
    """Membuat keyboard inline untuk pembatalan pengiriman."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔙 Batal Kirim", callback_data="sub_back_kirim")],
        [InlineKeyboardButton("🔙 Kembali ke Menu Utama", callback_data="sub_back_main")]
    ])

async def safe_edit_query_message(query, text: str, reply_markup=None, parse_mode="Markdown", context=None):
    """Helper aman untuk edit_message_text callback query - fallback tanpa markdown jika gagal"""
    try:
        await query.edit_message_text(text, reply_markup=reply_markup, parse_mode=parse_mode)
        return
    except Exception as e:
        logger.warning(f"edit_message_text dengan Markdown gagal: {e}, fallback tanpa parse_mode")
        try:
            await query.edit_message_text(text, reply_markup=reply_markup, parse_mode=None)
            return
        except Exception as e2:
            logger.error(f"edit_message_text fallback juga gagal: {e2}")
    
    if context and getattr(context, "bot", None) and getattr(query, "message", None):
        try:
            chat_id = query.message.chat_id if hasattr(query.message, "chat_id") else query.message.chat.id
            await context.bot.send_message(chat_id=chat_id, text=text, reply_markup=reply_markup, parse_mode=None)
            return
        except Exception:
            pass

    if getattr(query, "message", None) and hasattr(query.message, "reply_text"):
        try:
            await query.message.reply_text(text, reply_markup=reply_markup, parse_mode=None)
        except Exception:
            pass
