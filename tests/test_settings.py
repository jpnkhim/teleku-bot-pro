import pytest
from unittest.mock import AsyncMock, MagicMock, patch
import mongomock
from telegram import Update, Message, User, Chat
import botaku.database as db_mod
import botaku.handlers.settings as set_mod
from botaku.states import STATE_MAIN_MENU, STATE_SETTINGS_VALUE

@pytest.fixture(autouse=True)
def setup_db():
    client = mongomock.MongoClient()
    db = client["indonesian"]
    db_mod.client = client
    db_mod.db = db
    db_mod.collection = db["telegram_accounts"]
    set_mod.collection = db_mod.collection
    yield

def test_user_settings_get_set():
    context = MagicMock()
    context.user_data = {}

    settings = set_mod.get_user_settings(context)
    assert settings["kirim_delay"] == 2
    assert settings["parallel_batch"] == 3

    set_mod.set_user_settings(context, "kirim_delay", 5)
    updated = set_mod.get_user_settings(context)
    assert updated["kirim_delay"] == 5

@pytest.mark.asyncio
async def test_bot_settings_choice_and_value():
    user = User(id=123456, first_name="Admin", is_bot=False)
    chat = Chat(id=123456, type="private")

    # Step 1: Choice
    msg1 = Message(message_id=70, date=MagicMock(), chat=chat, from_user=user, text="2️⃣ Delay kirim pesan")
    update1 = Update(update_id=70, message=msg1)
    context = MagicMock()
    context.user_data = {}

    with patch.object(Message, "reply_text", new_callable=AsyncMock):
        s1 = await set_mod.bot_settings_choice(update1, context)
        assert s1 == STATE_SETTINGS_VALUE
        assert context.user_data.get("settings_choice") == "2"

    # Step 2: Value
    msg2 = Message(message_id=71, date=MagicMock(), chat=chat, from_user=user, text="10")
    update2 = Update(update_id=71, message=msg2)
    context.bot = MagicMock()
    context.bot.send_message = AsyncMock()

    with patch.object(Message, "reply_text", new_callable=AsyncMock):
        s2 = await set_mod.bot_settings_value(update2, context)
        assert s2 == STATE_MAIN_MENU
        assert set_mod.get_user_settings(context)["kirim_delay"] == 10
