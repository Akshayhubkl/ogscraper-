"""Admin commands for the auto-post system (auto-loaded by Pyrogram).

  /autopost            status      /autopost on | off   resume / pause
  /addsource <channel> start watching a channel (@username, t.me link,
                       invite link or -100 id). Only NEW posts are mirrored.
  /delsource <channel> stop watching a channel (@username or id)
  /sources             list the watched channels

Group -2 + stop_propagation, so plugins/channel_post.py never mistakes these
commands for files to store.
"""
import html

from pyrogram import filters
from pyrogram.types import Message

from bot import Bot
from config import ADMINS
from autopost import get_engine
from autopost.engine import AutoPostError

_ADMIN = filters.private & filters.user(ADMINS)


def _engine_or_none():
    engine = get_engine()
    return engine if engine is not None and engine.running else None


async def _not_running(message: Message) -> None:
    engine = get_engine()
    text = engine.status_text() if engine else (
        "<b>📡 Auto-post is not available.</b>\nSet <code>AUTOPOST_SESSION</code> and redeploy."
    )
    await message.reply_text(text, quote=True)


@Bot.on_message(_ADMIN & filters.command("autopost"), group=-2)
async def autopost_status(client, message: Message):
    engine = _engine_or_none()
    if not engine:
        await _not_running(message)
    elif len(message.command) > 1 and message.command[1].lower() in ("on", "off"):
        await engine.set_paused(message.command[1].lower() == "off")
        await message.reply_text(engine.status_text(), quote=True)
    else:
        await message.reply_text(
            engine.status_text() + "\n\n<i>/addsource · /delsource · /sources · "
            "/autopost on|off</i>", quote=True)
    message.stop_propagation()


@Bot.on_message(_ADMIN & filters.command("addsource"), group=-2)
async def add_source(client, message: Message):
    engine = _engine_or_none()
    if not engine:
        await _not_running(message)
    elif len(message.command) < 2:
        await message.reply_text(
            "Usage: <code>/addsource &lt;@username | t.me link | invite link | -100id&gt;</code>",
            quote=True)
    else:
        wait = await message.reply_text("⏳ Checking the channel...", quote=True)
        try:
            doc, created = await engine.add_source(message.command[1], message.from_user.id)
        except AutoPostError as e:
            await wait.edit_text(f"❌ {html.escape(str(e))}")
        except Exception as e:
            await wait.edit_text(f"❌ Failed: <code>{html.escape(str(e))}</code>")
        else:
            title = html.escape(doc.get("title") or str(doc["_id"]))
            if created:
                await wait.edit_text(
                    f"✅ Now watching <b>{title}</b>\n<code>{doc['_id']}</code>\n\n"
                    "New posts will be copied to our channel automatically.")
            else:
                await wait.edit_text(f"ℹ️ <b>{title}</b> is already on the list.")
    message.stop_propagation()


@Bot.on_message(_ADMIN & filters.command("delsource"), group=-2)
async def del_source(client, message: Message):
    engine = _engine_or_none()
    if not engine:
        await _not_running(message)
    elif len(message.command) < 2:
        await message.reply_text("Usage: <code>/delsource &lt;@username | id&gt;</code>", quote=True)
    else:
        try:
            doc = await engine.remove_source(message.command[1])
            await message.reply_text(
                f"🗑 Stopped watching <b>{html.escape(doc.get('title') or '')}</b>.", quote=True)
        except AutoPostError as e:
            await message.reply_text(f"❌ {html.escape(str(e))}", quote=True)
    message.stop_propagation()


@Bot.on_message(_ADMIN & filters.command("sources"), group=-2)
async def list_sources(client, message: Message):
    engine = _engine_or_none()
    if not engine:
        await _not_running(message)
    elif not engine.sources:
        await message.reply_text("No channels yet. Add one with <code>/addsource</code>.", quote=True)
    else:
        lines = ["<b>📡 Watched channels</b>\n"]
        for doc in engine.sources.values():
            name = f"@{doc['username']}" if doc.get("username") else f"<code>{doc['_id']}</code>"
            lines.append(f"• <b>{html.escape(doc.get('title') or '')}</b> - {name} · "
                         f"posted <code>{doc.get('posted', 0)}</code>")
        await message.reply_text("\n".join(lines), quote=True, disable_web_page_preview=True)
    message.stop_propagation()
