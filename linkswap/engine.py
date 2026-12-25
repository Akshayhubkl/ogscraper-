"""Link-swap engine.

For a post that contains a link like  https://t.me/SomeBot?start=XYZ :

1. The bot must be on the approved list (/allowbot). Links to any other bot
   are never touched.
2. The helper (user) account sends  /start XYZ  to that bot and collects the
   files the bot answers with.
3. The files are stored in our DB channel (through AutoPoster, so the same
   copy / download+upload rules apply).
4. The link in the post (text, caption and URL buttons) is replaced by our own
   bot link, and only then is the post published.

Finished swaps are cached, so the same link is never requested twice.

Running many swaps at once
--------------------------
* Different bots are opened IN PARALLEL (LINKSWAP_CONCURRENCY). The same bot is
  never hit twice at the same moment, and the same link requested by two posts
  is fetched only once (they share the result).
* Several helper accounts can work together (LINKSWAP_SESSIONS): the least busy
  one takes the next link; an account that gets a FloodWait rests while the
  others carry on.
* Fetching is parallel; only the short "store into the DB channel" step is
  serialised, because the stored message ids must stay consecutive.
* A failing fetch is retried with a growing pause; a link that still fails is
  parked for a while so the helper accounts are not used up on it.
* Posts an admin sends straight to the bot (or to the helper account) are
  swapped and published automatically (see handle_inbox).
"""
import asyncio
import re
import time

from pyrogram import Client, filters
from pyrogram.enums import MessageMediaType
from pyrogram.errors import FloodWait
from pyrogram.handlers import MessageHandler
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config import ADMINS, API_HASH, APP_ID, CHANNEL_ID, DISABLE_CHANNEL_BUTTON, LOGGER
from . import settings
from . import store as default_store
from .pool import BotGates, Helper, HelperPool, InFlight

log = LOGGER("linkswap")

LINK_RE = re.compile(
    r"(?:https?://)?(?:t|telegram)\.me/([A-Za-z][A-Za-z0-9_]{3,31})\?start=([A-Za-z0-9_-]+)", re.I)

_FILE_KINDS = {
    MessageMediaType.PHOTO, MessageMediaType.VIDEO, MessageMediaType.DOCUMENT,
    MessageMediaType.AUDIO, MessageMediaType.VOICE, MessageMediaType.ANIMATION,
    MessageMediaType.VIDEO_NOTE,
}


def _key(username: str, payload: str) -> str:
    return f"{username.lower()}:{payload}"


