"""UPI / QR top-up logic, built on top of the credit system.

Flow
----
1. User picks a package        -> order created      (status "created")
2. Bot shows a UPI QR code with the exact amount
3. User pays, taps "I've Paid" and sends the 12-digit UTR (bank reference)
                               -> status "submitted" (admins are notified)
4. Admin checks the payment in their bank/UPI app and taps Approve / Reject
                               -> "approved" (credits added) or "rejected"

Safety
------
* Approval is one atomic database update, so an order can never be paid out
  twice, even if two admins tap Approve at the same moment.
* A UTR can only be used on ONE order (unique index + explicit check), so the
  same payment can't be claimed again.
* Credits are only added after an admin has confirmed the money arrived.

Collection `payments`:
  {_id: order_id, user_id, amount, credits, status, utr, created_at,
   submitted_at, decided_at, decided_by}
"""
import asyncio
import io
import secrets
from urllib.parse import quote

from pymongo.errors import DuplicateKeyError

from . import db, settings

CREATED = "created"
SUBMITTED = "submitted"
APPROVED = "approved"
REJECTED = "rejected"
CANCELLED = "cancelled"


def available() -> bool:
    return settings.payments_available()


def fmt_money(amount: float) -> str:
    return f"₹{amount:g}"


def new_order_id() -> str:
    return "KC" + secrets.token_hex(4).upper()


# --------------------------------------------------------------------------- #
# orders
# --------------------------------------------------------------------------- #


async def create_order(user_id: int, package_index: int):
    """Create an order for a package. Returns (order, error).

    error is None on success, otherwise "disabled", "bad_package" or
    "too_many_pending".
    """
    if not available():
        return None, "disabled"
    if not 0 <= package_index < len(settings.PAYMENT_PACKAGES):
        return None, "bad_package"
    await db._ensure_indexes()
    col = db.payments_col()

    waiting = await col.count_documents({"user_id": user_id, "status": SUBMITTED})
    if waiting >= settings.PAYMENT_MAX_PENDING:
        return None, "too_many_pending"

    # Starting a new order replaces any unpaid one.
    await col.update_many(
        {"user_id": user_id, "status": CREATED},
        {"$set": {"status": CANCELLED, "decided_at": db._now()}},
    )

    price, credits = settings.PAYMENT_PACKAGES[package_index]
    for _ in range(5):  # order ids are random; a clash is practically impossible
        order = {
            "_id": new_order_id(),
            "user_id": user_id,
            "amount": price,
            "credits": credits,
            "status": CREATED,
            "utr": None,
            "created_at": db._now(),
        }
        try:
            await col.insert_one(order)
            return order, None
        except DuplicateKeyError:
            continue
    return None, "disabled"


async def get_order(order_id: str):
    return await db.payments_col().find_one({"_id": order_id})


async def cancel_order(order_id: str, user_id: int) -> bool:
    doc = await db.payments_col().find_one_and_update(
        {"_id": order_id, "user_id": user_id, "status": CREATED},
        {"$set": {"status": CANCELLED, "decided_at": db._now()}},
    )
    return doc is not None


async def submit_utr(order_id: str, user_id: int, utr: str) -> str:
    """Attach the UTR to the user's order and send it for review.

    Returns "ok", "duplicate" (UTR already used), "not_found" (no such order
    of this user) or "bad_state" (already submitted / finished).
    """
    col = db.payments_col()
    order = await col.find_one({"_id": order_id, "user_id": user_id})
    if not order:
        return "not_found"
    if order["status"] != CREATED:
        return "bad_state"
    if await col.find_one({"utr": utr}):
        return "duplicate"
    try:
        doc = await col.find_one_and_update(
            {"_id": order_id, "user_id": user_id, "status": CREATED},
            {"$set": {"status": SUBMITTED, "utr": utr, "submitted_at": db._now()}},
        )
    except DuplicateKeyError:  # same UTR submitted at the same moment elsewhere
        return "duplicate"
    return "ok" if doc else "bad_state"


async def approve(order_id: str, admin_id: int):
    """Approve a submitted order and add the credits.

    Returns (status, order, balance). status is "ok", "not_found" or
    "already_done" (someone else already approved / rejected it).
    """
    col = db.payments_col()
    order = await col.find_one_and_update(
        {"_id": order_id, "status": SUBMITTED},
        {"$set": {"status": APPROVED, "decided_by": admin_id, "decided_at": db._now()}},
        return_document=db.ReturnDocument.AFTER,
    )
    if not order:
        existing = await get_order(order_id)
        return ("already_done" if existing else "not_found"), existing, None
    try:
        balance = await db.grant(
            order["user_id"], order["credits"], "purchase",
            f"Order {order_id} ({fmt_money(order['amount'])})", by=admin_id,
        )
    except Exception:
        # Crediting failed: put the order back so the admin can retry.
        await col.update_one({"_id": order_id}, {"$set": {"status": SUBMITTED}})
        raise
    return "ok", order, balance


async def reject(order_id: str, admin_id: int):
    """Reject a submitted order. Returns (status, order)."""
    col = db.payments_col()
    order = await col.find_one_and_update(
        {"_id": order_id, "status": SUBMITTED},
        {"$set": {"status": REJECTED, "decided_by": admin_id, "decided_at": db._now()}},
        return_document=db.ReturnDocument.AFTER,
    )
    if order:
        return "ok", order
    existing = await get_order(order_id)
    return ("already_done" if existing else "not_found"), existing


async def pending(limit: int = 10) -> list:
    cursor = db.payments_col().find({"status": SUBMITTED}).sort("submitted_at", 1).limit(limit)
    return await cursor.to_list(limit)


async def user_orders(user_id: int, limit: int = 5) -> list:
    cursor = db.payments_col().find({"user_id": user_id}).sort("created_at", -1).limit(limit)
    return await cursor.to_list(limit)


async def stats() -> dict:
    col = db.payments_col()
    rows = await col.aggregate([
        {"$match": {"status": APPROVED}},
        {"$group": {"_id": None, "revenue": {"$sum": "$amount"},
                    "credits": {"$sum": "$credits"}, "orders": {"$sum": 1}}},
    ]).to_list(1)
    paid = rows[0] if rows else {"revenue": 0, "credits": 0, "orders": 0}
    return {
        "revenue": paid["revenue"],
        "credits": paid["credits"],
        "approved": paid["orders"],
        "pending": await col.count_documents({"status": SUBMITTED}),
        "rejected": await col.count_documents({"status": REJECTED}),
    }


# --------------------------------------------------------------------------- #
# UPI link + QR
# --------------------------------------------------------------------------- #


def upi_link(order: dict) -> str:
    """Standard UPI payment link; the amount and the order id are pre-filled."""
    return (
        "upi://pay"
        f"?pa={quote(settings.UPI_ID, safe='@.-_')}"
        f"&pn={quote(settings.UPI_NAME)}"
        f"&am={order['amount']:.2f}"
        "&cu=INR"
        f"&tn={quote('Credits ' + order['_id'])}"
    )


def _qr_png(data: str):
    import segno  # lazy: the bot still works (text-only) if it is missing

    buf = io.BytesIO()
    segno.make(data, error="m").save(buf, kind="png", scale=8, border=4)
    buf.seek(0)
    buf.name = "upi_qr.png"
    return buf


async def make_qr(order: dict):
    """PNG QR code (BytesIO) for the order, or None if it can't be made."""
    try:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _qr_png, upi_link(order))
    except Exception as e:
        print(f"[payment] QR generation failed: {e}")
        return None
