"""UPI / QR payment handlers (auto-loaded by Pyrogram's plugin loader).

User:   /buy (/topup, /recharge) - buy credits      /orders - last 5 orders
Admin:  /pending - orders waiting for approval      /paystats - revenue summary
        (Approve / Reject are buttons on the notification each admin receives)

All handlers use group -2 (like the other credit commands) and stop
propagation, so the original bot's catch-all handlers never see these messages.
"""
import re
import time

from pyrogram import filters
from pyrogram.types import (
    CallbackQuery, InlineKeyboardButton as Button,
    InlineKeyboardMarkup as Markup, Message,
)

from bot import Bot
from config import ADMINS
from credit_system import db, payment, settings

# user_id -> (order_id, expires_at). Users who tapped "I've Paid" and now owe
# us their UTR. Kept in memory on purpose; after a restart they just tap
# "I've Paid" again.
_AWAITING = {}

UTR_RE = re.compile(r"\d{12}")
STATUS_ICON = {
    payment.CREATED: "🕓", payment.SUBMITTED: "⏳", payment.APPROVED: "✅",
    payment.REJECTED: "❌", payment.CANCELLED: "🚫",
}


def _support_line() -> str:
    return f"\nNeed help? Contact {settings.PAYMENT_SUPPORT}" if settings.PAYMENT_SUPPORT else ""


def _menu_markup() -> Markup:
    rows = [
        [Button(f"{payment.fmt_money(price)}  →  {credits} credits", callback_data=f"pay_pkg:{i}")]
        for i, (price, credits) in enumerate(settings.PAYMENT_PACKAGES)
    ]
    rows.append([Button("🔒 Close", callback_data="pay_close")])
    return Markup(rows)


async def _menu_text(user_id: int) -> str:
    balance = await db.get_balance(user_id)
    return (
        "<b>💳 Buy Credits</b>\n\n"
        f"Your balance: <code>{balance}</code>\n"
        f"Each file link costs <code>{settings.CREDIT_COST_PER_ACCESS}</code> credit(s).\n\n"
        "Choose a package:"
    )


def _order_card(order: dict, user=None) -> str:
    who = ""
    if user:
        who = f"User: <a href='tg://user?id={user.id}'>{user.first_name}</a> (<code>{user.id}</code>)\n"
    elif order.get("user_id"):
        who = f"User: <code>{order['user_id']}</code>\n"
    return (
        f"<b>💰 Payment {order['_id']}</b>\n\n"
        f"{who}"
        f"Amount: <b>{payment.fmt_money(order['amount'])}</b>\n"
        f"Credits: <code>{order['credits']}</code>\n"
        f"UTR: <code>{order.get('utr') or '-'}</code>"
    )


def _admin_markup(order_id: str) -> Markup:
    return Markup([[
        Button("✅ Approve", callback_data=f"pay_ok:{order_id}"),
        Button("❌ Reject", callback_data=f"pay_no:{order_id}"),
    ]])


# --------------------------------------------------------------------------- #
# user: /buy and the package menu
# --------------------------------------------------------------------------- #


@Bot.on_message(filters.private & filters.command(["buy", "topup", "recharge"]), group=-2)
async def buy_command(client, message: Message):
    if not payment.available():
        await message.reply_text(
            "Online payment is not available right now." + _support_line(), quote=True
        )
    else:
        await message.reply_text(
            await _menu_text(message.from_user.id), reply_markup=_menu_markup(), quote=True
        )
    message.stop_propagation()


@Bot.on_callback_query(filters.regex(r"^pay_menu$"), group=-2)
async def menu_callback(client, query: CallbackQuery):
    if not payment.available():
        await query.answer("Online payment is not available right now.", show_alert=True)
        return
    await query.message.edit_text(
        await _menu_text(query.from_user.id), reply_markup=_menu_markup()
    )
    await query.answer()


@Bot.on_callback_query(filters.regex(r"^pay_close$"), group=-2)
async def close_callback(client, query: CallbackQuery):
    try:
        await query.message.delete()
    except Exception:
        pass


