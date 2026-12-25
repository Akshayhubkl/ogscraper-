"""Offline tests for the auto-post engine (no Telegram, no MongoDB)."""
import asyncio
import os
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from pyrogram.enums import ChatType, MessageMediaType
from pyrogram.errors import ChatForwardsRestricted, FloodWait

from autopost import settings
from autopost.engine import AutoPoster, AutoPostError

SRC = -1001111111111
DEST = settings.DEST


def run(coro):
    return asyncio.run(coro)


# ----------------------------- fakes ------------------------------------- #

class FakeStore:
    def __init__(self):
        self.docs, self.paused = {}, False

    async def list_sources(self):
        return list(self.docs.values())

    async def get_source(self, cid):
        return self.docs.get(cid)

    async def add_source(self, cid, title, username, last_id, by):
        self.docs[cid] = {"_id": cid, "title": title, "username": username,
                          "last_id": last_id, "posted": 0}
        return self.docs[cid]

    async def remove_source(self, cid):
        return bool(self.docs.pop(cid, None))

    async def set_last_id(self, cid, last_id, posted_inc=0):
        self.docs[cid]["last_id"] = last_id
        self.docs[cid]["posted"] += posted_inc

    async def is_paused(self):
        return self.paused

    async def set_paused(self, v):
        self.paused = v


class Msg:
    def __init__(self, mid, chat=SRC, text=None, media=None, gid=None, age=60,
                 caption=None, calls=None, fail=None):
        self.id, self.chat = mid, NS(id=chat)
        self.text = NS(html=text) if text else None
        self.caption = NS(html=caption) if caption else None
        self.media, self.media_group_id = media, gid
        self.date = datetime.now() - timedelta(seconds=age)
        self.empty, self.service = False, None
        self._calls, self._fail = calls, fail
        self.photo = NS() if media == MessageMediaType.PHOTO else None
        self.video = self.audio = self.document = None
        self.reply_markup_set = None

    async def copy(self, dest):
        if self._fail:
            raise self._fail
        self._calls.append(("copy", dest, self.id))
        return NS(id=self.id)

    async def edit_reply_markup(self, markup):
        self.reply_markup_set = markup


class FakeUser:
    def __init__(self):
        self.history = {}          # chat -> list of Msg (oldest first)
        self.calls = []
        self.album_fail = None

    async def get_chat_history(self, chat_id, limit=0):
        for m in list(reversed(self.history.get(chat_id, [])))[:limit]:
            yield m

    async def copy_media_group(self, dest, src, mid):
        if self.album_fail:
            raise self.album_fail
        self.calls.append(("album", dest, mid))

    async def download_media(self, msg, file_name):
        path = os.path.join(file_name, f"file{msg.id}.bin")
        os.makedirs(file_name, exist_ok=True)
        open(path, "wb").write(b"x")
        return path


class FakeBot:
    username = "kuchu_bot"
    db_channel = NS(id=settings.DEST)

    def __init__(self):
        self.sent = []

    async def send_message(self, dest, text, **kw):
        m = Msg(900 + len(self.sent)); self.sent.append(("text", text)); return m

    async def send_photo(self, dest, path, **kw):
        assert os.path.exists(path)
        m = Msg(900 + len(self.sent)); self.sent.append(("photo", kw.get("caption"))); return m

    async def send_media_group(self, dest, items):
        self.sent.append(("group", len(items)))
        return [Msg(950 + i) for i in range(len(items))]


def make(copy_ok=True, paused=False):
    eng = AutoPoster(FakeBot(), store=FakeStore())
    eng.user, eng._poller = FakeUser(), object()   # "running"
    eng.copy_ok, eng.paused = copy_ok, paused
    eng.store.docs[SRC] = {"_id": SRC, "title": "Src", "username": "src", "last_id": 10, "posted": 0}
    eng.sources[SRC] = eng.store.docs[SRC]
    return eng


def feed(eng, *msgs):
    for m in msgs:
        m._calls = eng.user.calls if m._calls is None else m._calls
    eng.user.history.setdefault(SRC, []).extend(msgs)


# ----------------------------- tests ------------------------------------- #

