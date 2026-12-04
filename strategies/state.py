"""
Persistent state helper for indices_bot (MongoDB `bot_state` + local JSON fallback).
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import tempfile
from typing import Optional

from data.mongo_store import is_mongo_enabled, mongo_load_state, mongo_save_state

logger = logging.getLogger(__name__)


def _apply_defaults(data: dict) -> dict:
    data.setdefault("last_dir_utc", {})
    data.setdefault("last_engine_bar", {})
    data.setdefault("fired_sessions", [])
    data.setdefault("last_sleep_date", "")
    data.setdefault("last_weekly_report_week", "")
    data.setdefault("last_signal_num", 0)
    return data


def _load_local(path: str) -> Optional[dict]:
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return _apply_defaults(data)
        except Exception as e:
            logger.warning(f"Could not read state file {path}: {e}")
    return None


def load_state(path: str) -> dict:
    if is_mongo_enabled():
        key = Path(path).name
        remote = mongo_load_state(key)
        if remote is not None:
            return _apply_defaults(remote)
        local_seed = _load_local(path)
        if local_seed is not None:
            if mongo_save_state(key, local_seed):
                logger.info(f"Migrated {path} to MongoDB ({key}).")
            return local_seed

    local_data = _load_local(path)
    if local_data is not None:
        return local_data
    return _apply_defaults({})


def save_state(state: dict, path: str) -> None:
    try:
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".idx_state_", suffix=".tmp", dir=str(dest.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2)
            os.replace(tmp_path, dest)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise
    except Exception as e:
        logger.warning(f"Could not save state file {path}: {e}")

    if is_mongo_enabled():
        mongo_save_state(Path(path).name, state)
