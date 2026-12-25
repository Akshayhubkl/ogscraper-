"""MongoDB storage for the add-on. The session string is encrypted at rest."""
import hashlib
import os

import motor.motor_asyncio
import tgcrypto

from config import DB_URI, DB_NAME, TG_BOT_TOKEN

_col = None


def _c():
    global _col
    if _col is None:
        _col = motor.motor_asyncio.AsyncIOMotorClient(DB_URI)[DB_NAME]["scraper_addon"]
    return _col


async def get(key, default=None):
    doc = await _c().find_one({"_id": key})
    return doc["value"] if doc else default


async def put(key, value):
    await _c().update_one({"_id": key}, {"$set": {"value": value}}, upsert=True)


async def delete(key):
    await _c().delete_one({"_id": key})


def _crypt(data: bytes, iv: bytes) -> bytes:
    key = hashlib.sha256(TG_BOT_TOKEN.encode()).digest()
    return tgcrypto.ctr256_encrypt(data, key, bytearray(iv), bytearray(1))


async def save_session(text: str):
    iv = os.urandom(16)
    await put("session", iv + _crypt(text.encode(), iv))


async def load_session():
    blob = await get("session")
    if not blob:
        return None
    try:
        return _crypt(bytes(blob[16:]), bytes(blob[:16])).decode("ascii")
    except UnicodeDecodeError:  # bot token changed: add the session again
        return None
