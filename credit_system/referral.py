"""Referral logic, built on top of the credit system (credit_system/db.py).

How it works
------------
Every user has an invite link:  https://t.me/<bot>?start=ref_<user_id>

When a NEW user opens it (and passes the force-sub check) :
  * the inviter earns   REFERRAL_BONUS credits
  * the new user earns  REFERRED_BONUS credits (on top of FREE_CREDITS)

Anti-abuse rules (all enforced here, in one place)
  * self-invites are ignored
  * only brand-new users count (not in `users`, no credit account yet)
  * one referral per user, ever (unique _id in the `referrals` collection)
  * the inviter must already be a real user of the bot
  * optional cap per inviter (REFERRAL_MAX_PER_USER), checked atomically

Collection `referrals`: {_id: invited_user_id, referrer, ts, referrer_reward,
                         referred_reward}
Extra fields on the inviter's `credits` document: referral_count,
referral_earned (kept there so stats are a single cheap read).
"""
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from database.database import present_user
from . import db, settings

# Result codes returned by register()
OK = "ok"
DISABLED = "disabled"
SELF = "self"
NOT_NEW = "not_new"
BAD_REFERRER = "bad_referrer"
ALREADY = "already"
LIMIT = "limit"        # invite counted, but inviter reached the cap (no reward for them)

PAYLOAD_PREFIX = "ref_"


def make_payload(user_id: int) -> str:
    return f"{PAYLOAD_PREFIX}{user_id}"


def parse_payload(payload: str):
    """'ref_123' -> 123, anything else -> None."""
    if not payload or not payload.startswith(PAYLOAD_PREFIX):
        return None
    number = payload[len(PAYLOAD_PREFIX):]
    if not number.isdigit() or len(number) > 15:
        return None
    value = int(number)
    return value if value > 0 else None


async def is_new_user(user_id: int) -> bool:
    """New = unknown to the bot's user list AND has no credit account yet."""
    if await present_user(user_id):
        return False
    return not await db.account_exists(user_id)


async def _reward_referrer(referrer_id: int, amount: int):
    """Atomically pay the inviter. Returns the new balance, or None if the
    cap is reached (or amount is 0)."""
    if amount <= 0:
        return None
    await db.ensure_user(referrer_id)
    query = {"_id": referrer_id}
    cap = settings.REFERRAL_MAX_PER_USER
    if cap:
        query["$or"] = [
            {"referral_count": {"$exists": False}},
            {"referral_count": {"$lt": cap}},
        ]
    doc = await db._cols()[0].find_one_and_update(
        query,
        {"$inc": {
            "balance": amount,
            "total_earned": amount,
            "referral_count": 1,
            "referral_earned": amount,
        }},
        return_document=ReturnDocument.AFTER,
    )
    if not doc:
        return None
    await db._log(referrer_id, amount, "referral", "Invite reward", doc["balance"])
    return int(doc["balance"])


async def register(referrer_id: int, referred_id: int) -> dict:
    """Try to register `referred_id` as invited by `referrer_id`.

    Returns {"status": <code>, "referrer_balance": int|None,
             "referred_balance": int|None}
    """
    result = {"status": OK, "referrer_balance": None, "referred_balance": None}

    if not settings.REFERRAL_ENABLED:
        result["status"] = DISABLED
        return result
    if referrer_id == referred_id:
        result["status"] = SELF
        return result
    if not await is_new_user(referred_id):
        result["status"] = NOT_NEW
        return result
    if not (await db.account_exists(referrer_id) or await present_user(referrer_id)):
        result["status"] = BAD_REFERRER
        return result

    # The unique _id makes this the single "only once" guard, even if the
    # same user taps the link twice at the same moment.
    try:
        await db.referrals_col().insert_one({
            "_id": referred_id,
            "referrer": referrer_id,
            "ts": db._now(),
            "referrer_reward": 0,
            "referred_reward": 0,
        })
    except DuplicateKeyError:
        result["status"] = ALREADY
        return result

    paid = await _reward_referrer(referrer_id, settings.REFERRAL_BONUS)
    if paid is None and settings.REFERRAL_BONUS > 0:
        result["status"] = LIMIT
    result["referrer_balance"] = paid

    if settings.REFERRED_BONUS > 0:
        result["referred_balance"] = await db.grant(
            referred_id, settings.REFERRED_BONUS, "referral_bonus",
            f"Joined via invite of {referrer_id}",
        )

    await db.referrals_col().update_one(
        {"_id": referred_id},
        {"$set": {
            "referrer_reward": settings.REFERRAL_BONUS if paid is not None else 0,
            "referred_reward": settings.REFERRED_BONUS,
        }},
    )
    return result


async def user_stats(user_id: int) -> dict:
    """{'count': invites rewarded, 'earned': credits earned from invites}"""
    acc = await db.get_account(user_id)
    return {
        "count": int(acc.get("referral_count", 0)),
        "earned": int(acc.get("referral_earned", 0)),
    }


async def global_stats(top: int = 5) -> dict:
    """Totals plus the top inviters, for the admin."""
    total = await db.referrals_col().count_documents({})
    cursor = db._cols()[0].find({"referral_count": {"$gt": 0}}) \
        .sort("referral_count", -1).limit(top)
    leaders = await cursor.to_list(top)
    return {
        "total": total,
        "top": [(d["_id"], int(d.get("referral_count", 0)),
                 int(d.get("referral_earned", 0))) for d in leaders],
    }
