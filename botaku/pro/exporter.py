"""Export/import data user TeleKu Pro — TANPA secret.

Yang diexport: templates, automations, schedules, favorites, groups,
settings. Akun Telegram (session/api_hash/password_2fa/nomor) TIDAK pernah ikut:
akun tidak bisa dipindah lewat file export, user menambah ulang akunnya
di bot tujuan. Semua kunci berbau secret dibuang rekursif sebagai
jaring pengaman, walau sumbernya seharusnya sudah bersih.

Format:
    {"format": "teleku-pro-export", "version": 1, "exported_at": iso,
     "templates": [{"name", "body"}],
     "automations": [{"name", "steps"}],
     "schedules": [{"automation_name", "mode", "value", "target",
                    "timezone", "enabled"}],
     "favorites": [{"target", "label"}],
     "groups": [{"name"}],
     "settings": {...}}

Import idempotent: item dengan nama/target yang sudah ada dilewati.
Jadwal dihubungkan ke automation lewat nama (id berubah antar bot).
"""
from __future__ import annotations

import copy
import inspect
import math
from datetime import datetime, timezone

EXPORT_FORMAT = "teleku-pro-export"
EXPORT_VERSION = 1

_SECRET_MARKERS = (
    "session", "api_hash", "ciphertext", "phone_hash", "token",
    "password", "password_2fa", "otp", "vault", "secret", "pepper", "credential",
)


def _is_secret_key(key) -> bool:
    k = str(key).lower()
    return any(marker in k for marker in _SECRET_MARKERS)


_MAX_ITEMS = 1000
_MAX_STEPS = 50
_MAX_BODY = 10000


def _sanitize(value, _depth=0):
    """Salin dalam, buang kunci secret di semua level (kedalaman dibatasi)."""
    if _depth > 20:
        raise ValueError("data bersarang terlalu dalam")
    if isinstance(value, dict):
        return {k: _sanitize(v, _depth + 1) for k, v in value.items()
                if not _is_secret_key(k)}
    if isinstance(value, list):
        return [_sanitize(v, _depth + 1) for v in value[:_MAX_ITEMS]]
    return copy.deepcopy(value)


async def _maybe_list(repo, method, owner):
    fn = getattr(repo, method, None)
    if fn is None:
        return []
    rows = await fn(owner)
    return rows if isinstance(rows, list) else []


def _clean_str(value, *, max_len=500):
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > max_len:
        return None
    return value


async def export_user_data(repo, owner) -> dict:
    """Export semua data non-secret milik owner jadi dict JSON-safe."""
    templates = await _maybe_list(repo, "list_templates", owner)
    automations = await _maybe_list(repo, "list_automations", owner)
    schedules = await _maybe_list(repo, "list_schedules", owner)
    favorites = await _maybe_list(repo, "list_favorite_targets", owner)
    groups = await _maybe_list(repo, "list_account_groups", owner)

    settings = {}
    get_settings = getattr(repo, "get_settings", None)
    if get_settings is not None:
        raw = await get_settings(owner)
        if isinstance(raw, dict):
            settings = {k: _sanitize(v) for k, v in raw.items()
                        if not _is_secret_key(k)}

    automation_names = {a.get("id"): a.get("name") for a in automations
                        if isinstance(a, dict)}

    return {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "templates": [
            {"name": t.get("name"), "body": t.get("body", t.get("text", ""))}
            for t in templates if isinstance(t, dict)
        ],
        "automations": [
            {"name": a.get("name"), "steps": _sanitize(a.get("steps") or [])}
            for a in automations if isinstance(a, dict)
        ],
        "schedules": [
            {
                "automation_name": automation_names.get(s.get("automation_id")),
                "mode": s.get("mode"),
                "value": str(s.get("value", "")),
                "target": s.get("target"),
                "timezone": s.get("timezone") or "Asia/Jakarta",
                "enabled": bool(s.get("enabled", True)),
            }
            for s in schedules if isinstance(s, dict)
        ],
        "favorites": [
            {"target": f.get("target"), "label": f.get("label") or ""}
            for f in favorites if isinstance(f, dict)
        ],
        "groups": [
            {"name": g.get("name")} for g in groups if isinstance(g, dict)
        ],
        "settings": settings,
    }


def _section(data, key):
    value = data.get(key, [])
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"bagian '{key}' harus berupa list")
    if len(value) > _MAX_ITEMS:
        raise ValueError(f"bagian '{key}' melebihi {_MAX_ITEMS} item")
    return value


