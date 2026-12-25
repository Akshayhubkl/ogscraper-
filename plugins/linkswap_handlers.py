"""Admin commands for link-swap (auto-loaded by Pyrogram).

  /allowbot @bot        approve a bot whose links may be swapped (only bots you
                        have permission to re-host files from)
  /denybot @bot         remove a bot from the approved list
  /allowedbots          list approved bots (same as /linkswap)
  /linkswap [on|off]    status / switch on or off
  /swaplink <links>     swap one or several bot links right now (in parallel)

Automatic: any post an admin sends to the bot (or to the helper account) that
contains a link of an approved bot is swapped, stored, published with OUR link
and also posted in the public channel (AUTOPOST_PUBLIC_CHANNEL). No command needed.
"""
import asyncio
import html
import re

from pyrogram import filters
from pyrogram.types import Message

from bot import Bot
from config import ADMINS
from autopost import get_engine
from autopost.engine import AutoPostError
from linkswap import store
from linkswap.engine import LINK_RE

_ADMIN = filters.private & filters.user(ADMINS)
_NAME_RE = re.compile(r"(?:https?://)?(?:t|telegram)\.me/|@")


def _swapper():
    engine = get_engine()
    return engine.linkswap if engine is not None else None


def _bot_name(arg: str) -> str:
    return _NAME_RE.sub("", arg.strip()).split("?")[0].strip("/ ").lower()


@Bot.on_message(_ADMIN & filters.command(["linkswap", "allowedbots"]), group=-2)
async def linkswap_status(client, message: Message):
    swapper = _swapper()
    if swapper is None:
        await message.reply_text("Link-swap needs auto-post (set <code>AUTOPOST_SESSION</code>).", quote=True)
    else:
        if message.command[0].lower() == "linkswap" and len(message.command) > 1 \
                and message.command[1].lower() in ("on", "off"):
            await swapper.set_enabled(message.command[1].lower() == "on")
        await message.reply_text(await swapper.status_text(), quote=True)
    message.stop_propagation()


@Bot.on_message(_ADMIN & filters.command("allowbot"), group=-2)
async def allow_bot(client, message: Message):
    if len(message.command) < 2 or not _bot_name(message.command[1]):
        await message.reply_text("Usage: <code>/allowbot @botusername</code>", quote=True)
    else:
        name = _bot_name(message.command[1])
        added = await store.add_bot(name, message.from_user.id)
        await message.reply_text(
            f"✅ @{html.escape(name)} approved." if added else f"ℹ️ @{html.escape(name)} was already approved.",
            quote=True)
    message.stop_propagation()


@Bot.on_message(_ADMIN & filters.command("denybot"), group=-2)
async def deny_bot(client, message: Message):
    if len(message.command) < 2 or not _bot_name(message.command[1]):
        await message.reply_text("Usage: <code>/denybot @botusername</code>", quote=True)
    else:
        name = _bot_name(message.command[1])
        gone = await store.remove_bot(name)
        await message.reply_text(
            f"🗑 @{html.escape(name)} removed." if gone else f"ℹ️ @{html.escape(name)} was not on the list.",
            quote=True)
    message.stop_propagation()


@Bot.on_message(_ADMIN & filters.command("swaplink"), group=-2)
async def swap_one(client, message: Message):
    swapper = _swapper()
    found = {(m.group(1).lower(), m.group(2)) for m in LINK_RE.finditer(message.text or "")}
    if swapper is None or not swapper.usable:
        await message.reply_text("Link-swap is not available (auto-post must be running).", quote=True)
    elif not found:
        await message.reply_text("Usage: <code>/swaplink https://t.me/SomeBot?start=...</code> "
                                 "(one or several links)", quote=True)
    else:
        wait = await message.reply_text(f"⏳ Opening {len(found)} link(s) and storing the files...", quote=True)
        links = sorted(found)
        results = await asyncio.gather(*(swapper.swap_link(b, p) for b, p in links
                                         if await store.is_allowed(b)), return_exceptions=True)
        allowed = [k for k in links if await store.is_allowed(k[0])]
        lines = []
        for (bot, payload), res in zip(allowed, results):
            if isinstance(res, AutoPostError):
                lines.append(f"❌ @{html.escape(bot)}: {html.escape(str(res))}")
            elif isinstance(res, Exception):
                lines.append(f"❌ @{html.escape(bot)}: <code>{html.escape(str(res))}</code>")
            else:
                lines.append(f"✅ @{html.escape(bot)} → {res}")
        for bot, _ in links:
            if not await store.is_allowed(bot):
                lines.append(f"🚫 @{html.escape(bot)} is not approved "
                             f"(<code>/allowbot @{html.escape(bot)}</code>)")
        await wait.edit_text("\n".join(lines), disable_web_page_preview=True)
    message.stop_propagation()


async def _is_inbox_post(_, __, message) -> bool:
    """An admin's post with a link of an approved bot (and not a command)."""
    swapper = _swapper()
    if swapper is None:
        return False
    if (message.text or message.caption or "").startswith("/"):
        return False
    return await swapper.wants(message)


@Bot.on_message(_ADMIN & filters.create(_is_inbox_post), group=-1)
async def inbox_post(client, message: Message):
    """Fully automatic: swap, store, publish with our link. Everything else an
    admin sends is handled by plugins/channel_post.py exactly as before."""
    await _swapper().handle_inbox(message)
    message.stop_propagation()
