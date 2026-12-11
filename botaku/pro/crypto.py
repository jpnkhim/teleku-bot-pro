"""botaku.pro.crypto — TANPA enkripsi (keputusan Mudin, NO_ENCRYPTION_CONTRACT).

Session string, api_hash, dan nomor telepon disimpan PLAINTEXT apa adanya
di database. Modul ini dipertahankan hanya agar interface pemanggil lama
tidak berubah:

- ``Vault.encrypt``/``decrypt`` adalah passthrough identitas; kunci dan
  AAD diabaikan sepenuhnya. Tidak ada AES, nonce, atau key_version bermakna.
- ``phone_hash`` mengembalikan nomor ternormalisasi (bukan hash), sehingga
  kolom ``phone_hash`` berisi nomor plaintext dan dedup
  unique (owner_id, phone_hash) tetap jalan.
- ``mask_phone`` mengembalikan nomor penuh ternormalisasi (tidak disamarkan).

PERINGATAN: siapa pun yang mengakses database atau file backup bisa
memakai semua akun. TELEKU_VAULT_KEY/TELEKU_PHONE_PEPPER tidak lagi
dibutuhkan; bila terisi, diabaikan.
"""
from __future__ import annotations

import base64
import binascii
import os
import re

_KEY_LEN = 32


def _decode_key(key_b64: str, *, name: str = "vault key") -> bytes:
    """Kompatibilitas lama: validasi base64 32 byte. Tidak dipakai lagi."""
    if not key_b64 or not isinstance(key_b64, str):
        raise ValueError(f"{name} kosong")
    try:
        key = base64.b64decode(key_b64.strip(), validate=True)
    except (binascii.Error, ValueError) as e:
        raise ValueError(f"{name} bukan base64 valid") from e
    if len(key) != _KEY_LEN:
        raise ValueError(f"{name} harus {_KEY_LEN} byte (dapat {len(key)})")
    return key


def generate_key() -> str:
    """Kompatibilitas lama: base64 32 byte acak. Tidak dibutuhkan lagi."""
    return base64.b64encode(os.urandom(_KEY_LEN)).decode("ascii")


class Vault:
    """Passthrough plaintext: encrypt/decrypt mengembalikan apa adanya.

    Argumen kunci dan AAD diterima demi kompatibilitas pemanggil lama,
    tetapi diabaikan — tidak ada enkripsi sama sekali.
    """

    def __init__(self, key_b64: str | None = None):
        self._key_ignored = key_b64  # diabaikan; disimpan hanya untuk repr/debug lama

    def encrypt(self, plaintext: str, aad: str = "") -> str:
        if not isinstance(plaintext, str):
            raise TypeError("plaintext harus str")
        return plaintext

    def decrypt(self, token: str, aad: str = "") -> str:
        if token is None:
            return ""
        if not isinstance(token, str):
            raise TypeError("token harus str")
        return token


def _normalize_phone(phone: str) -> str:
    """Normalisasi ringan: buang spasi/strip/titik/kurung, pertahankan '+' awal."""
    return re.sub(r"[\s\-\.\(\)]", "", str(phone or "").strip())


def phone_hash(phone: str, pepper_key_b64: str = "") -> str:
    """Nomor ternormalisasi plaintext (pepper diabaikan).

    Nama fungsi dipertahankan; hasilnya disimpan di kolom ``phone_hash``
    untuk dedup unique (owner_id, phone_hash) tanpa hashing apa pun.
    """
    normalized = _normalize_phone(phone)
    if not normalized:
        raise ValueError("nomor telepon kosong")
    return normalized


def mask_phone(phone: str) -> str:
    """Nomor penuh ternormalisasi — tidak disamarkan lagi."""
    return _normalize_phone(phone)
