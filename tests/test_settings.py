"""Offline tests: live settings (/settings, /set), their storage, and the
public-channel link post of the auto-poster. No Telegram, no MongoDB."""
import asyncio
from types import SimpleNamespace as NS

import pytest
from pyrogram.enums import MessageMediaType

import runtime_settings as rs
from autopost import settings as ap_settings
from autopost.engine import AutoPostError
from credit_system import settings as cs

from test_autopost import FakeBot as _FakeBot, Msg, SRC, feed, make  # noqa: E402


def run(coro):
    return asyncio.run(coro)


# ----------------------------- fakes ------------------------------------- #

class FakeCol:
    """Just enough of a Motor collection for runtime_settings."""

    def __init__(self):
        self.doc = None

    async def find_one(self, query):
        return self.doc

    async def update_one(self, query, update, upsert=False):
        self.doc = self.doc or {"_id": query["_id"]}
        values = self.doc.setdefault("values", {})
        for path, value in update.get("$set", {}).items():
            if path.startswith("values."):
                values[path[len("values."):]] = value
        for path in update.get("$unset", {}):
            values.pop(path[len("values."):], None)


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    """Every test starts from the defaults and leaves nothing behind."""
    col = FakeCol()
    monkeypatch.setattr(rs, "_col", lambda: col)
    yield col
    for key, spec in rs.SPECS.items():
        setattr(spec.module, spec.attr, rs.DEFAULTS[key])


# ----------------------------- storage ----------------------------------- #

def test_change_is_applied_instantly_and_saved(clean_state):
    run(rs.set_value("FREE_CREDITS", 9))
    assert cs.FREE_CREDITS == 9 and rs.get("FREE_CREDITS") == 9
    assert clean_state.doc["values"]["FREE_CREDITS"] == 9
    assert rs.is_changed("FREE_CREDITS")


def test_reset_brings_back_the_default(clean_state):
    run(rs.set_value("REFERRAL_BONUS", 11))
    run(rs.reset("REFERRAL_BONUS"))
    assert cs.REFERRAL_BONUS == rs.DEFAULTS["REFERRAL_BONUS"]
    assert "REFERRAL_BONUS" not in clean_state.doc["values"]
    assert not rs.is_changed("REFERRAL_BONUS")


def test_saved_values_come_back_after_a_restart(clean_state):
    run(rs.set_value("PAYMENT_PACKAGES", rs.parse(rs.SPECS["PAYMENT_PACKAGES"], "5:6,20:30")))
    run(rs.set_value("UPI_ID", "shop@upi"))
    run(rs.set_value("CREDITS_ENABLED", False))
    run(rs.set_value("PUBLIC_CHANNEL", -1001234567890))
    # "restart": the module goes back to env defaults, then load() runs
    for key, spec in rs.SPECS.items():
        setattr(spec.module, spec.attr, rs.DEFAULTS[key])
    assert cs.UPI_ID == "" and cs.CREDITS_ENABLED is True
    assert run(rs.load()) == 4
    assert cs.PAYMENT_PACKAGES == [(5.0, 6), (20.0, 30)]
    assert cs.UPI_ID == "shop@upi" and cs.CREDITS_ENABLED is False
    assert ap_settings.PUBLIC_CHANNEL == -1001234567890
    assert cs.payments_available()      # a new UPI ID switches payments on, live


def test_bad_or_unknown_saved_data_is_ignored(clean_state):
    clean_state.doc = {"_id": rs.DOC_ID, "values": {
        "FREE_CREDITS": "banana", "NOT_A_SETTING": 1, "CREDITS_ENABLED": "yes",
        "POLL_SECONDS": 9999, "UPI_ID": "not-an-upi"}}
    assert run(rs.load()) == 0
    assert cs.FREE_CREDITS == rs.DEFAULTS["FREE_CREDITS"]
    assert ap_settings.POLL_SECONDS == rs.DEFAULTS["POLL_SECONDS"]


