"""botaku.pro.config — konfigurasi TeleKu Pro (multi-user, Supabase).

Semua fitur gratis; donasi QRIS sukarela. Keputusan Mudin 2026-12-11:
semua user TANPA LIMIT (UNLIMITED_CONTRACT.md).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Mapping

# Tanpa limit per user: None = unlimited. Konstanta dipertahankan agar
# pemanggil lama tetap jalan; semua perbandingan wajib cek None dulu.
MAX_ACCOUNTS = None
MAX_SEND_PER_DAY = None
MAX_CONCURRENT_JOBS = None
MAX_JOIN_PER_DAY = None
MAX_AUTOMATIONS = None
MAX_SCHEDULES = None
MAX_WORKSPACES_OWNED = None
MAX_WORKSPACE_MEMBERS = None


@dataclass(frozen=True)
class ProConfig:
    bot_token: str
    database_url: str
    # Enkripsi dihapus (NO_ENCRYPTION_CONTRACT): kedua field dipertahankan
    # demi kompatibilitas pemanggil lama, selalu kosong dan diabaikan.
    vault_key: str = ''
    phone_pepper: str = ''
    owner_user_ids: frozenset = field(default_factory=frozenset)
    qris_image_path: str | None = None
    port: int = 8000
    webapp_url: str | None = None  # URL https Mini App; kosong = tombol disembunyikan
    database_urls: tuple = ()  # multi-Supabase; kosong = pakai database_url
    # Split DB: pool user + pool session terpisah (jumlah bebas, mis. 5+5).
    # Keduanya kosong = mode lama DATABASE_URL(S) satu pool untuk semua.
    user_database_urls: tuple = ()
    session_database_urls: tuple = ()
    # Kapasitas penempatan per shard (profil di pool user, akun di pool
    # session): user/akun pertama baru masuk shard paling sedikit isinya
    # di bawah angka ini; semua penuh tetap diterima di yang tersedikit.
    db_capacity_per_shard: int = 10000

    @property
    def is_split_db(self) -> bool:
        return bool(self.user_database_urls and self.session_database_urls)

    def is_owner(self, telegram_user_id: int) -> bool:
        return int(telegram_user_id) in self.owner_user_ids


def _parse_owner_ids(raw: str) -> frozenset:
    ids = set()
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        if not part.lstrip("-").isdigit():
            raise ValueError(f"OWNER_USER_IDS tidak valid: {part!r} bukan angka")
        ids.add(int(part))
    return frozenset(ids)


def _parse_database_urls(raw: str | None, name: str) -> list:
    """Parse daftar pooler URL pisah koma/baris baru; dedup, urutan tetap."""
    urls = []
    for part in (raw or "").replace("\n", ",").split(","):
        part = part.strip()
        if part and part not in urls:
            urls.append(part)
    for url in urls:
        if not url.startswith(("postgres://", "postgresql://")):
            raise ValueError(
                f"{name} harus URI postgres:// atau postgresql://")
    return urls


def load_config(env: Mapping | None = None) -> ProConfig:
    """Baca config dari env; raise ValueError bila wajib kosong/invalid."""
    e = os.environ if env is None else env

    bot_token = (
        (e.get("TELEKU_BOT_TOKEN") or "").strip()
        or (e.get("BOT_TOKEN") or "").strip()
    )
    if not bot_token:
        raise ValueError("TELEKU_BOT_TOKEN/BOT_TOKEN belum di-set")

    # Split DB: USER_DATABASE_URLS + SESSION_DATABASE_URLS pasangan wajib,
    # jumlah tiap pool bebas (mis. 5 user + 5 session, atau 2 + 3).
    user_database_urls = _parse_database_urls(
        e.get("USER_DATABASE_URLS"), "USER_DATABASE_URLS")
    session_database_urls = _parse_database_urls(
        e.get("SESSION_DATABASE_URLS"), "SESSION_DATABASE_URLS")
    if bool(user_database_urls) != bool(session_database_urls):
        raise ValueError(
            "USER_DATABASE_URLS dan SESSION_DATABASE_URLS pasangan wajib: "
            "isi keduanya untuk split DB, atau kosongkan keduanya untuk "
            "memakai DATABASE_URL/DATABASE_URLS lama")

    if user_database_urls:
        # Mode split menang atas DATABASE_URL(S) lama; database_url(s)
        # dipertahankan menunjuk pool user untuk kompatibilitas pemanggil lama.
        database_urls = user_database_urls
    else:
        # Multi-Supabase: DATABASE_URLS pisah koma/baris baru, fallback tunggal.
        database_urls = _parse_database_urls(
            e.get("DATABASE_URLS"), "DATABASE_URL(S)")
        if not database_urls and (e.get("DATABASE_URL") or "").strip():
            database_urls = _parse_database_urls(
                e.get("DATABASE_URL"), "DATABASE_URL(S)")
        if not database_urls:
            raise ValueError(
                "DATABASE_URL/DATABASE_URLS (Supabase Postgres pooler) "
                "belum di-set, atau isi USER_DATABASE_URLS + "
                "SESSION_DATABASE_URLS untuk split DB")
    database_url = database_urls[0]

    # TELEKU_VAULT_KEY & TELEKU_PHONE_PEPPER tidak lagi wajib dan diabaikan
    # bila terisi: session/api_hash/nomor disimpan plaintext.
    vault_key = ""
    phone_pepper = ""

    owner_user_ids = _parse_owner_ids(e.get("OWNER_USER_IDS") or "")

    qris_image_path = (e.get("QRIS_IMAGE_PATH") or "").strip() or None

    webapp_url = (e.get("WEBAPP_URL") or "").strip() or None
    if webapp_url and not webapp_url.startswith("https://"):
        raise ValueError("WEBAPP_URL harus diawali https:// (syarat Telegram Mini App)")

    raw_capacity = (e.get("DB_CAPACITY_PER_SHARD") or "").strip()
    if raw_capacity:
        try:
            db_capacity_per_shard = int(raw_capacity)
        except ValueError as exc:
            raise ValueError(
                f"DB_CAPACITY_PER_SHARD tidak valid: {raw_capacity!r}"
            ) from exc
        if db_capacity_per_shard < 0:
            raise ValueError(
                "DB_CAPACITY_PER_SHARD tidak boleh negatif: "
                f"{db_capacity_per_shard}")
    else:
        db_capacity_per_shard = 10000

    raw_port = (e.get("PORT") or "8000").strip()
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise ValueError(f"PORT tidak valid: {raw_port!r}") from exc
    if not 1 <= port <= 65535:
        raise ValueError(f"PORT di luar rentang 1-65535: {port}")

    return ProConfig(
        bot_token=bot_token,
        database_url=database_url,
        vault_key=vault_key,
        phone_pepper=phone_pepper,
        owner_user_ids=owner_user_ids,
        qris_image_path=qris_image_path,
        port=port,
        webapp_url=webapp_url,
        database_urls=tuple(database_urls),
        user_database_urls=tuple(user_database_urls),
        session_database_urls=tuple(session_database_urls),
        db_capacity_per_shard=db_capacity_per_shard,
    )
