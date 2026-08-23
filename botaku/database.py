"""
botaku.database - MongoDB init + async wrappers
Robust TLS/SSL connection handling for Firestore MongoDB API, MongoDB Atlas, and Koyeb deployments
"""
from __future__ import annotations
import os
import asyncio
import logging
from .config import MONGO_URL

logger = logging.getLogger("telekubot")

try:
    import certifi
    CERTIFI_CA = certifi.where()
except ImportError:
    CERTIFI_CA = None

try:
    from pymongo import MongoClient, ASCENDING
    from pymongo.errors import DuplicateKeyError, ConnectionFailure, ServerSelectionTimeoutError
except ImportError:
    MongoClient = None
    ASCENDING = 1
    DuplicateKeyError = Exception
    ConnectionFailure = Exception
    ServerSelectionTimeoutError = Exception

# Global collections (akan diisi init_database)
client = None
db = None
collection = None
log_collection = None
automation_collection = None
schedule_collection = None

def init_database():
    global client, db, collection, log_collection, automation_collection, schedule_collection
    if MongoClient is None:
        logger.error("❌ pymongo not installed")
        return None, None, None
    
    mongo_uri = (
        MONGO_URL
        or os.getenv("MONGODB_URI", "").strip()
        or os.getenv("MONGO_URL", "").strip()
        or os.getenv("TELEKU_MONGO_URL", "").strip()
        or os.getenv("MONGODB_URL", "").strip()
    )
    if not mongo_uri:
        logger.error("❌ MONGODB_URI / MONGO_URL environment variable tidak di-set!")
        return None, None, None

    # Sanitasi URI: hilangkan whitespace/kutip yang tidak sengaja terbawa
    mongo_uri = mongo_uri.strip().strip("'").strip('"')

    # Attempt 1: Standard connection with certifi CA bundle
    try:
        kwargs = {
            "serverSelectionTimeoutMS": 10000,
            "connectTimeoutMS": 10000,
            "socketTimeoutMS": 10000
        }
        if CERTIFI_CA and os.path.exists(CERTIFI_CA):
            kwargs["tlsCAFile"] = CERTIFI_CA

        candidate_client = MongoClient(mongo_uri, **kwargs)
        candidate_client.admin.command('ping')
        client = candidate_client
        logger.info("✅ Database connected via certifi TLS bundle")
    except Exception as e1:
        logger.warning(f"⚠️ Primary TLS connection attempt failed: {e1}. Trying fallback TLS configuration...")
        try:
            # Attempt 2: Fallback with tlsAllowInvalidCertificates for Firestore/DocumentDB TLS compatibility
            fallback_client = MongoClient(
                mongo_uri,
                tlsAllowInvalidCertificates=True,
                serverSelectionTimeoutMS=12000,
                connectTimeoutMS=12000,
                socketTimeoutMS=12000
            )
            fallback_client.admin.command('ping')
            client = fallback_client
            logger.info("✅ Database connected via fallback TLS configuration")
        except Exception as e2:
            logger.error(f"❌ DB connection error: Primary ({e1}) | Fallback ({e2})")
            return None, None, None

    try:
        try:
            db_name = client.get_default_database().name
        except Exception:
            db_name = "indonesian"
            
        db = client[db_name]
        collection = db['telegram_accounts']
        try:
            collection.create_index([("nomor_telepon", ASCENDING)], unique=True)
        except Exception as idx_err:
            logger.warning(f"Index check: {idx_err}")
            
        log_collection = db["telegram_logs"]
        automation_collection = db["automation_tasks"]
        schedule_collection = db["automation_schedules"]
        logger.info(f"✅ Database initialized successfully (Database: {db_name}, Accounts: {collection.count_documents({})})")
        return client, db, collection
    except Exception as e:
        logger.error(f"❌ DB initialization error: {e}")
        return None, None, None

# === Async wrappers untuk hindari blocking event loop ===
async def db_find_one(coll, *args, **kwargs):
    if coll is None:
        return None
    return await asyncio.to_thread(coll.find_one, *args, **kwargs)

async def db_find(coll, *args, **kwargs):
    if coll is None:
        return []
    return await asyncio.to_thread(lambda: list(coll.find(*args, **kwargs)))

async def db_count(coll, filter_dict=None):
    if coll is None:
        return 0
    if filter_dict is None:
        filter_dict = {}
    return await asyncio.to_thread(coll.count_documents, filter_dict)

async def db_update_one(coll, *a, **kw):
    if coll is None:
        return None
    return await asyncio.to_thread(coll.update_one, *a, **kw)

async def db_insert_one(coll, *a, **kw):
    if coll is None:
        raise RuntimeError("DB not initialized")
    return await asyncio.to_thread(coll.insert_one, *a, **kw)

async def db_delete_one(coll, *a, **kw):
    if coll is None:
        return None
    return await asyncio.to_thread(coll.delete_one, *a, **kw)

async def db_update_many(coll, *a, **kw):
    if coll is None:
        return None
    return await asyncio.to_thread(coll.update_many, *a, **kw)

def get_collections():
    return {
        "client": client,
        "db": db,
        "collection": collection,
        "log_collection": log_collection,
        "automation_collection": automation_collection,
        "schedule_collection": schedule_collection,
    }
