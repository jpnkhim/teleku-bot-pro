"""botaku.pro.antiabuse — sinyal spam TeleKu Pro; tanpa rate limit user.

Keputusan Mudin 2026-12-11: semua user tanpa limit. ``ACTION_LIMITS``
kosong dan ``check`` selalu mengizinkan. Kelas ``RateLimiter`` dipertahankan
sebagai utilitas (tidak dipakai untuk membatasi user).

``looks_like_spam`` hanya menghasilkan peringatan untuk preview kirim,
tidak pernah memblokir pengiriman.
"""
from __future__ import annotations

import math
import re
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Callable

# Tanpa limit aksi per user: tidak ada batas yang diberlakukan.
ACTION_LIMITS: dict[str, dict[str, int]] = {}


def _to_epoch(now) -> float:
    """Terima epoch float/int atau datetime (naive dianggap UTC)."""
    if isinstance(now, datetime):
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return now.timestamp()
    return float(now)


class RateLimiter:
    """Sliding window in-memory, thread-safe.

    ``clock`` bisa di-inject untuk test (callable -> epoch detik);
    default ``time.monotonic`` agar kebal lompatan jam sistem.
    """

    # Di atas jumlah key ini, key kedaluwarsa disapu agar dict tidak
    # tumbuh tanpa batas (dulu setiap key tersimpan selamanya).
    _SWEEP_AT = 1024

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.monotonic
        self._hits: dict[str, tuple[deque, float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, window_seconds: float,
              now=None) -> tuple[bool, int]:
        """Catat satu aksi untuk ``key`` bila masih di bawah limit.

        Return ``(True, 0)`` bila diizinkan, atau ``(False, retry_after)``
        dengan retry_after = detik (dibulatkan ke atas) sampai slot
        tertua keluar dari window.
        """
        if type(limit) is not int or limit <= 0:
            raise ValueError("limit harus int > 0")
        if type(window_seconds) not in (int, float) \
                or not math.isfinite(window_seconds) or window_seconds <= 0:
            raise ValueError("window_seconds harus angka finite > 0")
        ts = _to_epoch(now) if now is not None else float(self._clock())
        if not math.isfinite(ts):
            raise ValueError("now harus finite")
        cutoff = ts - window_seconds
        with self._lock:
            if len(self._hits) > self._SWEEP_AT:
                expired = [k for k, (h, w) in self._hits.items()
                           if not h or h[-1] <= ts - w]
                for k in expired:
                    del self._hits[k]
            hits, _ = self._hits.get(str(key), (deque(), window_seconds))
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) < limit:
                hits.append(ts)
                self._hits[str(key)] = (hits, window_seconds)
                return True, 0
            self._hits[str(key)] = (hits, window_seconds)
            retry_after = hits[0] + window_seconds - ts
            return False, max(1, math.ceil(retry_after))

    def reset(self, key: str | None = None) -> None:
        """Hapus riwayat satu key, atau semua key bila ``key=None``."""
        with self._lock:
            if key is None:
                self._hits.clear()
            else:
                self._hits.pop(str(key), None)


def check(limiter: RateLimiter, telegram_user_id: int, action: str,
          now=None) -> tuple[bool, int]:
    """Selalu izinkan: semua user tanpa limit aksi.

    Signature dipertahankan agar pemanggil lama tidak berubah. Return
    selalu ``(True, 0)`` untuk aksi apa pun, berapa kali pun dipanggil.
    """
    return True, 0


_LINK_RE = re.compile(
    r"(?<![\w.-])(?:https?://|www\.|t\.me/|telegram\.me/)\S+", re.IGNORECASE)
_MENTION_RE = re.compile(r"@\w+")
_REPEAT_RE = re.compile(r"(.)\1{20,}", re.DOTALL)


def looks_like_spam(text: str | None) -> list[str]:
    """Sinyal spam untuk peringatan preview; list kosong = bersih.

    Sinyal (kontrak Fase 3): >5 link, >10 mention, huruf kapital >80%
    dengan panjang >50, karakter berulang >20 kali berturut-turut.
    Hanya peringatan — pemanggil tidak boleh memblokir berdasarkan ini.
    """
    if not isinstance(text, str) or not text:
        return []
    # Batasi pindaian: preview pesan wajar jauh di bawah ini, teks
    # raksasa tidak perlu dipindai regex sampai habis.
    text = text[:100_000]
    signals: list[str] = []

    links = len(_LINK_RE.findall(text))
    if links > 5:
        signals.append(f"terlalu banyak link ({links})")

    mentions = len(_MENTION_RE.findall(text))
    if mentions > 10:
        signals.append(f"terlalu banyak mention ({mentions})")

    if len(text) > 50:
        alpha = [c for c in text if c.isalpha()]
        if alpha:
            caps_ratio = sum(1 for c in alpha if c.isupper()) / len(alpha)
            if caps_ratio > 0.8:
                signals.append("huruf kapital berlebihan")

    if _REPEAT_RE.search(text):
        signals.append("karakter berulang berlebihan")

    return signals
