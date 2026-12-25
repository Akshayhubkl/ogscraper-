"""Credit system handlers (auto-loaded by Pyrogram's plugin loader).

How it works without touching existing code
-------------------------------------------
Pyrogram runs one matching handler per *group*, lowest group first, and a
handler can stop later groups with message.stop_propagation().
All existing handlers are in group 0, so:

  group -2  credit commands (/credits, /daily, /history, admin commands).
            They stop propagation so channel_post.py / useless.py don't
            also react to the same message.
  group -1  the credit gate on "/start <file link>". It checks the link and
            that the files exist, charges a credit and lets start.py deliver
            the files, or replies "no credits" and stops propagation so
            start.py never runs.
  (group -3 is used by plugins/referral_handlers.py for invite links, and
   plugins/payment_handlers.py adds the /buy UPI top-up in group -2.)
"""
from datetime import datetime, timezone

from pyrogram import filters
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot import Bot
from config import ADMINS
from helper_func import subscribed1, subscribed2, decode
from credit_system import settings, db, payment

# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


async def _has_payload(_, __, message: Message) -> bool:
    return bool(message.command) and len(message.command) > 1


file_request = filters.create(_has_payload)


async def _resolve_ids(client, payload: str):
    """Decode a file link into the DB-channel message ids (a range), using the
    exact rules start.py uses. Returns None if the link is not valid.

    Valid payloads decode to get-<id> or get-<first>-<last>, where every id
    is a positive whole multiple of the DB channel id.
    """
    try:
        parts = (await decode(payload)).split("-")
    except Exception:
        return None
    if parts[0] != "get" or len(parts) not in (2, 3):
        return None
    channel = abs(client.db_channel.id)
    try:
        numbers = [int(value) for value in parts[1:]]
    except ValueError:
        return None
    if any(n <= 0 or n % channel for n in numbers):
        return None
    ids = [n // channel for n in numbers]
    if len(ids) == 1:
        return range(ids[0], ids[0] + 1)
    first, last = ids
    # A lazy range: a forged link with a gigantic span must not eat memory.
    return range(first, last + 1) if first <= last else range(first, last - 1, -1)


async def _files_exist(client, ids) -> bool:
    """True if at least one of the (first 200) messages still exists in the
    DB channel, so users are never charged for deleted files."""
    msgs = await client.get_messages(client.db_channel.id, list(ids[:200]))
    if not isinstance(msgs, list):
        msgs = [msgs]
    return any(m and not m.empty for m in msgs)


def _hint() -> str:
    parts = []
    if settings.DAILY_CREDITS > 0:
        parts.append(f"Use /daily to claim <code>{settings.DAILY_CREDITS}</code> free credits.")
    if settings.REFERRAL_ENABLED and settings.REFERRAL_BONUS > 0:
        parts.append(
            f"Use /refer to invite friends and earn <code>{settings.REFERRAL_BONUS}</code> credits each."
        )
    if payment.available():
        parts.append("Use /buy to buy credits with UPI.")
    else:
        parts.append("Contact the admin to get more credits.")
    return "\n".join(parts)


def _fmt_delta(seconds: int) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m = rem // 60
    return f"{h}h {m}m" if h else f"{m}m"


def _parse_admin_args(message: Message):
    """Parse '<user_id> <amount> [note...]'. Returns (user_id, amount, note) or None."""
    try:
        user_id = int(message.command[1])
        amount = int(message.command[2])
    except (IndexError, ValueError):
        return None
    if amount <= 0:
        return None
    note = " ".join(message.command[3:])[:100]
    return user_id, amount, note


# --------------------------------------------------------------------------- #
# group -1: the gate on file links
# --------------------------------------------------------------------------- #


@Bot.on_message(
    filters.command("start") & filters.private & subscribed1 & subscribed2 & file_request,
    group=-1,
)
async def credit_gate(client, message: Message):
    if not settings.CREDITS_ENABLED:
        return
    user_id = message.from_user.id
    if settings.ADMINS_FREE and user_id in ADMINS:
        return

    # Only charge for valid file links, in the exact format start.py expects.
    # Invalid links are answered here (no charge) because start.py would
    # not handle them properly.
    ids = await _resolve_ids(client, message.command[1])
    if not ids:
        await message.reply_text("<b>❌ Invalid or expired link.</b>", quote=True)
        message.stop_propagation()
        return

    if settings.MAX_FILES_PER_LINK and len(ids) > settings.MAX_FILES_PER_LINK:
        await message.reply_text("<b>❌ This link is not allowed.</b>", quote=True)
        message.stop_propagation()
        return

    # Never charge for files that no longer exist (or if Telegram errors out).
    try:
        available = await _files_exist(client, ids)
    except Exception as e:
        print(f"[credits] file check failed: {e}")
        await message.reply_text(
            "<b>⚠️ Something went wrong. No credit was used, please try again.</b>",
            quote=True,
        )
        message.stop_propagation()
        return
    if not available:
        await message.reply_text(
            "<b>❌ These files are no longer available.</b> No credit was used.",
            quote=True,
        )
        message.stop_propagation()
        return

    cost = settings.CREDIT_COST_PER_ACCESS
    ok, balance = await db.charge(user_id, cost, "file link access")
    if ok:
        await message.reply_text(
            f"✅ <code>{cost}</code> credit used. Balance: <code>{balance}</code>"
        )
        return  # let start.py deliver the files

    try:
        text = settings.NO_CREDITS_TEXT.format(balance=balance, cost=cost, hint=_hint())
    except (KeyError, IndexError, ValueError):  # bad custom text in env
        text = f"❌ Not enough credits. Balance: {balance}, needed: {cost}.\n{_hint()}"
    markup = None
    if payment.available():
        markup = InlineKeyboardMarkup(
            [[InlineKeyboardButton("💳 Buy Credits", callback_data="pay_menu")]]
        )
    await message.reply_text(text, quote=True, reply_markup=markup)
    message.stop_propagation()


# --------------------------------------------------------------------------- #
# group -2: user commands
# --------------------------------------------------------------------------- #


@Bot.on_message(filters.private & filters.command(["credits", "balance"]), group=-2)
async def show_credits(client, message: Message):
    acc = await db.get_account(message.from_user.id)
    text = (
        "<b>💳 Your Credits</b>\n\n"
        f"Balance: <code>{acc['balance']}</code>\n"
        f"Total earned: <code>{acc['total_earned']}</code>\n"
        f"Total used: <code>{acc['total_spent']}</code>\n\n"
        f"Each file link costs <code>{settings.CREDIT_COST_PER_ACCESS}</code> credit(s)."
    )
    if settings.DAILY_CREDITS > 0:
        text += "\nUse /daily for a free bonus."
    if settings.REFERRAL_ENABLED:
        text += "\nUse /refer to invite friends and earn credits."
    if payment.available():
        text += "\nUse /buy to buy more credits."
    await message.reply_text(text, quote=True)
    message.stop_propagation()


@Bot.on_message(filters.private & filters.command("daily"), group=-2)
async def daily_bonus(client, message: Message):
    if settings.DAILY_CREDITS <= 0:
        await message.reply_text("Daily bonus is not enabled.", quote=True)
        message.stop_propagation()
        return
    claimed, balance, nxt = await db.claim_daily(message.from_user.id)
    if claimed:
        await message.reply_text(
            f"🎁 You received <code>{settings.DAILY_CREDITS}</code> credits.\n"
            f"Balance: <code>{balance}</code>",
            quote=True,
        )
    else:
        wait = (nxt - datetime.now(timezone.utc)).total_seconds()
        await message.reply_text(
            f"⏳ Already claimed. Try again in <code>{_fmt_delta(wait)}</code>.\n"
            f"Balance: <code>{balance}</code>",
            quote=True,
        )
    message.stop_propagation()


@Bot.on_message(filters.private & filters.command("history"), group=-2)
async def credit_history(client, message: Message):
    rows = await db.history(message.from_user.id, 10)
    if not rows:
        text = "No credit activity yet."
    else:
        lines = ["<b>🧾 Last credit activity</b>\n"]
        for r in rows:
            sign = "+" if r["amount"] > 0 else ""
            when = r["ts"].strftime("%d %b %H:%M")
            lines.append(
                f"<code>{when}</code> {sign}{r['amount']} · {r['type']} "
                f"(bal {r['balance_after']})"
            )
        text = "\n".join(lines)
    await message.reply_text(text, quote=True)
    message.stop_propagation()


# --------------------------------------------------------------------------- #
# group -2: admin commands
# --------------------------------------------------------------------------- #

ADMIN_USAGE = {
    "addcredits": "/addcredits <user_id> <amount> [note]",
    "removecredits": "/removecredits <user_id> <amount> [note]",
}


@Bot.on_message(
    filters.private & filters.user(ADMINS) & filters.command("addcredits"), group=-2
)
async def admin_add(client, message: Message):
    parsed = _parse_admin_args(message)
    if not parsed:
        await message.reply_text(f"Usage: <code>{ADMIN_USAGE['addcredits']}</code>")
        message.stop_propagation()
        return
    user_id, amount, note = parsed
    balance = await db.grant(user_id, amount, "admin_add", note, by=message.from_user.id)
    await message.reply_text(
        f"✅ Added <code>{amount}</code> credits to <code>{user_id}</code>.\n"
        f"New balance: <code>{balance}</code>"
    )
    try:
        await client.send_message(
            user_id, f"🎁 You received <code>{amount}</code> credits.\n"
                     f"Balance: <code>{balance}</code>"
        )
    except Exception:
        pass  # user may have blocked the bot or never started it
    message.stop_propagation()


@Bot.on_message(
    filters.private & filters.user(ADMINS) & filters.command("removecredits"), group=-2
)
async def admin_remove(client, message: Message):
    parsed = _parse_admin_args(message)
    if not parsed:
        await message.reply_text(f"Usage: <code>{ADMIN_USAGE['removecredits']}</code>")
        message.stop_propagation()
        return
    user_id, amount, note = parsed
    ok, balance = await db.deduct(user_id, amount, note, by=message.from_user.id)
    if ok:
        await message.reply_text(
            f"✅ Removed <code>{amount}</code> credits from <code>{user_id}</code>.\n"
            f"New balance: <code>{balance}</code>"
        )
    else:
        await message.reply_text(
            f"❌ User only has <code>{balance}</code> credits, can't remove {amount}."
        )
    message.stop_propagation()


@Bot.on_message(
    filters.private & filters.user(ADMINS) & filters.command("checkcredits"), group=-2
)
async def admin_check(client, message: Message):
    try:
        user_id = int(message.command[1])
    except (IndexError, ValueError):
        await message.reply_text("Usage: <code>/checkcredits &lt;user_id&gt;</code>")
        message.stop_propagation()
        return
    acc = await db.get_account(user_id)
    await message.reply_text(
        f"<b>User</b> <code>{user_id}</code>\n"
        f"Balance: <code>{acc['balance']}</code>\n"
        f"Earned: <code>{acc['total_earned']}</code>\n"
        f"Used: <code>{acc['total_spent']}</code>\n"
        f"Invited: <code>{acc.get('referral_count', 0)}</code>"
    )
    message.stop_propagation()


@Bot.on_message(
    filters.private & filters.user(ADMINS) & filters.command("creditstats"), group=-2
)
async def admin_stats(client, message: Message):
    s = await db.stats()
    await message.reply_text(
        "<b>📊 Credit stats</b>\n\n"
        f"Accounts: <code>{s['accounts']}</code>\n"
        f"Credits in circulation: <code>{s['balance']}</code>\n"
        f"Total issued: <code>{s['earned']}</code>\n"
        f"Total spent: <code>{s['spent']}</code>"
    )
    message.stop_propagation()
