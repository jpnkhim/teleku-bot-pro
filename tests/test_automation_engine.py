import pytest
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import mongomock
import botaku.database as db_mod
import botaku.automation.engine as auto_engine

@pytest.fixture(autouse=True)
def setup_db():
    client = mongomock.MongoClient()
    db = client["indonesian"]
    db_mod.client = client
    db_mod.db = db
    db_mod.automation_collection = db["automation_tasks"]
    db_mod.collection = db["telegram_accounts"]
    db_mod.log_collection = db["action_logs"]
    auto_engine.automation_collection = db_mod.automation_collection
    yield

@pytest.mark.asyncio
async def test_execute_automation_steps_simulation():
    account = {
        "api_id": 12345,
        "api_hash": "hash_123",
        "string_sesi": "session_123",
        "nomor_telepon": "+62812345678",
        "name": "Auto Exec User",
        "status": "aktif",
    }
    steps = [
        {"type": "send_message", "text": "Hello bot"},
        {"type": "delay", "seconds": 1},
        {"type": "click_button", "button_id": "data_btn_123"},
    ]
    auto_doc = {
        "id": "auto_test_1",
        "name": "Test Routine",
        "steps": steps,
    }

    with patch("botaku.automation.engine.get_telegram_client") as mock_get_client, \
         patch("botaku.automation.engine.safe_connect_and_check", new_callable=AsyncMock) as mock_connect, \
         patch("botaku.automation.engine.safe_disconnect", new_callable=AsyncMock) as mock_disconnect, \
         patch("botaku.automation.engine.safe_telegram_operation", new_callable=AsyncMock) as mock_op:

        mock_connect.return_value = (True, None)

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        mock_btn_msg = MagicMock()
        mock_btn_msg.id = 100
        mock_btn_msg.buttons = []
        mock_op.return_value = mock_btn_msg

        stats = {}
        log_lines = []
        cancel_event = asyncio.Event()

        res_stats = await auto_engine.execute_automation_for_account(
            automation=auto_doc,
            akun=account,
            target="test_target_bot",
            loop_count=1,
            loop_delay=0,
            cancel_event=cancel_event,
            log_lines=log_lines,
            stats=stats,
            account_index=0,
        )

        assert res_stats["loops_done"] == 1
        assert res_stats["steps_success"] >= 2
        assert mock_disconnect.called
