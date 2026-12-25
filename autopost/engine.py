"""The auto-post engine.

How it works
------------
* A user account (string session) is a member of every target channel. A plain
  bot cannot read channels it does not own, so this is the only way to "see"
  other people's posts.
* New posts reach the engine in two ways, both leading to the same function
  (`sync_source`):
    1. live updates  -> a post is handled ~3 seconds after it appears
    2. a poll loop   -> every AUTOPOST_POLL_SECONDS every channel is re-checked,
                        so even a missed update is posted well within a minute
* `last_id` (stored in MongoDB per channel) marks the newest handled post, so
  restarts never repost or lose anything, and albums are posted as albums.
* Posting: if the user account is an admin of our channel it copies the post
  straight over (instant, any file size, nothing is downloaded). Otherwise, or
  if the target channel forbids forwarding, the file is downloaded and the BOT
  uploads it.
"""
import asyncio
import html
import os
import re
import shutil
import uuid
from datetime import datetime

from pyrogram import Client, filters
from pyrogram.enums import ChatMemberStatus, ChatType, MessageMediaType, ParseMode
from pyrogram.errors import (
    ChatAdminRequired,
    ChatForwardsRestricted,
    ChatWriteForbidden,
    FloodWait,
    InviteHashExpired,
    InviteHashInvalid,
    PeerIdInvalid,
    UserAlreadyParticipant,
    UserNotParticipant,
)
from pyrogram.handlers import MessageHandler
from pyrogram.types import (
    ChatPreview,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaAudio,
    InputMediaDocument,
    InputMediaPhoto,
    InputMediaVideo,
)

from config import API_HASH, APP_ID, CHANNEL_ID, DISABLE_CHANNEL_BUTTON, LOGGER
from . import settings
from . import store as default_store

log = LOGGER("autopost")

WAKE_DELAY = 4          # seconds to wait after a live update (lets albums finish)
ALBUM_SETTLE = 3        # an album whose newest part is younger than this is not complete yet
MAX_ATTEMPTS = 3        # a post that keeps failing is skipped after this many tries
MAX_ROUNDS = 5          # sync passes in a row for one channel

_INVITE_RE = re.compile(r"(?:https?://)?(?:t|telegram)\.me/(?:joinchat/|\+)[\w-]+", re.I)
_PRIVATE_POST_RE = re.compile(r"(?:https?://)?(?:t|telegram)\.me/c/(\d+)(?:/\d+)*/?$", re.I)
_USERNAME_URL_RE = re.compile(r"(?:https?://)?(?:t|telegram)\.me/([A-Za-z][\w]{3,})(?:/\d+)?/?$", re.I)


class AutoPostError(Exception):
    """An error whose message is safe to show to the admin."""


