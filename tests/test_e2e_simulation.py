import pytest
from unittest.mock import AsyncMock, MagicMock, patch
import mongomock
import botaku.database as db_mod
import botaku.handlers.join as join_mod
import botaku.handlers.kirim as kirim_mod
import botaku.handlers.kirim_file as kirim_file_mod
import botaku.automation.engine as auto_engine

@pytest.fixture(autouse=True)
def setup_db():
    client = mongomock.MongoClient()
    db = client["indonesian"]
    db_mod.client = client
    db_mod.db = db
    db_mod.collection = db["telegram_accounts"]
    db_mod.automation_collection = db["automation_tasks"]
    db_mod.schedule_collection = db["automation_schedules"]
    db_mod.log_collection = db["action_logs"]
    join_mod.collection = db_mod.collection
    kirim_mod.collection = db_mod.collection
    kirim_file_mod.collection = db_mod.collection
    auto_engine.automation_collection = db_mod.automation_collection
    yield

def test_join_target_parsing():
    # Public username
    p1 = join_mod.parse_join_target("@mychannel")
    assert p1["type"] == "public"
    assert p1["value"] == "mychannel"

    # Public URL
    p2 = join_mod.parse_join_target("https://t.me/mygroup")
    assert p2["type"] == "public"
    assert p2["value"] == "mygroup"

    # Private invite link
    p3 = join_mod.parse_join_target("https://t.me/+AbCdEf12345")
    assert p3["type"] == "private"
    assert p3["value"] == "AbCdEf12345"

    # Multi-line bulk parsing
    bulk_text = """
    @chan1
    https://t.me/chan2
    https://t.me/+invitecode123
    invalid$$target@@
    @chan1
    """
    valid, invalid = join_mod.parse_join_targets_text(bulk_text)
    assert len(valid) == 3
    assert len(invalid) == 1
    assert valid[0]["value"] == "chan1"
    assert valid[1]["value"] == "chan2"
    assert valid[2]["value"] == "invitecode123"

@pytest.mark.asyncio
async def test_round_robin_file_dispatch():
    accounts = [
        {"name": "Acc1", "nomor_telepon": "+6281", "api_id": 1, "api_hash": "h1", "string_sesi": "s1", "status": "aktif"},
        {"name": "Acc2", "nomor_telepon": "+6282", "api_id": 2, "api_hash": "h2", "string_sesi": "s2", "status": "aktif"},
    ]
    messages = ["Msg 1", "Msg 2", "Msg 3", "Msg 4", "Msg 5"]

    with patch("botaku.handlers.kirim_file.kirim_pesan_ke_bot_async", new_callable=AsyncMock) as mock_send:
        mock_send.return_value = (True, None)

        result = await kirim_file_mod.proses_kirim_file_round_robin_async(
            target="testbot",
            pesan_list=messages,
            akun_list=accounts,
            delay_detik=0,
            parallel_batch=2,
        )

        assert mock_send.call_count == 5
        assert "✅ *Proses Selesai!*" in result
        assert "Berhasil: 5" in result

def test_automation_crud():
    owner_id = 777777
    steps = [
        {"type": "send_message", "text": "/start"},
        {"type": "delay", "seconds": 2},
        {"type": "click_button", "button_id": "btn_confirm"},
    ]

    ok, auto_id = auto_engine.automation_save(owner_id, "Daily Bot Routine", steps)
    assert ok is True
    assert auto_id is not None

    auto = auto_engine.automation_get(owner_id, auto_id)
    assert auto is not None
    assert auto["name"] == "Daily Bot Routine"
    assert len(auto["steps"]) == 3

    all_autos = auto_engine.automation_list(owner_id)
    assert len(all_autos) == 1

    deleted = auto_engine.automation_delete(owner_id, auto_id)
    assert deleted is True

    assert auto_engine.automation_get(owner_id, auto_id) is None
