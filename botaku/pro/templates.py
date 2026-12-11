"""Template pesan TeleKu Pro Fase 5.

Variabel yang didukung: {nama}, {username}, {tanggal}, {waktu}, {target}.
Variabel tak dikenal dibiarkan apa adanya (tidak error, tidak hilang),
supaya user sadar ada placeholder yang belum terisi. Kurung ganda
``{{nama}}`` menghasilkan teks literal ``{nama}``.
"""
from __future__ import annotations

import re
from datetime import datetime

try:
    from zoneinfo import ZoneInfo

    _TZ = ZoneInfo("Asia/Jakarta")
except Exception:  # pragma: no cover - tzdata tidak tersedia
    _TZ = None

AVAILABLE_VARIABLES = ("nama", "username", "tanggal", "waktu", "target")

# Alias Inggris yang diterima dari context pemanggil.
_ALIASES = {"name": "nama", "date": "tanggal", "time": "waktu"}

_PATTERN = re.compile(r"\{\{(\w+)\}\}|\{(\w+)\}")


def extract_variables(body: str) -> list[str]:
    """Daftar variabel {..} unik di body, urut kemunculan (tanpa yang di-escape)."""
    seen: list[str] = []
    for match in _PATTERN.finditer(body or ""):
        if match.group(1) is not None:  # {{..}} = literal
            continue
        name = match.group(2)
        if name not in seen:
            seen.append(name)
    return seen


def render_template(body: str, context: dict | None = None) -> str:
    """Render body dengan context; variabel tak dikenal/kosong dibiarkan.

    {tanggal} dan {waktu} terisi otomatis (Asia/Jakarta) bila tidak ada
    di context. Nilai None dianggap tidak ada (placeholder dibiarkan).
    """
    if not body:
        return ""
    ctx: dict[str, object] = {}
    for key, value in (context or {}).items():
        ctx[_ALIASES.get(str(key), str(key))] = value

    now = None

    def _default(name: str) -> str | None:
        nonlocal now
        if name not in ("tanggal", "waktu"):
            return None
        if now is None:
            now = datetime.now(_TZ) if _TZ else datetime.now()
        return now.strftime("%d-%m-%Y") if name == "tanggal" else now.strftime("%H:%M")

    def _replace(match: re.Match) -> str:
        if match.group(1) is not None:  # {{nama}} -> {nama}
            return "{" + match.group(1) + "}"
        name = match.group(2)
        if name not in AVAILABLE_VARIABLES:
            return match.group(0)
        value = ctx.get(name)
        if value is None:
            value = _default(name)
        if value is None:
            return match.group(0)
        return str(value)

    return _PATTERN.sub(_replace, body)
