import pytest
from unittest.mock import AsyncMock, MagicMock, patch
import mongomock
from telegram import Update, Message, User, Chat, CallbackQuery
import botaku.database as db_mod
import botaku.handlers.accounts as acc_mod
from botaku.states import STATE_MAIN_MENU, STATE_SEARCH_QUERY

@pytest.fixture(autouse=True)
def setup_db():
    client = mongomock.MongoClient()
    db = client["indonesian"]
    db_mod.client = client
    db_mod.db = db
    db_mod.collection = db["telegram_accounts"]
    db_mod.log_collection = db["action_logs"]
    acc_mod.collection = db_mod.collection
    yield

@pytest.mark.asyncio
async def test_bot_accounts_search():
    await db_mod.db_insert_one(
        db_mod.collection,
        {
            "api_id": 111,
            "api_hash": "h1",
            "string_sesi": "s1",
            "nomor_telepon": "+62812349999",
            "name": "Budi Marketing",
            "status": "aktif",
            "tags": ["promo"],
        }
    )

    user = User(id=123456, first_name="Admin", is_bot=False)
    chat = Chat(id=123456, type="private")
    msg = Message(
        message_id=60,
        date=MagicMock(),
        chat=chat,
        from_user=user,
        text="Budi"
    )
    update = Update(update_id=60, message=msg)

    context = MagicMock()
    context.user_data = {}
    context.bot = MagicMock()
    context.bot.send_message = AsyncMock()

    next_state = await acc_mod.bot_search_query(update, context)
    assert next_state == STATE_MAIN_MENU
    assert context.bot.send_message.called
    sent_text = context.bot.send_message.call_args[1]["text"]
    assert "Budi Marketing" in sent_text
    assert "+62812349999" in sent_text

@pytest.mark.asyncio
async def test_reset_status_batch():
    await db_mod.db_insert_one(
        db_mod.collection,
        {
            "api_id": 111,
            "api_hash": "h1",
            "string_sesi": "s1",
            "nomor_telepon": "+62811111111",
            "name": "User 1",
            "status": "timeout",
        }
    )
    await db_mod.db_insert_one(
        db_mod.collection,
        {
            "api_id": 222,
            "api_hash": "h2",
            "string_sesi": "s2",
            "nomor_telepon": "+62822222222",
            "name": "User 2",
            "status": "flood_wait",
        }
    )

    user = User(id=123456, first_name="Admin", is_bot=False)
    chat = Chat(id=123456, type="private")
    msg = Message(
        message_id=61,
        date=MagicMock(),
        chat=chat,
        from_user=user,
        text="✅ Ya, reset sekarang"
    )
    update = Update(update_id=61, message=msg)

    context = MagicMock()
    context.user_data = {"reset_target_statuses": ["timeout", "flood_wait"]}
    context.bot = MagicMock()
    context.bot.send_message = AsyncMock()

    with patch.object(Message, "reply_text", new_callable=AsyncMock):
        next_state = await acc_mod.bot_reset_status_confirm(update, context)
        assert next_state == STATE_MAIN_MENU

    doc1 = await db_mod.db_find_one(db_mod.collection, {"nomor_telepon": "+62811111111"})
    doc2 = await db_mod.db_find_one(db_mod.collection, {"nomor_telepon": "+62822222222"})
    assert doc1["status"] == "aktif"
    assert doc2["status"] == "aktif"
