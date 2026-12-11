"""OTP login akun Telegram milik user sendiri (Fase 2).

State machine in-memory dengan TTL 10 menit dan batas percobaan.
Kode OTP tidak pernah di-log/disimpan. Modul ini tidak menyimpan apa pun
persisten dan tidak me-log password 2FA/api_hash; session_string hasil
login dikembalikan ke caller (handler), yang menyimpan session, api_hash,
dan password 2FA yang berhasil dipakai secara PLAINTEXT lewat repository
ke database session (keputusan Mudin).

Client Telethon dapat diganti lewat ``client_factory`` untuk test:
    factory(api_id, api_hash, session_string) -> client (atau awaitable)
Client wajib menyediakan: connect(), send_code_request(phone),
sign_in(...), get_me(), disconnect(), session.save().
"""
from __future__ import annotations

import asyncio
import inspect
import time

TTL_SECONDS = 600  # 10 menit
MAX_CODE_ATTEMPTS = 3
MAX_PASSWORD_ATTEMPTS = 3
_OP_TIMEOUT = 15


class OtpLoginSession:
    """Satu sesi login OTP in-memory. Buang (wipe) setelah selesai/gagal.

    Pemakaian:
        s = OtpLoginSession().start(api_id, api_hash, phone)
        await s.send_code()            # atau request_code() + set_code_hash()
        result = await s.submit_code(code)
        if result["status"] == "need_password":
            result = await s.submit_password(password)
    """

    def __init__(self, api_id=None, api_hash=None, phone=None, *, clock=None,
                 ttl_seconds: int = TTL_SECONDS):
        self._clock = clock or time.monotonic
        self.ttl_seconds = ttl_seconds
        self.api_id = None
        self.api_hash = None
        self.phone = None
        self.phone_code_hash = None
        self.session_string = None
        self.stage = "idle"  # idle|awaiting_code|awaiting_password|done|expired|locked
        self.code_attempts = 0
        self.password_attempts = 0
        self._deadline = None
        self._lock = asyncio.Lock()
        if api_id is not None:
            self.start(api_id, api_hash, phone)

    # -- state ---------------------------------------------------------
    def start(self, api_id, api_hash, phone):
        api_id, api_hash, phone = _validate_creds(api_id, api_hash, phone)
        self.api_id, self.api_hash, self.phone = api_id, api_hash, phone
        self.phone_code_hash = None
        self.session_string = None
        self.code_attempts = 0
        self.password_attempts = 0
        self.stage = "awaiting_code"
        self._deadline = self._clock() + self.ttl_seconds
        return self

    @classmethod
    def create(cls, api_id, api_hash, phone, **kwargs):
        return cls(api_id, api_hash, phone, **kwargs)

    def set_code_hash(self, phone_code_hash, session_string):
        if self.stage in ("locked", "done", "expired"):
            return self  # sesi mati tidak bisa dihidupkan lagi
        self.phone_code_hash = phone_code_hash
        self.session_string = session_string
        if self.stage in ("idle", "awaiting_code"):
            self.stage = "awaiting_code"
        return self

    def expired(self) -> bool:
        if self._deadline is None:
            return True
        if self._clock() >= self._deadline:
            if self.stage not in ("done",):
                self.stage = "expired"
            return True
        return False

    def remaining_seconds(self) -> int:
        if self._deadline is None:
            return 0
        return max(0, int(self._deadline - self._clock()))

    @property
    def code_attempts_left(self) -> int:
        return max(0, MAX_CODE_ATTEMPTS - self.code_attempts)

    @property
    def password_attempts_left(self) -> int:
        return max(0, MAX_PASSWORD_ATTEMPTS - self.password_attempts)

    def wipe(self):
        """Hapus semua rahasia dari memori sesi."""
        self.api_hash = None
        self.phone = None
        self.phone_code_hash = None
        self.session_string = None
        if self.stage not in ("done", "expired", "locked"):
            self.stage = "idle"

    def __repr__(self):  # jangan pernah bocorkan rahasia lewat repr/log
        return (f"<OtpLoginSession stage={self.stage} "
                f"code_attempts={self.code_attempts} "
                f"password_attempts={self.password_attempts}>")

    # -- alur terintegrasi (enforce TTL + attempts) --------------------
    async def send_code(self, *, client_factory=None) -> dict:
        async with self._lock:
            return await self._send_code_locked(client_factory=client_factory)

    async def _send_code_locked(self, *, client_factory=None) -> dict:
        if self.stage == "idle" or self.api_id is None:
            raise ValueError("Sesi login belum dimulai")
        if self.stage in ("done", "locked"):
            return {"status": self.stage}  # sesi mati tidak dihidupkan lagi
        if self.expired():
            self.wipe()
            return {"status": "expired"}
        result = await request_code(self.api_id, self.api_hash, self.phone,
                                    client_factory=client_factory)
        self.set_code_hash(result["phone_code_hash"], result["session_string"])
        return {"status": "code_sent", "phone_code_hash": self.phone_code_hash,
                "session_string": self.session_string}

    async def submit_code(self, code, *, client_factory=None) -> dict:
        # Lock: submit konkuren tidak boleh melewati batas percobaan.
        async with self._lock:
            return await self._submit_code_locked(code, client_factory=client_factory)

    async def _submit_code_locked(self, code, *, client_factory=None) -> dict:
        if self.stage in ("awaiting_code", "expired") and self.expired():
            self.wipe()
            return {"status": "expired", "session_string": None, "me": None}
        if self.stage != "awaiting_code":
            return {"status": "invalid", "locked": self.stage == "locked",
                    "attempts_left": self.code_attempts_left,
                    "session_string": None, "me": None}
        if self.code_attempts >= MAX_CODE_ATTEMPTS:
            self.stage = "locked"
            return {"status": "invalid", "locked": True, "attempts_left": 0,
                    "session_string": None, "me": None}
        result = await confirm_code(
            self.api_id, self.api_hash, self.phone, code,
            self.phone_code_hash, self.session_string,
            client_factory=client_factory)
        if result["status"] == "invalid":
            self.code_attempts += 1
            result["attempts_left"] = self.code_attempts_left
            if self.code_attempts >= MAX_CODE_ATTEMPTS:
                self.stage = "locked"
                result["locked"] = True
                self.wipe()
        elif result["status"] == "need_password":
            self.session_string = result.get("session_string") or self.session_string
            self.stage = "awaiting_password"
        elif result["status"] == "ok":
            self.stage = "done"
            self.wipe()
            self.stage = "done"
        elif result["status"] == "expired":
            self.stage = "expired"
            self.wipe()
            self.stage = "expired"
        return result

    async def submit_password(self, password, *, client_factory=None) -> dict:
        async with self._lock:
            return await self._submit_password_locked(
                password, client_factory=client_factory)

    async def _submit_password_locked(self, password, *, client_factory=None) -> dict:
        if self.stage in ("awaiting_password", "expired") and self.expired():
            self.wipe()
            return {"status": "expired", "session_string": None, "me": None}
        if self.stage != "awaiting_password":
            return {"status": "invalid", "locked": self.stage == "locked",
                    "attempts_left": self.password_attempts_left,
                    "session_string": None, "me": None}
        if self.password_attempts >= MAX_PASSWORD_ATTEMPTS:
            self.stage = "locked"
            return {"status": "invalid", "locked": True, "attempts_left": 0,
                    "session_string": None, "me": None}
        result = await confirm_password(
            self.api_id, self.api_hash, password, self.session_string,
            client_factory=client_factory)
        if result["status"] == "invalid":
            self.password_attempts += 1
            result["attempts_left"] = self.password_attempts_left
            if self.password_attempts >= MAX_PASSWORD_ATTEMPTS:
                self.stage = "locked"
                result["locked"] = True
                self.wipe()
        elif result["status"] == "ok":
            self.stage = "done"
            self.wipe()
            self.stage = "done"
        return result


