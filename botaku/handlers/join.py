from __future__ import annotations
from ..keyboards import *
from ..database import *
from ..telegram_client import *
from ..ux import *
from ..states import *
from ..config import *
from ..config import _INVITE_RE, _PUBLIC_URL_RE, _USERNAME_RE, _RESERVED_PATHS, MAX_BULK_JOIN_TARGETS
from ..config import ADMIN_USER_IDS, BOT_TOKEN, MONGO_URL
import re
import asyncio
import logging
import uuid as _uuid
from telethon.tl.functions.channels import JoinChannelRequest
from telethon.tl.functions.messages import ImportChatInviteRequest, CheckChatInviteRequest
from telegram import Update
from telegram.ext import ContextTypes, ConversationHandler
from ..database import collection, db_count, db_find
from .common import *
from .settings import get_user_settings, set_last_action
from ..other import log_action, update_account_status
from ..telegram_client import is_account_restricted_error

logger = logging.getLogger("telekubot")

def parse_join_target(raw: str) -> dict | None:
    """Parse 1 string target join. Return dict {type, value, display, original} atau None."""
    s = (raw or "").strip()
    if not s:
        return None
    s = s.strip("\"' \t\r\n")

    m = _INVITE_RE.match(s)
    if m:
        code = m.group(1)
        if code.lower() not in _RESERVED_PATHS:
            return {
                "type": "private",
                "value": code,
                "display": f"t.me/+{code[:6]}…",
                "original": s,
            }

    m = _PUBLIC_URL_RE.match(s)
    if m:
        uname = m.group(1).lstrip("@")
        if uname.lower() not in _RESERVED_PATHS and len(uname) >= 3:
            return {
                "type": "public",
                "value": uname,
                "display": f"@{uname}",
                "original": s,
            }

    m = _USERNAME_RE.match(s)
    if m:
        uname = m.group(1).lstrip("@")
        if uname.lower() not in _RESERVED_PATHS:
            return {
                "type": "public",
                "value": uname,
                "display": f"@{uname}",
                "original": s,
            }

    if s.startswith("+") and len(s) > 5 and "/" not in s and " " not in s:
        code = s[1:]
        return {
            "type": "private",
            "value": code,
            "display": f"t.me/+{code[:6]}…",
            "original": s,
        }

    return None

def parse_join_targets_text(text: str) -> tuple[list, list]:
    """Parse multi-line teks target. Return (valid_targets_list, invalid_lines_list)."""
    valid = []
    invalid = []
    seen = set()

    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parsed = parse_join_target(line)
        if not parsed:
            invalid.append(line)
            continue
        key = (parsed["type"], parsed["value"].lower())
        if key in seen:
            continue
        seen.add(key)
        valid.append(parsed)
        if len(valid) >= MAX_BULK_JOIN_TARGETS:
            break

    return valid, invalid

def _normalize_target(raw_target: str | dict) -> dict:
    if isinstance(raw_target, dict) and "type" in raw_target and "value" in raw_target:
        return raw_target
    p = parse_join_target(str(raw_target))
    if p:
        return p
    s = str(raw_target).strip().lstrip("@")
    return {"type": "public", "value": s, "display": f"@{s}", "original": str(raw_target)}

async def validasi_join_target(api_id, api_hash, string_sesi, target: dict | str):
    """Validasi target (public entity atau private invite hash) via Telethon."""
    t = _normalize_target(target)
    client = None
    try:
        client = get_telegram_client(
            string_sesi, api_id, api_hash,
            connection_retries=1, retry_delay=1,
            timeout=TELEGRAM_CONNECT_TIMEOUT,
        )
        ok, err = await safe_connect_and_check(client, timeout=TELEGRAM_CONNECT_TIMEOUT)
        if not ok:
            return False, f"Gagal connect: {err}", None

        if t["type"] == "public":
            entity = await safe_telegram_operation(
                client.get_entity(t["value"]), timeout=TELEGRAM_OP_TIMEOUT
            )
            title = getattr(entity, "title", None) or getattr(entity, "first_name", None) or t["display"]
            return True, None, {"title": title, "type": "public", "id": getattr(entity, "id", None)}
        else:
            res = await safe_telegram_operation(
                client(CheckChatInviteRequest(t["value"])), timeout=TELEGRAM_OP_TIMEOUT
            )
            title = getattr(res, "title", None) or getattr(getattr(res, "chat", None), "title", None) or t["display"]
            return True, None, {"title": title, "type": "private", "raw": res}

    except InviteHashInvalidError:
        return False, "Link invite private tidak valid atau sudah kadaluarsa", None
    except InviteHashExpiredError:
        return False, "Link invite private sudah expired", None
    except UserAlreadyParticipantError:
        return True, None, {"title": t["display"], "type": t["type"], "already_joined": True}
    except asyncio.TimeoutError:
        return False, "Timeout saat validasi target", None
    except Exception as e:
        err_str = str(e)
        if "Cannot find any entity" in err_str or "USERNAME_NOT_OCCUPIED" in err_str:
            return False, f"Username `{t['display']}` tidak ditemukan", None
        return False, f"Gagal validasi `{t['display']}`: {err_str}", None
    finally:
        await safe_disconnect(client)

