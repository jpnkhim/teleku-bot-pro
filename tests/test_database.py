import pytest
import mongomock
import asyncio
from botaku.database import (
    db_find,
    db_find_one,
    db_insert_one,
    db_update_one,
    db_delete_one,
    db_count,
)

@pytest.fixture
def mock_collection():
    client = mongomock.MongoClient()
    db = client["test_indonesian"]
    coll = db["telegram_accounts"]
    return coll

@pytest.mark.asyncio
async def test_db_insert_and_find(mock_collection):
    account_doc = {
        "api_id": 1234567,
        "api_hash": "abcdef1234567890abcdef1234567890",
        "string_sesi": "1BJWap1wBu8...",
        "nomor_telepon": "+6281234567890",
        "name": "Test User",
        "status": "aktif",
        "tags": ["promo", "marketing"],
        "added_at": "2026-08-23T10:00:00",
    }
    insert_res = await db_insert_one(mock_collection, account_doc)
    assert insert_res is not None

    count = await db_count(mock_collection, {})
    assert count == 1

    doc = await db_find_one(mock_collection, {"nomor_telepon": "+6281234567890"})
    assert doc is not None
    assert doc["name"] == "Test User"
    assert doc["api_id"] == 1234567
    assert doc["tags"] == ["promo", "marketing"]

    all_docs = await db_find(mock_collection, {}, {"_id": 0})
    assert len(all_docs) == 1
    assert "_id" not in all_docs[0]

@pytest.mark.asyncio
async def test_db_update_and_delete(mock_collection):
    account_doc = {
        "api_id": 9999999,
        "api_hash": "hash123",
        "string_sesi": "session_str",
        "nomor_telepon": "+628999999999",
        "name": "User To Update",
        "status": "aktif",
    }
    await db_insert_one(mock_collection, account_doc)

    upd_res = await db_update_one(
        mock_collection,
        {"nomor_telepon": "+628999999999"},
        {"$set": {"status": "dibatasi", "status_alasan": "Spam report"}},
    )
    assert upd_res.modified_count == 1

    updated_doc = await db_find_one(mock_collection, {"nomor_telepon": "+628999999999"})
    assert updated_doc["status"] == "dibatasi"
    assert updated_doc["status_alasan"] == "Spam report"

    del_res = await db_delete_one(mock_collection, {"nomor_telepon": "+628999999999"})
    assert del_res.deleted_count == 1

    count_after = await db_count(mock_collection, {})
    assert count_after == 0
