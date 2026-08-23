import pytest
import os
import json
import asyncio
from datetime import datetime, timezone
from pymongo import MongoClient

# Load environment values safely from prompt definition if not already in environment
PROMPT_PATH = "/home/user/uploads/teleku_bot_real_e2e_env_with_values_prompt.json"
if os.path.exists(PROMPT_PATH):
    with open(PROMPT_PATH) as f:
        pdata = json.load(f)
    rt_vals = pdata.get("real_test_environment", {}).get("runtime_values", {})
    for k, v in rt_vals.items():
        if k not in os.environ:
            os.environ[k] = str(v)

import botaku.config as cfg
cfg.BOT_TOKEN = os.environ.get("TELEKU_BOT_TOKEN", os.environ.get("BOT_TOKEN", ""))
cfg.MONGO_URL = os.environ.get("MONGODB_URI", os.environ.get("MONGO_URL", ""))
cfg.ADMIN_USER_IDS = set(int(uid.strip()) for uid in os.environ.get("ADMIN_USER_IDS", "").split(",") if uid.strip().isdigit())

from telegram import Bot, Update, Message, User, Chat, CallbackQuery
from botaku.bot import build_application
import botaku.database as db_mod
from botaku.telegram_client import get_telegram_client, safe_connect_and_check, safe_disconnect
import botaku.handlers.start as start_mod
import botaku.handlers.accounts as acc_mod
import botaku.handlers.export as exp_mod
import botaku.handlers.join as join_mod
import botaku.handlers.kirim as kirim_mod
import botaku.handlers.kirim_file as kirim_file_mod
import botaku.handlers.otp as otp_mod
import botaku.handlers.settings as set_mod
import botaku.handlers.schedule as sch_handler
import botaku.handlers.automation as auto_handler
import botaku.automation.engine as auto_engine
import botaku.automation.scheduler as sch_engine

@pytest.fixture(scope="session")
def real_db():
    client = MongoClient(cfg.MONGO_URL, serverSelectionTimeoutMS=10000)
    db = client["indonesian"]
    db_mod.client = client
    db_mod.db = db
    db_mod.collection = db["telegram_accounts"]
    db_mod.log_collection = db["telegram_logs"]
    db_mod.automation_collection = db["automation_tasks"]
    db_mod.schedule_collection = db["automation_schedules"]
    return db

@pytest.mark.asyncio
async def test_live_bot_api_connection():
    bot = Bot(cfg.BOT_TOKEN)
    me = await bot.get_me()
    assert me is not None
    assert me.is_bot is True
    assert me.id == 8580277995
    assert me.username == "serverkutelebot"

@pytest.mark.asyncio
async def test_live_database_schema_and_accounts_read_only(real_db):
    accounts = list(real_db["telegram_accounts"].find({}))
    assert len(accounts) >= 1
    sample = accounts[0]
    required_keys = {"nomor_telepon", "api_id", "status", "string_sesi", "api_hash"}
    assert required_keys.issubset(set(sample.keys()))

    tasks = list(real_db["automation_tasks"].find({}))
    assert len(tasks) >= 1
    t_sample = tasks[0]
    assert {"id", "owner_user_id", "name", "steps"}.issubset(set(t_sample.keys()))

    schedules = list(real_db["automation_schedules"].find({}))
    assert len(schedules) >= 1
    s_sample = schedules[0]
    assert {"id", "owner_user_id", "automation_id", "schedule_type", "enabled"}.issubset(set(s_sample.keys()))

@pytest.mark.asyncio
async def test_live_telethon_mtproto_connection(real_db):
    active_acc = real_db["telegram_accounts"].find_one({"status": "aktif", "string_sesi": {"$exists": True, "$ne": ""}})
    assert active_acc is not None

    tc = get_telegram_client(
        active_acc["string_sesi"],
        active_acc["api_id"],
        active_acc["api_hash"],
        timeout=10
    )
    try:
        ok, err = await safe_connect_and_check(tc, timeout=10)
        assert ok is True, f"Telethon MTProto check failed: {err}"
        me = await tc.get_me()
        assert me is not None
        assert me.id > 0
    finally:
        await safe_disconnect(tc)

@pytest.mark.asyncio
async def test_live_application_builder_and_handler_graph(real_db):
    app = build_application()
    assert app is not None
    assert len(app.handlers[0]) >= 1
    from telegram.ext import ConversationHandler
    conv = [h for h in app.handlers[0] if isinstance(h, ConversationHandler)][0]
    assert len(conv.states) >= 30
