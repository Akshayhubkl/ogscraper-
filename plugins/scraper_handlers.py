"""Scraper, session manager and force-sub, all controlled from the bot.

/grab on|off            every post you send the bot is stored and published
/addsession             (owner) log in the helper account
/session  /delsession   (owner) status / remove
/fsub add|del <channel>, /fsub list
"""
import asyncio
import html
import re

from pyrogram import Client, filters
from pyrogram.enums import ChatMemberStatus
from pyrogram.errors import FloodWait, UserNotParticipant
from pyrogram.types import InlineKeyboardButton as Button, InlineKeyboardMarkup as Markup

from bot import Bot
from config import ADMINS, API_HASH, APP_ID, CHANNEL_ID, LOGGER, OWNER_ID
from autopost import get_engine, start_autopost, stop_autopost
from autopost import settings as ap
from helper_func import encode
from scraper import store

log = LOGGER("scraper")
ADMIN = filters.private & filters.user(ADMINS)
OWNER = filters.private & filters.user(OWNER_ID)
ENV_SESSION = ap.SESSION_STRING
SESSION_RE = re.compile(r"[A-Za-z0-9_-]{300,}={0,2}")
POST_RE = re.compile(r"(?:https?://)?(?:t|telegram)\.me/(c/\d+|[A-Za-z]\w{3,})/(?:\d+/)?(\d+)(?:\?single)?")

waiting = set()          # owner ids that are about to paste a session
albums = {}              # media_group_id -> messages
session_lock = asyncio.Lock()
post_lock = asyncio.Lock()


async def retry(call, *args, **kwargs):
    for _ in range(3):
        try:
            return await call(*args, **kwargs)
        except FloodWait as e:
            await asyncio.sleep(e.value + 1)
    return await call(*args, **kwargs)


# ---------------------------------------------------------------- scraper
async def bot_link(client, ids):
    mult = abs(client.db_channel.id)
    text = f"get-{ids[0] * mult}" + (f"-{ids[-1] * mult}" if len(ids) > 1 else "")
    return f"https://t.me/{client.username}?start={await encode(text)}"


async def publish(client, ids):
    """Post stored DB-channel message(s) to the public channel. Returns report text."""
    link = await bot_link(client, ids)
    public = ap.PUBLIC_CHANNEL
    if not public or public == CHANNEL_ID:
        return f"✅ Stored\n{link}\n\nTo publish too: <code>/set PUBLIC_CHANNEL -100...</code>"
    markup = Markup([[Button(ap.PUBLIC_BUTTON_TEXT, url=link)]])
    try:
        if len(ids) == 1:
            await retry(client.copy_message, public, CHANNEL_ID, ids[0], reply_markup=markup)
        else:
            await retry(client.copy_media_group, public, CHANNEL_ID, ids[0])
            await retry(client.send_message, public, f"<b>📦 {len(ids)} files</b>", reply_markup=markup)
    except Exception as e:
        return f"⚠️ Stored, but publishing failed: <code>{html.escape(str(e))}</code>\n{link}"
    return f"✅ Stored and published\n{link}"


async def grab_messages(client, unit, status):
    """Posts sent or forwarded straight to the bot."""
    try:
        async with post_lock:
            if any(m.has_protected_content for m in unit):
                raise ValueError("This post is protected by its owner.")
            chat_id = unit[0].chat.id
            if len(unit) > 1:
                sent = await retry(client.copy_media_group, CHANNEL_ID, chat_id, unit[0].id)
            else:
                sent = [await retry(client.copy_message, CHANNEL_ID, chat_id, unit[0].id)]
            report = await publish(client, [m.id for m in sent])
    except Exception as e:
        report = f"❌ {html.escape(str(e))}"
    await status.edit_text(report, disable_web_page_preview=True)


