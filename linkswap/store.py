"""MongoDB storage for link-swap.

linkswap_bots    {_id: "<bot username lowercase>", added_by, added_at}  approved bots
linkswap_done    {_id: "<bot>:<payload>", new_url, ids, at}             finished swaps
linkswap_config  {_id: "settings", enabled: bool}
"""
from datetime import datetime, timezone

import motor.motor_asyncio

from config import DB_URI, DB_NAME
from . import settings

_cache = {}


def _cols():
    if not _cache:
        database = motor.motor_asyncio.AsyncIOMotorClient(DB_URI)[DB_NAME]
        _cache["bots"] = database[settings.BOTS_COLLECTION]
        _cache["done"] = database[settings.DONE_COLLECTION]
        _cache["config"] = database[settings.CONFIG_COLLECTION]
    return _cache["bots"], _cache["done"], _cache["config"]


def _now():
    return datetime.now(timezone.utc)


async def list_bots() -> list:
    return [d["_id"] for d in await _cols()[0].find({}).sort("added_at", 1).to_list(None)]


async def is_allowed(username: str) -> bool:
    return await _cols()[0].find_one({"_id": username.lower()}) is not None


async def add_bot(username: str, by: int) -> bool:
    if await is_allowed(username):
        return False
    await _cols()[0].insert_one({"_id": username.lower(), "added_by": by, "added_at": _now()})
    return True


async def remove_bot(username: str) -> bool:
    return (await _cols()[0].delete_one({"_id": username.lower()})).deleted_count > 0


async def get_done(key: str):
    return await _cols()[1].find_one({"_id": key})


async def save_done(key: str, new_url: str, ids: list) -> None:
    await _cols()[1].update_one(
        {"_id": key}, {"$set": {"new_url": new_url, "ids": ids, "at": _now()}}, upsert=True)


async def forget_done(key: str) -> None:
    await _cols()[1].delete_one({"_id": key})


async def get_enabled():
    doc = await _cols()[2].find_one({"_id": "settings"})
    return None if not doc or "enabled" not in doc else bool(doc["enabled"])


async def set_enabled(value: bool) -> None:
    await _cols()[2].update_one({"_id": "settings"}, {"$set": {"enabled": bool(value)}}, upsert=True)