async def validasi_grup_channel(api_id, api_hash, string_sesi, grup_username):
    ok, err, info = await validasi_join_target(api_id, api_hash, string_sesi, grup_username)
    return ok, err

async def join_grup_async(nama_akun, data, target: dict | str):
    """Join ke 1 target (public atau private invite) untuk 1 akun."""
    t = _normalize_target(target)
    client = None
    nomor = data.get("nomor_telepon", "N/A")

    try:
        client = get_telegram_client(
            data["string_sesi"],
            data["api_id"],
            data["api_hash"],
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

        if t["type"] == "public":
            try:
                entity = await safe_telegram_operation(
                    client.get_entity(t["value"]), timeout=TELEGRAM_OP_TIMEOUT
                )
                await safe_telegram_operation(
                    client(JoinChannelRequest(entity)), timeout=TELEGRAM_OP_TIMEOUT
                )
            except UserAlreadyParticipantError:
                update_account_status(nomor, "aktif", "Sudah member (join grup)")
                return True, "ALREADY_JOINED"
        else:
            try:
                await safe_telegram_operation(
                    client(ImportChatInviteRequest(t["value"])), timeout=TELEGRAM_OP_TIMEOUT
                )
            except UserAlreadyParticipantError:
                update_account_status(nomor, "aktif", "Sudah member (join grup)")
                return True, "ALREADY_JOINED"
            except InviteRequestSentError:
                update_account_status(nomor, "aktif", "Request join terkirim")
                return True, "REQUEST_SENT"

        update_account_status(nomor, "aktif", "Berhasil join grup")
        return True, None

    except asyncio.TimeoutError:
        update_account_status(nomor, "timeout", "Timeout saat join grup")
        return False, "TIMEOUT: Akun tidak merespon saat join"
    except FloodWaitError as e:
        update_account_status(nomor, "flood_wait", f"FloodWait {e.seconds}s")
        return False, f"FLOOD_WAIT: Harus tunggu {e.seconds} detik"
    except (UserDeactivatedBanError, InputUserDeactivatedError) as e:
        update_account_status(nomor, "terblokir", str(e))
        return False, "BANNED: Akun dinonaktifkan/banned"
    except AuthKeyUnregisteredError as e:
        update_account_status(nomor, "expired", str(e))
        return False, "EXPIRED: Session tidak valid"
    except (PeerFloodError, UserBannedInChannelError, ChatWriteForbiddenError) as e:
        update_account_status(nomor, "dibatasi", str(e))
        return False, f"RESTRICTED: {type(e).__name__}"
    except ChannelsTooMuchError:
        update_account_status(nomor, "dibatasi", "Limit channel/grup tercapai (ChannelsTooMuch)")
        return False, "CHANNELS_TOO_MUCH: Akun mencapai limit maksimal grup/channel"
    except (InviteHashInvalidError, InviteHashExpiredError) as e:
        return False, f"INVITE_INVALID: Link invite tidak valid/expired ({type(e).__name__})"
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

async def proses_join_semua_akun_async(
    targets_input,
    akun_list=None,
    delay_detik=3,
    parallel_batch=3,
    cancel_event=None,
    stats_hook=None,
    pause_event=None,
):
    if isinstance(targets_input, list):
        targets = [_normalize_target(t) for t in targets_input]
    else:
        parsed = parse_join_target(str(targets_input))
        targets = [parsed] if parsed else [_normalize_target(str(targets_input))]

    if not targets:
        return "❌ Tidak ada target join yang valid."

    if akun_list is None:
        akun_list = await db_find(collection, {})

    if not akun_list:
        return "⚠️ Tidak ada akun yang tersimpan di database."

    hasil = []
    mode_label = f"PARALEL ({parallel_batch} akun/batch)" if parallel_batch > 1 else "SEKUENSIAL"
    target_header = (
        f"🎯 Target: `{targets[0]['display']}`"
        if len(targets) == 1
        else f"🎯 Target: *{len(targets)} target* (bulk)"
    )
    hasil.append(f"👥 *Memproses join ke {len(akun_list)} akun...*\n")
    hasil.append(target_header)
    hasil.append(f"⚡ Mode: {mode_label}\n")
    hasil.append("⏳ *Mohon tunggu, sedang diproses...*\n")

    sukses = 0
    gagal = 0
    dilewati = 0
    total_ops = len(akun_list) * len(targets)
    done_ops = 0
    cancelled = False
    detail_errors = {}

    akun_aktif = []
    for idx, akun in enumerate(akun_list, 1):
        nama_akun = akun.get("name", "Unknown")
        nomor = akun.get("nomor_telepon", "N/A")
        akun_status = akun.get("status", "aktif")

        if akun_status in SKIP_STATUSES:
            dilewati += len(targets)
            done_ops += len(targets)
            alasan_skip = akun.get("status_alasan", akun_status)
            hasil.append(
                f"{idx}. ⏭️ `{nomor}` ({nama_akun}) — SKIP: {akun_status} ({shorten_text(alasan_skip, 50)})"
            )
            log_action(
                "gabung_grup",
                {
                    "nomor_telepon": nomor,
                    "nama": nama_akun,
                    "target": targets[0]["display"],
                    "status": "dilewati",
                    "alasan": f"status akun: {akun_status}",
                },
            )
        else:
            akun_aktif.append((idx, akun))

    for target_idx, target_item in enumerate(targets, 1):
        if cancel_event and cancel_event.is_set():
            cancelled = True
            break

        if len(targets) > 1:
            hasil.append(f"\n📌 *Target {target_idx}/{len(targets)}:* `{target_item['display']}`")

        for batch_start in range(0, len(akun_aktif), parallel_batch if parallel_batch > 0 else 1):
            if cancel_event and cancel_event.is_set():
                cancelled = True
                break

            batch = akun_aktif[batch_start : batch_start + (parallel_batch if parallel_batch > 0 else 1)]

            async def _join_satu(idx_akun_tuple, t_item=target_item):
                idx, akun = idx_akun_tuple
                nama_akun = akun.get("name", "Unknown")
                return idx, akun, await join_grup_async(nama_akun, akun, t_item)

            tasks = [_join_satu(item) for item in batch]
            for completed_task in asyncio.as_completed(tasks):
                done_ops += 1
                try:
                    result = await completed_task
                    idx, akun, (success, err) = result
                    nama_akun = akun.get("name", "Unknown")
                    nomor = akun.get("nomor_telepon", "N/A")

                    if success:
                        sukses += 1
                        note = ""
                        if err == "ALREADY_JOINED":
                            note = " _(sudah member)_"
                        elif err == "REQUEST_SENT":
                            note = " _(request terkirim)_"
                        hasil.append(f"{idx}. ✅ `{nomor}` ({nama_akun}){note}")
                        log_action(
                            "gabung_grup",
                            {
                                "nomor_telepon": nomor,
                                "nama": nama_akun,
                                "target": target_item["display"],
                                "status": "sukses",
                                "note": err,
                            },
                        )
                    else:
                        gagal += 1
                        err_category = (err or "unknown").split(":")[0].strip()
                        detail_errors[err_category] = detail_errors.get(err_category, 0) + 1
                        hasil.append(f"{idx}. ❌ `{nomor}` ({nama_akun}) — {shorten_text(err, 100)}")
                        log_action(
                            "gabung_grup",
                            {
                                "nomor_telepon": nomor,
                                "nama": nama_akun,
                                "target": target_item["display"],
                                "status": "gagal",
                                "error": err,
                            },
                        )

                except Exception as e:
                    gagal += 1
                    err_str = str(e)
                    err_category = type(e).__name__
                    detail_errors[err_category] = detail_errors.get(err_category, 0) + 1
                    hasil.append(f"❌ Akun bermasalah — {shorten_text(err_str, 100)}")

                if stats_hook:
                    try:
                        await stats_hook({
                            "done": done_ops,
                            "total": total_ops,
                            "sukses": sukses,
                            "gagal": gagal,
                            "skip": dilewati,
                            "current_target": target_item["display"],
                            "current_target_idx": target_idx,
                            "total_targets": len(targets),
                        })
                    except Exception:
                        pass

            if pause_event is not None:
                while pause_event.is_set():
                    if cancel_event and cancel_event.is_set():
                        break
                    await asyncio.sleep(0.5)

            if batch_start + (parallel_batch if parallel_batch > 0 else 1) < len(akun_aktif):
                await asyncio.sleep(delay_detik)

    hasil.append(f"\n{'='*40}")
    if cancelled:
        belum = total_ops - done_ops
        hasil.append("⚠️ *Proses Join DIBATALKAN oleh user!*")
        hasil.append(f"• Selesai diproses: {done_ops}/{total_ops}")
        hasil.append(f"• Belum diproses: {belum}")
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
            hasil.append(f"  • {err_type}: {count} operasi")

    hasil.append(f"{'='*40}")

    return join_lines_truncate(hasil)

async def q_bot_gabung_scope(update, context): return await bot_inline_opt_bridge(update, context, bot_gabung_scope)
async def q_bot_gabung_confirm(update, context): return await bot_inline_opt_bridge(update, context, bot_gabung_confirm)

async def bot_gabung_grup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pesan = (update.message.text or "").strip() if update.message else ""
    if pesan.startswith("🔙"):
        return await handle_cancel(update, context)

    if not pesan:
        if update.message:
            await update.message.reply_text(
                "❌ Target tidak boleh kosong.\nMasukkan username/link grup atau upload file .txt:",
                reply_markup=get_cancel_keyboard(),
                parse_mode="Markdown",
            )
        return STATE_GABUNG_GROUP

    valid_targets, invalid_lines = parse_join_targets_text(pesan)
    return await _bot_gabung_after_parse(update, context, valid_targets, invalid_lines)

async def bot_gabung_grup_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None or update.message.document is None:
        await bot_send_main_menu(update, context, "⚠️ Tidak ada file yang diterima.")
        return STATE_MAIN_MENU

    doc = update.message.document
    if not doc.file_name or not doc.file_name.lower().endswith(".txt"):
        await update.message.reply_text(
            "❌ File harus berformat .txt (1 target per baris). Kirim ulang file:",
            reply_markup=get_cancel_keyboard(),
        )
        return STATE_GABUNG_GROUP

    file = await doc.get_file()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filepath = BASE_DIR / f"join_targets_{timestamp}.txt"
    await file.download_to_drive(custom_path=str(filepath))

    try:
        with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
    except Exception as e:
        filepath.unlink(missing_ok=True)
        await bot_send_main_menu(update, context, f"❌ Gagal membaca file: {e}")
        return STATE_MAIN_MENU
    finally:
        filepath.unlink(missing_ok=True)

    valid_targets, invalid_lines = parse_join_targets_text(content)
    return await _bot_gabung_after_parse(update, context, valid_targets, invalid_lines)

async def _bot_gabung_after_parse(update: Update, context: ContextTypes.DEFAULT_TYPE, valid_targets: list, invalid_lines: list):
    if not valid_targets:
        msg = "❌ Tidak ada target yang valid ditemukan."
        if invalid_lines:
            preview_inv = ", ".join([f"`{l}`" for l in invalid_lines[:3]])
            msg += f"\nContoh input yang tidak dikenali: {preview_inv}\n\nMasukkan target yang benar:"
        if update.message:
            await update.message.reply_text(msg, reply_markup=get_cancel_keyboard(), parse_mode="Markdown")
        return STATE_GABUNG_GROUP

    context.user_data["gabung_targets"] = valid_targets

    akun_list = await db_find(collection, {})
    if not akun_list:
        await bot_send_main_menu(update, context, "⚠️ Tidak ada akun yang tersimpan di database.")
        return STATE_MAIN_MENU

    context.user_data["gabung_all_akun_list"] = akun_list

    if len(valid_targets) == 1:
        t = valid_targets[0]
        if update.message:
            await update.message.reply_text(f"🔍 Memvalidasi `{t['display']}`... Mohon tunggu.")
        akun_pertama = akun_list[0]
        ok, err, info = await validasi_join_target(
            akun_pertama["api_id"], akun_pertama["api_hash"], akun_pertama["string_sesi"], t
        )
        if not ok:
            if update.message:
                await update.message.reply_text(
                    f"❌ Target `{t['display']}` tidak valid:\n{err}\n\nMasukkan target yang benar:",
                    reply_markup=get_cancel_keyboard(),
                    parse_mode="Markdown",
                )
            return STATE_GABUNG_GROUP
        target_label = f"`{t['display']}` ({info.get('title', '')})" if info else f"`{t['display']}`"
    else:
        target_label = f"*{len(valid_targets)} target* (bulk)"
        if invalid_lines:
            if update.message:
                await update.message.reply_text(
                    f"⚠️ {len(invalid_lines)} baris di-skip karena format tidak valid.",
                    parse_mode="Markdown",
                )

    msg = (
        f"✅ Target valid: {target_label}\n\n"
        f"📊 Total akun tersedia: *{len(akun_list)} akun*\n\n"
        "Pilih akun yang akan digunakan:"
    )
    if update.message:
        await update.message.reply_text(msg, reply_markup=get_akun_scope_keyboard(), parse_mode="Markdown")
    return STATE_GABUNG_SCOPE

async def bot_gabung_scope(update: Update, context: ContextTypes.DEFAULT_TYPE):
    def _fmt_targets_summary(targets):
        if not targets:
            return "(tidak ada)"
        if len(targets) == 1:
            t = targets[0]
            tipe = "🔒 private" if t["type"] == "private" else "🌐 public"
            return f"`{t['display']}` ({tipe})"
        preview = ", ".join([f"`{t['display']}`" for t in targets[:3]])
        if len(targets) > 3:
            preview += f", … (+{len(targets) - 3})"
        return f"*{len(targets)} target* — {preview}"

    pesan = (update.message.text or "").strip() if update.message else ""
    if pesan.startswith("🔙"):
        return await handle_cancel(update, context)

    targets = context.user_data.get("gabung_targets") or []

    # Priority 1: Check waiting flags first
    if context.user_data.get("gabung_waiting_jumlah"):
        akun_list = context.user_data.get("gabung_all_akun_list") or await db_find(collection, {})
        try:
            jumlah = int(pesan)
        except ValueError:
            if update.message:
                await update.message.reply_text(
                    "❌ Input harus berupa angka. Coba lagi:",
                    reply_markup=get_cancel_keyboard(),
                )
            return STATE_GABUNG_SCOPE
        if jumlah < 1 or jumlah > len(akun_list):
            if update.message:
                await update.message.reply_text(
                    f"❌ Jumlah harus antara 1-{len(akun_list)}. Coba lagi:",
                    reply_markup=get_cancel_keyboard(),
                )
            return STATE_GABUNG_SCOPE
        context.user_data.pop("gabung_waiting_jumlah", None)
        akun_terpilih = akun_list[:jumlah]
        context.user_data["gabung_akun_list"] = akun_terpilih
        settings = get_user_settings(context)
        estimasi = estimate_time(len(akun_terpilih) * max(1, len(targets)), settings.get("join_delay", 3))
        if update.message:
            await update.message.reply_text(
                f"📦 *RINGKASAN JOIN*\n\n"
                f"👥 Target: {_fmt_targets_summary(targets)}\n"
                f"📊 Jumlah akun: {len(akun_terpilih)}\n"
                f"⏱️ Estimasi: {estimasi}\n\n"
                f"Konfirmasi untuk melanjutkan.",
                reply_markup=get_confirm_keyboard(),
                parse_mode="Markdown",
            )
        return STATE_GABUNG_CONFIRM

    # Priority 2: Menu choices
    if pesan == "📋 Semua Akun":
        akun_list = await db_find(collection, {})
        context.user_data["gabung_akun_list"] = akun_list
        settings = get_user_settings(context)
        estimasi = estimate_time(len(akun_list) * max(1, len(targets)), settings.get("join_delay", 3))
        if update.message:
            await update.message.reply_text(
                f"📦 *RINGKASAN JOIN*\n\n"
                f"👥 Target: {_fmt_targets_summary(targets)}\n"
                f"📊 Jumlah akun: {len(akun_list)}\n"
                f"⏱️ Estimasi: {estimasi}\n\n"
                f"Konfirmasi untuk melanjutkan.",
                reply_markup=get_confirm_keyboard(),
                parse_mode="Markdown",
            )
        return STATE_GABUNG_CONFIRM

    if pesan == "🔢 Jumlah Tertentu":
        akun_list = await db_find(collection, {})
        context.user_data["gabung_all_akun_list"] = akun_list
        if update.message:
            await update.message.reply_text(
                f"🔢 Masukkan jumlah akun untuk join (1-{len(akun_list)}):",
                reply_markup=get_cancel_keyboard(),
            )
        context.user_data["gabung_waiting_jumlah"] = True
        return STATE_GABUNG_SCOPE

    if pesan == "🏷️ Berdasarkan Tag":
        if update.message:
            await update.message.reply_text(
                "🏷️ Masukkan nama tag (contoh: marketing):",
                reply_markup=get_cancel_keyboard(),
            )
        return STATE_GABUNG_TAG

    if pesan.isdigit():
        akun_list = context.user_data.get("gabung_all_akun_list") or await db_find(collection, {})
        jumlah = int(pesan)
        if jumlah < 1 or jumlah > len(akun_list):
            if update.message:
                await update.message.reply_text(
                    f"❌ Jumlah harus antara 1-{len(akun_list)}. Coba lagi:",
                    reply_markup=get_cancel_keyboard(),
                )
            return STATE_GABUNG_SCOPE
        akun_terpilih = akun_list[:jumlah]
        context.user_data["gabung_akun_list"] = akun_terpilih
        settings = get_user_settings(context)
        estimasi = estimate_time(len(akun_terpilih) * max(1, len(targets)), settings.get("join_delay", 3))
        if update.message:
            await update.message.reply_text(
                f"📦 *RINGKASAN JOIN*\n\n"
                f"👥 Target: {_fmt_targets_summary(targets)}\n"
                f"📊 Jumlah akun: {len(akun_terpilih)}\n"
                f"⏱️ Estimasi: {estimasi}\n\n"
                f"Konfirmasi untuk melanjutkan.",
                reply_markup=get_confirm_keyboard(),
                parse_mode="Markdown",
            )
        return STATE_GABUNG_CONFIRM

    if update.message:
        await update.message.reply_text(
            "❌ Pilihan tidak valid. Gunakan tombol di bawah:",
            reply_markup=get_akun_scope_keyboard(),
        )
    return STATE_GABUNG_SCOPE

async def bot_gabung_tag(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pesan = (update.message.text or "").strip() if update.message else ""
    if pesan.startswith("🔙"):
        return await handle_cancel(update, context)

    tag = pesan.strip().lower()
    if not tag:
        if update.message:
            await update.message.reply_text(
                "❌ Tag tidak boleh kosong. Masukkan tag lagi:",
                reply_markup=get_cancel_keyboard(),
            )
        return STATE_GABUNG_TAG

    akun_list = await db_find(collection, {})
    akun_terpilih = [
        a for a in akun_list if tag in [t.lower() for t in (a.get("tags", []) or [])]
    ]
    if not akun_terpilih:
        if update.message:
            await update.message.reply_text(
                "⚠️ Tidak ada akun dengan tag tersebut. Masukkan tag lain:",
                reply_markup=get_cancel_keyboard(),
            )
        return STATE_GABUNG_TAG

    context.user_data["gabung_akun_list"] = akun_terpilih
    settings = get_user_settings(context)
    targets = context.user_data.get("gabung_targets") or []
    estimasi = estimate_time(len(akun_terpilih) * max(1, len(targets)), settings.get("join_delay", 3))

    if len(targets) <= 1:
        t = targets[0] if targets else {"display": "(tidak ada)", "type": "public"}
        tipe = "🔒 private" if t.get("type") == "private" else "🌐 public"
        target_summary = f"`{t['display']}` ({tipe})"
    else:
        preview = ", ".join([f"`{t['display']}`" for t in targets[:3]])
        if len(targets) > 3:
            preview += f", … (+{len(targets) - 3})"
        target_summary = f"*{len(targets)} target* — {preview}"

    if update.message:
        await update.message.reply_text(
            f"📦 *RINGKASAN JOIN*\n\n"
            f"👥 Target: {target_summary}\n"
            f"📊 Jumlah akun: {len(akun_terpilih)}\n"
            f"🏷️ Tag: `{tag}`\n"
            f"⏱️ Estimasi: {estimasi}\n\n"
            f"Konfirmasi untuk melanjutkan.",
            reply_markup=get_confirm_keyboard(),
            parse_mode="Markdown",
        )
    return STATE_GABUNG_CONFIRM

async def bot_gabung_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pesan = (update.message.text or "").strip() if update.message else ""
    if pesan.startswith("🔙") or pesan == "❌ Batal":
        return await handle_cancel(update, context)

    targets = context.user_data.get("gabung_targets") or []
    akun_list = context.user_data.get("gabung_akun_list") or []
    if not targets or not akun_list:
        await bot_send_main_menu(update, context, "⚠️ Data tidak lengkap. Silakan ulangi.")
        return STATE_MAIN_MENU

    chat = update.effective_chat
    if not chat:
        return STATE_MAIN_MENU
    chat_id = chat.id
    settings = get_user_settings(context)

    total_tasks = len(akun_list) * len(targets)

    cancel_event = asyncio.Event()
    pause_event = asyncio.Event()
    context.user_data["repeat_cancel_event"] = cancel_event
    context.user_data["repeat_done"] = False

    if len(targets) <= 1:
        t = targets[0]
        tipe = ICON["locked"] + " private" if t.get("type") == "private" else ICON["public"] + " public"
        target_summary = f"`{t['display']}` ({tipe})"
    else:
        target_summary = f"*{len(targets)} target* (bulk)"

    run_id = _uuid.uuid4().hex[:10]
    user = update.effective_user
    user_id = user.id if user else 0
    register_runtime_control("gabung", run_id, cancel_event, pause_event, user_id)

    start_ts = _now_ts()
    initial_text = render_live_dashboard(
        title="BULK JOIN BERJALAN", icon=ICON["running"],
        target_summary=target_summary, accounts_count=len(akun_list),
        done=0, total=total_tasks, sukses=0, gagal=0, skip=0,
        start_ts=start_ts, current_line="Mempersiapkan batch pertama...",
    )
    live = await LiveMessage.create(
        context.bot, chat_id, initial_text=initial_text,
        reply_markup=build_runtime_inline_keyboard(run_id, kind="gabung"),
    )

    async def _stats_hook(stats):
        paused = pause_event.is_set()
        frame = SPINNER_FRAMES[(int(_now_ts() * 2) % len(SPINNER_FRAMES))]
        current_line = (
            f"{frame} Target {stats.get('current_target_idx', 1)}/{stats.get('total_targets', 1)}: "
            f"{stats.get('current_target', '-')}"
        )
        if paused:
            current_line = "⏸ PAUSED — tekan Resume untuk lanjut"
        txt = render_live_dashboard(
            title="BULK JOIN BERJALAN" + (" ⏸" if paused else ""),
            icon=ICON["running"],
            target_summary=target_summary,
            accounts_count=len(akun_list),
            done=stats["done"], total=total_tasks,
            sukses=stats["sukses"], gagal=stats["gagal"], skip=stats.get("skip", 0),
            start_ts=start_ts, current_line=current_line,
        )
        await live.update(txt, reply_markup=build_runtime_inline_keyboard(run_id, kind="gabung", paused=paused))

    async def run_gabung_task():
        try:
            hasil = await proses_join_semua_akun_async(
                targets,
                akun_list=akun_list,
                delay_detik=settings.get("join_delay", 3),
                parallel_batch=settings.get("parallel_batch", 3),
                cancel_event=cancel_event,
                stats_hook=_stats_hook,
                pause_event=pause_event,
            )
            context.user_data["last_group"] = targets[0]["original"]
            context.user_data["last_gabung_targets"] = targets
            set_last_action(
                context, "gabung_grup",
                {"grup_username": targets[0]["original"],
                 "targets": targets, "akun_list": akun_list},
            )
            context.user_data["repeat_done"] = True
            final_txt = (
                f"{ICON['done']} *BULK JOIN SELESAI*\n\n"
                f"{ICON['timer']} Durasi: *{fmt_duration(_now_ts() - start_ts)}*\n\n"
                + hasil[:3600]
            )
            await live.finalize(final_txt)
            await send_toast(
                context.bot, chat_id,
                f"{ICON['success']} Bulk join selesai ({fmt_duration(_now_ts() - start_ts)})",
                duration=8,
            )
        except Exception as e:
            context.user_data["repeat_done"] = True
            await live.finalize(f"{ICON['error']} *Error:* {e}")
        finally:
            unregister_runtime_control("gabung", run_id)

    task = asyncio.create_task(run_gabung_task())
    context.user_data["repeat_task"] = task
    return STATE_REPEAT_RUNNING
