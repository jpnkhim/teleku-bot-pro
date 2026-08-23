import pytest
from datetime import datetime, timedelta
import mongomock
import botaku.database as db_mod
import botaku.automation.scheduler as sch_mod

@pytest.fixture(autouse=True)
def setup_mock_db():
    client = mongomock.MongoClient()
    db = client["indonesian"]
    db_mod.client = client
    db_mod.db = db
    db_mod.schedule_collection = db["automation_schedules"]
    sch_mod.schedule_collection = db_mod.schedule_collection
    yield

def test_compute_next_run_interval():
    now = datetime(2026, 8, 23, 10, 0, 0)
    nxt = sch_mod.compute_next_run("interval", "300", 0, now=now)
    expected = (now + timedelta(seconds=300)).isoformat()
    assert nxt == expected

def test_compute_next_run_daily_future():
    now = datetime(2026, 8, 23, 10, 0, 0)
    # Target 14:30 today
    nxt = sch_mod.compute_next_run("daily", "14:30", 0, now=now)
    assert nxt.startswith("2026-08-23T14:30:00")

def test_compute_next_run_daily_past():
    now = datetime(2026, 8, 23, 16, 0, 0)
    # Target 09:00 (already passed today) -> must be tomorrow
    nxt = sch_mod.compute_next_run("daily", "09:00", 0, now=now)
    assert nxt.startswith("2026-08-24T09:00:00")

def test_schedule_save_and_disable():
    ok, sch_id = sch_mod.schedule_save(
        owner_user_id=123456,
        automation_id="auto_123",
        automation_name="Auto Test",
        schedule_type="interval",
        schedule_value="60",
        jitter_minutes=0,
        target="my_bot",
        akun_scope="all",
        akun_value="",
    )
    assert ok is True
    assert isinstance(sch_id, str)

    sch = sch_mod.schedule_get(123456, sch_id)
    assert sch is not None
    assert sch["enabled"] is True
    assert sch["automation_name"] == "Auto Test"

    ok, new_enabled = sch_mod.schedule_toggle(123456, sch_id)
    assert ok is True
    assert new_enabled is False

    sch_after = sch_mod.schedule_get(123456, sch_id)
    assert sch_after["enabled"] is False
