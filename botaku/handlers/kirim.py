from __future__ import annotations
from ..keyboards import *
from ..database import *
from ..telegram_client import *
from ..ux import *
from ..states import *
from ..config import *
from ..config import ADMIN_USER_IDS, BOT_TOKEN, MONGO_URL
import asyncio
from telegram import Update
from telegram.ext import ContextTypes, ConversationHandler
from ..database import collection, db_count, db_find
from .common import *
from .settings import get_user_settings, set_last_action
from ..other import log_action, update_account_status, validasi_target_user
from ..telegram_client import is_account_restricted_error

async def kirim_pesan_ke_bot_async(nama_akun, data, target, pesan):
    """Mengirim pesan dari satu akun ke bot/user - dengan timeout dan error handling pembatasan"""
    client = None
    nomor = data.get('nomor_telepon', 'N/A')
    try:
        client = get_telegram_client(
            data['string_sesi'], 
            data['api_id'], 
            data['api_hash'],
            connection_retries=1,
            retry_delay=1,
            timeout=TELEGRAM_CONNECT_TIMEOUT,
        )
        
        ok, connect_err = await safe_connect_and_check(client, timeout=TELEGRAM_CONNECT_TIMEOUT)
        if not ok:
            if "TIMEOUT" in str(connect_err).upper():
                update_account_status(nomor, "timeout", connect_err)
            elif "SESSION" in str(connect_err).upper() or "expired" in str(connect_err).lower():
                update_account_status(nomor, "expired", connect_err)
            else:
                update_account_status(nomor, "timeout", connect_err)
            return False, f"CONNECT_FAIL: {connect_err}"
        
        await safe_telegram_operation(client.send_message(target, pesan), timeout=TELEGRAM_OP_TIMEOUT)
        
        prev_status = data.get('status', 'aktif')
        if prev_status != 'aktif':
            update_account_status(nomor, "aktif", "Berhasil kirim pesan")
        
        return True, None
        
    except asyncio.TimeoutError:
        update_account_status(nomor, "timeout", "Timeout saat kirim pesan")
        return False, "TIMEOUT: Akun tidak merespon, kemungkinan dibatasi/diblokir"
    except FloodWaitError as e:
        update_account_status(nomor, "flood_wait", f"FloodWait {e.seconds}s")
        return False, f"FLOOD_WAIT: Harus tunggu {e.seconds} detik (skip ke akun berikutnya)"
    except (UserDeactivatedBanError, InputUserDeactivatedError) as e:
        update_account_status(nomor, "terblokir", str(e))
        return False, "BANNED: Akun dinonaktifkan/banned"
    except AuthKeyUnregisteredError as e:
        update_account_status(nomor, "expired", str(e))
        return False, "EXPIRED: Session tidak valid"
    except (PeerFloodError, UserBannedInChannelError, ChatWriteForbiddenError) as e:
        update_account_status(nomor, "dibatasi", str(e))
        return False, f"RESTRICTED: {type(e).__name__}"
    except (ConnectionError, OSError, ConnectionResetError) as e:
        update_account_status(nomor, "timeout", f"Connection error: {e}")
        return False, f"CONNECTION_ERROR: {type(e).__name__}: {e}"
    except Exception as e:
        is_restricted, status, alasan = is_account_restricted_error(e)
        if is_restricted:
            update_account_status(nomor, status, alasan)
            return False, f"{status.upper()}: {alasan}"
        return False, str(e)
    finally:
        await safe_disconnect(client)

