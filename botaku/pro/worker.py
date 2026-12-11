"""Scheduler/worker TeleKu Pro Fase 2.

Menjalankan jadwal automation yang jatuh tempo dari repository (Supabase):
ambil ``due_schedules`` -> buat job -> jalankan automation milik owner ->
``finish_job`` -> majukan ``next_run_at``. Semua akses automation/job
terfilter ``owner_id`` dari baris jadwal; jadwal yang automation/profile-nya
hilang tetap dimajukan agar tidak macet di antrean due selamanya.

Runner default adalah ``botaku.pro.services.run_automation`` (lazy import,
mockable lewat parameter ``runner`` untuk test).
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import re
from datetime import datetime, timedelta, timezone

logger = logging.getLogger("teleku.pro.worker")

DEFAULT_INTERVAL = 30


def _fallback_compute_next_run(mode, value, timezone_name, now=None):
    """Cadangan bila services.compute_next_run belum tersedia.

    daily 'HH:MM' di timezone user, interval detik >=60. Return aware UTC.
    """
    from zoneinfo import ZoneInfo

    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if mode == "interval":
        seconds = max(60, int(value))
        return now + timedelta(seconds=seconds)
    # daily
    try:
        tz = ZoneInfo(timezone_name or "Asia/Jakarta")
    except Exception:
        tz = ZoneInfo("Asia/Jakarta")
    hour, minute = (int(p) for p in str(value).split(":", 1))
    local_now = now.astimezone(tz)
    candidate = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= local_now:
        candidate += timedelta(days=1)
    return candidate.astimezone(timezone.utc)


def _compute_next_run(mode, value, timezone_name, now=None):
    try:
        from .services import compute_next_run

        return compute_next_run(mode, value, timezone_name, now=now)
    except Exception:
        return _fallback_compute_next_run(mode, value, timezone_name, now=now)


_SECRET_RE = re.compile(r"[A-Za-z0-9_\-+/=]{24,}")


def _safe_text(value, limit=500) -> str:
    return _SECRET_RE.sub("[redacted]", str(value))[:limit]


async def _call_runner(runner, repo, vault, profile, automation, target,
                       loop_count=None):
    """Panggil runner sekali saja.

    Signature dicek di depan: fallback TypeError lama akan menjalankan
    ulang automation (kirim dobel) bila TypeError muncul dari DALAM runner.
    """
    kwargs = {}
    if loop_count is not None:
        try:
            params = inspect.signature(runner).parameters
            accepts = ("loop_count" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in params.values()))
        except (TypeError, ValueError):
            accepts = True
        if accepts:
            kwargs["loop_count"] = loop_count
    return await runner(repo, vault, profile, automation, target, **kwargs)


def _default_runner():
    from .services import run_automation

    return run_automation


def _schedule_fields(schedule: dict):
    mode = schedule.get("mode") or schedule.get("schedule_type") or "daily"
    value = schedule.get("value", schedule.get("schedule_value"))
    tz_name = schedule.get("timezone") or schedule.get("tz") or "Asia/Jakarta"
    return mode, value, tz_name


async def _advance(repo, schedule: dict, now: datetime, expected=None):
    """Majukan next_run_at; return datetime berikutnya atau None bila gagal.

    ``expected`` = nilai next_run_at yang sedang tersimpan (untuk claim
    kedua anti-burst, nilai lama di dict schedule sudah basi).
    """
    mode, value, tz_name = _schedule_fields(schedule)
    try:
        next_run = _compute_next_run(mode, value, tz_name, now=now)
        claim = getattr(repo, "claim_schedule", None)
        current = expected if expected is not None else schedule.get("next_run_at")
        if claim is not None and current:
            ok = await claim(schedule["id"], str(current),
                             next_run.isoformat())
            return next_run if ok else None
        await repo.mark_schedule_ran(schedule["id"], next_run.isoformat())
        return next_run
    except Exception as exc:  # jangan sampai satu jadwal rusak menghentikan loop
        logger.warning("Gagal memajukan jadwal %s: %s", schedule.get("id"),
                       _safe_text(exc, 200))
        return None


async def run_due_schedules(repo, vault, *, now=None, runner=None, notify=None) -> int:
    """Jalankan semua jadwal yang due. Return jumlah jadwal yang dieksekusi.

    Jadwal yang profile/automation-nya tidak ditemukan tidak dieksekusi
    (tidak dihitung) tapi ``next_run_at``-nya tetap dimajukan.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    due = await repo.due_schedules(now.isoformat())
    if not due:
        return 0
    if runner is None:
        runner = _default_runner()

    executed = 0
    seen_ids = set()
    for schedule in due:
        sid = schedule.get("id")
        if sid is not None:
            if sid in seen_ids:  # agregasi multi-shard bisa menggandakan
                continue
            seen_ids.add(sid)
        # Klaim jadwal SEBELUM menjalankan: next_run_at maju duluan agar
        # worker/instance lain tidak mengambil jadwal yang sama (dobel-run).
        claimed_next = await _advance(repo, schedule, now)
        if claimed_next is None:
            continue  # sudah diklaim worker/instance lain
        owner_id = schedule.get("owner_id")
        automation_id = schedule.get("automation_id")
        target = schedule.get("target")
        try:
            profile = await repo.get_profile_by_id(owner_id)
            if not profile:
                logger.warning(
                    "Jadwal %s dilewati: profile owner %s tidak ditemukan",
                    schedule.get("id"), owner_id,
                )
                continue
            if (profile.get("status") or "active") in (
                    "banned", "suspended", "deleted"):
                logger.warning("Jadwal %s dilewati: owner %s %s",
                               schedule.get("id"), owner_id,
                               profile.get("status"))
                continue
            automation = await repo.get_automation(owner_id, automation_id)
            if not automation:
                logger.warning(
                    "Jadwal %s dilewati: automation %s tidak ditemukan untuk owner",
                    schedule.get("id"), automation_id,
                )
                continue

            job = await repo.create_job(owner_id, "automation", {
                "schedule_id": schedule.get("id"),
                "automation_id": automation_id,
                "target": target,
            })
            executed += 1
            try:
                result = await _call_runner(runner, repo, vault, profile, automation, target)
                gagal = (result or {}).get("gagal", 0) if isinstance(result, dict) else 0
                status = "failed" if gagal else "succeeded"
                summary = (
                    f"loops={result.get('loops')} sukses={result.get('sukses')} "
                    f"gagal={gagal}"
                    if isinstance(result, dict) else str(result)
                )
                await repo.finish_job(owner_id, job["id"], status, _safe_text(summary))
                await _notify_owner(repo, owner_id, {**job, "status": status},
                                    summary[:500], notify)
            except asyncio.CancelledError:
                await repo.finish_job(owner_id, job["id"], "failed", "dibatalkan")
                raise
            except Exception as exc:
                logger.warning(
                    "Automation jadwal %s gagal: %s", schedule.get("id"),
                    _safe_text(exc, 200))
                await repo.finish_job(
                    owner_id, job["id"], "failed", _safe_text(exc)
                )
                await _notify_owner(repo, owner_id, {**job, "status": "failed"},
                                    _safe_text(exc), notify)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Satu jadwal rusak (profile/create_job error) tidak boleh
            # menghentikan jadwal due lain di putaran yang sama.
            logger.warning("Jadwal %s gagal diproses: %s",
                           schedule.get("id"), _safe_text(exc, 200))
        finally:
            # Anti-burst: run yang lebih lama dari interval tidak boleh
            # membuat next_run_at tertinggal di masa lalu (langsung due lagi).
            mode, _v, _tz = _schedule_fields(schedule)
            finished = datetime.now(timezone.utc)
            if (mode == "interval" and claimed_next is not None
                    and claimed_next <= finished):
                await _advance(repo, schedule, finished,
                               expected=claimed_next.isoformat())
    return executed