class AutoPoster:
    def __init__(self, bot, store=default_store):
        self.bot = bot
        self.store = store
        self.user = None
        self.me = None
        self.dest = settings.DEST
        self.copy_ok = False          # user account may post straight into dest
        self.paused = False
        self.sources = {}             # chat_id -> source document
        self.stats = {"posted": 0, "skipped": 0, "errors": 0,
                      "last_post": None, "last_error": None}
        self._locks = {}
        self._wake_pending = set()
        self._restricted = set()      # source chats that forbid forwarding
        self._attempts = {}
        self._tasks = set()
        self._poller = None
        self._dest_lock = asyncio.Lock()   # one writer at a time into DEST
        from linkswap.engine import LinkSwapper
        self.linkswap = LinkSwapper(self)  # optional add-on, OFF until enabled

    # ------------------------------------------------------------------ #
    # life cycle
    # ------------------------------------------------------------------ #

    @property
    def configured(self) -> bool:
        return bool(settings.ENABLED and settings.SESSION_STRING)

    @property
    def running(self) -> bool:
        return self.user is not None and self._poller is not None

    async def start(self) -> None:
        if not settings.ENABLED:
            log.info("Auto-post is switched off (AUTOPOST_ENABLED=False).")
            return
        if not settings.SESSION_STRING:
            log.info("Auto-post is idle: set AUTOPOST_SESSION to turn it on "
                     "(see AUTOPOST_README.md).")
            return
        try:
            self.user = Client(
                "autopost_user",
                api_id=APP_ID,
                api_hash=API_HASH,
                session_string=settings.SESSION_STRING,
                in_memory=True,
                workers=2,
            )
            await self.user.start()
            self.me = await self.user.get_me()
            await self._warm_peers()
            await self._check_dest()
            self.paused = await self.store.is_paused()
            await self.linkswap.load()
            for doc in await self.store.list_sources():
                self.sources[doc["_id"]] = doc
            self.user.add_handler(
                MessageHandler(self._on_live_message,
                               filters.channel & filters.create(self._is_source))
            )
            await self._seed_env_sources()
        except Exception as e:  # a bad session must never stop the bot itself
            log.error(f"Auto-post could not start: {e}")
            self.stats["last_error"] = str(e)
            await self._close_user()
            return
        self._poller = asyncio.create_task(self._poll_loop())
        mode = "user account copies" if self.copy_ok else "bot uploads"
        log.info(f"Auto-post running as {self.me.first_name} | "
                 f"{len(self.sources)} channel(s) | dest {self.dest} | {mode}")

    async def stop(self) -> None:
        if self._poller:
            self._poller.cancel()
            self._poller = None
        for task in list(self._tasks):
            task.cancel()
        try:
            await self.linkswap.close()
        except Exception:
            pass
        await self._close_user()

    async def _close_user(self) -> None:
        user, self.user = self.user, None
        if user is not None:
            try:
                await user.stop()
            except Exception:
                pass

    async def _warm_peers(self) -> None:
        """A fresh session knows no channels. Loading the dialog list teaches
        it every channel it is a member of (needed to use -100 ids)."""
        try:
            async for _ in self.user.get_dialogs():
                pass
        except Exception as e:
            log.warning(f"Could not load the account's chat list: {e}")

    async def _check_dest(self) -> None:
        """Decide whether the user account may post into our channel."""
        self.copy_ok = False
        if settings.FORCE_BOT_UPLOAD:
            return
        try:
            member = await self.user.get_chat_member(self.dest, "me")
            if member.status == ChatMemberStatus.OWNER:
                self.copy_ok = True
            elif member.status == ChatMemberStatus.ADMINISTRATOR:
                priv = member.privileges
                self.copy_ok = bool(priv and priv.can_post_messages)
        except Exception:
            self.copy_ok = False  # not a member / no rights: the bot uploads instead

    async def _seed_env_sources(self) -> None:
        for ref in settings.SOURCES:
            try:
                await self.add_source(ref, by=0)
            except Exception as e:
                log.warning(f"AUTOPOST_SOURCES: could not add {ref!r}: {e}")

    # ------------------------------------------------------------------ #
    # managing channels (used by the admin commands)
    # ------------------------------------------------------------------ #

    def _require_running(self) -> None:
        if not self.running:
            raise AutoPostError(
                "Auto-post is not running. Set AUTOPOST_SESSION and redeploy "
                "(see AUTOPOST_README.md)."
            )

    async def _resolve(self, ref: str):
        """Turn a username / link / id into a joined channel (a Chat object)."""
        ref = (ref or "").strip()
        if not ref:
            raise AutoPostError("Send a channel username, link or id.")
        invite = None
        if _INVITE_RE.fullmatch(ref):
            target = invite = ref
        elif _PRIVATE_POST_RE.fullmatch(ref):
            target = int("-100" + _PRIVATE_POST_RE.fullmatch(ref).group(1))
        elif re.fullmatch(r"-?\d+", ref):
            target = int(ref)
        elif _USERNAME_URL_RE.fullmatch(ref):
            target = _USERNAME_URL_RE.fullmatch(ref).group(1)
        else:
            target = ref.lstrip("@")
            if not re.fullmatch(r"[A-Za-z][\w]{3,}", target):
                raise AutoPostError("That does not look like a channel username, link or id.")

        try:
            chat = await self.user.get_chat(target)
        except UserNotParticipant:   # invite link of a channel we have not joined
            chat = None
        except PeerIdInvalid:
            raise AutoPostError(
                "The user account does not know this channel. Join it first, "
                "or use its @username / invite link."
            )
        except (InviteHashExpired, InviteHashInvalid):
            raise AutoPostError("This invite link is invalid or expired.")
        except Exception as e:
            raise AutoPostError(f"Channel not found ({e.__class__.__name__}).")

        if isinstance(chat, ChatPreview):   # invite link of a channel we have not joined
            chat = None
        joined = chat is not None
        if chat is not None and chat.type == ChatType.CHANNEL and not invite:
            try:
                await self.user.get_chat_member(chat.id, "me")
            except UserNotParticipant:
                joined = False
            except Exception:
                joined = True   # cannot tell; the history check below decides

        if not joined:
            try:
                chat = await self.user.join_chat(invite or target)
            except UserAlreadyParticipant:
                chat = await self.user.get_chat(target)
            except (InviteHashExpired, InviteHashInvalid):
                raise AutoPostError("This invite link is invalid or expired.")
            except Exception as e:
                raise AutoPostError(f"Could not join the channel ({e.__class__.__name__}).")
        return chat

    async def add_source(self, ref: str, by: int):
        """Start watching a channel. Returns (document, created)."""
        self._require_running()
        chat = await self._resolve(ref)
        if chat.type != ChatType.CHANNEL:
            raise AutoPostError("Only channels can be watched (not groups or chats).")
        if chat.id in (self.dest, CHANNEL_ID, settings.PUBLIC_CHANNEL):
            raise AutoPostError("That is our own channel - it can't be a target.")
        existing = self.sources.get(chat.id) or await self.store.get_source(chat.id)
        if existing:
            self.sources[chat.id] = existing
            return existing, False
        # Start from "now": only posts made AFTER this moment are mirrored.
        last_id = 0
        async for msg in self.user.get_chat_history(chat.id, limit=1):
            last_id = msg.id
        doc = await self.store.add_source(chat.id, chat.title, chat.username, last_id, by)
        self.sources[chat.id] = doc
        return doc, True

    async def remove_source(self, ref: str) -> dict:
        """Stop watching a channel (matched by id or @username)."""
        ref = (ref or "").strip().lstrip("@").lower()
        for chat_id, doc in list(self.sources.items()):
            if ref and ref in (str(chat_id), (doc.get("username") or "").lower()):
                await self.store.remove_source(chat_id)
                self.sources.pop(chat_id, None)
                return doc
        raise AutoPostError("No such channel in the list. Use /sources to see them.")

    async def set_paused(self, paused: bool) -> None:
        self.paused = bool(paused)
        await self.store.set_paused(self.paused)

    # ------------------------------------------------------------------ #
    # detecting new posts
    # ------------------------------------------------------------------ #

    async def _is_source(self, _, __, message) -> bool:
        return bool(message.chat) and message.chat.id in self.sources

    async def _on_live_message(self, client, message) -> None:
        chat_id = message.chat.id
        if self.paused or chat_id in self._wake_pending:
            return
        self._wake_pending.add(chat_id)
        self._spawn(self._delayed_sync(chat_id))

    async def _delayed_sync(self, chat_id: int) -> None:
        await asyncio.sleep(WAKE_DELAY)
        self._wake_pending.discard(chat_id)
        await self.sync_source(chat_id)

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _poll_loop(self) -> None:
        while True:
            try:
                if not self.paused:
                    for chat_id in list(self.sources):
                        if not self._lock(chat_id).locked():
                            self._spawn(self.sync_source(chat_id))
                await asyncio.sleep(settings.POLL_SECONDS)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.error(f"poll loop: {e}")
                await asyncio.sleep(settings.POLL_SECONDS)

    def _lock(self, chat_id: int) -> asyncio.Lock:
        return self._locks.setdefault(chat_id, asyncio.Lock())

    # ------------------------------------------------------------------ #
    # handling new posts
    # ------------------------------------------------------------------ #

    async def sync_source(self, chat_id: int) -> int:
        """Post everything new in one channel. Returns how many posts were made."""
        lock = self._lock(chat_id)
        if lock.locked():
            return 0   # a pass is already running; it (or the next poll) covers this
        total = 0
        async with lock:
            for _ in range(MAX_ROUNDS):
                try:
                    done, more = await self._sync_once(chat_id)
                except FloodWait as e:
                    await asyncio.sleep(min(e.value, 60) + 1)
                    break
                except Exception as e:
                    self._error(f"sync {chat_id}: {e}")
                    break
                total += done
                if not more:
                    break
        return total

    async def _sync_once(self, chat_id: int):
        """One pass. Returns (posts_made, should_run_again)."""
        doc = self.sources.get(chat_id)
        if not doc or self.paused or not self.running:
            return 0, False
        last_id = doc["last_id"]
        fresh = []
        async for msg in self.user.get_chat_history(chat_id, limit=settings.CATCHUP_LIMIT + 30):
            if msg.id <= last_id:
                break
            fresh.append(msg)
        if not fresh:
            return 0, False
        fresh.reverse()                       # oldest first
        if len(fresh) > settings.CATCHUP_LIMIT:
            fresh = fresh[-settings.CATCHUP_LIMIT:]

        made = 0
        advanced = False
        for unit in self._units(fresh):
            if self._album_incomplete(unit):
                break                         # wait for the rest of the album
            result = await self._deliver(chat_id, unit)
            if result == "retry":
                break                         # keep order: try again next pass
            if result == "posted":
                made += 1
            await self._advance(chat_id, unit[-1].id, 1 if result == "posted" else 0)
            advanced = True
        return made, advanced

    async def _advance(self, chat_id: int, last_id: int, posted: int) -> None:
        self.sources[chat_id]["last_id"] = last_id
        try:
            await self.store.set_last_id(chat_id, last_id, posted)
        except Exception as e:
            log.error(f"could not save progress for {chat_id}: {e}")

    @staticmethod
    def _units(messages: list) -> list:
        """Group consecutive album parts together; everything else is alone."""
        units, current = [], []
        for msg in messages:
            gid = getattr(msg, "media_group_id", None)
            if current and gid and gid == getattr(current[-1], "media_group_id", None):
                current.append(msg)
                continue
            if current:
                units.append(current)
            current = [msg]
        if current:
            units.append(current)
        return units

    @staticmethod
    def _album_incomplete(unit: list) -> bool:
        if not getattr(unit[0], "media_group_id", None):
            return False
        newest = unit[-1].date
        return bool(newest) and (datetime.now() - newest).total_seconds() < ALBUM_SETTLE

    async def _deliver(self, chat_id: int, unit: list) -> str:
        """Post one unit. Returns "posted", "skipped" or "retry"."""
        first = unit[0]
        if all(getattr(m, "empty", False) or getattr(m, "service", None) for m in unit):
            return "skipped"
        key = (chat_id, first.id)
        try:
            swaps = await self.linkswap.resolve(unit)      # {} unless link-swap applies
            sent = await self._post(unit)
            if swaps:
                await self.linkswap.rewrite(unit, sent, swaps)
        except FloodWait as e:
            await asyncio.sleep(min(e.value, 60) + 1)
            return "retry"
        except Exception as e:
            tries = self._attempts[key] = self._attempts.get(key, 0) + 1
            self._error(f"post {chat_id}/{first.id} failed ({tries}/{MAX_ATTEMPTS}): {e}")
            if tries >= MAX_ATTEMPTS:
                self._attempts.pop(key, None)
                self.stats["skipped"] += 1
                return "skipped"
            return "retry"
        self._attempts.pop(key, None)
        self.stats["posted"] += 1
        self.stats["last_post"] = datetime.now()
        await self._announce(sent)    # public copy with the link button (never raises)
        return "posted"

    def _error(self, text: str) -> None:
        self.stats["errors"] += 1
        self.stats["last_error"] = text
        log.error(text)

    # ------------------------------------------------------------------ #
    # posting
    # ------------------------------------------------------------------ #

    async def _post(self, unit: list) -> list:
        """Post one unit into DEST. Returns the messages created there."""
        async with self._dest_lock:
            return await self._post_unlocked(unit)

    async def _post_unlocked(self, unit: list, via=None) -> list:
        """`via` = another helper account that owns these messages (link-swap with
        several accounts). Only the main account may copy straight into DEST, so
        files of other accounts always go through download + bot upload."""
        source_id = unit[0].chat.id
        own = via is None or via is self.user
        if own and self.copy_ok and source_id not in self._restricted:
            try:
                if len(unit) > 1:
                    sent = await self.user.copy_media_group(self.dest, source_id, unit[0].id)
                else:
                    sent = [await unit[0].copy(self.dest)]
                return sent or []
            except ChatForwardsRestricted:
                self._restricted.add(source_id)       # protected channel: download instead
            except (ChatWriteForbidden, ChatAdminRequired):
                self.copy_ok = False                  # lost posting rights: bot uploads
        return await self._post_via_bot(unit, via)

    async def _post_via_bot(self, unit: list, via=None) -> list:
        folder = os.path.join(settings.TMP_DIR, uuid.uuid4().hex)
        os.makedirs(folder, exist_ok=True)
        try:
            if len(unit) > 1:
                sent = await self._send_album(unit, folder, via)
            else:
                sent = [await self._send_single(unit[0], folder, via)]
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        await self._add_share_buttons(sent)
        return sent

    async def _download(self, msg, folder: str, via=None) -> str:
        media = getattr(msg, msg.media.value)
        size = getattr(media, "file_size", 0) or 0
        if size > settings.MAX_FILE_MB * 1024 * 1024:
            raise AutoPostError(f"file is larger than {settings.MAX_FILE_MB} MB")
        path = await (via or self.user).download_media(msg, file_name=folder + os.sep)
        if not path:
            raise AutoPostError("download failed")
        return path

    async def _send_single(self, msg, folder: str, via=None):
        bot, dest = self.bot, self.dest
        caption = msg.caption.html if msg.caption else None
        kind = msg.media
        if kind is None:
            if not msg.text:
                raise AutoPostError("empty message")
            return await bot.send_message(dest, msg.text.html, parse_mode=ParseMode.HTML)
        if kind == MessageMediaType.POLL:
            poll = msg.poll
            if poll.type.value != "regular":
                raise AutoPostError("quiz polls are not supported")
            return await bot.send_poll(
                dest, poll.question, [o.text for o in poll.options],
                is_anonymous=poll.is_anonymous,
                allows_multiple_answers=bool(poll.allows_multiple_answers),
            )
        if kind not in _SENDERS:
            raise AutoPostError(f"unsupported content: {kind.value}")
        path = await self._download(msg, folder, via)
        return await _SENDERS[kind](bot, dest, path, msg, caption)

    async def _send_album(self, unit: list, folder: str, via=None):
        items = []
        for msg in unit:
            caption = msg.caption.html if msg.caption else None
            path = await self._download(msg, folder, via)
            if msg.photo:
                items.append(InputMediaPhoto(path, caption=caption, parse_mode=ParseMode.HTML))
            elif msg.video:
                v = msg.video
                items.append(InputMediaVideo(
                    path, caption=caption, parse_mode=ParseMode.HTML, width=v.width,
                    height=v.height, duration=v.duration, supports_streaming=True))
            elif msg.audio:
                a = msg.audio
                items.append(InputMediaAudio(
                    path, caption=caption, parse_mode=ParseMode.HTML, duration=a.duration,
                    performer=a.performer, title=a.title))
            elif msg.document:
                items.append(InputMediaDocument(path, caption=caption, parse_mode=ParseMode.HTML))
            else:
                raise AutoPostError("unsupported content in album")
        return await self.bot.send_media_group(self.dest, items)

    async def _link(self, first_id: int, last_id: int = None) -> str:
        """Bot link (same format as the rest of the bot) for DB-channel message(s)."""
        from helper_func import encode
        mult = abs(self.bot.db_channel.id)
        string = f"get-{first_id * mult}" + (f"-{last_id * mult}" if last_id else "")
        return f"https://t.me/{self.bot.username}?start={await encode(string)}"

    async def _announce(self, sent: list) -> None:
        """Post the stored message(s) into the public channel with a link button.

        Runs AFTER the post counted as done, and swallows its own errors, so a
        problem here can never cause a repost or block the queue."""
        public = settings.PUBLIC_CHANNEL
        if not public or not sent or public == self.dest or self.dest != CHANNEL_ID:
            return
        ids = [m.id for m in sent]
        for attempt in range(2):
            try:
                if len(ids) == 1:
                    button = InlineKeyboardButton(settings.PUBLIC_BUTTON_TEXT, url=await self._link(ids[0]))
                    await self.bot.copy_message(public, self.dest, ids[0],
                                                reply_markup=InlineKeyboardMarkup([[button]]))
                else:
                    button = InlineKeyboardButton(settings.PUBLIC_BUTTON_TEXT,
                                                  url=await self._link(ids[0], ids[-1]))
                    await self.bot.copy_media_group(public, self.dest, ids[0])
                    await self.bot.send_message(public, f"<b>📦 {len(ids)} files</b>",
                                                reply_markup=InlineKeyboardMarkup([[button]]))
                return
            except FloodWait as e:
                await asyncio.sleep(min(e.value, 60) + 1)
            except Exception as e:
                self._error(f"public post to {public} failed: {e}")
                return

    async def _add_share_buttons(self, sent: list) -> None:
        """Same "Share URL" button the bot puts on every DB-channel post.
        (Posts copied by the user account get theirs from plugins/channel_post.py.)"""
        if DISABLE_CHANNEL_BUTTON or self.dest != CHANNEL_ID:
            return
        from helper_func import encode   # imported here to keep start-up light
        for msg in sent:
            try:
                string = f"get-{msg.id * abs(self.bot.db_channel.id)}"
                link = f"https://t.me/{self.bot.username}?start={await encode(string)}"
                markup = InlineKeyboardMarkup(
                    [[InlineKeyboardButton("🔁 Share URL", url=f"https://telegram.me/share/url?url={link}")]]
                )
                await msg.edit_reply_markup(markup)
            except Exception as e:
                log.warning(f"share button failed for {msg.id}: {e}")

    # ------------------------------------------------------------------ #
    # status text for /autopost
    # ------------------------------------------------------------------ #

    def status_text(self) -> str:
        if not self.configured:
            return ("<b>📡 Auto-post is OFF</b>\n\n"
                    "Set the <code>AUTOPOST_SESSION</code> variable and redeploy.\n"
                    "Guide: <code>AUTOPOST_README.md</code>")
        if not self.running:
            err = html.escape(self.stats["last_error"] or "unknown error")
            return f"<b>📡 Auto-post could not start</b>\n\n<code>{err}</code>"
        state = "⏸ PAUSED" if self.paused else "✅ RUNNING"
        mode = "user account copies (instant)" if self.copy_ok else "bot uploads"
        last = self.stats["last_post"].strftime("%d %b %H:%M:%S") if self.stats["last_post"] else "-"
        text = (
            f"<b>📡 Auto-post {state}</b>\n\n"
            f"Account: <b>{html.escape(self.me.first_name or '')}</b>\n"
            f"Channels watched: <code>{len(self.sources)}</code>\n"
            f"Destination: <code>{self.dest}</code>\n"
            f"Public channel: <code>{settings.PUBLIC_CHANNEL or 'off'}</code>\n"
            f"Posting mode: {mode}\n"
            f"Check every: <code>{settings.POLL_SECONDS}s</code> (+ live updates)\n\n"
            f"Posted: <code>{self.stats['posted']}</code> · "
            f"Skipped: <code>{self.stats['skipped']}</code> · "
            f"Errors: <code>{self.stats['errors']}</code>\n"
            f"Last post: <code>{last}</code>"
        )
        if self.stats["last_error"]:
            text += f"\nLast error: <code>{html.escape(self.stats['last_error'][:200])}</code>"
        return text