async def proses_kirim_akun_terpilih_async(target, pesan, akun_list, delay_detik=2, progress_hook=None, parallel_batch=3, cancel_event=None, stats_hook=None, pause_event=None):
    """Memproses pengiriman pesan ke akun yang dipilih - PARALLEL BATCH MODE"""
    if not akun_list:
        return "⚠️ Tidak ada akun yang tersimpan di database."
    
    hasil = []
    mode_label = f"PARALEL ({parallel_batch} akun/batch)" if parallel_batch > 1 else "SEKUENSIAL"
    hasil.append(f"📊 *Mengirim pesan ke {len(akun_list)} akun...*\n")
    hasil.append(f"🎯 Target: `@{target}`")
    hasil.append(f"💬 Pesan: {pesan}")
    hasil.append(f"⚡ Mode: {mode_label}\n")
    hasil.append("⏳ *Mohon tunggu, sedang diproses...*\n")
    
    sukses = 0
    gagal = 0
    dilewati = 0
    cancelled = False
    detail_errors = {}
    
    akun_aktif = []
    for idx, akun in enumerate(akun_list, 1):
        nama_akun = akun.get('name', 'Unknown')
        nomor = akun.get('nomor_telepon', 'N/A')
        akun_status = akun.get('status', 'aktif')
        
        if akun_status in SKIP_STATUSES:
            dilewati += 1
            alasan_skip = akun.get('status_alasan', akun_status)
            hasil.append(f"{idx}. ⏭️ `{nomor}` ({nama_akun}) — SKIP: {akun_status} ({shorten_text(alasan_skip, 60)})")
            log_action(
                "kirim_pesan",
                {
                    "nomor_telepon": nomor,
                    "nama": nama_akun,
                    "target": target,
                    "status": "dilewati",
                    "alasan": f"status akun: {akun_status}",
                },
            )
        else:
            akun_aktif.append((idx, akun))
    
    processed_count = 0
    for batch_start in range(0, len(akun_aktif), parallel_batch if parallel_batch > 0 else 1):
        if cancel_event and cancel_event.is_set():
            cancelled = True
            break

        batch = akun_aktif[batch_start:batch_start + (parallel_batch if parallel_batch > 0 else 1)]
        
        async def _kirim_satu(idx_akun_tuple):
            idx, akun = idx_akun_tuple
            nama_akun = akun.get('name', 'Unknown')
            return idx, akun, await kirim_pesan_ke_bot_async(nama_akun, akun, target, pesan)
        
        tasks = [_kirim_satu(item) for item in batch]
        for completed_task in asyncio.as_completed(tasks):
            processed_count += 1
            try:
                result = await completed_task
                idx, akun, (success, err) = result
                nama_akun = akun.get('name', 'Unknown')
                nomor = akun.get('nomor_telepon', 'N/A')
                if success:
                    sukses += 1
                    hasil.append(f"{idx}. ✅ `{nomor}` ({nama_akun})")
                else:
                    gagal += 1
                    err_category = (err or "unknown").split(":")[0].strip()
                    detail_errors[err_category] = detail_errors.get(err_category, 0) + 1
                    hasil.append(f"{idx}. ❌ `{nomor}` ({nama_akun}) — {shorten_text(err, 120)}")
                
                await asyncio.to_thread(log_action, "kirim_pesan", {"nomor_telepon": nomor, "nama": nama_akun, "target": target, "status": "sukses" if success else "gagal", "error": err if not success else None})
                
            except Exception as e:
                gagal += 1
                err_str = str(e)
                err_category = type(e).__name__
                detail_errors[err_category] = detail_errors.get(err_category, 0) + 1
                hasil.append(f"❌ Akun bermasalah — {shorten_text(err_str, 120)}")
                
            if stats_hook:
                try:
                    await stats_hook({
                        "done": processed_count,
                        "total": len(akun_aktif),
                        "sukses": sukses,
                        "gagal": gagal,
                        "skip": dilewati,
                        "current_target": target,
                    })
                except Exception:
                    pass
        
        if progress_hook:
            await progress_hook(processed_count + dilewati, len(akun_list), True)

        if pause_event is not None:
            while pause_event.is_set():
                if cancel_event and cancel_event.is_set():
                    break
                await asyncio.sleep(0.5)

        if batch_start + (parallel_batch if parallel_batch > 0 else 1) < len(akun_aktif):
            await asyncio.sleep(delay_detik)
    
    hasil.append(f"\n{'='*40}")
    if cancelled:
        belum = len(akun_aktif) - processed_count
        hasil.append("⚠️ *Pengiriman DIBATALKAN oleh user!*")
        hasil.append(f"• Terkirim: {processed_count}/{len(akun_aktif)}")
        hasil.append(f"• Belum terkirim: {belum}")
    else:
        hasil.append("✅ *Proses Selesai!*")
    hasil.append(f"• Berhasil: {sukses}")
    hasil.append(f"• Gagal: {gagal}")
    if dilewati > 0:
        hasil.append(f"• Dilewati (akun bermasalah): {dilewati}")
    hasil.append(f"• Mode: {mode_label}")
    
    if detail_errors:
        hasil.append("\n📋 *Rincian Error:*")
        for err_type, count in detail_errors.items():
            hasil.append(f"  • {err_type}: {count} akun")
    
    hasil.append(f"{'='*40}")
    
    return join_lines_truncate(hasil)