def test_clearing_the_upi_id_turns_payments_off(clean_state):
    run(rs.set_value("UPI_ID", "shop@upi"))
    assert cs.payments_available()
    run(rs.set_value("UPI_ID", rs.parse(rs.SPECS["UPI_ID"], "-")))
    assert cs.UPI_ID == "" and not cs.payments_available()
    assert run(rs.load()) == 1 and cs.UPI_ID == ""      # "empty" survives a restart too


# ----------------------------- parsing ----------------------------------- #

@pytest.mark.parametrize("key,raw", [
    ("FREE_CREDITS", "abc"), ("FREE_CREDITS", "-1"), ("CREDIT_COST_PER_ACCESS", "0"),
    ("POLL_SECONDS", "5"), ("POLL_SECONDS", "60"), ("CREDITS_ENABLED", "maybe"),
    ("UPI_ID", "nope"), ("PAYMENT_PACKAGES", "10-10"), ("PAYMENT_PACKAGES", "0:5"),
    ("PAYMENT_PACKAGES", ",".join(["1:1"] * 9)), ("PUBLIC_CHANNEL", "12345"),
    ("NO_CREDITS_TEXT", "hi {oops}"), ("PAYMENT_SUPPORT", ""),
])
def test_bad_input_is_rejected_with_a_message(key, raw):
    with pytest.raises(ValueError) as err:
        rs.parse(rs.SPECS[key], raw)
    assert str(err.value)


@pytest.mark.parametrize("key,raw,expected", [
    ("FREE_CREDITS", " 12 ", 12), ("CREDITS_ENABLED", "OFF", False),
    ("CREDITS_ENABLED", "Yes", True), ("PUBLIC_CHANNEL", "0", 0),
    ("PUBLIC_CHANNEL", "-1002324804439", -1002324804439),
    ("PAYMENT_PACKAGES", "10:10, 25.5:30", [(10.0, 10), (25.5, 30)]),
    ("PAYMENT_SUPPORT", "-", ""), ("NO_CREDITS_TEXT", "Need {cost}, have {balance}. {hint}",
                                   "Need {cost}, have {balance}. {hint}"),
])
def test_good_input_is_understood(key, raw, expected):
    assert rs.parse(rs.SPECS[key], raw) == expected


def test_every_setting_has_a_default_and_a_screen_text():
    for spec in rs.SPECS.values():
        assert rs.show(spec) and rs.show_full(spec) is not None
        assert spec.group in dict(rs.GROUPS)
        assert len(f"st:k:{spec.key}") <= 64          # Telegram callback_data limit


# ----------------------------- the panel --------------------------------- #

class Query:
    def __init__(self, data, admin=1):
        self.data, self.from_user = data, NS(id=admin)
        self.message = NS(edited=None, deleted=False)
        self.answers = []

        async def edit_text(text, reply_markup=None, **kw):
            self.message.edited = (text, reply_markup)

        async def delete():
            self.message.deleted = True
        self.message.edit_text, self.message.delete = edit_text, delete

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


class Message:
    def __init__(self, text, admin=1):
        self.text, self.from_user = text, NS(id=admin)
        self.replies, self.stopped = [], False

    async def reply_text(self, text, **kw):
        self.replies.append((text, kw.get("reply_markup")))

    def stop_propagation(self):
        self.stopped = True


def _buttons(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row]


@pytest.fixture
def panel():
    from plugins import settings_panel
    settings_panel._PENDING.clear()
    yield settings_panel
    settings_panel._PENDING.clear()


def test_panel_menus_open_and_all_buttons_fit(panel):
    q = Query("st:h")
    run(panel.panel_buttons(None, q))
    assert _buttons(q.message.edited[1]) == ["st:g:credits", "st:g:referral", "st:g:payment",
                                              "st:g:autopost", "st:x"]
    for gid, _ in rs.GROUPS:
        q = Query(f"st:g:{gid}")
        run(panel.panel_buttons(None, q))
        for data in _buttons(q.message.edited[1]):
            assert len(data) <= 64