class LinkSwapper:
    def __init__(self, poster, store=default_store):
        self.poster = poster            # the running AutoPoster
        self.store = store
        self._enabled = None            # None = use the environment value
        self.pool = HelperPool(interval=settings.COOLDOWN)
        self.gates = BotGates(gap=settings.COOLDOWN)
        self._inflight = InFlight()
        self._sem = asyncio.Semaphore(settings.CONCURRENCY)
        self._extra = []                # extra helper clients started by us
        self._dead = {}                 # key -> (retry_after, reason)
        self.stats = {"swapped": 0, "cached": 0, "failed": 0, "retries": 0,
                      "inbox": 0, "last_error": None}

    # ------------------------------------------------------------------ #
    # state / life cycle
    # ------------------------------------------------------------------ #

    async def load(self) -> None:
        try:
            self._enabled = await self.store.get_enabled()
        except Exception as e:
            log.warning(f"could not load link-swap state: {e}")
        await self._start_extra_helpers()
        self._register_inbox()

    async def close(self) -> None:
        extra, self._extra = self._extra, []
        for client in extra:
            try:
                await client.stop()
            except Exception:
                pass
        self.pool.helpers.clear()

    async def _start_extra_helpers(self) -> None:
        """Start the accounts of LINKSWAP_SESSIONS. A bad session is skipped."""
        for i, session in enumerate(settings.SESSIONS, 1):
            try:
                client = Client(f"linkswap_helper_{i}", api_id=APP_ID, api_hash=API_HASH,
                                session_string=session, in_memory=True, workers=2)
                await client.start()
                me = await client.get_me()
            except Exception as e:
                log.error(f"helper account #{i} could not start: {e}")
                self.stats["last_error"] = f"helper #{i}: {e}"
                continue
            self._extra.append(client)
            self.pool.add(Helper(client, me.first_name or f"helper{i}",
                                 slots=settings.PER_ACCOUNT))
            log.info(f"link-swap helper account #{i} ready: {me.first_name}")

    def _ensure_pool(self) -> None:
        """The main (auto-post) account is always part of the pool."""
        user = self.poster.user
        if user is None:
            return
        if not any(h.primary and h.client is user for h in self.pool.helpers):
            self.pool.helpers[:] = [h for h in self.pool.helpers if not h.primary]
            self.pool.add(Helper(user, "main", primary=True, slots=settings.PER_ACCOUNT))

    @property
    def enabled(self) -> bool:
        return settings.ENABLED if self._enabled is None else self._enabled

    async def set_enabled(self, value: bool) -> None:
        self._enabled = bool(value)
        await self.store.set_enabled(value)

    @property
    def usable(self) -> bool:
        """Stored files must land in the DB channel, or our links would not work."""
        return bool(self.poster.running and self.poster.dest == CHANNEL_ID)

    # ------------------------------------------------------------------ #
    # finding links
    # ------------------------------------------------------------------ #

    @staticmethod
    def _texts(msg) -> list:
        out = []
        for part in (getattr(msg, "text", None), getattr(msg, "caption", None)):
            if part is not None and getattr(part, "html", None):
                out.append(part.html)
        markup = getattr(msg, "reply_markup", None)
        for row in getattr(markup, "inline_keyboard", None) or []:
            for button in row:
                if getattr(button, "url", None):
                    out.append(button.url)
        return out

    def find_links(self, unit: list) -> dict:
        """{(bot, payload): original text} for every bot-start link in the unit."""
        found = {}
        for msg in unit:
            for text in self._texts(msg):
                for m in LINK_RE.finditer(text):
                    found.setdefault((m.group(1).lower(), m.group(2)), m.group(0))
        return found

    async def wants(self, message) -> bool:
        """True when swapping is on and the message holds a link to an approved bot."""
        if not (settings.INBOX and self.enabled):
            return False
        for (bot, _payload) in self.find_links([message]):
            if await self.store.is_allowed(bot):
                return True
        return False

    # ------------------------------------------------------------------ #
    # step 1: get our own link for every approved bot link of a post
    # ------------------------------------------------------------------ #

    async def resolve(self, unit: list) -> dict:
        """{(bot, payload): our_link}. All links of the post are swapped at the
        same time. Raises AutoPostError when a link must be swapped but cannot
        be (unless LINKSWAP_ON_FAIL=keep)."""
        from autopost.engine import AutoPostError

        if not self.enabled:
            return {}
        links = self.find_links(unit)
        if not links:
            return {}
        if not self.usable:
            if settings.ON_FAIL == "keep":
                return {}
            raise AutoPostError("link-swap needs AUTOPOST_DEST to be the DB channel")
        todo = [k for k in links if await self.store.is_allowed(k[0])]   # others: untouched
        results = await asyncio.gather(*(self.swap_link(b, p) for b, p in todo),
                                       return_exceptions=True)
        swaps, error = {}, None
        for (bot, payload), res in zip(todo, results):
            if isinstance(res, asyncio.CancelledError):
                raise res
            if isinstance(res, Exception):
                if settings.ON_FAIL == "keep":
                    log.warning(f"link to @{bot} kept as is: {res}")
                    continue
                if error is None:
                    error = res if isinstance(res, AutoPostError) else AutoPostError(str(res))
                continue
            swaps[(bot, payload)] = res
        if error is not None:
            raise error
        return swaps

    async def swap_link(self, bot: str, payload: str, refresh: bool = False) -> str:
        from autopost.engine import AutoPostError

        key = _key(bot, payload)
        if refresh:
            self._dead.pop(key, None)
        else:
            done = await self.store.get_done(key)
            if done:
                self.stats["cached"] += 1
                return done["new_url"]
            dead = self._dead.get(key)
            if dead and dead[0] > time.monotonic():
                raise AutoPostError(f"{dead[1]} (parked, will be tried again in "
                                    f"{int(dead[0] - time.monotonic())}s)")
        # the same link asked for twice at once is fetched only once
        return await self._inflight.run(key, lambda: self._swap(bot, payload, key, refresh))

    async def _swap(self, bot: str, payload: str, key: str, refresh: bool) -> str:
        from autopost.engine import AutoPostError

        if not refresh:
            done = await self.store.get_done(key)
            if done:
                return done["new_url"]
        files, helper, last = [], None, None
        for attempt in range(settings.RETRIES + 1):
            if attempt:
                self.stats["retries"] += 1
                await asyncio.sleep(settings.RETRY_DELAY * attempt)
            try:
                files, helper = await self._fetch(bot, payload)
            except AutoPostError as e:
                last = e
                continue
            except Exception as e:
                last = AutoPostError(f"could not read the answer of @{bot}: {e}")
                continue
            if files:
                break
            last = AutoPostError(
                f"@{bot} sent no files (it may ask to join a channel or verify first)")
        if not files:
            self._fail(key, last)
            raise last
        if len(files) > settings.MAX_FILES:
            self._fail(key, AutoPostError(f"@{bot} sent more than {settings.MAX_FILES} files"))
            raise AutoPostError(f"@{bot} sent more than {settings.MAX_FILES} files")
        try:
            ids = await self._store_files(files, helper)
            new_url = await self._build_link(ids)
        except AutoPostError as e:
            self.stats["failed"] += 1
            self.stats["last_error"] = str(e)
            raise
        await self.store.save_done(key, new_url, ids)
        self._dead.pop(key, None)
        self.stats["swapped"] += 1
        log.info(f"swapped @{bot} link -> {len(ids)} file(s) via {helper.name}")
        return new_url

    def _fail(self, key: str, err: Exception) -> None:
        """Count a failed fetch and park the link for a while."""
        self.stats["failed"] += 1
        self.stats["last_error"] = str(err)
        if settings.DEAD_SECONDS:
            self._dead[key] = (time.monotonic() + settings.DEAD_SECONDS, str(err))

    # ---- talking to the other bot (helper accounts) ---- #

    async def _fetch(self, bot: str, payload: str):
        """Open the link with the least busy helper. Returns (files, helper)."""
        from autopost.engine import AutoPostError

        self._ensure_pool()
        if not len(self.pool):
            raise AutoPostError("no helper account available (auto-post is not running)")
        self.pool.interval = self.gates.gap = settings.COOLDOWN
        async with self.gates.gate(bot):                    # one request per bot at a time
            async with self._sem, self.pool.acquire() as helper:   # CONCURRENCY at once
                try:
                    sent = await helper.client.send_message(bot, f"/start {payload}")
                except FloodWait as e:
                    helper.failed += 1
                    self.pool.penalize(helper, min(e.value, 300) + 1)
                    raise AutoPostError(f"helper {helper.name} is rate-limited, trying again")
                except Exception as e:
                    helper.failed += 1
                    raise AutoPostError(f"could not open @{bot}: {e}")
                msgs = await self._collect(helper.client, bot, sent.id)
                files = [m for m in msgs if m.media in _FILE_KINDS]
                if files:
                    helper.done += 1
                return files, helper

    async def _collect(self, user, bot: str, after_id: int) -> list:
        started = last_change = time.monotonic()
        count, msgs = 0, []
        while True:
            await asyncio.sleep(_POLL)
            msgs = [m async for m in user.get_chat_history(bot, limit=settings.MAX_FILES + 30)
                    if m.id > after_id and not getattr(m, "outgoing", False)]
            now = time.monotonic()
            if len(msgs) != count:
                count, last_change = len(msgs), now
            if count and now - last_change >= settings.QUIET_SECONDS:
                break
            if not count and now - started >= settings.FIRST_WAIT:
                break
            if now - started >= settings.MAX_WAIT:
                break
        return sorted(msgs, key=lambda m: m.id)

    # ---- storing the files in our channel ---- #

    async def _store_files(self, files: list, helper=None) -> list:
        from autopost.engine import AutoPostError

        poster, ids = self.poster, []
        via = None if helper is None or helper.primary else helper.client
        async with poster._dest_lock:           # nothing else posts in between,
            try:                                # so the new ids stay consecutive
                for unit in poster._units(files):
                    sent = await (poster._post_unlocked(unit) if via is None
                                  else poster._post_unlocked(unit, via=via))
                    ids.extend(m.id for m in sent)
            except Exception as e:
                await self._undo(ids)
                raise AutoPostError(f"could not store the files: {e}")
        if not ids:
            raise AutoPostError("nothing was stored")
        return ids

    async def _build_link(self, ids: list) -> str:
        from autopost.engine import AutoPostError

        if len(ids) == 1:
            return await self.poster._link(ids[0])
        if ids != list(range(ids[0], ids[0] + len(ids))):
            await self._undo(ids)
            raise AutoPostError("stored files were not consecutive, please retry")
        return await self.poster._link(ids[0], ids[-1])

    async def _undo(self, ids: list) -> None:
        if not ids:
            return
        try:
            await self.poster.bot.delete_messages(self.poster.dest, ids)
        except Exception as e:
            log.warning(f"could not remove stored messages {ids}: {e}")

    # ------------------------------------------------------------------ #
    # step 2: put our link into the published post
    # ------------------------------------------------------------------ #

    @staticmethod
    def _sub(text: str, swaps: dict) -> str:
        def repl(m):
            return swaps.get((m.group(1).lower(), m.group(2)), m.group(0))
        return LINK_RE.sub(repl, text) if text else text

    async def rewrite(self, unit: list, sent: list, swaps: dict) -> None:
        """Edit the already published copies. If that fails, they are removed
        again, so a foreign link is never left published."""
        from autopost.engine import AutoPostError

        if not swaps:
            return
        try:
            if len(unit) != len(sent):
                raise AutoPostError("posted messages do not match the original post")
            for src, out in zip(unit, sent):
                await self._rewrite_one(src, out, swaps)
        except Exception as e:
            await self._undo([m.id for m in sent])
            raise AutoPostError(f"could not replace the link: {e}")

    async def _rewrite_one(self, src, out, swaps: dict) -> None:
        poster = self.poster
        part = src.caption if src.media else src.text
        old = part.html if part is not None and getattr(part, "html", None) else None
        new = self._sub(old, swaps) if old else old

        rows = getattr(getattr(src, "reply_markup", None), "inline_keyboard", None) or []
        new_rows, btn_changed = [], False
        for row in rows:
            new_row = []
            for b in row:
                url = getattr(b, "url", None)
                fixed = self._sub(url, swaps) if url else url
                btn_changed = btn_changed or fixed != url
                new_row.append(InlineKeyboardButton(b.text, url=fixed) if url else b)
            new_rows.append(new_row)

        if new == old and not btn_changed:
            return
        if not DISABLE_CHANNEL_BUTTON and poster.dest == CHANNEL_ID:
            link = await poster._link(out.id)
            new_rows.append([InlineKeyboardButton(
                "🔁 Share URL", url=f"https://telegram.me/share/url?url={link}")])
        markup = InlineKeyboardMarkup(new_rows) if new_rows else None
        if src.media:
            await poster.bot.edit_message_caption(poster.dest, out.id, new or "", reply_markup=markup)
        else:
            await poster.bot.edit_message_text(poster.dest, out.id, new, reply_markup=markup,
                                               disable_web_page_preview=True)

    # ------------------------------------------------------------------ #
    # posts an admin sends straight to the bot / helper account
    # ------------------------------------------------------------------ #

    def _register_inbox(self) -> None:
        """Posts an admin sends to the helper account itself are handled too."""
        user = self.poster.user
        if not settings.INBOX or user is None:
            return
        user.add_handler(MessageHandler(
            self._on_user_dm, filters.private & filters.incoming & filters.user(ADMINS)))

    async def _on_user_dm(self, client, message) -> None:
        text = (getattr(message, "text", None) or getattr(message, "caption", None))
        if text is not None and str(text).startswith("/"):
            return
        try:
            if await self.wants(message):
                await self.handle_inbox(message, from_helper=True)
        except Exception as e:
            log.error(f"inbox (helper account): {e}")

    async def handle_inbox(self, message, from_helper: bool = False) -> None:
        """Swap the approved-bot links of an admin's post, store the post in the DB
        channel with OUR link, publish it to the public channel, tell the admin."""
        from autopost.engine import AutoPostError

        note = await message.reply_text("⏳ Swapping the link(s) and publishing...", quote=True)
        try:
            swaps = await self.resolve([message])
            if from_helper:
                sent = await self.poster._post([message])
            else:
                sent = [await message.copy(self.poster.dest, disable_notification=True)]
            await self.rewrite([message], sent, swaps)
            await self.poster._announce(sent)               # public channel (if set); never raises
            link = await self.poster._link(sent[0].id)
        except AutoPostError as e:
            self.stats["last_error"] = str(e)
            await note.edit_text(f"❌ {_esc(str(e))}")
        except Exception as e:
            self.stats["last_error"] = str(e)
            await note.edit_text(f"❌ Failed: <code>{_esc(str(e))}</code>")
        else:
            self.stats["inbox"] += 1
            await note.edit_text(f"✅ Published with our link ({len(swaps)} swapped):\n{link}",
                                 disable_web_page_preview=True)

    # ------------------------------------------------------------------ #
    # status text for /linkswap
    # ------------------------------------------------------------------ #

    async def status_text(self) -> str:
        bots = await self.store.list_bots()
        state = "✅ ON" if self.enabled else "⏸ OFF"
        lines = [f"<b>🔁 Link-swap {state}</b>",
                 f"If a link can't be swapped: <code>{settings.ON_FAIL}</code>"]
        if self.enabled and not self.usable:
            lines.append("⚠️ Not active: auto-post must be running with AUTOPOST_DEST = the DB channel.")
        lines.append("Approved bots: " + (", ".join(f"@{b}" for b in bots) if bots else "none yet"))
        helpers = len(self.pool) or (1 if self.poster.user is not None else 0) + len(self._extra)
        st = self.stats
        lines.append(f"Helper accounts: <code>{helpers}</code> · parallel links: "
                     f"<code>{settings.CONCURRENCY}</code> · running now: <code>{len(self._inflight)}</code>")
        lines.append(f"Swapped <code>{st['swapped']}</code> · cached <code>{st['cached']}</code> · "
                     f"failed <code>{st['failed']}</code> · retries <code>{st['retries']}</code> · "
                     f"from inbox <code>{st['inbox']}</code>")
        for h in self.pool.helpers:
            lines.append(f"  • {_esc(h.name)}: ok {h.done} / failed {h.failed}"
                         + (f" (resting {int(h.resting())}s)" if h.resting() > 0 else ""))
        if st["last_error"]:
            lines.append(f"Last error: <code>{_esc(st['last_error'][:160])}</code>")
        lines.append("\n<i>/allowbot @bot · /denybot @bot · /linkswap on|off · /swaplink &lt;link&gt;</i>")
        return "\n".join(lines)


_POLL = 1.5   # seconds between checks of the other bot's chat (tests shorten it)


def _esc(text: str) -> str:
    import html
    return html.escape(text or "")