def test_new_posts_are_copied_in_order_once():
    eng = make()
    feed(eng, Msg(9, text="old"), Msg(10, text="old2"), Msg(11, text="a"), Msg(12, text="b"))
    assert run(eng.sync_source(SRC)) == 2
    assert eng.user.calls == [("copy", DEST, 11), ("copy", DEST, 12)]    # old posts untouched
    assert eng.sources[SRC]["last_id"] == 12 and eng.store.docs[SRC]["posted"] == 2
    assert run(eng.sync_source(SRC)) == 0                                # nothing twice
    assert len(eng.user.calls) == 2


def test_album_is_posted_once_as_album():
    eng = make()
    feed(eng, Msg(11, media=MessageMediaType.PHOTO, gid="g1"),
         Msg(12, media=MessageMediaType.PHOTO, gid="g1"),
         Msg(13, media=MessageMediaType.PHOTO, gid="g1"), Msg(14, text="after"))
    assert run(eng.sync_source(SRC)) == 2
    assert eng.user.calls == [("album", DEST, 11), ("copy", DEST, 14)]
    assert eng.sources[SRC]["last_id"] == 14


def test_unfinished_album_waits():
    eng = make()
    feed(eng, Msg(11, media=MessageMediaType.PHOTO, gid="g1", age=1),
         Msg(12, media=MessageMediaType.PHOTO, gid="g1", age=0))
    assert run(eng.sync_source(SRC)) == 0
    assert eng.user.calls == [] and eng.sources[SRC]["last_id"] == 10     # retried later


def test_protected_channel_falls_back_to_bot_upload():
    eng = make()
    feed(eng, Msg(11, media=MessageMediaType.PHOTO, caption="cap",
                  fail=ChatForwardsRestricted(), calls=[]))
    assert run(eng.sync_source(SRC)) == 1
    assert eng.bot.sent == [("photo", "cap")]
    assert SRC in eng._restricted
    assert not os.path.isdir(settings.TMP_DIR) or os.listdir(settings.TMP_DIR) == []   # cleaned up


def test_bot_upload_mode_text_and_album():
    eng = make(copy_ok=False)
    feed(eng, Msg(11, text="hello"),
         Msg(12, media=MessageMediaType.PHOTO, gid="g", caption="c"),
         Msg(13, media=MessageMediaType.PHOTO, gid="g"))
    # album parts need a video/photo etc. attribute set for _send_album
    for m in eng.user.history[SRC][1:]:
        m.photo = NS()
    assert run(eng.sync_source(SRC)) == 2
    assert eng.bot.sent[0] == ("text", "hello") and eng.bot.sent[1] == ("group", 2)


def test_failing_post_is_retried_then_skipped_without_blocking():
    eng = make()
    feed(eng, Msg(11, text="bad", fail=RuntimeError("boom"), calls=[]), Msg(12, text="good"))
    for _ in range(3):
        run(eng.sync_source(SRC))
    assert eng.stats["skipped"] == 1 and eng.stats["errors"] == 3
    assert ("copy", DEST, 12) in eng.user.calls and eng.sources[SRC]["last_id"] == 12


def test_flood_wait_retries_without_losing_post(monkeypatch):
    eng = make()
    async def no_sleep(_): pass
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    feed(eng, Msg(11, text="x", fail=FloodWait(value=2), calls=[]))
    assert run(eng.sync_source(SRC)) == 0
    assert eng.sources[SRC]["last_id"] == 10 and eng.stats["errors"] == 0


def test_paused_posts_nothing():
    eng = make(paused=True)
    feed(eng, Msg(11, text="a"))
    assert run(eng.sync_source(SRC)) == 0 and eng.user.calls == []


def test_catchup_limit():
    eng = make()
    feed(eng, *[Msg(i, text=str(i)) for i in range(11, 11 + settings.CATCHUP_LIMIT + 10)])
    run(eng.sync_source(SRC))
    assert len(eng.user.calls) == settings.CATCHUP_LIMIT


