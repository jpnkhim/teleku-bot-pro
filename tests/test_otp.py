import pytest
from unittest.mock import AsyncMock, MagicMock, patch
import mongomock
from telegram import Update, Message, User, Chat, CallbackQuery
import botaku.database as db_mod
import botaku.handlers.otp as otp_mod
from botaku.states import STATE_MAIN_MENU, STATE_OTP_CONFIRM

@pytest.fixture(autouse=True)
def setup_db():
    client = mongomock.MongoClient()
    db = client["indonesian"]
    db_mod.client = client
    db_mod.db = db
    db_mod.collection = db["telegram_accounts"]
    db_mod.log_collection = db["action_logs"]
    otp_mod.collection = db_mod.collection
    yield

@pytest.mark.asyncio
async def test_ambil_pesan_terbaru_text_mocked():
    with patch("botaku.handlers.otp.get_telegram_client") as mock_get_client, \
         patch("botaku.handlers.otp.safe_connect_and_check", new_callable=AsyncMock) as mock_connect, \
         patch("botaku.handlers.otp.safe_disconnect", new_callable=AsyncMock) as mock_disconnect, \
         patch("botaku.handlers.otp.safe_telegram_operation", new_callable=AsyncMock) as mock_op:

        mock_connect.return_value = (True, None)

        mock_msg1 = MagicMock()
        mock_msg1.text = "Your login code is: 12345"
        mock_msg1.date.strftime.return_value = "2026-08-23 10:00:00"

        mock_op.return_value = [mock_msg1]

        res_text = await otp_mod.ambil_pesan_terbaru_text(
            api_id=12345,
            api_hash="hash_123",
            string_sesi="session_123",
            group_id=777000,
            jumlah_pesan=1,
        )

        assert "12345" in res_text
        assert mock_disconnect.called

@pytest.mark.asyncio
async def test_q_bot_otp_confirm_bridge():
    user = User(id=123456, first_name="Admin", is_bot=False)
    chat = Chat(id=123456, type="private")
    orig_msg = Message(
        message_id=50,
        date=MagicMock(),
        chat=chat,
        from_user=user,
        text="OTP Confirm Menu"
    )
    cb_query = CallbackQuery(
        id="q_otp",
        from_user=user,
        chat_instance="inst_otp",
        message=orig_msg,
        data="menu_opt:❌ Batal"
    )
    update = Update(update_id=50, callback_query=cb_query)

    context = MagicMock()
    context.user_data = {}
    context.bot = MagicMock()
    context.bot.send_message = AsyncMock()

    with patch.object(Message, "reply_text", new_callable=AsyncMock):
        next_state = await otp_mod.q_bot_otp_confirm(update, context)
        assert next_state == STATE_MAIN_MENU