async def scheduler_loop(repo, vault, interval=DEFAULT_INTERVAL, *, runner=None, notify=None):
    """Loop scheduler: cek jadwal due tiap ``interval`` detik.

    Berhenti rapi saat task di-cancel (CancelledError diteruskan).
    Error satu putaran tidak menghentikan loop.
    """
    interval = max(1, interval or DEFAULT_INTERVAL)
    logger.info("Scheduler TeleKu Pro jalan (interval %ss)", interval)
    try:
        while True:
            try:
                ran = await run_due_schedules(repo, vault, runner=runner, notify=notify)
                if ran:
                    logger.info("Scheduler menjalankan %s jadwal", ran)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Scheduler loop error: %s", _safe_text(exc, 200))
            await asyncio.sleep(interval)
    except asyncio.CancelledError:
        logger.info("Scheduler TeleKu Pro berhenti")
        raise


# ---------------------------------------------------------------- Fase 5
# Antrean job persisten: claim -> progress -> run -> finish -> notify.
# Job dibuat handler/webhook (kind "automation", payload automation_id,
# target, loop_count opsional). Method repo claim_next_job /
# update_job_progress / requeue_stale_jobs sesuai FASE5_CONTRACT;
# dicek defensif agar worker lama tetap jalan sebelum migration 005.

QUEUE_INTERVAL = 5
STALE_JOB_SECONDS = 900


def _format_job_notification(job, result_text):
    try:
        from .notify import format_job_notification

        return format_job_notification(job, result_text)
    except Exception:
        status = (job or {}).get("status") or "selesai"
        kind = (job or {}).get("kind") or "job"
        return f"🔔 Job {kind} {status}: {result_text}"


