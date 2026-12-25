"""Link-swap settings (environment variables, same style as autopost/settings.py)."""
import os


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


# Master switch. OFF until an admin turns it on (env or /linkswap on).
ENABLED = _bool("LINKSWAP_ENABLED", False)

# What to do when a link to an approved bot cannot be swapped:
#   "skip" -> the post is NOT published (retried, then skipped). Default, so a
#             foreign link is never published by accident.
#   "keep" -> the post is published with the original link.
ON_FAIL = os.environ.get("LINKSWAP_ON_FAIL", "skip").strip().lower()
if ON_FAIL not in ("skip", "keep"):
    ON_FAIL = "skip"

# Seconds to wait for the bot's first reply, for the files to stop arriving,
# and as an absolute limit per link.
FIRST_WAIT = max(5, _int("LINKSWAP_FIRST_WAIT", 20))
QUIET_SECONDS = max(2, _int("LINKSWAP_QUIET_SECONDS", 8))
MAX_WAIT = max(15, _int("LINKSWAP_MAX_WAIT", 180))

# Pause between two /start requests to other bots (keeps the helper account safe).
COOLDOWN = max(0, _int("LINKSWAP_COOLDOWN", 5))

# Most files taken from one link.
MAX_FILES = max(1, _int("LINKSWAP_MAX_FILES", 50))

# --- running many swaps at once ------------------------------------------- #
# How many links are fetched in parallel (different bots at the same time).
CONCURRENCY = max(1, _int("LINKSWAP_CONCURRENCY", 3))

# Extra helper accounts (session strings, separated by comma/space/newline).
# Every account is a member of the pool; the primary AUTOPOST_SESSION is always in it.
SESSIONS = [x for x in os.environ.get("LINKSWAP_SESSIONS", "").replace(",", " ").split() if x]

# Requests one helper account may run at the same time.
PER_ACCOUNT = max(1, _int("LINKSWAP_PER_ACCOUNT", 2))

# Extra tries when a bot did not answer / an error happened, and the pause
# between tries (grows with every try).
RETRIES = max(0, _int("LINKSWAP_RETRIES", 2))
RETRY_DELAY = max(0, _int("LINKSWAP_RETRY_DELAY", 6))

# A link that failed all its tries is not requested again for this many seconds
# (stops the helper accounts from hammering a bot that will not answer).
DEAD_SECONDS = max(0, _int("LINKSWAP_DEAD_SECONDS", 600))

# Posts an admin sends to the bot (or to the helper account) that contain an
# approved bot link are swapped and published automatically.
INBOX = _bool("LINKSWAP_INBOX", True)

# MongoDB collections (same database as the rest of the bot).
BOTS_COLLECTION = os.environ.get("LINKSWAP_BOTS_COLLECTION", "linkswap_bots")
DONE_COLLECTION = os.environ.get("LINKSWAP_DONE_COLLECTION", "linkswap_done")
CONFIG_COLLECTION = os.environ.get("LINKSWAP_CONFIG_COLLECTION", "linkswap_config")
