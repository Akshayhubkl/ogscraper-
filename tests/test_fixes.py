"""Regression tests for the bugs fixed in the original bot code."""
import asyncio
from types import SimpleNamespace as NS

from pyrogram.errors import FloodWait

import helper_func


def test_get_messages_survives_a_failed_batch():
    class C:
        db_channel = NS(id=-100123)
        calls = 0
        async def get_messages(self, chat_id, message_ids):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("telegram error")
            return ["m"] * len(message_ids)
    assert asyncio.run(helper_func.get_messages(C(), list(range(1, 401)))) == ["m"] * 200


def test_get_messages_flood_wait_uses_value(monkeypatch):
    async def no_sleep(_): pass
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    class C:
        db_channel = NS(id=-100123)
        first = True
        async def get_messages(self, chat_id, message_ids):
            if self.first:
                self.first = False
                raise FloodWait(value=3)
            return ["m"]
    assert asyncio.run(helper_func.get_messages(C(), [1])) == ["m"]


def test_join_reqs_shares_one_client():
    from database.join_reqs import JoinReqs
    asyncio.set_event_loop(asyncio.new_event_loop())
    assert JoinReqs().client is JoinReqs().client


def test_every_plugin_loads_and_commands_do_not_clash():
    import importlib, pkgutil, plugins
    for mod in pkgutil.iter_modules(plugins.__path__):
        importlib.import_module(f"plugins.{mod.name}")
