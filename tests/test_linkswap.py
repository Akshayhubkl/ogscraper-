"""Offline tests for link-swap (no Telegram, no MongoDB)."""
import asyncio
from types import SimpleNamespace as NS

import pytest
from pyrogram.enums import MessageMediaType

from autopost.engine import AutoPoster, AutoPostError
from linkswap import engine as ls_engine, settings as ls_settings
from linkswap.engine import LinkSwapper

DB = -1001234567890


def run(coro):
    return asyncio.run(coro)


class FakeStore:
    def __init__(self, allowed=("goodbot",)):
        self.allowed, self.done, self.enabled = set(allowed), {}, True

    async def is_allowed(self, name): return name.lower() in self.allowed
    async def get_done(self, key): return self.done.get(key)
    async def save_done(self, key, url, ids): self.done[key] = {"new_url": url, "ids": ids}
    async def list_bots(self): return sorted(self.allowed)
    async def get_enabled(self): return self.enabled
    async def set_enabled(self, v): self.enabled = v


class M:
    def __init__(self, mid, media=None, text=None, caption=None, buttons=None):
        self.id, self.media, self.outgoing = mid, media, False
        self.text = NS(html=text) if text else None
        self.caption = NS(html=caption) if caption else None
        self.media_group_id = None
        self.reply_markup = NS(inline_keyboard=[[NS(text=t, url=u) for t, u in buttons]]) if buttons else None


class FakeUser:
    def __init__(self, replies): self.replies, self.sent, self.chat = replies, [], []

    async def send_message(self, bot, text):
        self.sent.append((bot, text))
        self.chat = list(self.replies)
        return NS(id=1000)

    async def get_chat_history(self, bot, limit=0):
        for m in reversed(self.chat):
            yield m


class FakeBot:
    username = "kuchu_bot"
    def __init__(self): self.edits, self.deleted = [], []
    async def edit_message_text(self, dest, mid, text, **kw): self.edits.append(("text", mid, text, kw))
    async def edit_message_caption(self, dest, mid, cap, **kw): self.edits.append(("cap", mid, cap, kw))
    async def delete_messages(self, dest, ids): self.deleted.append(list(ids))


class FakePoster:
    def __init__(self, replies, first_id=500, fail=False):
        self.user, self.bot, self.dest, self.running = FakeUser(replies), FakeBot(), ls_engine.CHANNEL_ID, True
        self._dest_lock, self.next, self.fail, self.posted = asyncio.Lock(), first_id, fail, 0

    _units = staticmethod(AutoPoster._units)

    async def _post_unlocked(self, unit):
        if self.fail:
            raise RuntimeError("boom")
        self.posted += len(unit)
        out = [NS(id=self.next + i) for i in range(len(unit))]
        self.next += len(unit)
        return out

    async def _link(self, a, b=None):
        return f"https://t.me/kuchu_bot?start=ours-{a}" + (f"-{b}" if b else "")


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(ls_engine, "_POLL", 0.01)
    monkeypatch.setattr(ls_settings, "QUIET_SECONDS", 0.03)
    monkeypatch.setattr(ls_settings, "FIRST_WAIT", 0.05)
    monkeypatch.setattr(ls_settings, "MAX_WAIT", 0.5)
    monkeypatch.setattr(ls_settings, "ENABLED", True)
    monkeypatch.setattr(ls_settings, "COOLDOWN", 0)
    monkeypatch.setattr(ls_settings, "RETRY_DELAY", 0)
    monkeypatch.setattr(ls_settings, "RETRIES", 1)
    monkeypatch.setattr(ls_settings, "ON_FAIL", "skip")


def files(n):
    return [M(1001 + i, media=MessageMediaType.DOCUMENT) for i in range(n)]


def make(replies, **kw):
    poster = FakePoster(replies, **kw)
    return LinkSwapper(poster, store=FakeStore()), poster


LINK = "https://t.me/GoodBot?start=abc123"


def test_approved_link_is_swapped_and_cached():
    sw, poster = make(files(1) + [M(1002, text="here you go")])
    unit = [M(7, text=f'Get it: <a href="{LINK}">here</a>')]
    swaps = run(sw.resolve(unit))
    assert swaps == {("goodbot", "abc123"): "https://t.me/kuchu_bot?start=ours-500"}
    assert poster.user.sent == [("goodbot", "/start abc123")] and poster.posted == 1
    run(sw.resolve(unit))                                   # second time: cache, no new request
    assert len(poster.user.sent) == 1


def test_several_files_make_one_range_link():
    sw, _ = make(files(3))
    swaps = run(sw.resolve([M(7, text=LINK)]))
    assert list(swaps.values()) == ["https://t.me/kuchu_bot?start=ours-500-502"]


def test_unapproved_bot_is_untouched():
    sw, poster = make(files(1))
    assert run(sw.resolve([M(7, text="https://t.me/OtherBot?start=zzz")])) == {}
    assert poster.user.sent == []


def test_off_by_default_does_nothing(monkeypatch):
    sw, poster = make(files(1))
    sw._enabled = False
    assert run(sw.resolve([M(7, text=LINK)])) == {} and poster.user.sent == []


def test_no_files_blocks_the_post_by_default():
    sw, _ = make([M(1001, text="please join our channel first")])
    with pytest.raises(AutoPostError):
        run(sw.resolve([M(7, text=LINK)]))