# -- validasi & client ---------------------------------------------------

def _validate_creds(api_id, api_hash, phone):
    try:
        api_id_int = int(str(api_id).strip())
    except (TypeError, ValueError):
        raise ValueError("API ID tidak valid") from None
    api_hash_str = str(api_hash or "").strip()
    phone_str = str(phone or "").strip().replace(" ", "")
    if api_id_int <= 0 or not api_hash_str:
        raise ValueError("API ID/Hash tidak valid")
    digits = phone_str.lstrip("+")
    if not digits.isdigit() or not (7 <= len(digits) <= 15):
        raise ValueError("Nomor telepon tidak valid")
    return api_id_int, api_hash_str, phone_str


def _default_client_factory(api_id, api_hash, session_string):
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    session = StringSession(session_string) if session_string else StringSession()
    return TelegramClient(session, int(api_id), str(api_hash))


async def _make_client(client_factory, api_id, api_hash, session_string):
    factory = client_factory or _default_client_factory
    client = factory(api_id, api_hash, session_string)
    if inspect.isawaitable(client):
        client = await client
    return client


async def _disconnect(client):
    try:
        result = client.disconnect()
        if inspect.isawaitable(result):
            await asyncio.wait_for(result, timeout=_OP_TIMEOUT)
    except Exception:
        pass


