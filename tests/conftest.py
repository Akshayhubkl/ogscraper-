import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("TG_BOT_TOKEN", "123:test")
os.environ.setdefault("DATABASE_URL", "mongodb://localhost:27017")  # never connected in tests

# pyromod / motor grab the current event loop when imported / created (the real
# bot always has one because Pyrogram starts first); give the tests one too.
import asyncio

asyncio.set_event_loop(asyncio.new_event_loop())
import pyromod.listen  # noqa: E402,F401
