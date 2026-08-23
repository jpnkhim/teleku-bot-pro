import pytest
from datetime import datetime, timezone
from telegram import Update, Message, User, Chat, CallbackQuery
from botaku.handlers.common import UpdateProxy, MessageProxy, bot_inline_opt_bridge

@pytest.fixture
def real_ptb_callback_update():
    user = User(id=123456, first_name="Admin", is_bot=False)
    chat = Chat(id=123456, type="private")
    orig_msg = Message(
        message_id=99,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=user,
        text="Original Menu Message"
    )
    cb_query = CallbackQuery(
        id="query_123",
        from_user=user,
        chat_instance="instance_abc",
        message=orig_msg,
        data="menu_opt:✅ Ya, lanjutkan"
    )
    update = Update(update_id=1, callback_query=cb_query)
    return update

@pytest.mark.asyncio
async def test_update_proxy_properties(real_ptb_callback_update):
    orig_msg = real_ptb_callback_update.callback_query.message
    msg_proxy = MessageProxy(text="✅ Ya, lanjutkan", chat=orig_msg.chat, from_user=orig_msg.from_user, orig_message=orig_msg)
    upd_proxy = UpdateProxy(real_ptb_callback_update, "✅ Ya, lanjutkan")

    assert upd_proxy.message.text == "✅ Ya, lanjutkan"
    assert upd_proxy.effective_user.id == 123456
    assert upd_proxy.effective_chat.id == 123456
    assert upd_proxy.effective_message.text == "✅ Ya, lanjutkan"
    assert upd_proxy.callback_query is not None

@pytest.mark.asyncio
async def test_bot_inline_opt_bridge_execution(real_ptb_callback_update):
    called_with = []

    async def sample_handler(update, context):
        called_with.append({
            "text": update.message.text,
            "user_id": update.effective_user.id,
            "chat_id": update.effective_chat.id,
        })
        return "STATE_OK"

    class DummyContext:
        user_data = {}

    result = await bot_inline_opt_bridge(real_ptb_callback_update, DummyContext(), sample_handler)

    assert result == "STATE_OK"
    assert len(called_with) == 1
    assert called_with[0]["text"] == "✅ Ya, lanjutkan"
    assert called_with[0]["user_id"] == 123456
    assert called_with[0]["chat_id"] == 123456