async def q_bot_kirim_confirm(update, context): return await bot_inline_opt_bridge(update, context, bot_kirim_confirm)
async def q_bot_kirim_pilih_akun(update, context): return await bot_inline_opt_bridge(update, context, bot_kirim_pilih_akun)
async def q_bot_kirim_cepat_confirm(update, context): return await bot_inline_opt_bridge(update, context, bot_kirim_cepat_confirm)
async def q_bot_kirim_cepat_scope(update, context): return await bot_inline_opt_bridge(update, context, bot_kirim_cepat_scope)

async def bot_kirim_target(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pesan = (update.message.text or "").strip() if update.message else ""
    
    if pesan.startswith("🔙"):
        return await handle_cancel(update, context)
    
    if not pesan:
        if update.message:
            await update.message.reply_text(
                "❌ Target tidak boleh kosong.\nMasukkan *username bot/user* tujuan (contoh: `@username`):",
                reply_markup=get_cancel_keyboard(),
                parse_mode="Markdown"
            )
        return STATE_KIRIM_TARGET
    
    if pesan.startswith("@"):
        target = pesan[1:]
    else:
        target = pesan
    
    context.user_data["kirim_target"] = target
    
    akun_list = await db_find(collection, {})
    if not akun_list:
        await bot_send_main_menu(
            update,
            context,
            "⚠️ Tidak ada akun yang tersimpan di database."
        )
        return STATE_MAIN_MENU
    
    context.user_data["kirim_akun_list"] = akun_list
    
    if update.message:
        await update.message.reply_text("🔍 Memvalidasi target username... Mohon tunggu.")
    
    akun_pertama = akun_list[0]
    target_valid, error_msg = await validasi_target_user(
        akun_pertama["api_id"],
        akun_pertama["api_hash"],
        akun_pertama["string_sesi"],
        target
    )
    
    if not target_valid:
        if update.message:
            await update.message.reply_text(
                f"❌ Target `@{target}` tidak valid atau tidak ditemukan:\n{error_msg}\n\n"
                "Silakan masukkan username yang benar:",
                reply_markup=get_cancel_keyboard(),
                parse_mode="Markdown"
            )
        return STATE_KIRIM_TARGET
    
    if update.message:
        await update.message.reply_text(
            f"✅ Target `@{target}` valid!\n\n"
            f"📊 Total akun tersedia: *{len(akun_list)} akun*\n\n"
            "Berapa banyak akun yang akan mengirim pesan?",
            reply_markup=get_akun_scope_keyboard(),
            parse_mode="Markdown"
        )
    return STATE_KIRIM_PILIH_AKUN

async def bot_kirim_pilih_akun(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handler untuk memilih jumlah akun yang akan mengirim pesan"""
    pesan = (update.message.text or "").strip() if update.message else ""
    
    if pesan.startswith("🔙"):
        return await handle_cancel(update, context)
    
    akun_list = context.user_data.get("kirim_akun_list") or []
    if not akun_list:
        try:
            akun_list = await db_find(collection, {})
            context.user_data["kirim_akun_list"] = akun_list
        except Exception:
            akun_list = []
    
    if not akun_list:
        await bot_send_main_menu(
            update,
            context,
            "⚠️ Data akun tidak tersedia. Silakan ulangi dari menu Kirim Pesan."
        )
        return STATE_MAIN_MENU
    
    # Priority 1: Check waiting flags first
    if context.user_data.get("kirim_waiting_jumlah"):
        try:
            jumlah = int(pesan)
        except ValueError:
            if update.message:
                await update.message.reply_text(
                    "❌ Input harus berupa angka. Coba lagi:",
                    reply_markup=get_cancel_keyboard()
                )
            return STATE_KIRIM_PILIH_AKUN
        if jumlah < 1 or jumlah > len(akun_list):
            if update.message:
                await update.message.reply_text(
                    f"❌ Jumlah harus antara 1-{len(akun_list)}. Coba lagi:",
                    reply_markup=get_cancel_keyboard()
                )
            return STATE_KIRIM_PILIH_AKUN
        akun_terpilih = akun_list[:jumlah]
        context.user_data.pop("kirim_waiting_jumlah", None)
        context.user_data["kirim_akun_terpilih"] = akun_terpilih
        if update.message:
            await update.message.reply_text(
                f"✅ Dipilih: *{len(akun_terpilih)}* akun\n\n"
                f"💬 Sekarang masukkan *pesan* yang ingin dikirim:",
                reply_markup=get_cancel_keyboard(),
                parse_mode="Markdown"
            )
        return STATE_KIRIM_PESAN

    if context.user_data.get("kirim_waiting_tag"):
        tag = pesan.strip().lower()
        if not tag:
            if update.message:
                await update.message.reply_text(
                    "❌ Tag tidak boleh kosong. Masukkan nama tag:",
                    reply_markup=get_cancel_keyboard(),
                )
            return STATE_KIRIM_PILIH_AKUN
        akun_terpilih = [
            a for a in akun_list if tag in [t.lower() for t in (a.get("tags", []) or [])]
        ]
        if not akun_terpilih:
            if update.message:
                await update.message.reply_text(
                    "⚠️ Tidak ada akun dengan tag tersebut. Coba lagi:",
                    reply_markup=get_cancel_keyboard(),
                )
            return STATE_KIRIM_PILIH_AKUN
        context.user_data.pop("kirim_waiting_tag", None)
        context.user_data["kirim_akun_terpilih"] = akun_terpilih
        if update.message:
            await update.message.reply_text(
                f"✅ Dipilih: *{len(akun_terpilih)}* akun (tag: `{tag}`)\n\n"
                f"💬 Sekarang masukkan *pesan* yang ingin dikirim:",
                reply_markup=get_cancel_keyboard(),
                parse_mode="Markdown"
            )
        return STATE_KIRIM_PESAN

    # Priority 2: Menu button selections
    if pesan == "📋 Semua Akun":
        akun_terpilih = akun_list
    elif pesan == "🔢 Jumlah Tertentu":
        if update.message:
            await update.message.reply_text(
                f"🔢 Berapa akun yang akan mengirim pesan? (1-{len(akun_list)}):",
                reply_markup=get_cancel_keyboard()
            )
        context.user_data["kirim_waiting_jumlah"] = True
        return STATE_KIRIM_PILIH_AKUN
    elif pesan == "🏷️ Berdasarkan Tag":
        if update.message:
            await update.message.reply_text(
                "🏷️ Masukkan nama tag (contoh: marketing):",
                reply_markup=get_cancel_keyboard()
            )
        context.user_data["kirim_waiting_tag"] = True
        return STATE_KIRIM_PILIH_AKUN
    elif pesan.lower().startswith("tag:"):
        tag = pesan.split(":", 1)[1].strip().lower()
        if not tag:
            if update.message:
                await update.message.reply_text(
                    "❌ Tag tidak boleh kosong. Gunakan format tag:nama:",
                    reply_markup=get_cancel_keyboard(),
                )
            return STATE_KIRIM_PILIH_AKUN
        akun_terpilih = [
            a for a in akun_list if tag in [t.lower() for t in (a.get("tags", []) or [])]
        ]
        if not akun_terpilih:
            if update.message:
                await update.message.reply_text(
                    "⚠️ Tidak ada akun dengan tag tersebut. Coba lagi:",
                    reply_markup=get_cancel_keyboard(),
                )
            return STATE_KIRIM_PILIH_AKUN
    elif pesan.isdigit():
        jumlah = int(pesan)
        if jumlah < 1 or jumlah > len(akun_list):
            if update.message:
                await update.message.reply_text(
                    f"❌ Jumlah harus antara 1-{len(akun_list)}. Coba lagi:",
                    reply_markup=get_cancel_keyboard()
                )
            return STATE_KIRIM_PILIH_AKUN
        akun_terpilih = akun_list[:jumlah]
    else:
        if update.message:
            await update.message.reply_text(
                "❌ Pilihan tidak valid. Pilih opsi dari tombol di bawah:",
                reply_markup=get_akun_scope_keyboard(),
            )
        return STATE_KIRIM_PILIH_AKUN
    
    context.user_data["kirim_akun_terpilih"] = akun_terpilih
    if update.message:
        await update.message.reply_text(
            f"✅ Dipilih: *{len(akun_terpilih)}* akun\n\n"
            f"💬 Sekarang masukkan *pesan* yang ingin dikirim:",
            reply_markup=get_cancel_keyboard(),
            parse_mode="Markdown"
        )
    return STATE_KIRIM_PESAN

async def bot_kirim_pesan(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pesan_text = (update.message.text or "").strip() if update.message else ""
    
    if pesan_text.startswith("🔙"):
        return await handle_cancel(update, context)
    
    pesan = pesan_text
    if not pesan:
        if update.message:
            await update.message.reply_text(
                "❌ Pesan tidak boleh kosong. Masukkan pesan lagi:",
                reply_markup=get_cancel_keyboard()
            )
        return STATE_KIRIM_PESAN
    
    context.user_data["kirim_pesan"] = pesan
    
    target = context.user_data.get("kirim_target")
    akun_terpilih = context.user_data.get("kirim_akun_terpilih") or []
    
    if not target or not akun_terpilih:
        await bot_send_main_menu(
            update,
            context,
            "⚠️ Data tidak lengkap. Silakan ulangi dari menu Kirim Pesan."
        )
        return STATE_MAIN_MENU
    
    settings = get_user_settings(context)
    delay_detik = settings.get("kirim_delay", 2)
    parallel_batch = settings.get("parallel_batch", 3)
    
    pesan_preview = pesan[:100] + "..." if len(pesan) > 100 else pesan
    
    if update.message:
        await update.message.reply_text(
            f"📋 *KONFIRMASI PENGIRIMAN PESAN*\n\n"
            f"🎯 Target: `@{target}`\n"
            f"💬 Pesan: {pesan_preview}\n"
            f"📊 Jumlah Akun: *{len(akun_terpilih)} akun*\n"
            f"⚡ Mode: Paralel ({parallel_batch} akun/batch, delay {delay_detik}s)\n\n"
            f"Apakah Anda yakin ingin mengirim pesan ini?",
            reply_markup=get_confirm_keyboard(),
            parse_mode="Markdown"
        )
    return STATE_KIRIM_CONFIRM

async def bot_kirim_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pesan_confirm = (update.message.text or "").strip() if update.message else ""
    
    if pesan_confirm.startswith("🔙") or pesan_confirm == "❌ Batal":
        return await handle_cancel(update, context)
    
    if not (pesan_confirm.startswith("✅") or "ya, lanjutkan" in pesan_confirm.lower() or pesan_confirm.lower() in ("ya", "y", "yes", "oke", "ok")):
        if update.message:
            await update.message.reply_text(
                "❓ Tekan *✅ Ya, lanjutkan* untuk mengirim, atau 🔙 untuk batal.",
                reply_markup=get_confirm_keyboard(),
                parse_mode="Markdown"
            )
        return STATE_KIRIM_CONFIRM
    
    target = context.user_data.get("kirim_target")
    pesan = context.user_data.get("kirim_pesan")
    akun_terpilih = context.user_data.get("kirim_akun_terpilih") or []
    
    if not target or not pesan or not akun_terpilih:
        await bot_send_main_menu(
            update,
            context,
            "⚠️ Data tidak lengkap. Silakan ulangi dari menu Kirim Pesan."
        )
        return STATE_MAIN_MENU
    
    chat = update.effective_chat
    if not chat:
        return STATE_MAIN_MENU
    chat_id = chat.id
    settings = get_user_settings(context)
    
    cancel_event = asyncio.Event()
    context.user_data["repeat_cancel_event"] = cancel_event
    context.user_data["repeat_done"] = False
    
    if update.message:
        await update.message.reply_text(
            "⏳ Memulai proses pengiriman pesan...",
            reply_markup=get_cancel_sending_keyboard(),
            parse_mode="Markdown"
        )
    
    async def run_kirim_task():
        try:
            hasil = await proses_kirim_akun_terpilih_async(
                target,
                pesan,
                akun_terpilih,
                delay_detik=settings["kirim_delay"],
                parallel_batch=settings["parallel_batch"],
                cancel_event=cancel_event,
            )
            set_last_action(
                context,
                "kirim_pesan",
                {"target": target, "pesan": pesan, "akun_list": akun_terpilih}
            )
            context.user_data["repeat_done"] = True
            await context.bot.send_message(
                chat_id=chat_id,
                text=hasil,
                reply_markup=get_submenu_kirim_inline_keyboard(),
                parse_mode="Markdown"
            )
        except Exception as e:
            context.user_data["repeat_done"] = True
            await context.bot.send_message(
                chat_id=chat_id,
                text=f"❌ Error saat pengiriman pesan: {e}",
                reply_markup=get_submenu_kirim_inline_keyboard(),
            )
    
    task = asyncio.create_task(run_kirim_task())
    context.user_data["repeat_task"] = task
    return STATE_REPEAT_RUNNING

async def bot_kirim_cepat_target(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pesan = (update.message.text or "").strip() if update.message else ""
    if pesan.startswith("🔙"):
        return await handle_cancel(update, context)

    if not pesan:
        if update.message:
            await update.message.reply_text(
                "❌ Target tidak boleh kosong.\nMasukkan *username bot/user* tujuan (contoh: `@username`):",
                reply_markup=get_cancel_keyboard(),
                parse_mode="Markdown",
            )
        return STATE_KIRIM_CEPAT_TARGET

    target = pesan.lstrip("@")
    context.user_data["quick_target"] = target

    if update.message:
        await update.message.reply_text(
            f"💬 Target: `@{target}`\n\nSekarang masukkan *pesan* yang ingin dikirim:",
            reply_markup=get_cancel_keyboard(),
            parse_mode="Markdown",
        )
    return STATE_KIRIM_CEPAT_PESAN

async def bot_kirim_cepat_pesan(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pesan = (update.message.text or "").strip() if update.message else ""
    if pesan.startswith("🔙"):
        return await handle_cancel(update, context)

    if not pesan:
        if update.message:
            await update.message.reply_text(
                "❌ Pesan tidak boleh kosong. Masukkan pesan lagi:",
                reply_markup=get_cancel_keyboard(),
            )
        return STATE_KIRIM_CEPAT_PESAN

    context.user_data["quick_pesan"] = pesan
    if update.message:
        await update.message.reply_text(
            "📊 Pilih akun untuk kirim cepat:",
            reply_markup=get_akun_scope_keyboard(),
            parse_mode="Markdown",
        )
    return STATE_KIRIM_CEPAT_SCOPE

async def bot_kirim_cepat_scope(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pesan = (update.message.text or "").strip() if update.message else ""
    if pesan.startswith("🔙"):
        return await handle_cancel(update, context)

    akun_list = await db_find(collection, {})
    if not akun_list:
        await bot_send_main_menu(update, context, "⚠️ Tidak ada akun yang tersimpan.")
        return STATE_MAIN_MENU

    # Priority 1: Check waiting flags first
    if context.user_data.get("cepat_waiting_jumlah"):
        try:
            jumlah = int(pesan)
        except ValueError:
            if update.message:
                await update.message.reply_text(
                    "❌ Input harus berupa angka. Coba lagi:",
                    reply_markup=get_cancel_keyboard(),
                )
            return STATE_KIRIM_CEPAT_SCOPE
        if jumlah < 1 or jumlah > len(akun_list):
            if update.message:
                await update.message.reply_text(
                    f"❌ Jumlah harus antara 1-{len(akun_list)}. Coba lagi:",
                    reply_markup=get_cancel_keyboard(),
                )
            return STATE_KIRIM_CEPAT_SCOPE
        akun_terpilih = akun_list[:jumlah]
        context.user_data.pop("cepat_waiting_jumlah", None)
        context.user_data["quick_akun_terpilih"] = akun_terpilih
        target = context.user_data.get("quick_target")
        pesan_text = context.user_data.get("quick_pesan")
        if update.message:
            await update.message.reply_text(
                f"⚡ *RINGKASAN KIRIM CEPAT*\n\n"
                f"🎯 Target: `@{target}`\n"
                f"💬 Pesan: {pesan_text}\n"
                f"📊 Jumlah akun: {len(akun_terpilih)}\n\n"
                f"Konfirmasi untuk langsung mengirim.",
                reply_markup=get_confirm_keyboard(),
                parse_mode="Markdown",
            )
        return STATE_KIRIM_CEPAT_CONFIRM

    if context.user_data.get("cepat_waiting_tag"):
        tag = pesan.strip().lower()
        if not tag:
            if update.message:
                await update.message.reply_text(
                    "❌ Tag tidak boleh kosong. Masukkan nama tag:",
                    reply_markup=get_cancel_keyboard(),
                )
            return STATE_KIRIM_CEPAT_SCOPE
        akun_terpilih = [
            a for a in akun_list if tag in [t.lower() for t in (a.get("tags", []) or [])]
        ]
        if not akun_terpilih:
            if update.message:
                await update.message.reply_text(
                    "⚠️ Tidak ada akun dengan tag tersebut. Masukkan lagi:",
                    reply_markup=get_cancel_keyboard(),
                )
            return STATE_KIRIM_CEPAT_SCOPE
        context.user_data.pop("cepat_waiting_tag", None)
        context.user_data["quick_akun_terpilih"] = akun_terpilih
        target = context.user_data.get("quick_target")
        pesan_text = context.user_data.get("quick_pesan")
        if update.message:
            await update.message.reply_text(
                f"⚡ *RINGKASAN KIRIM CEPAT*\n\n"
                f"🎯 Target: `@{target}`\n"
                f"💬 Pesan: {pesan_text}\n"
                f"📊 Jumlah akun: {len(akun_terpilih)} (tag: `{tag}`)\n\n"
                f"Konfirmasi untuk langsung mengirim.",
                reply_markup=get_confirm_keyboard(),
                parse_mode="Markdown",
            )
        return STATE_KIRIM_CEPAT_CONFIRM

    # Priority 2: Menu options
    if pesan == "📋 Semua Akun":
        akun_terpilih = akun_list
    elif pesan == "🔢 Jumlah Tertentu":
        if update.message:
            await update.message.reply_text(
                f"🔢 Masukkan jumlah akun (1-{len(akun_list)}):",
                reply_markup=get_cancel_keyboard(),
            )
        context.user_data["cepat_waiting_jumlah"] = True
        return STATE_KIRIM_CEPAT_SCOPE
    elif pesan == "🏷️ Berdasarkan Tag":
        if update.message:
            await update.message.reply_text(
                "🏷️ Masukkan nama tag (contoh: marketing):",
                reply_markup=get_cancel_keyboard(),
            )
        context.user_data["cepat_waiting_tag"] = True
        return STATE_KIRIM_CEPAT_SCOPE
    elif pesan.lower().startswith("tag:"):
        tag = pesan.split(":", 1)[1].strip().lower()
        if not tag:
            if update.message:
                await update.message.reply_text(
                    "❌ Tag tidak boleh kosong. Gunakan format tag:nama:",
                    reply_markup=get_cancel_keyboard(),
                )
            return STATE_KIRIM_CEPAT_SCOPE
        akun_terpilih = [
            a for a in akun_list if tag in [t.lower() for t in (a.get("tags", []) or [])]
        ]
        if not akun_terpilih:
            if update.message:
                await update.message.reply_text(
                    "⚠️ Tidak ada akun dengan tag tersebut. Masukkan lagi:",
                    reply_markup=get_cancel_keyboard(),
                )
            return STATE_KIRIM_CEPAT_SCOPE
    elif pesan.isdigit():
        jumlah = int(pesan)
        if jumlah < 1 or jumlah > len(akun_list):
            if update.message:
                await update.message.reply_text(
                    f"❌ Jumlah harus antara 1-{len(akun_list)}. Coba lagi:",
                    reply_markup=get_cancel_keyboard(),
                )
            return STATE_KIRIM_CEPAT_SCOPE
        akun_terpilih = akun_list[:jumlah]
    else:
        if update.message:
            await update.message.reply_text(
                "❌ Input tidak valid. Pilih opsi dari tombol:",
                reply_markup=get_akun_scope_keyboard(),
            )
        return STATE_KIRIM_CEPAT_SCOPE

    context.user_data["quick_akun_terpilih"] = akun_terpilih
    target = context.user_data.get("quick_target")
    pesan_text = context.user_data.get("quick_pesan")

    if update.message:
        await update.message.reply_text(
            f"⚡ *RINGKASAN KIRIM CEPAT*\n\n"
            f"🎯 Target: `@{target}`\n"
            f"💬 Pesan: {pesan_text}\n"
            f"📊 Jumlah akun: {len(akun_terpilih)}\n\n"
            f"Konfirmasi untuk langsung mengirim.",
            reply_markup=get_confirm_keyboard(),
            parse_mode="Markdown",
        )
    return STATE_KIRIM_CEPAT_CONFIRM

async def bot_kirim_cepat_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pesan = (update.message.text or "").strip() if update.message else ""
    if pesan.startswith("🔙") or pesan == "❌ Batal":
        return await handle_cancel(update, context)

    if not (pesan.startswith("✅") or "ya, lanjutkan" in pesan.lower() or pesan.lower() in ("ya", "y", "yes", "oke", "ok")):
        if update.message:
            await update.message.reply_text(
                "❓ Tekan *✅ Ya, lanjutkan* untuk mengirim, atau 🔙 untuk batal.",
                reply_markup=get_confirm_keyboard(),
                parse_mode="Markdown"
            )
        return STATE_KIRIM_CEPAT_CONFIRM

    target = context.user_data.get("quick_target")
    pesan_text = context.user_data.get("quick_pesan")
    akun_terpilih = context.user_data.get("quick_akun_terpilih") or []

    if not target or not pesan_text or not akun_terpilih:
        await bot_send_main_menu(update, context, "⚠️ Data tidak lengkap. Silakan ulangi.")
        return STATE_MAIN_MENU

    chat = update.effective_chat
    if not chat:
        return STATE_MAIN_MENU
    chat_id = chat.id
    settings = get_user_settings(context)

    cancel_event = asyncio.Event()
    context.user_data["repeat_cancel_event"] = cancel_event
    context.user_data["repeat_done"] = False

    if update.message:
        await update.message.reply_text(
            "⏳ Memulai kirim cepat...",
            reply_markup=get_cancel_sending_keyboard(),
            parse_mode="Markdown",
        )

    async def run_kirim_cepat_task():
        try:
            hasil = await proses_kirim_akun_terpilih_async(
                target,
                pesan_text,
                akun_terpilih,
                delay_detik=settings["kirim_delay"],
                parallel_batch=settings["parallel_batch"],
                cancel_event=cancel_event,
            )
            set_last_action(
                context,
                "kirim_pesan",
                {"target": target, "pesan": pesan_text, "akun_list": akun_terpilih},
            )
            context.user_data["repeat_done"] = True
            await context.bot.send_message(
                chat_id=chat_id,
                text=hasil,
                reply_markup=get_submenu_kirim_inline_keyboard(),
                parse_mode="Markdown",
            )
        except Exception as e:
            context.user_data["repeat_done"] = True
            await context.bot.send_message(
                chat_id=chat_id,
                text=f"❌ Error saat kirim cepat: {e}",
                reply_markup=get_submenu_kirim_inline_keyboard(),
            )

    task = asyncio.create_task(run_kirim_cepat_task())
    context.user_data["repeat_task"] = task
    return STATE_REPEAT_RUNNING