def test_live_updates_are_debounced(monkeypatch):
    import autopost.engine as engine_mod
    monkeypatch.setattr(engine_mod, "WAKE_DELAY", 0)
    eng = make()
    feed(eng, Msg(11, text="a"))

    async def go():
        m = NS(chat=NS(id=SRC))
        for _ in range(5):                      # 5 updates -> one sync
            await eng._on_live_message(None, m)
        await asyncio.sleep(0.2)
    run(go())
    assert eng.user.calls == [("copy", DEST, 11)]


def test_commands_resolve_and_guard():
    eng = make()
    chan = NS(id=-1002222222222, type=ChatType.CHANNEL, title="News", username="news")
    eng.user.history[chan.id] = [Msg(77, chat=chan.id, text="old")]

    async def get_chat(t): return chan
    async def get_member(c, me): return NS()
    eng.user.get_chat, eng.user.get_chat_member = get_chat, get_member

    doc, created = run(eng.add_source("@news", by=1))
    assert created and doc["last_id"] == 77                 # starts from "now"
    assert run(eng.add_source("@news", by=1))[1] is False   # no duplicates
    assert run(eng.remove_source("@news"))["_id"] == chan.id
    with pytest.raises(AutoPostError):
        run(eng.remove_source("@news"))

    chan.id = DEST                                          # our own channel: refused (loop guard)
    with pytest.raises(AutoPostError):
        run(eng.add_source("@news", by=1))
    chan.id, chan.type = -1003333333333, ChatType.SUPERGROUP
    with pytest.raises(AutoPostError):
        run(eng.add_source("@news", by=1))
    with pytest.raises(AutoPostError):
        run(eng.add_source("not a channel!!", by=1))


# ----------------------------- start-up ---------------------------------- #

def test_idle_without_session(monkeypatch):
    monkeypatch.setattr(settings, "SESSION_STRING", "")
    eng = AutoPoster(FakeBot(), store=FakeStore())
    run(eng.start())
    assert not eng.running and not eng.configured
    assert "OFF" in eng.status_text()


def test_start_wires_everything(monkeypatch):
    import autopost.engine as engine_mod
    from pyrogram.enums import ChatMemberStatus

    class FakeClient(FakeUser):
        handlers = []
        def __init__(self, *a, **kw):
            super().__init__(); self.kw = kw; self.stopped = False
        async def start(self): pass
        async def stop(self): self.stopped = True
        async def get_me(self): return NS(first_name="Watcher")
        async def get_dialogs(self):
            for i in range(3): yield i
        async def get_chat_member(self, chat, me):
            return NS(status=ChatMemberStatus.ADMINISTRATOR, privileges=NS(can_post_messages=True))
        def add_handler(self, h): FakeClient.handlers.append(h)

    monkeypatch.setattr(engine_mod, "Client", FakeClient)
    monkeypatch.setattr(settings, "SESSION_STRING", "abc")
    monkeypatch.setattr(settings, "SOURCES", [])

    async def go():
        eng = AutoPoster(FakeBot(), store=FakeStore())
        eng.store.docs[SRC] = {"_id": SRC, "title": "S", "username": None, "last_id": 5, "posted": 0}
        await eng.start()
        assert eng.running and eng.copy_ok and SRC in eng.sources
        assert FakeClient.handlers and "Watcher" in eng.status_text()
        assert eng.user.kw["in_memory"] is True and eng.user.kw["session_string"] == "abc"
        await eng.set_paused(True)
        assert eng.store.paused and "PAUSED" in eng.status_text()
        user = eng.user
        await eng.stop()
        assert user.stopped and not eng.running
    run(go())


def test_bad_session_never_crashes_the_bot(monkeypatch):
    import autopost.engine as engine_mod

    class Broken:
        def __init__(self, *a, **kw): pass
        async def start(self): raise RuntimeError("AUTH_KEY_UNREGISTERED")
        async def stop(self): pass

    monkeypatch.setattr(engine_mod, "Client", Broken)
    monkeypatch.setattr(settings, "SESSION_STRING", "bad")
    eng = AutoPoster(FakeBot(), store=FakeStore())
    run(eng.start())                      # must not raise
    assert not eng.running and "AUTH_KEY" in eng.status_text()