# --------------------------------------------------------------------------- #
# one small sender per media type (bot-upload path)
# --------------------------------------------------------------------------- #

async def _photo(bot, dest, path, m, cap):
    return await bot.send_photo(dest, path, caption=cap, parse_mode=ParseMode.HTML)


async def _video(bot, dest, path, m, cap):
    v = m.video
    return await bot.send_video(dest, path, caption=cap, parse_mode=ParseMode.HTML,
                                duration=v.duration, width=v.width, height=v.height,
                                supports_streaming=True)


async def _document(bot, dest, path, m, cap):
    return await bot.send_document(dest, path, caption=cap, parse_mode=ParseMode.HTML,
                                   file_name=m.document.file_name)


async def _audio(bot, dest, path, m, cap):
    a = m.audio
    return await bot.send_audio(dest, path, caption=cap, parse_mode=ParseMode.HTML,
                                duration=a.duration, performer=a.performer, title=a.title)


async def _voice(bot, dest, path, m, cap):
    return await bot.send_voice(dest, path, caption=cap, parse_mode=ParseMode.HTML,
                                duration=m.voice.duration)


async def _animation(bot, dest, path, m, cap):
    a = m.animation
    return await bot.send_animation(dest, path, caption=cap, parse_mode=ParseMode.HTML,
                                    duration=a.duration, width=a.width, height=a.height)


async def _video_note(bot, dest, path, m, cap):
    n = m.video_note
    return await bot.send_video_note(dest, path, duration=n.duration, length=n.length)


async def _sticker(bot, dest, path, m, cap):
    return await bot.send_sticker(dest, path)


_SENDERS = {
    MessageMediaType.PHOTO: _photo,
    MessageMediaType.VIDEO: _video,
    MessageMediaType.DOCUMENT: _document,
    MessageMediaType.AUDIO: _audio,
    MessageMediaType.VOICE: _voice,
    MessageMediaType.ANIMATION: _animation,
    MessageMediaType.VIDEO_NOTE: _video_note,
    MessageMediaType.STICKER: _sticker,
}
