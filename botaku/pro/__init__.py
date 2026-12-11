"""botaku.pro — TeleKu Pro: bot multi-user, data per user di Supabase.

Terpisah dari legacy (main.py/handlers lama). Semua fitur gratis,
donasi QRIS sukarela.
"""
from .config import (
    MAX_ACCOUNTS,
    MAX_AUTOMATIONS,
    MAX_CONCURRENT_JOBS,
    MAX_JOIN_PER_DAY,
    MAX_SCHEDULES,
    MAX_SEND_PER_DAY,
    MAX_WORKSPACE_MEMBERS,
    MAX_WORKSPACES_OWNED,
    ProConfig,
    load_config,
)
from .crypto import Vault, generate_key, mask_phone, phone_hash

__all__ = [
    "MAX_ACCOUNTS",
    "MAX_AUTOMATIONS",
    "MAX_CONCURRENT_JOBS",
    "MAX_JOIN_PER_DAY",
    "MAX_SCHEDULES",
    "MAX_SEND_PER_DAY",
    "MAX_WORKSPACE_MEMBERS",
    "MAX_WORKSPACES_OWNED",
    "ProConfig",
    "Vault",
    "generate_key",
    "load_config",
    "mask_phone",
    "phone_hash",
]