def _save_session(client):
    try:
        return client.session.save()
    except Exception:
        return None


def _me_dict(me) -> dict:
    if me is None:
        return {"name": "", "username": "", "phone": ""}
    name = " ".join(x for x in [getattr(me, "first_name", None),
                                getattr(me, "last_name", None)] if x).strip()
    phone = getattr(me, "phone", None)
    return {
        "name": name or (getattr(me, "username", None) or "Akun Telegram"),
        "username": getattr(me, "username", None) or "",
        "phone": f"+{phone}" if phone else "",
    }


async def _finish_ok(client, sign_in_result) -> dict:
    me = sign_in_result if hasattr(sign_in_result, "first_name") else None
    if me is None:
        me = await asyncio.wait_for(client.get_me(), timeout=_OP_TIMEOUT)
    return {"status": "ok", "session_string": _save_session(client),
            "me": _me_dict(me)}


# -- fungsi publik ---------------------------------------------------------

async def request_code(api_id, api_hash, phone, *, client_factory=None) -> dict:
    """Kirim kode OTP ke akun user. Return {phone_code_hash, session_string}."""
    api_id, api_hash, phone = _validate_creds(api_id, api_hash, phone)
    client = await _make_client(client_factory, api_id, api_hash, None)
    try:
        await asyncio.wait_for(client.connect(), timeout=_OP_TIMEOUT)
        sent = await asyncio.wait_for(client.send_code_request(phone),
                                      timeout=_OP_TIMEOUT)
        return {"phone_code_hash": sent.phone_code_hash,
                "session_string": _save_session(client)}
    finally:
        await _disconnect(client)


async def confirm_code(api_id, api_hash, phone, code, phone_code_hash,
                       session_string, *, client_factory=None) -> dict:
    """Verifikasi kode OTP. Status: ok|need_password|invalid|expired."""
    api_id, api_hash, phone = _validate_creds(api_id, api_hash, phone)
    code_str = str(code or "").replace(" ", "").strip()
    if not code_str.isdigit():
        return {"status": "invalid", "session_string": session_string, "me": None}
    client = await _make_client(client_factory, api_id, api_hash, session_string)
    try:
        await asyncio.wait_for(client.connect(), timeout=_OP_TIMEOUT)
        try:
            result = await asyncio.wait_for(
                client.sign_in(phone=phone, code=code_str,
                               phone_code_hash=phone_code_hash),
                timeout=_OP_TIMEOUT)
        except Exception as exc:  # petakan berdasarkan nama error Telethon
            name = type(exc).__name__
            if name == "SessionPasswordNeededError":
                return {"status": "need_password",
                        "session_string": _save_session(client) or session_string,
                        "me": None}
            if name in ("PhoneCodeInvalidError", "PhoneCodeEmptyError"):
                return {"status": "invalid", "session_string": session_string,
                        "me": None}
            if name == "PhoneCodeExpiredError":
                return {"status": "expired", "session_string": None, "me": None}
            raise
        return await _finish_ok(client, result)
    finally:
        await _disconnect(client)


async def confirm_password(api_id, api_hash, password, session_string, *,
                           client_factory=None) -> dict:
    """Verifikasi password 2FA. Status sama seperti confirm_code."""
    if not password:
        return {"status": "invalid", "session_string": session_string, "me": None}
    try:
        api_id_int = int(str(api_id).strip())
    except (TypeError, ValueError):
        return {"status": "invalid", "session_string": None, "me": None}
    if api_id_int <= 0 or not str(api_hash or "").strip():
        return {"status": "invalid", "session_string": None, "me": None}
    client = await _make_client(client_factory, api_id_int, str(api_hash),
                                session_string)
    try:
        await asyncio.wait_for(client.connect(), timeout=_OP_TIMEOUT)
        try:
            result = await asyncio.wait_for(
                client.sign_in(password=password), timeout=_OP_TIMEOUT)
        except Exception as exc:
            name = type(exc).__name__
            if name in ("PasswordHashInvalidError", "SessionPasswordNeededError"):
                status = "invalid" if name == "PasswordHashInvalidError" \
                    else "need_password"
                return {"status": status, "session_string": session_string,
                        "me": None}
            raise
        return await _finish_ok(client, result)
    finally:
        await _disconnect(client)
