"""Auto-post add-on: mirrors new posts of target channels into our channel.

Everything here is additive. bot.py starts it with two optional hook lines;
the admin commands live in plugins/autopost_handlers.py.
"""
from .engine import AutoPoster

_engine = None


def get_engine():
    """The running AutoPoster, or None if it was never started."""
    return _engine


async def start_autopost(bot) -> None:
    global _engine
    _engine = AutoPoster(bot)
    await _engine.start()


async def stop_autopost() -> None:
    if _engine is not None:
        await _engine.stop()