@Bot.on_callback_query(filters.regex(r"^pay_pkg:\d+$"), group=-2)
async def package_callback(client, query: CallbackQuery):
    user_id = query.from_user.id
    order, error = await payment.create_order(user_id, int(query.data.split(":")[1]))
    if error == "too_many_pending":
        await query.answer(
            "You already have payments waiting for approval. Please wait for them.",
            show_alert=True,
        )
        return
    if error:
        await query.answer("This package is not available.", show_alert=True)
        return

    caption = (
        f"<b>💳 Pay {payment.fmt_money(order['amount'])}</b> for "
        f"<code>{order['credits']}</code> credits\n\n"
        "1. Scan this QR with any UPI app (GPay, PhonePe, Paytm...)\n"
        f"   or pay to UPI ID: <code>{settings.UPI_ID}</code>\n"
        f"2. Pay exactly <b>{payment.fmt_money(order['amount'])}</b>\n"
        "3. Tap <b>I've Paid</b> and send the 12-digit UTR / Ref No.\n\n"
        f"Order ID: <code>{order['_id']}</code>"
        f"{_support_line()}"
    )
    markup = Markup([[
        Button("✅ I've Paid", callback_data=f"pay_paid:{order['_id']}"),
        Button("❌ Cancel", callback_data=f"pay_cancel:{order['_id']}"),
    ]])

    chat_id = query.message.chat.id
    qr = await payment.make_qr(order)
    try:
        await query.message.delete()
    except Exception:
        pass
    if qr:
        await client.send_photo(chat_id, photo=qr, caption=caption, reply_markup=markup)
    else:  # QR library missing: the UPI ID in the text still works
        await client.send_message(chat_id, caption, reply_markup=markup)
    await query.answer()


# --------------------------------------------------------------------------- #
# user: "I've Paid" -> UTR
# --------------------------------------------------------------------------- #


@Bot.on_callback_query(filters.regex(r"^pay_cancel:"), group=-2)
async def cancel_callback(client, query: CallbackQuery):
    order_id = query.data.split(":", 1)[1]
    if await payment.cancel_order(order_id, query.from_user.id):
        _AWAITING.pop(query.from_user.id, None)
        try:
            await query.message.delete()
        except Exception:
            pass
        await query.answer("Order cancelled.")
    else:
        await query.answer("This order can't be cancelled.", show_alert=True)


@Bot.on_callback_query(filters.regex(r"^pay_paid:"), group=-2)
async def paid_callback(client, query: CallbackQuery):
    user_id = query.from_user.id
    order = await payment.get_order(query.data.split(":", 1)[1])
    if not order or order["user_id"] != user_id:
        await query.answer("Order not found.", show_alert=True)
        return
    if order["status"] != payment.CREATED:
        await query.answer(
            "This payment was already sent for review." if order["status"] == payment.SUBMITTED
            else "This order is closed.",
            show_alert=True,
        )
        return
    _AWAITING[user_id] = (
        order["_id"], time.time() + settings.PAYMENT_PROOF_MINUTES * 60
    )
    await client.send_message(
        user_id,
        "<b>Send your 12-digit UTR / Ref No.</b>\n\n"
        "You can find it in your UPI app under the payment details "
        "(\"UPI Ref No.\", \"UTR\" or \"Transaction ID\").\n"
        "Example: <code>412345678901</code>",
    )
    await query.answer()


async def _is_awaiting_utr(_, __, message: Message) -> bool:
    if not message.from_user:
        return False
    if message.text and message.text.startswith("/"):
        return False  # commands (/buy, /orders...) always work normally
    item = _AWAITING.get(message.from_user.id)
    if not item:
        return False
    if item[1] < time.time():
        _AWAITING.pop(message.from_user.id, None)
        return False
    return True


awaiting_utr = filters.create(_is_awaiting_utr)


async def _notify_admins(client, order: dict, user) -> int:
    sent = 0
    for admin_id in set(ADMINS):
        try:
            await client.send_message(
                admin_id, _order_card(order, user) + "\n\nCheck the money in your UPI/bank app, then:",
                reply_markup=_admin_markup(order["_id"]),
            )
            sent += 1
        except Exception:
            pass  # admin never started the bot / blocked it
    return sent


@Bot.on_message(filters.private & awaiting_utr, group=-2)
async def receive_utr(client, message: Message):
    user = message.from_user
    utr = re.sub(r"\s+", "", message.text or "")
    if not message.text or not UTR_RE.fullmatch(utr):
        await message.reply_text(
            "❌ That doesn't look right. Please send the <b>12-digit</b> UTR / Ref No. "
            "as text (digits only).",
            quote=True,
        )
        message.stop_propagation()
        return

    item = _AWAITING.get(user.id)
    if not item:  # expired between the filter and now
        message.stop_propagation()
        return
    order_id = item[0]
    result = await payment.submit_utr(order_id, user.id, utr)
    if result == "duplicate":
        await message.reply_text(
            "❌ This UTR was already used. Please check the number." + _support_line(),
            quote=True,
        )
    elif result != "ok":
        _AWAITING.pop(user.id, None)
        await message.reply_text("This order is no longer open. Use /buy to start again.", quote=True)
    else:
        _AWAITING.pop(user.id, None)
        order = await payment.get_order(order_id)
        await message.reply_text(
            "✅ <b>Payment received for review.</b>\n\n"
            f"Order: <code>{order_id}</code>\n"
            "Credits are added as soon as an admin confirms your payment."
            f"{_support_line()}",
            quote=True,
        )
        await _notify_admins(client, order, user)
    message.stop_propagation()


