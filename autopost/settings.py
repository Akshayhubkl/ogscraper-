"""Auto-post settings. Everything comes from environment variables, so no
existing file has to be edited (same style as credit_system/settings.py)."""
import os
import re

from config import CHANNEL_ID


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


# Master switch. The system also stays off until a session string is set.
ENABLED = _bool("AUTOPOST_ENABLED", True)

# Pyrogram *string session* of the account that watches the target channels.
# A normal bot cannot read channels it does not own, so a user account is
# needed. Create one with:  python3 generate_session.py
SESSION_STRING = (
    os.environ.get("AUTOPOST_SESSION") or os.environ.get("SESSION_STRING") or ""
).strip()

# Optional starting list of target channels (usernames, links or -100 ids),
# separated by commas or spaces. More can be added later with /addsource.
SOURCES = [s for s in re.split(r"[,\s]+", os.environ.get("AUTOPOST_SOURCES", "")) if s]

# Channel the posts are copied INTO ("our channel"). Defaults to the bot's
# DB channel (CHANNEL_ID), where every post also gets its "Share URL" button.
DEST = _int("AUTOPOST_DEST", CHANNEL_ID)

# OPTIONAL public channel (the one your audience sees). When set, every
# mirrored post is stored in DEST (the bot's DB channel, which is what makes
# the share link work) and then ALSO posted here with a "Get File" button that
# opens the bot link. 0 = off. Editable at runtime with /settings.
PUBLIC_CHANNEL = _int("AUTOPOST_PUBLIC_CHANNEL", 0)

# Text of that button.
PUBLIC_BUTTON_TEXT = os.environ.get("AUTOPOST_PUBLIC_BUTTON_TEXT", "📥 Get File").strip() or "📥 Get File"

# How often every target channel is re-checked. New posts are normally picked
# up in ~3 seconds by live updates; this is the safety net that guarantees a
# post is never later than about this many seconds (kept well under 1 minute).
POLL_SECONDS = min(50, max(10, _int("AUTOPOST_POLL_SECONDS", 20)))

# After downtime, at most this many missed posts per channel are posted.
CATCHUP_LIMIT = max(1, _int("AUTOPOST_CATCHUP_LIMIT", 20))

# Normally the user account copies posts straight into DEST (instant, any
# file size) when it is an admin there, and the bot uploads them otherwise.
# Set True to always let the BOT upload (downloads each file first).
FORCE_BOT_UPLOAD = _bool("AUTOPOST_FORCE_BOT_UPLOAD", False)

# Largest file the bot-upload path will download (MB).
MAX_FILE_MB = max(1, _int("AUTOPOST_MAX_FILE_MB", 1900))

# Temporary folder used by the bot-upload path (emptied after every post).
TMP_DIR = os.environ.get("AUTOPOST_TMP_DIR", "autopost_tmp")

# MongoDB collection names (same database as the rest of the bot).
SOURCES_COLLECTION = os.environ.get("AUTOPOST_SOURCES_COLLECTION", "autopost_sources")
CONFIG_COLLECTION = os.environ.get("AUTOPOST_CONFIG_COLLECTION", "autopost_config")