async def import_user_data(repo, owner, data) -> dict:
    """Import hasil export ke owner; return {"counts": {...}, "skipped": n}.

    Data top-level rusak -> ValueError. Item per-item tidak valid atau
    sudah ada (nama/target sama) dilewati dan dihitung di skipped.
    """
    if not isinstance(data, dict):
        raise ValueError("data import harus berupa objek JSON")
    fmt = data.get("format")
    if fmt is not None and fmt != EXPORT_FORMAT:
        raise ValueError("format file bukan export TeleKu Pro")
    version = data.get("version", EXPORT_VERSION)
    if not isinstance(version, int) or isinstance(version, bool) \
            or version != EXPORT_VERSION:
        raise ValueError(f"versi export {version!r} tidak didukung")

    counts = {"templates": 0, "automations": 0, "schedules": 0,
              "favorites": 0, "groups": 0, "settings": 0}
    skipped = 0

    # --- templates
    existing = {t.get("name") for t in
                await _maybe_list(repo, "list_templates", owner)
                if isinstance(t, dict)}
    create_template = getattr(repo, "create_template", None)
    for item in _section(data, "templates"):
        if not isinstance(item, dict) or create_template is None:
            skipped += 1
            continue
        name = _clean_str(item.get("name"), max_len=200)
        body = item.get("body", item.get("text", item.get("content")))
        if not name or not isinstance(body, str) or not body.strip() \
                or len(body) > _MAX_BODY or name in existing:
            skipped += 1
            continue
        try:
            await create_template(owner, name, body)
        except Exception:
            skipped += 1
            continue
        existing.add(name)
        counts["templates"] += 1

    # --- automations (sebelum schedules, untuk pemetaan nama -> id)
    automation_ids = {}
    for a in await _maybe_list(repo, "list_automations", owner):
        if isinstance(a, dict) and a.get("name"):
            automation_ids[a["name"]] = a.get("id")
    create_automation = getattr(repo, "create_automation", None)
    for item in _section(data, "automations"):
        if not isinstance(item, dict) or create_automation is None:
            skipped += 1
            continue
        name = _clean_str(item.get("name"), max_len=200)
        steps = item.get("steps")
        if not name or name in automation_ids \
                or not isinstance(steps, list) or not steps \
                or len(steps) > _MAX_STEPS \
                or not all(isinstance(s, dict) for s in steps):
            skipped += 1
            continue
        try:
            created = await create_automation(owner, name, _sanitize(steps))
        except Exception:
            skipped += 1
            continue
        if isinstance(created, dict):
            automation_ids[name] = created.get("id")
        counts["automations"] += 1

    # --- schedules
    existing_sched = {
        (s.get("automation_id"), s.get("mode"), str(s.get("value")),
         s.get("target"))
        for s in await _maybe_list(repo, "list_schedules", owner)
        if isinstance(s, dict)
    }
    create_schedule = getattr(repo, "create_schedule", None)
    set_enabled = getattr(repo, "set_schedule_enabled", None)
    for item in _section(data, "schedules"):
        if not isinstance(item, dict) or create_schedule is None:
            skipped += 1
            continue
        automation_id = automation_ids.get(item.get("automation_name"))
        mode = item.get("mode")
        value = item.get("value")
        target = _clean_str(item.get("target"), max_len=500)
        if not automation_id or mode not in ("daily", "interval") \
                or value is None or str(value).strip() == "" or not target:
            skipped += 1
            continue
        key = (automation_id, mode, str(value), target)
        if key in existing_sched:
            skipped += 1
            continue
        tz = _clean_str(item.get("timezone"), max_len=100) or "Asia/Jakarta"
        try:
            # Inspeksi signature dulu: retry TypeError bisa membuat
            # jadwal dobel bila TypeError muncul di dalam repo.
            try:
                params = inspect.signature(create_schedule).parameters
                accepts_tz = len(params) >= 6 or any(
                    p.kind == inspect.Parameter.VAR_POSITIONAL
                    for p in params.values())
            except (TypeError, ValueError):
                accepts_tz = True
            if accepts_tz:
                created = await create_schedule(
                    owner, automation_id, mode, value, target, tz)
            else:
                created = await create_schedule(
                    owner, automation_id, mode, value, target)
        except Exception:
            skipped += 1
            continue
        existing_sched.add(key)
        counts["schedules"] += 1
        if item.get("enabled") is False and set_enabled is not None \
                and isinstance(created, dict) and created.get("id"):
            try:
                await set_enabled(owner, created["id"], False)
            except Exception:
                pass

    # --- favorites
    existing_fav = {f.get("target") for f in
                    await _maybe_list(repo, "list_favorite_targets", owner)
                    if isinstance(f, dict)}
    add_favorite = getattr(repo, "add_favorite_target", None)
    for item in _section(data, "favorites"):
        if not isinstance(item, dict) or add_favorite is None:
            skipped += 1
            continue
        target = _clean_str(item.get("target"), max_len=500)
        label = item.get("label") or ""
        if not target or target in existing_fav \
                or not isinstance(label, str):
            skipped += 1
            continue
        try:
            await add_favorite(owner, target, label[:200])
        except Exception:
            skipped += 1
            continue
        existing_fav.add(target)
        counts["favorites"] += 1

    # --- groups (nama saja; keanggotaan akun tidak ikut export)
    existing_groups = {g.get("name") for g in
                       await _maybe_list(repo, "list_account_groups", owner)
                       if isinstance(g, dict)}
    create_group = getattr(repo, "create_account_group", None)
    for item in _section(data, "groups"):
        if not isinstance(item, dict) or create_group is None:
            skipped += 1
            continue
        name = _clean_str(item.get("name"), max_len=200)
        if not name or name in existing_groups:
            skipped += 1
            continue
        try:
            await create_group(owner, name)
        except Exception:
            skipped += 1
            continue
        existing_groups.add(name)
        counts["groups"] += 1

    # --- settings (skalar saja, tanpa kunci secret)
    raw_settings = data.get("settings", {})
    if raw_settings is None:
        raw_settings = {}
    if not isinstance(raw_settings, dict):
        raise ValueError("bagian 'settings' harus berupa objek")
    set_setting = getattr(repo, "set_setting", None)
    if len(raw_settings) > 200:
        raise ValueError("bagian 'settings' melebihi 200 item")
    for key, value in raw_settings.items():
        if _is_secret_key(key) or set_setting is None or len(str(key)) > 100 \
                or not isinstance(value, (str, int, float, bool)) \
                or (isinstance(value, float) and not math.isfinite(value)) \
                or (isinstance(value, str) and len(value) > 1000):
            skipped += 1
            continue
        try:
            await set_setting(owner, str(key), value)
        except Exception:
            skipped += 1
            continue
        counts["settings"] += 1

    return {"counts": counts, "skipped": skipped}