# --------------------------------------------------------------------------- #
# admin: approve / reject
# --------------------------------------------------------------------------- #


@Bot.on_callback_query(filters.regex(r"^pay_(ok|no):"), group=-2)
async def admin_decision(client, query: CallbackQuery):
    if query.from_user.id not in ADMINS:
        await query.answer("Only admins can do this.", show_alert=True)
        return
    action, order_id = query.data.split(":", 1)
    admin = query.from_user

    if action == "pay_ok":
        try:
            status, order, balance = await payment.approve(order_id, admin.id)
        except Exception as e:
            print(f"[payment] approve failed for {order_id}: {e}")
            await query.answer("Database error. Nothing was changed, try again.", show_alert=True)
            return
    else:
        status, order = await payment.reject(order_id, admin.id)
        balance = None

    if status == "not_found":
        await query.answer("Order not found.", show_alert=True)
        return
    if status == "already_done":
        await query.answer(f"Already {order['status']}.", show_alert=True)
        try:
            await query.message.edit_text(
                _order_card(order) + f"\n\n<b>Already {order['status']}.</b>"
            )
        except Exception:
            pass
        return

    if action == "pay_ok":
        verdict = f"✅ Approved by {admin.first_name}"
        user_text = (
            "✅ <b>Payment approved!</b>\n\n"
            f"Credits added: <code>+{order['credits']}</code>\n"
            f"Balance: <code>{balance}</code>\n\n"
            "Open your file link again to get your files."
        )
    else:
        verdict = f"❌ Rejected by {admin.first_name}"
        user_text = (
            f"❌ <b>Payment {order['_id']} could not be verified.</b>\n\n"
            "If you did pay, please contact support with your UTR and screenshot."
            f"{_support_line()}"
        )
    try:
        await query.message.edit_text(_order_card(order) + f"\n\n<b>{verdict}</b>")
    except Exception:
        pass
    try:
        await client.send_message(order["user_id"], user_text)
    except Exception:
        pass  # user blocked the bot
    await query.answer("Done.")


# --------------------------------------------------------------------------- #
# commands: /orders, /pending, /paystats
# --------------------------------------------------------------------------- #


@Bot.on_message(filters.private & filters.command("orders"), group=-2)
async def my_orders(client, message: Message):
    rows = await payment.user_orders(message.from_user.id, 5)
    if not rows:
        text = "You have no orders yet. Use /buy to get credits."
    else:
        lines = ["<b>🧾 Your last orders</b>\n"]
        for o in rows:
            lines.append(
                f"{STATUS_ICON.get(o['status'], '•')} <code>{o['_id']}</code> · "
                f"{payment.fmt_money(o['amount'])} → {o['credits']} credits · {o['status']}"
            )
        text = "\n".join(lines)
    await message.reply_text(text, quote=True)
    message.stop_propagation()


@Bot.on_message(filters.private & filters.user(ADMINS) & filters.command("pending"), group=-2)
async def pending_orders(client, message: Message):
    rows = await payment.pending(10)
    if not rows:
        await message.reply_text("✅ No payments waiting for approval.", quote=True)
    else:
        await message.reply_text(f"<b>⏳ {len(rows)} payment(s) waiting</b>", quote=True)
        for order in rows:
            await message.reply_text(_order_card(order), reply_markup=_admin_markup(order["_id"]))
    message.stop_propagation()


@Bot.on_message(filters.private & filters.user(ADMINS) & filters.command("paystats"), group=-2)
async def payment_stats(client, message: Message):
    s = await payment.stats()
    await message.reply_text(
        "<b>📊 Payment stats</b>\n\n"
        f"Revenue: <b>{payment.fmt_money(s['revenue'])}</b>\n"
        f"Approved orders: <code>{s['approved']}</code>\n"
        f"Credits sold: <code>{s['credits']}</code>\n"
        f"Waiting for approval: <code>{s['pending']}</code>\n"
        f"Rejected: <code>{s['rejected']}</code>",
        quote=True,
    )
    message.stop_propagation()
