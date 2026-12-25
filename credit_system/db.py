"""Async MongoDB storage for credits (uses motor, already in requirements).

Collections
-----------
credits        one document per user:
               {_id: user_id, balance, total_earned, total_spent,
                last_daily, created_at}
credit_ledger  one document per balance change (audit trail):
               {user_id, amount, type, note, balance_after, by, ts}

All balance changes are single atomic Mongo operations, so two quick
requests can never spend the same credit twice or push a balance below 0.
"""
from datetime import datetime, timedelta, timezone

import motor.motor_asyncio
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from config import DB_URI, DB_NAME
from . import settings

_cache = {}
_indexes_ready = False


def _cols():
    """Return (users, ledger) collections.

    The Motor client is created lazily, inside a running event loop, because
    Motor binds to the loop that is current at creation time. Creating it at
    import time (before Pyrogram starts its loop) can raise
    "attached to a different loop" errors.
    """
    if not _cache:
        client = motor.motor_asyncio.AsyncIOMotorClient(DB_URI)
        database = client[DB_NAME]
        _cache["users"] = database[settings.CREDITS_COLLECTION]
        _cache["ledger"] = database[settings.LEDGER_COLLECTION]
        _cache["referrals"] = database[settings.REFERRALS_COLLECTION]
        _cache["payments"] = database[settings.PAYMENTS_COLLECTION]
    return _cache["users"], _cache["ledger"]


def referrals_col():
    """The referrals collection (one document per invited user)."""
    _cols()
    return _cache["referrals"]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime) -> datetime:
    # Mongo returns naive datetimes (UTC); make them comparable.
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def payments_col():
    """The payments collection (one document per top-up order)."""
    _cols()
    return _cache["payments"]


async def _ensure_indexes() -> None:
    """Create indexes once. Each one is independent: a failure in one never
    stops the others (or the bot)."""
    global _indexes_ready
    if _indexes_ready:
        return
    wanted = [
        (lambda: _cols()[1], [("user_id", 1), ("ts", -1)], {}),
        (referrals_col, "referrer", {}),
        (payments_col, [("user_id", 1), ("status", 1)], {}),
        (payments_col, "status", {}),
        # A UTR (bank reference) can be used for one order only. The partial
        # filter lets orders that have no UTR yet coexist.
        (payments_col, "utr", {"unique": True,
                               "partialFilterExpression": {"utr": {"$type": "string"}}}),
    ]
    for get_col, keys, options in wanted:
        try:
            await get_col().create_index(keys, **options)
        except Exception as e:  # indexes are an optimisation, never fatal
            print(f"[credits] index creation failed: {e}")
    _indexes_ready = True


async def _log(user_id: int, amount: int, kind: str, note: str,
               balance_after: int, by: int = None) -> None:
    try:
        await _cols()[1].insert_one({
            "user_id": user_id,
            "amount": amount,
            "type": kind,
            "note": note,
            "balance_after": balance_after,
            "by": by,
            "ts": _now(),
        })
    except Exception as e:
        print(f"[credits] ledger write failed for {user_id}: {e}")


async def ensure_user(user_id: int) -> None:
    """Create the user's credit account (with starter credits) if missing."""
    await _ensure_indexes()
    free = settings.FREE_CREDITS
    try:
        res = await _cols()[0].update_one(
            {"_id": user_id},
            {"$setOnInsert": {
                "balance": free,
                "total_earned": free,
                "total_spent": 0,
                "last_daily": None,
                "created_at": _now(),
            }},
            upsert=True,
        )
    except DuplicateKeyError:  # two requests created it at the same moment
        return
    if res.upserted_id is not None and free > 0:
        await _log(user_id, free, "signup_bonus", "Welcome credits", free)


async def account_exists(user_id: int) -> bool:
    """True if this user already has a credit account (does not create one)."""
    return await _cols()[0].find_one({"_id": user_id}, {"_id": 1}) is not None


async def get_account(user_id: int) -> dict:
    await ensure_user(user_id)
    return await _cols()[0].find_one({"_id": user_id})


async def get_balance(user_id: int) -> int:
    doc = await get_account(user_id)
    return int(doc.get("balance", 0)) if doc else 0


async def charge(user_id: int, amount: int, note: str = "") -> tuple:
    """Atomically spend `amount` credits. Returns (ok, balance)."""
    await ensure_user(user_id)
    doc = await _cols()[0].find_one_and_update(
        {"_id": user_id, "balance": {"$gte": amount}},
        {"$inc": {"balance": -amount, "total_spent": amount}},
        return_document=ReturnDocument.AFTER,
    )
    if doc:
        await _log(user_id, -amount, "spend", note, doc["balance"])
        return True, int(doc["balance"])
    return False, await get_balance(user_id)


async def grant(user_id: int, amount: int, kind: str = "admin_add",
                note: str = "", by: int = None) -> int:
    """Add credits. Returns the new balance."""
    await ensure_user(user_id)
    doc = await _cols()[0].find_one_and_update(
        {"_id": user_id},
        {"$inc": {"balance": amount, "total_earned": amount}},
        return_document=ReturnDocument.AFTER,
    )
    await _log(user_id, amount, kind, note, doc["balance"], by)
    return int(doc["balance"])


async def deduct(user_id: int, amount: int, note: str = "",
                 by: int = None) -> tuple:
    """Admin removal of credits (never goes below 0). Returns (ok, balance)."""
    await ensure_user(user_id)
    doc = await _cols()[0].find_one_and_update(
        {"_id": user_id, "balance": {"$gte": amount}},
        {"$inc": {"balance": -amount}},
        return_document=ReturnDocument.AFTER,
    )
    if doc:
        await _log(user_id, -amount, "admin_remove", note, doc["balance"], by)
        return True, int(doc["balance"])
    return False, await get_balance(user_id)


async def claim_daily(user_id: int) -> tuple:
    """Claim the daily bonus.

    Returns (claimed, balance, next_available). next_available is None when
    the claim succeeded.
    """
    await ensure_user(user_id)
    amount = settings.DAILY_CREDITS
    cooldown = timedelta(hours=settings.DAILY_COOLDOWN_HOURS)
    now = _now()
    doc = await _cols()[0].find_one_and_update(
        {"_id": user_id,
         "$or": [{"last_daily": None},
                 {"last_daily": {"$lte": now - cooldown}}]},
        {"$inc": {"balance": amount, "total_earned": amount},
         "$set": {"last_daily": now}},
        return_document=ReturnDocument.AFTER,
    )
    if doc:
        await _log(user_id, amount, "daily", "Daily bonus", doc["balance"])
        return True, int(doc["balance"]), None
    doc = await _cols()[0].find_one({"_id": user_id})
    nxt = _aware(doc["last_daily"]) + cooldown
    return False, int(doc["balance"]), nxt


async def history(user_id: int, limit: int = 10) -> list:
    cursor = _cols()[1].find({"user_id": user_id}).sort("ts", -1).limit(limit)
    return await cursor.to_list(limit)


async def stats() -> dict:
    rows = await _cols()[0].aggregate([{"$group": {
        "_id": None,
        "accounts": {"$sum": 1},
        "balance": {"$sum": "$balance"},
        "earned": {"$sum": "$total_earned"},
        "spent": {"$sum": "$total_spent"},
    }}]).to_list(1)
    return rows[0] if rows else {"accounts": 0, "balance": 0, "earned": 0, "spent": 0}