def test_toggle_button_flips_the_credit_system(panel):
    q = Query("st:t:CREDITS_ENABLED")
    run(panel.panel_buttons(None, q))
    assert cs.CREDITS_ENABLED is False
    assert "Saved" in q.message.edited[0]
    assert "st:r:CREDITS_ENABLED" in _buttons(q.message.edited[1])    # reset is now offered
    run(panel.panel_buttons(None, Query("st:r:CREDITS_ENABLED")))
    assert cs.CREDITS_ENABLED is True


def test_change_flow_with_a_typo_then_the_right_value(panel):
    run(panel.panel_buttons(None, Query("st:e:REFERRAL_BONUS")))
    assert panel._PENDING[1][0] == "REFERRAL_BONUS"

    wrong = Message("lots")
    assert run(panel._is_editing(None, None, wrong))
    run(panel.receive_value(None, wrong))
    assert "whole number" in wrong.replies[0][0] and wrong.stopped
    assert 1 in panel._PENDING and cs.REFERRAL_BONUS == rs.DEFAULTS["REFERRAL_BONUS"]

    right = Message("7")
    run(panel.receive_value(None, right))
    assert cs.REFERRAL_BONUS == 7 and 1 not in panel._PENDING
    assert "Saved" in right.replies[0][0] and right.stopped


def test_commands_and_other_chats_are_not_taken_as_values(panel):
    run(panel.panel_buttons(None, Query("st:e:FREE_CREDITS")))
    assert not run(panel._is_editing(None, None, Message("/credits")))
    assert not run(panel._is_editing(None, None, Message("5", admin=2)))   # another admin
    cancel = Message("/cancel")
    run(panel.cancel_command(None, cancel))
    assert cancel.stopped and 1 not in panel._PENDING
    again = Message("/cancel")                       # nothing pending: still must not leak
    run(panel.cancel_command(None, again))
    assert again.stopped and "Nothing" in again.replies[0][0]


def test_set_command(panel):
    ok = Message("/set daily_credits 4")
    run(panel.set_command(None, ok))
    assert cs.DAILY_CREDITS == 4 and "now" in ok.replies[0][0] and ok.stopped

    bad = Message("/set DAILY_CREDITS lots")
    run(panel.set_command(None, bad))
    assert "❌" in bad.replies[0][0] and cs.DAILY_CREDITS == 4

    usage = Message("/set")
    run(panel.set_command(None, usage))
    assert "Usage" in usage.replies[0][0] and "UPI_ID" in usage.replies[0][0]


def test_public_channel_is_checked_against_telegram(panel):
    class Bot:
        async def get_chat(self, cid):
            return NS(title="Public")

        async def get_chat_member(self, cid, me):
            from pyrogram.enums import ChatMemberStatus
            return NS(status=ChatMemberStatus.MEMBER, privileges=None)

    msg = Message("/set PUBLIC_CHANNEL -1001234567890")
    run(panel.set_command(Bot(), msg))
    assert "admin" in msg.replies[0][0] and ap_settings.PUBLIC_CHANNEL == 0

    own = Message(f"/set PUBLIC_CHANNEL {rs.CHANNEL_ID}")
    run(panel.set_command(Bot(), own))
    assert "DB channel" in own.replies[0][0]


# ----------------------------- public channel ---------------------------- #

PUBLIC = -1009999999999


class PublicBot(_FakeBot):
    def __init__(self):
        super().__init__()
        self.public = []

    async def copy_message(self, chat, src, mid, reply_markup=None, **kw):
        self.public.append(("copy", chat, src, mid, reply_markup))

    async def copy_media_group(self, chat, src, mid, **kw):
        self.public.append(("album", chat, src, mid))

    async def send_message(self, chat, text, reply_markup=None, **kw):
        self.public.append(("text", chat, text, reply_markup))
        return await super().send_message(chat, text, **kw)


def _url(markup):
    return markup.inline_keyboard[0][0].url