async def grab_link(client, message, match):
    status = await message.reply_text("⏳ Fetching...", quote=True)
    try:
        name, msg_id = match.group(1), int(match.group(2))
        chat = int("-100" + name[2:]) if name.startswith("c/") else name
        engine = get_engine()
        use_account = bool(engine and engine.running and engine.dest == CHANNEL_ID)
        reader = engine.user if use_account else client
        msg = await retry(reader.get_messages, chat, msg_id)
        if msg.empty or msg.service:
            raise ValueError("Post not found, or no access to that channel.")
        unit = await reader.get_media_group(chat, msg_id) if msg.media_group_id else [msg]
        # Respect the channel owner's "restrict saving content" setting.
        if any(m.has_protected_content or (m.chat and m.chat.has_protected_content) for m in unit):
            raise ValueError("This channel does not allow saving its content.")
        async with post_lock:
            if use_account:
                sent = await engine._post(unit)
            elif len(unit) > 1:
                sent = await retry(client.copy_media_group, CHANNEL_ID, chat, msg_id)
            else:
                sent = [await retry(client.copy_message, CHANNEL_ID, chat, msg_id)]
            if not sent:
                raise ValueError("Nothing was copied.")
            report = await publish(client, [m.id for m in sent])
    except Exception as e:
        report = f"❌ {html.escape(str(e))}"
    await status.edit_text(report, disable_web_page_preview=True)


async def _grab_filter(_, client, message):
    if message.service or (message.text or message.caption or "").startswith("/"):
        return False
    # /genlink or /batch is waiting for this message: leave it alone
    listener = getattr(client, "listening", {}).get(message.chat.id)
    if listener:
        future = listener.get("future") if isinstance(listener, dict) else None
        if future is None or not future.cancelled():
            return False
    engine = get_engine()
    if engine and await engine.linkswap.wants(message):
        return False  # link-swap handles it
    return bool(await store.get("grab", False))


@Bot.on_message(ADMIN & filters.create(_grab_filter), group=-1)
async def inbox_grab(client, message):
    match = POST_RE.fullmatch((message.text or "").strip())
    group_id = message.media_group_id
    if match:
        await grab_link(client, message, match)
    elif not group_id:
        status = await message.reply_text("⏳ Saving...", quote=True)
        await grab_messages(client, [message], status)
    elif group_id in albums:
        albums[group_id].append(message)
    else:
        albums[group_id] = [message]
        await asyncio.sleep(2.5)  # let the other album parts arrive
        unit = sorted(albums.pop(group_id), key=lambda m: m.id)
        status = await unit[0].reply_text("⏳ Saving album...", quote=True)
        await grab_messages(client, unit, status)
    message.stop_propagation()


@Bot.on_message(ADMIN & filters.command("grab"), group=-5)
async def grab_switch(client, message):
    arg = message.command[1].lower() if len(message.command) > 1 else ""
    if arg in ("on", "off"):
        await store.put("grab", arg == "on")
    state = "ON" if await store.get("grab", False) else "OFF"
    await message.reply_text(f"Grabber is <b>{state}</b>\n<code>/grab on</code> | <code>/grab off</code>")
    message.stop_propagation()


# ---------------------------------------------------------------- sessions
async def restart_account(client, session):
    ap.SESSION_STRING = session
    await stop_autopost()
    await start_autopost(client)


async def add_session(client, message, text):
    try:
        await message.delete()  # never leave the session in the chat
        note = ""
    except Exception:
        note = "\n⚠️ Delete your session message yourself."
    async with session_lock:
        try:
            test = Client("session_check", api_id=APP_ID, api_hash=API_HASH,
                          session_string=text, in_memory=True, no_updates=True)
            await test.start()
            me = await test.get_me()
            await test.stop()
            if me.is_bot:
                raise ValueError("That is a bot session; a user account is needed.")
            await store.save_session(text)
            await restart_account(client, text)
            report = f"✅ Logged in as <b>{html.escape(me.first_name or '')}</b>"
        except Exception as e:
            report = f"❌ Session not accepted ({e.__class__.__name__})."
    await client.send_message(message.chat.id, report + note)


async def _is_session(_, __, message):
    text = (message.text or "").strip()
    if text.startswith("/"):
        return False
    return message.from_user.id in waiting or bool(SESSION_RE.fullmatch(text))


@Bot.on_message(OWNER & filters.create(_is_session), group=-5)
async def session_paste(client, message):
    waiting.discard(message.from_user.id)
    await add_session(client, message, (message.text or "").strip())
    message.stop_propagation()