def test_keep_mode_publishes_original_when_swap_fails(monkeypatch):
    monkeypatch.setattr(ls_settings, "ON_FAIL", "keep")
    sw, _ = make([])
    assert run(sw.resolve([M(7, text=LINK)])) == {}


def test_store_failure_raises_and_cleans_up():
    sw, poster = make(files(2), fail=True)
    with pytest.raises(AutoPostError):
        run(sw.resolve([M(7, text=LINK)]))


def test_non_consecutive_ids_are_rolled_back():
    sw, poster = make(files(2))
    with pytest.raises(AutoPostError):
        run(sw._build_link([500, 502]))
    assert poster.bot.deleted == [[500, 502]]


def test_rewrite_replaces_text_caption_and_buttons():
    sw, poster = make([])
    swaps = {("goodbot", "abc123"): "https://t.me/kuchu_bot?start=NEW"}
    unit = [M(7, text=f'<a href="{LINK}">x</a>'),
            M(8, media=MessageMediaType.PHOTO, caption=f"get {LINK}", buttons=[("Open", LINK)])]
    run(sw.rewrite(unit, [NS(id=900), NS(id=901)], swaps))
    (k1, i1, t1, _), (k2, i2, t2, kw2) = poster.bot.edits
    assert (k1, i1, k2, i2) == ("text", 900, "cap", 901)
    assert "GoodBot" not in t1 and "start=NEW" in t1 and "start=NEW" in t2
    urls = [b.url for row in kw2["reply_markup"].inline_keyboard for b in row]
    assert urls[0] == "https://t.me/kuchu_bot?start=NEW"


def test_failed_rewrite_removes_published_copies():
    sw, poster = make([])
    async def boom(*a, **k): raise RuntimeError("no rights")
    poster.bot.edit_message_text = boom
    with pytest.raises(AutoPostError):
        run(sw.rewrite([M(7, text=LINK)], [NS(id=900)], {("goodbot", "abc123"): "https://t.me/kuchu_bot?start=N"}))
    assert poster.bot.deleted == [[900]]


# ---------------------------------------------------------------------- #
# parallel / multi-account behaviour
# ---------------------------------------------------------------------- #

class SlowUser(FakeUser):
    """Answers with one file per bot; remembers how many requests ran at once."""
    running = peak = 0

    def __init__(self):
        super().__init__([])
        self.by_bot = {}

    async def send_message(self, bot, text):
        SlowUser.running += 1
        SlowUser.peak = max(SlowUser.peak, SlowUser.running)
        self.sent.append((bot, text))
        self.by_bot[bot] = [M(1001, media=MessageMediaType.DOCUMENT)]
        await asyncio.sleep(0.1)
        SlowUser.running -= 1
        return NS(id=1000)

    async def get_chat_history(self, bot, limit=0):
        for m in self.by_bot.get(bot, []):
            yield m


def make_multi(allowed):
    poster = FakePoster([])
    poster.user = SlowUser()
    return LinkSwapper(poster, store=FakeStore(allowed=allowed)), poster


def test_different_bots_run_in_parallel():
    SlowUser.running = SlowUser.peak = 0
    sw, poster = make_multi(["aaabot", "bbbbot", "cccbot"])
    unit = [M(7, text="https://t.me/AaaBot?start=1 https://t.me/BbbBot?start=2 https://t.me/CccBot?start=3")]
    swaps = run(sw.resolve(unit))
    assert len(swaps) == 3 and len(set(swaps.values())) == 3
    assert SlowUser.peak >= 2                      # requests overlapped
    assert sw.stats["swapped"] == 3


def test_same_bot_is_never_hit_twice_at_once():
    SlowUser.running = SlowUser.peak = 0
    sw, _ = make_multi(["aaabot"])
    unit = [M(7, text="https://t.me/AaaBot?start=1 https://t.me/AaaBot?start=2")]
    run(sw.resolve(unit))
    assert SlowUser.peak == 1


def test_same_link_from_two_posts_is_fetched_once():
    sw, poster = make_multi(["aaabot"])

    async def both():
        return await asyncio.gather(sw.swap_link("aaabot", "x"), sw.swap_link("aaabot", "x"))

    a, b = run(both())
    assert a == b and len(poster.user.sent) == 1


def test_failed_link_is_parked_not_hammered():
    sw, poster = make([M(1001, text="join first")])
    for _ in range(2):
        with pytest.raises(AutoPostError):
            run(sw.swap_link("goodbot", "abc123"))
    # 1st call: 1 try + 1 retry = 2 requests; the 2nd call is refused without any request
    assert len(poster.user.sent) == 2


def test_pool_prefers_idle_account_and_rests_flooded_one():
    from linkswap.pool import Helper, HelperPool

    async def go():
        pool = HelperPool(interval=0)
        a, b = Helper(object(), "a", primary=True), Helper(object(), "b")
        pool.add(a); pool.add(b)
        pool.penalize(a, 30)
        async with pool.acquire() as h:
            assert h is b                           # a is resting
        async with pool.acquire() as h1, pool.acquire() as h2:
            assert {h1.name, h2.name} == {"b", "a"} or h1 is h2

    run(go())


def test_wants_only_for_approved_links_and_when_on():
    sw, _ = make([])
    assert run(sw.wants(M(7, text=LINK))) is True
    assert run(sw.wants(M(7, text="https://t.me/OtherBot?start=z"))) is False
    sw._enabled = False
    assert run(sw.wants(M(7, text=LINK))) is False