def test_single_post_gets_a_public_copy_with_a_working_link(monkeypatch):
    monkeypatch.setattr(ap_settings, "PUBLIC_CHANNEL", PUBLIC)
    eng = make()
    eng.bot = PublicBot()
    feed(eng, Msg(11, text="hello"))
    assert run(eng.sync_source(SRC)) == 1
    kind, chat, src, mid, markup = eng.bot.public[0]
    assert (kind, chat, src, mid) == ("copy", PUBLIC, eng.dest, 11)
    assert _url(markup).startswith("https://t.me/kuchu_bot?start=")

    from helper_func import decode
    code = _url(markup).split("start=")[1]
    assert run(decode(code)) == f"get-{11 * abs(eng.bot.db_channel.id)}"   # what start.py expects


def test_album_gets_one_album_and_one_range_link(monkeypatch):
    monkeypatch.setattr(ap_settings, "PUBLIC_CHANNEL", PUBLIC)
    eng = make(copy_ok=False)           # bot-upload path: ids come from the bot's own messages
    eng.bot = PublicBot()
    feed(eng, *[Msg(11 + i, media=MessageMediaType.PHOTO, gid="g") for i in range(3)])
    assert run(eng.sync_source(SRC)) == 1
    assert eng.bot.public[0][:3] == ("album", PUBLIC, eng.dest)
    kind, chat, text, markup = eng.bot.public[1]
    assert kind == "text" and "3 files" in text

    from helper_func import decode
    first, last = (run(decode(_url(markup).split("start=")[1]))).split("-")[1:]
    assert int(last) // abs(eng.bot.db_channel.id) - int(first) // abs(eng.bot.db_channel.id) == 2


def test_public_failure_never_reposts_or_blocks(monkeypatch):
    monkeypatch.setattr(ap_settings, "PUBLIC_CHANNEL", PUBLIC)
    eng = make()
    eng.bot = PublicBot()

    async def broken(*a, **k):
        raise RuntimeError("bot was kicked from the public channel")
    eng.bot.copy_message = broken
    feed(eng, Msg(11, text="a"), Msg(12, text="b"))
    assert run(eng.sync_source(SRC)) == 2
    assert eng.user.calls == [("copy", eng.dest, 11), ("copy", eng.dest, 12)]    # each once
    assert eng.sources[SRC]["last_id"] == 12 and eng.stats["errors"] == 2
    assert "public post" in eng.stats["last_error"]


def test_public_channel_off_means_nothing_extra(monkeypatch):
    monkeypatch.setattr(ap_settings, "PUBLIC_CHANNEL", 0)
    eng = make()
    eng.bot = PublicBot()
    feed(eng, Msg(11, text="a"))
    assert run(eng.sync_source(SRC)) == 1 and eng.bot.public == []


def test_public_channel_cannot_be_a_target(monkeypatch):
    monkeypatch.setattr(ap_settings, "PUBLIC_CHANNEL", PUBLIC)
    eng = make()

    async def resolve(ref):
        from pyrogram.enums import ChatType
        return NS(id=PUBLIC, type=ChatType.CHANNEL)
    eng._resolve = resolve
    with pytest.raises(AutoPostError):
        run(eng.add_source("@public", 1))


# ----------------------------- end to end -------------------------------- #

def test_a_panel_change_really_changes_what_users_experience(panel):
    """The values the rest of the bot reads change the moment the admin saves."""
    from plugins import credit_handlers

    class Boom:
        def __getattr__(self, name):
            raise AssertionError("the credit gate must not touch the database when credits are off")

    run(panel.panel_buttons(None, Query("st:t:CREDITS_ENABLED")))      # admin switches credits off
    msg = NS(from_user=NS(id=555), command=["start", "x"])
    assert run(credit_handlers.credit_gate(Boom(), msg)) is None       # returns: link is free

    run(panel.panel_buttons(None, Query("st:t:CREDITS_ENABLED")))      # ... and on again
    assert cs.CREDITS_ENABLED is True

    run(rs.set_value("REFERRAL_BONUS", 8))
    run(rs.set_value("DAILY_CREDITS", 3))
    hint = credit_handlers._hint()
    assert "<code>8</code>" in hint and "<code>3</code>" in hint       # texts follow the new numbers
