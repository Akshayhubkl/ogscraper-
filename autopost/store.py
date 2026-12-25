"""MongoDB storage for the auto-post system (motor, already in requirements).

Collections
-----------
autopost_sources  one document per watched channel:
                  {_id: chat_id, title, username, last_id, posted,
                   added_at, added_by, last_post_at}
autopost_config   {_id: "settings", paused: bool}

`last_id` is the newest post already handled in that channel. It is what makes
the system restart-safe: nothing is posted twice and nothing is missed.
"""
from datetime import datetime, timezone

import motor.motor_asyncio

from config import DB_URI, DB_NAME
from . import settings

_cache = {}


def _cols():
    # Created lazily inside the running event loop (Motor binds to it).
    if not _cache:
        database = motor.motor_asyncio.AsyncIOMotorClient(DB_URI)[DB_NAME]
        _cache["sources"] = database[settings.SOURCES_COLLECTION]
        _cache["config"] = database[settings.CONFIG_COLLECTION]
    return _cache["sources"], _cache["config"]


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def list_sources() -> list:
    return await _cols()[0].find({}).sort("added_at", 1).to_list(None)


async def get_source(chat_id: int):
    return await _cols()[0].find_one({"_id": chat_id})


async def add_source(chat_id: int, title: str, username, last_id: int, added_by: int) -> dict:
    doc = {
        "_id": chat_id,
        "title": title or str(chat_id),
        "username": username,
        "last_id": int(last_id),
        "posted": 0,
        "added_at": _now(),
        "added_by": added_by,
        "last_post_at": None,
    }
    await _cols()[0].insert_one(doc)
    return doc


async def remove_source(chat_id: int) -> bool:
    res = await _cols()[0].delete_one({"_id": chat_id})
    return res.deleted_count > 0


async def set_last_id(chat_id: int, last_id: int, posted_inc: int = 0) -> None:
    update = {"$set": {"last_id": int(last_id)}}
    if posted_inc:
        update["$inc"] = {"posted": posted_inc}
        update["$set"]["last_post_at"] = _now()
    await _cols()[0].update_one({"_id": chat_id}, update)


async def is_paused() -> bool:
    doc = await _cols()[1].find_one({"_id": "settings"})
    return bool(doc and doc.get("paused"))


async def set_paused(paused: bool) -> None:
    await _cols()[1].update_one(
        {"_id": "settings"}, {"$set": {"paused": bool(paused)}}, upsert=True
    )
