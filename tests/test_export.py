import pytest
import mongomock
from unittest.mock import AsyncMock, MagicMock
from datetime import datetime, timezone
from telegram import Update, Message, User, Chat, CallbackQuery
import botaku.database as db_mod
import botaku.handlers.export as export_mod

@pytest.fixture(autouse=True)
def setup_mock_db():
    client = mongomock.MongoClient()
    db = client["indonesian"]
    db_mod.client = client
    db_mod.db = db
    db_mod.collection = db["telegram_accounts"]
    export_mod.collection = db_mod.collection
    yield

@pytest.mark.asyncio
async def test_bot_export_json_from_callback_query():
    await db_mod.db_insert_one(
        db_mod.collection,
        {
            "api_id": 12345,
            "api_hash": "hash_abc",
            "string_sesi": "session_123",
            "nomor_telepon": "+62811111111",
            "name": "Export Account",
            "status": "aktif",
        }
    )

    user = User(id=123456, first_name="Admin", is_bot=False)
    chat = Chat(id=123456, type="private")
    orig_msg = Message(
        message_id=99,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="Export Menu"
    )
    cb_query = CallbackQuery(
        id="query_export",
        from_user=user,
        chat_instance="inst_1",
        message=orig_msg,
        data="sub_export_json"
    )
    update = Update(update_id=10, callback_query=cb_query)

    context = MagicMock()
    context.user_data = {}
    context.bot = MagicMock()
    context.bot.send_document = AsyncMock()
    context.bot.send_message = AsyncMock()

    res = await export_mod.bot_export_json(update, context)

    assert res == export_mod.STATE_MAIN_MENU
    assert context.bot.send_document.called
    call_kwargs = context.bot.send_document.call_args.kwargs
    assert call_kwargs["chat_id"] == 123456
    assert call_kwargs["filename"].startswith("telegram_accounts_")
    assert call_kwargs["filename"].endswith(".json")

@pytest.mark.asyncio
async def test_bot_export_ringkasan_from_callback_query():
    await db_mod.db_insert_one(
        db_mod.collection,
        {
            "api_id": 12345,
            "api_hash": "hash_abc",
            "string_sesi": "session_123",
            "nomor_telepon": "+62822222222",
            "name": "Summary Account",
            "status": "aktif",
            "tags": ["promo"],
        }
    )

    user = User(id=123456, first_name="Admin", is_bot=False)
    chat = Chat(id=123456, type="private")
    orig_msg = Message(
        message_id=99,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="Export Summary"
    )
    cb_query = CallbackQuery(
        id="query_summary",
        from_user=user,
        chat_instance="inst_2",
        message=orig_msg,
        data="sub_export_ringkasan"
    )
    update = Update(update_id=11, callback_query=cb_query)

    context = MagicMock()
    context.user_data = {}
    context.bot = MagicMock()
    context.bot.send_message = AsyncMock()

    res = await export_mod.bot_export_ringkasan(update, context)
    assert res == export_mod.STATE_MAIN_MENU
    assert context.bot.send_message.called
    msg_text = context.bot.send_message.call_args.kwargs["text"]
    assert "RINGKASAN AKUN" in msg_text
    assert "+62822222222" in msg_text
