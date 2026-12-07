"""
MongoDB Atlas persistence backend for indices_bot (separate DB `indices_bot`).
Activated automatically when MONGODB_URI is set; falls back cleanly to local JSON.
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger("mongo_store")

_MONGO_CRED_RE = re.compile(r"mongodb(?:\+srv)?://[^@\s]+@")
_CLIENT_CACHE: Dict[str, Any] = {}


def _mask_mongo_err(exc: Any) -> str:
    return _MONGO_CRED_RE.sub("mongodb+srv://[REDACTED]@", str(exc))


def get_mongo_uri() -> str:
    return os.getenv("MONGODB_URI", "").strip()


def get_mongo_db_name() -> str:
    return os.getenv("MONGODB_DB_NAME", "indices_bot").strip() or "indices_bot"


def is_mongo_enabled() -> bool:
    return bool(get_mongo_uri())


def _get_db():
    uri = get_mongo_uri()
    if not uri:
        return None
    try:
        from pymongo import MongoClient
    except ImportError as e:
        logger.warning(f"pymongo not installed; falling back to local JSON: {e}")
        return None

    client = _CLIENT_CACHE.get(uri)
    if client is None:
        client = MongoClient(
            uri,
            serverSelectionTimeoutMS=8000,
            connectTimeoutMS=8000,
            socketTimeoutMS=10000,
        )
        _CLIENT_CACHE[uri] = client
    return client[get_mongo_db_name()]


def mongo_load_state(state_key: str) -> Optional[Dict[str, Any]]:
    db = _get_db()
    if db is None:
        return None
    try:
        doc = db["bot_state"].find_one({"_id": state_key})
        if doc and isinstance(doc.get("data"), dict):
            return dict(doc["data"])
        return None
    except Exception as e:
        logger.warning(f"MongoDB load_state({state_key}) failed: {_mask_mongo_err(e)}")
        return None


def mongo_save_state(state_key: str, state: Dict[str, Any]) -> bool:
    db = _get_db()
    if db is None:
        return False
    try:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        db["bot_state"].update_one(
            {"_id": state_key},
            {"$set": {"data": state, "updated_at_utc": now_iso}},
            upsert=True,
        )
        return True
    except Exception as e:
        logger.warning(f"MongoDB save_state({state_key}) failed: {_mask_mongo_err(e)}")
        return False


LAUNCH_CUTOFF_UTC = "2026-12-06T20:30:00Z"  # 2026-12-07 00:00 Asia/Tehran


def _purge_retired_nas100(db) -> None:
    """One-time idempotent cleanup removing retired NAS100 history & state from MongoDB."""
    try:
        if db["dashboard_meta"].find_one({"_id": "cleanup_retired_nas100_v1"}):
            return
        sig_res = db["signals"].delete_many({"symbol": "NAS100"})
        state_res = db["bot_state"].delete_many({"_id": "state_nas100.json"})
        db["dashboard_meta"].update_one({"_id": "latest"}, {"$unset": {"markets.NAS100": ""}})
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        db["dashboard_meta"].update_one(
            {"_id": "cleanup_retired_nas100_v1"},
            {
                "$set": {
                    "done": True,
                    "deleted_signals": int(getattr(sig_res, "deleted_count", 0)),
                    "deleted_states": int(getattr(state_res, "deleted_count", 0)),
                    "cleaned_at_utc": now_iso,
                }
            },
            upsert=True,
        )
        logger.info(
            f"Purged retired NAS100 MongoDB records "
            f"(signals={getattr(sig_res, 'deleted_count', 0)}, states={getattr(state_res, 'deleted_count', 0)})."
        )
    except Exception as e:
        logger.warning(f"NAS100 MongoDB cleanup warning: {_mask_mongo_err(e)}")


def _purge_pre_launch_signals(db) -> None:
    """One-time idempotent cleanup removing pre-2026-12-07 (Tehran) test signals from MongoDB."""
    try:
        if db["dashboard_meta"].find_one({"_id": "cleanup_pre_launch_20261207_v1"}):
            return
        res = db["signals"].delete_many({"timestamp_utc": {"$lt": LAUNCH_CUTOFF_UTC}})
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        db["dashboard_meta"].update_one(
            {"_id": "cleanup_pre_launch_20261207_v1"},
            {
                "$set": {
                    "done": True,
                    "cutoff_utc": LAUNCH_CUTOFF_UTC,
                    "deleted_signals": int(getattr(res, "deleted_count", 0)),
                    "cleaned_at_utc": now_iso,
                }
            },
            upsert=True,
        )
        logger.info(f"Purged pre-launch MongoDB signals (< {LAUNCH_CUTOFF_UTC}): deleted={getattr(res, 'deleted_count', 0)}.")
    except Exception as e:
        logger.warning(f"Pre-launch MongoDB cleanup warning: {_mask_mongo_err(e)}")


def mongo_load_history(max_signals: int = 500) -> Optional[Dict[str, Any]]:
    db = _get_db()
    if db is None:
        return None
    try:
        _purge_retired_nas100(db)
        _purge_pre_launch_signals(db)
        sig_docs = list(
            db["signals"]
            .find({}, {"_id": 0})
            .sort([("timestamp_utc", -1), ("signal_num", -1)])
            .limit(max_signals)
        )
        meta = db["dashboard_meta"].find_one({"_id": "latest"}) or {}
        if not sig_docs and not meta:
            return None
        return {
            "signals": sig_docs,
            "news": meta.get("news", []) if isinstance(meta.get("news"), list) else [],
            "news_updated_utc": meta.get("news_updated_utc", ""),
            "markets": meta.get("markets", {}) if isinstance(meta.get("markets"), dict) else {},
        }
    except Exception as e:
        logger.warning(f"MongoDB load_history failed: {_mask_mongo_err(e)}")
        return None


def mongo_save_history(history: Dict[str, Any]) -> bool:
    db = _get_db()
    if db is None:
        return False
    try:
        from pymongo import UpdateOne

        signals: List[dict] = history.get("signals", []) or []
        ops = []
        for s in signals:
            if not isinstance(s, dict):
                continue
            sid = s.get("id") or f"{s.get('symbol', 'NAS100')}_{s.get('signal_num', '')}_{s.get('timestamp_utc', '')}"
            doc = {k: v for k, v in s.items() if k != "_id"}
            doc["id"] = sid
            ops.append(UpdateOne({"_id": sid}, {"$set": doc}, upsert=True))

        if ops:
            db["signals"].bulk_write(ops, ordered=False)

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        meta_update: Dict[str, Any] = {
            "news": history.get("news", []),
            "news_updated_utc": history.get("news_updated_utc", ""),
            "synced_at_utc": now_iso,
        }
        if isinstance(history.get("markets"), dict):
            meta_update["markets"] = history["markets"]
        db["dashboard_meta"].update_one(
            {"_id": "latest"},
            {"$set": meta_update},
            upsert=True,
        )
        return True
    except Exception as e:
        logger.warning(f"MongoDB save_history failed: {_mask_mongo_err(e)}")
        return False
