import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime, timezone
import mongomock
from telegram import Update, Message, User, Chat, CallbackQuery
from botaku.bot import build_application
import botaku.database as db_mod
import botaku.handlers.start as start_mod
import botaku.handlers.menu as menu_mod
import botaku.handlers.kirim as kirim_mod
from botaku.states import (
    STATE_MAIN_MENU,
    STATE_KIRIM_TARGET,
    STATE_KIRIM_PILIH_AKUN,
    STATE_KIRIM_PESAN,
    STATE_KIRIM_CONFIRM,
)

@pytest.fixture(autouse=True)
def setup_db(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11")
    monkeypatch.setenv("ADMIN_USER_IDS", "123456")
    client = mongomock.MongoClient()
    db = client["indonesian"]
    db_mod.client = client
    db_mod.db = db
    db_mod.collection = db["telegram_accounts"]
    db_mod.automation_collection = db["automation_tasks"]
    db_mod.schedule_collection = db["automation_schedules"]
    db_mod.log_collection = db["action_logs"]
    start_mod.collection = db_mod.collection
    start_mod.automation_collection = db_mod.automation_collection
    start_mod.schedule_collection = db_mod.schedule_collection
    menu_mod.collection = db_mod.collection
    kirim_mod.collection = db_mod.collection
    yield

def test_build_application_handlers():
    with patch("botaku.bot.BOT_TOKEN", "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"):
        app = build_application()
        assert app is not None
        group_0_handlers = app.handlers[0]
        from telegram.ext import ConversationHandler
        convs = [h for h in group_0_handlers if isinstance(h, ConversationHandler)]
        assert len(convs) == 1
        conv = convs[0]
        assert STATE_MAIN_MENU in conv.states
        assert STATE_KIRIM_CONFIRM in conv.states

@pytest.mark.asyncio
async def test_start_command_flow():
    import botaku.handlers.common as comm
    comm.ADMIN_USER_IDS.add(123456)
    user = User(id=123456, first_name="Admin", is_bot=False)
    chat = Chat(id=123456, type="private")
    msg = Message(
        message_id=1,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="/start"
    )
    update = Update(update_id=1, message=msg)

    context = MagicMock()
    context.user_data = {}
    context.bot = MagicMock()
    sent_msg = MagicMock()
    sent_msg.message_id = 42
    context.bot.send_message = AsyncMock(return_value=sent_msg)
    context.bot.delete_message = AsyncMock()

    next_state = await start_mod.bot_start(update, context)
    assert next_state == STATE_MAIN_MENU
    assert context.user_data.get("menu_message_id") == 42

@pytest.mark.asyncio
async def test_kirim_scope_waiting_jumlah_priority():
    await db_mod.db_insert_one(
        db_mod.collection,
        {
            "api_id": 11111,
            "api_hash": "hash1",
            "string_sesi": "session1",
            "nomor_telepon": "+62811111111",
            "name": "Account 1",
            "status": "aktif",
        }
    )
    await db_mod.db_insert_one(
        db_mod.collection,
        {
            "api_id": 22222,
            "api_hash": "hash2",
            "string_sesi": "session2",
            "nomor_telepon": "+62822222222",
            "name": "Account 2",
            "status": "aktif",
        }
    )

    user = User(id=123456, first_name="Admin", is_bot=False)
    chat = Chat(id=123456, type="private")
    msg = Message(
        message_id=2,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="1"
    )
    update = Update(update_id=2, message=msg)

    context = MagicMock()
    context.user_data = {
        "kirim_target": "target_bot",
        "kirim_waiting_jumlah": True,
    }

    with patch.object(Message, "reply_text", new_callable=AsyncMock) as mock_reply:
        next_state = await kirim_mod.bot_kirim_pilih_akun(update, context)
        assert next_state == STATE_KIRIM_PESAN
        assert len(context.user_data.get("kirim_akun_terpilih", [])) == 1
        assert context.user_data.get("kirim_waiting_jumlah") is None
        assert mock_reply.called