@Bot.on_message(OWNER & filters.command(["addsession", "session", "delsession"]), group=-5)
async def session_commands(client, message):
    command = message.command[0].lower()
    waiting.discard(message.from_user.id)
    if command == "addsession" and len(message.command) > 1:
        await add_session(client, message, message.command[1])
    elif command == "addsession":
        waiting.add(message.from_user.id)
        await message.reply_text("Paste the session string now (from <code>generate_session.py</code>). "
                                 "Send /session to cancel.")
    elif command == "delsession":
        async with session_lock:
            await store.delete("session")
            await restart_account(client, ENV_SESSION)
        await message.reply_text("🗑 Saved session removed." +
                                 (" The host's AUTOPOST_SESSION is in use." if ENV_SESSION else ""))
    else:
        engine = get_engine()
        await message.reply_text(engine.status_text() if engine else "Account is not running.")
    message.stop_propagation()


async def restore_session():
    """At boot, switch to the session saved from the bot."""
    try:
        for _ in range(120):
            if get_engine() is not None:
                break
            await asyncio.sleep(1)
        engine = get_engine()
        saved = await store.load_session()
        if engine and saved and saved != ap.SESSION_STRING:
            await asyncio.sleep(5)  # let the first start finish
            async with session_lock:
                while ap.SESSION_STRING and engine.user and not engine.running and not engine.stats["last_error"]:
                    await asyncio.sleep(2)
                await restart_account(engine.bot, saved)
    except Exception as e:
        log.warning(f"saved session not restored: {e}")


_boot_task = asyncio.get_event_loop().create_task(restore_session())


# ---------------------------------------------------------------- force sub
async def missing_channels(client, user_id):
    missing = []
    for ch in await store.get("fsub", []):
        try:
            member = await client.get_chat_member(ch["id"], user_id)
            if member.status in (ChatMemberStatus.BANNED, ChatMemberStatus.LEFT) or (
                    member.status == ChatMemberStatus.RESTRICTED and not member.is_member):
                missing.append(ch)
        except UserNotParticipant:
            missing.append(ch)
        except Exception as e:  # bot lost admin rights: don't lock everyone out
            log.warning(f"force-sub check failed for {ch['id']}: {e}")
    return missing


async def _is_start_user(_, __, message):
    return bool(message.from_user) and message.from_user.id not in ADMINS


@Bot.on_message(filters.private & filters.command("start") & filters.create(_is_start_user), group=-5)
async def force_sub_gate(client, message):
    missing = await missing_channels(client, message.from_user.id)
    if not missing:
        return
    rows = [[Button(f"📢 Join {c['title'][:40]}", url=c["link"])] for c in missing]
    payload = f"?start={message.command[1]}" if len(message.command) > 1 else "?start"
    rows.append([Button("🔄 Try again", url=f"https://t.me/{client.username}{payload}")])
    await message.reply_text("<b>Please join these channels first.</b>", reply_markup=Markup(rows))
    message.stop_propagation()


@Bot.on_message(ADMIN & filters.command("fsub"), group=-5)
async def force_sub_admin(client, message):
    args = message.command[1:]
    channels = await store.get("fsub", [])
    try:
        if len(args) == 2 and args[0] in ("add", "del"):
            ref = int(args[1]) if re.fullmatch(r"-\d+", args[1]) else args[1].lstrip("@")
            if args[0] == "add":
                chat = await client.get_chat(ref)
                me = await client.get_chat_member(chat.id, "me")
                if me.status not in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER):
                    raise ValueError("Make the bot an admin there first.")
                link = (f"https://t.me/{chat.username}" if chat.username
                        else (await client.create_chat_invite_link(chat.id)).invite_link)
                channels = [c for c in channels if c["id"] != chat.id]
                channels.append({"id": chat.id, "title": chat.title, "link": link})
            else:
                kept = [c for c in channels if str(ref).lower() not in
                        (str(c["id"]), c["link"].rsplit("/", 1)[-1].lower())]
                if len(kept) == len(channels):
                    raise ValueError("Not in the list.")
                channels = kept
            await store.put("fsub", channels)
        lines = [f"• {html.escape(c['title'])} <code>{c['id']}</code>" for c in channels]
        report = ("<b>Force-sub channels</b>\n" + ("\n".join(lines) or "none") +
                  "\n\n<code>/fsub add @channel</code>\n<code>/fsub del @channel</code>")
    except Exception as e:
        report = f"❌ {html.escape(str(e))}"
    await message.reply_text(report)
    message.stop_propagation()
