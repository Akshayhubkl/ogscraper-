"""Referral system handlers (auto-loaded by Pyrogram's plugin loader).

Handler groups (existing bot handlers are all in group 0):

  group -3  "/start ref_<id>"  - registers the invite, pays the credits, then
            turns the message into a plain "/start" so the bot's normal
            welcome message (start.py) is shown. Only runs for users who
            passed the force-sub check; others get the normal "join channel"
            screen with a working "Try Again" button.
  group -2  /refer (/invite, /referral) and the admin command /refstats.
"""
from pyrogram import filters
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot import Bot
from config import ADMINS
from helper_func import subscribed1, subscribed2
from credit_system import referral, settings


async def _is_referral_start(_, __, message: Message) -> bool:
    return (
        bool(message.command)
        and len(message.command) > 1
        and referral.parse_payload(message.command[1]) is not None
    )


referral_start = filters.create(_is_referral_start)


def _invite_link(client, user_id: int) -> str:
    return f"https://t.me/{client.username}?start={referral.make_payload(user_id)}"


# --------------------------------------------------------------------------- #
# group -3: someone opened an invite link
# --------------------------------------------------------------------------- #


@Bot.on_message(
    filters.command("start") & filters.private & referral_start & subscribed1 & subscribed2,
    group=-3,
)
async def referral_gate(client, message: Message):
    user = message.from_user
    referrer_id = referral.parse_payload(message.command[1])
    try:
        res = await referral.register(referrer_id, user.id)
    except Exception as e:  # never block the user from using the bot
        print(f"[referral] failed for {user.id}: {e}")
        res = {"status": "error"}
    finally:
        # Make start.py treat this as a plain /start (welcome screen) instead
        # of trying to decode "ref_..." as a file link.
        message.text = "/start"

    if res["status"] in (referral.OK, referral.LIMIT):
        if res.get("referred_balance") is not None:
            await message.reply_text(
                "🎉 <b>Welcome!</b> You joined through an invite link.\n"
                f"Bonus: <code>+{settings.REFERRED_BONUS}</code> credits · "
                f"Balance: <code>{res['referred_balance']}</code>",
                quote=True,
            )
        if res["status"] == referral.OK and res.get("referrer_balance") is not None:
            try:
                await client.send_message(
                    referrer_id,
                    f"🎉 <b>{user.first_name}</b> joined with your invite link!\n"
                    f"Reward: <code>+{settings.REFERRAL_BONUS}</code> credits · "
                    f"Balance: <code>{res['referrer_balance']}</code>",
                )
            except Exception:
                pass  # inviter blocked the bot - nothing to do


# --------------------------------------------------------------------------- #
# group -2: user + admin commands
# --------------------------------------------------------------------------- #


@Bot.on_message(
    filters.private & filters.command(["refer", "invite", "referral"]), group=-2
)
async def my_referral(client, message: Message):
    if not settings.REFERRAL_ENABLED:
        await message.reply_text("Referral system is not enabled.", quote=True)
        message.stop_propagation()
        return

    user_id = message.from_user.id
    link = _invite_link(client, user_id)
    stats = await referral.user_stats(user_id)

    cap = settings.REFERRAL_MAX_PER_USER
    limit_line = (
        f"\nInvite limit: <code>{stats['count']}/{cap}</code>" if cap else ""
    )
    text = (
        "<b>👥 Invite &amp; Earn</b>\n\n"
        f"Share your link. For every <b>new</b> user who joins you get "
        f"<code>{settings.REFERRAL_BONUS}</code> credits, and they get "
        f"<code>{settings.REFERRED_BONUS}</code> bonus credits.\n\n"
        f"🔗 <code>{link}</code>\n\n"
        f"Invited: <code>{stats['count']}</code>\n"
        f"Credits earned: <code>{stats['earned']}</code>"
        f"{limit_line}"
    )
    share = (
        "https://t.me/share/url?url=" + link +
        "&text=Get%20free%20credits%20and%20files%20with%20this%20bot!"
    )
    markup = InlineKeyboardMarkup([[InlineKeyboardButton("📤 Share link", url=share)]])
    await message.reply_text(
        text, quote=True, reply_markup=markup, disable_web_page_preview=True
    )
    message.stop_propagation()


@Bot.on_message(
    filters.private & filters.user(ADMINS) & filters.command("refstats"), group=-2
)
async def referral_stats(client, message: Message):
    s = await referral.global_stats(5)
    lines = [
        "<b>📊 Referral stats</b>\n",
        f"Total invited users: <code>{s['total']}</code>",
    ]
    if s["top"]:
        lines.append("\n<b>Top inviters</b>")
        for rank, (uid, count, earned) in enumerate(s["top"], 1):
            lines.append(
                f"{rank}. <code>{uid}</code> - {count} invites ({earned} credits)"
            )
    await message.reply_text("\n".join(lines), quote=True)
    message.stop_propagation()