async def _notify_owner(repo, owner_id, job, result_text, notify):
    """Kirim notifikasi ke pemilik job; gagal diam, tidak mengganggu job."""
    if notify is None:
        return
    try:
        profile = await repo.get_profile_by_id(owner_id)
        telegram_id = (profile or {}).get("telegram_user_id")
        if not telegram_id:
            return
        text = _format_job_notification(job, result_text)
        maybe = notify(telegram_id, text)
        if asyncio.iscoroutine(maybe):
            await maybe
    except Exception as exc:
        logger.warning("Notifikasi job gagal: %s", type(exc).__name__)


async def _progress(repo, owner_id, job_id, progress, result=""):
    fn = getattr(repo, "update_job_progress", None)
    if fn is None:
        return
    try:
        await fn(owner_id, job_id, max(0, min(100, int(progress))), result)
    except Exception as exc:
        logger.warning("Update progress job %s gagal: %s", job_id, _safe_text(exc, 200))


async def run_next_queued_job(repo, vault, *, worker_id="worker-1",
                              runner=None, notify=None) -> bool:
    """Claim & jalankan satu job antrean. True bila ada job diproses."""
    claim = getattr(repo, "claim_next_job", None)
    if claim is None:
        return False
    job = await claim(worker_id)
    if not job:
        return False
    owner_id = job.get("owner_id")
    payload = job.get("payload") or {}
    if not isinstance(payload, dict):
        payload = {}
    kind = job.get("kind") or "automation"
    if runner is None:
        runner = _default_runner()

    async def fail(reason):
        await repo.finish_job(owner_id, job["id"], "failed", _safe_text(reason))
        await _notify_owner(repo, owner_id, {**job, "status": "failed"},
                            _safe_text(reason), notify)
        return True

    if kind != "automation":
        return await fail(f"jenis job tidak dikenal: {kind}")
    try:
        profile = await repo.get_profile_by_id(owner_id)
        if not profile:
            return await fail("profile pemilik tidak ditemukan")
        if (profile.get("status") or "active") in (
                "banned", "suspended", "deleted"):
            return await fail(f"pemilik {profile.get('status')}")
        automation_id = payload.get("automation_id")
        automation = await repo.get_automation(owner_id, automation_id)
        if not automation:
            shared = getattr(repo, "get_shared_automation", None)
            if shared is not None:
                automation = await shared(owner_id, automation_id)
        if not automation:
            return await fail("automation tidak ditemukan")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        # Tanpa ini job macet "running" -> requeue stale -> gagal lagi
        # selamanya (poison job) dan memblokir antrean tiap putaran.
        logger.warning("Job antrean %s gagal persiapan: %s",
                       job.get("id"), _safe_text(exc, 200))
        return await fail(exc)
    target = payload.get("target")
    await _progress(repo, owner_id, job["id"], 10, "mulai")
    try:
        raw_loop = payload.get("loop_count", payload.get("loop", 1))
        try:
            loop_count = max(1, min(int(raw_loop or 1), 100))
        except (TypeError, ValueError):
            loop_count = 1
        result = await _call_runner(runner, repo, vault, profile, automation,
                                    target, loop_count=loop_count)
        gagal = (result or {}).get("gagal", 0) if isinstance(result, dict) else 0
        status = "failed" if gagal else "succeeded"
        summary = _safe_text(
            f"loops={result.get('loops')} sukses={result.get('sukses')} gagal={gagal}"
            if isinstance(result, dict) else str(result))
        await _progress(repo, owner_id, job["id"], 100, summary)
        await repo.finish_job(owner_id, job["id"], status, summary)
        await _notify_owner(repo, owner_id, {**job, "status": status},
                            summary, notify)
    except asyncio.CancelledError:
        await repo.finish_job(owner_id, job["id"], "failed", "dibatalkan")
        raise
    except Exception as exc:
        logger.warning("Job antrean %s gagal: %s", job.get("id"), _safe_text(exc, 200))
        return await fail(exc)
    return True


async def job_queue_loop(repo, vault, interval=QUEUE_INTERVAL, *,
                         runner=None, notify=None, worker_id="worker-1",
                         stale_seconds=STALE_JOB_SECONDS):
    """Loop antrean: requeue job stale berkala, drain job, tidur bila kosong."""
    interval = max(1, interval or QUEUE_INTERVAL)
    logger.info("Job queue TeleKu Pro jalan (interval %ss)", interval)
    last_requeue = 0.0
    try:
        while True:
            try:
                now = asyncio.get_running_loop().time()
                requeue = getattr(repo, "requeue_stale_jobs", None)
                if requeue is not None and now - last_requeue >= 60:
                    last_requeue = now
                    n = await requeue(stale_seconds)
                    if n:
                        logger.info("%s job stale dikembalikan ke antrean", n)
                ran = await run_next_queued_job(
                    repo, vault, worker_id=worker_id, runner=runner,
                    notify=notify)
                if ran:
                    continue  # drain berikutnya tanpa tidur
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Job queue loop error: %s", _safe_text(exc, 200))
            await asyncio.sleep(interval)
    except asyncio.CancelledError:
        logger.info("Job queue TeleKu Pro berhenti")
        raise
