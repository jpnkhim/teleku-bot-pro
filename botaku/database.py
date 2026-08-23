"""
botaku.database - MongoDB init + async wrappers
Robust TLS/SSL connection handling for Firestore MongoDB API, MongoDB Atlas, and Koyeb deployments
"""
from __future__ import annotations
import os
import ssl
import asyncio
import logging
from .config import MONGO_URL

logger = logging.getLogger("telekubot")

# Monkey-patch PyMongo SSLContext builder to handle OpenSSL 3.0+ EOF/Renegotiation quirks
try:
    import pymongo.ssl_support as _ss
    _orig_get_ssl_ctx = _ss.get_ssl_context

    def _patch_ssl_ctx(*args, **kwargs):
        ctx = _orig_get_ssl_ctx(*args, **kwargs)
        if hasattr(ssl, "OP_IGNORE_UNEXPECTED_EOF"):
            ctx.options |= ssl.OP_IGNORE_UNEXPECTED_EOF
        if hasattr(ssl, "OP_LEGACY_SERVER_CONNECT"):
            ctx.options |= ssl.OP_LEGACY_SERVER_CONNECT
        if hasattr(ssl, "OP_NO_RENEGOTIATION"):
            ctx.options &= ~ssl.OP_NO_RENEGOTIATION
        return ctx

    _ss.get_ssl_context = _patch_ssl_ctx
except Exception as e:
    logger.debug(f"PyMongo SSL patch note: {e}")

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

    candidate_client = None
    errors = []

    # Attempt 1: Standard connection with certifi CA bundle
    try:
        kwargs = {
            "serverSelectionTimeoutMS": 8000,
            "connectTimeoutMS": 8000,
            "socketTimeoutMS": 8000
        }
        if CERTIFI_CA and os.path.exists(CERTIFI_CA):
            kwargs["tlsCAFile"] = CERTIFI_CA

        c1 = MongoClient(mongo_uri, **kwargs)
        c1.admin.command('ping')
        candidate_client = c1
        logger.info("✅ Database connected via certifi TLS bundle")
    except Exception as e1:
        errors.append(f"certifi: {e1}")

    # Attempt 2: Fallback with tlsInsecure=True / tlsAllowInvalidCertificates=True
    if candidate_client is None:
        try:
            c2 = MongoClient(
                mongo_uri,
                tlsAllowInvalidCertificates=True,
                tlsAllowInvalidHostnames=True,
                serverSelectionTimeoutMS=10000,
                connectTimeoutMS=10000,
                socketTimeoutMS=10000
            )
            c2.admin.command('ping')
            candidate_client = c2
            logger.info("✅ Database connected via fallback TLS configuration")
        except Exception as e2:
            errors.append(f"tlsAllowInvalid: {e2}")

    # Attempt 3: Bare connection with standard system certificates
    if candidate_client is None:
        try:
            c3 = MongoClient(
                mongo_uri,
                serverSelectionTimeoutMS=10000,
                connectTimeoutMS=10000,
                socketTimeoutMS=10000
            )
            c3.admin.command('ping')
            candidate_client = c3
            logger.info("✅ Database connected via system TLS")
        except Exception as e3:
            errors.append(f"system_tls: {e3}")

    if candidate_client is None:
        logger.error(f"❌ DB connection error across all strategies: {' | '.join(errors)}")
        return None, None, None

    client = candidate_client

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
