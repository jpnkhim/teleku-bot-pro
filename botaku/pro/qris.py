"""QRIS dinamis (EMVCo Merchant Presented Mode) TeleKu Pro Fase 5.

Mengubah payload QRIS statis menjadi dinamis dengan nominal tertentu:
- tag 01 (Point of Initiation Method): "11" (statis) -> "12" (dinamis)
- tag 54 (Transaction Amount): disisipkan/diganti dengan nominal IDR
- tag 63 (CRC): dihitung ulang, CRC16-CCITT (poly 0x1021, init 0xFFFF)
  atas seluruh payload termasuk "6304", ditulis 4 digit hex kapital.

Payload divalidasi ketat (struktur TLV, tag wajib, CRC asal harus valid)
agar QR rusak tidak diteruskan ke user.
"""
from __future__ import annotations


def crc16_ccitt(data: bytes | str, init: int = 0xFFFF) -> int:
    """CRC16-CCITT-FALSE. Vektor uji: crc16_ccitt(b'123456789') == 0x29B1."""
    if isinstance(data, str):
        data = data.encode("ascii")
    crc = init
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def _parse_tlv(payload: str) -> list[tuple[str, str]]:
    """Parse TLV level atas EMVCo: tag 2 digit + panjang 2 digit + nilai."""
    items: list[tuple[str, str]] = []
    pos = 0
    while pos < len(payload):
        if pos + 4 > len(payload):
            raise ValueError("payload QRIS terpotong")
        tag, length_s = payload[pos:pos + 2], payload[pos + 2:pos + 4]
        if not tag.isdigit() or not length_s.isdigit():
            raise ValueError(f"tag/panjang QRIS tidak valid di posisi {pos}")
        length = int(length_s)
        value = payload[pos + 4:pos + 4 + length]
        if len(value) != length:
            raise ValueError(f"nilai tag {tag} terpotong")
        items.append((tag, value))
        pos += 4 + length
    return items


def parse_qris(payload: str) -> dict[str, str]:
    """Parse + validasi payload QRIS; return dict tag -> nilai."""
    if not isinstance(payload, str) or not payload.strip():
        raise ValueError("payload QRIS kosong")
    payload = payload.strip()
    if not payload.isascii():
        raise ValueError("payload QRIS harus ASCII")
    items = _parse_tlv(payload)
    tags = [tag for tag, _ in items]
    if len(tags) != len(set(tags)):
        raise ValueError("payload QRIS punya tag duplikat")
    data = dict(items)
    if data.get("00") != "01":
        raise ValueError("tag 00 (Payload Format Indicator) harus '01'")
    if data.get("01") not in ("11", "12"):
        raise ValueError("tag 01 harus '11' (statis) atau '12' (dinamis)")
    if tags[-1] != "63" or len(data["63"]) != 4:
        raise ValueError("tag 63 (CRC) harus terakhir, 4 digit hex")
    expected = f"{crc16_ccitt(payload[:-4]):04X}"
    if data["63"].upper() != expected:
        raise ValueError("CRC payload QRIS tidak valid")
    return data


def _validate_amount(amount_idr) -> str:
    if isinstance(amount_idr, bool):
        raise ValueError("nominal harus bilangan bulat positif")
    if isinstance(amount_idr, float):
        if not amount_idr.is_integer():
            raise ValueError("nominal IDR tidak boleh ada sen/desimal")
        amount_idr = int(amount_idr)
    if isinstance(amount_idr, str):
        text = amount_idr.strip()
        if not text.isdigit():
            raise ValueError("nominal harus bilangan bulat positif")
        amount_idr = int(text)
    if not isinstance(amount_idr, int) or amount_idr <= 0:
        raise ValueError("nominal harus bilangan bulat positif")
    text = str(amount_idr)
    if len(text) > 13:  # batas panjang tag 54 EMVCo
        raise ValueError("nominal terlalu besar")
    return text


def make_dynamic_qris(static_payload: str, amount_idr) -> str:
    """Return payload QRIS dinamis dengan nominal amount_idr (rupiah bulat)."""
    amount = _validate_amount(amount_idr)
    payload = static_payload.strip() if isinstance(static_payload, str) else static_payload
    parse_qris(payload)  # validasi penuh termasuk CRC asal

    items = [(tag, value) for tag, value in _parse_tlv(payload) if tag != "63"]
    result: list[tuple[str, str]] = []
    inserted = False
    for tag, value in items:
        if tag == "01":
            value = "12"
        if tag == "54":
            if not inserted:
                result.append(("54", amount))
                inserted = True
            continue  # nominal lama diganti
        if not inserted and int(tag) > 54:
            result.append(("54", amount))
            inserted = True
        result.append((tag, value))
    if not inserted:
        result.append(("54", amount))

    body = "".join(f"{tag}{len(value):02d}{value}" for tag, value in result)
    body += "6304"
    return body + f"{crc16_ccitt(body):04X}"
