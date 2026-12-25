"""Live settings: change any important value from the bot, no redeploy needed.

How it works
------------
* Every editable value is described once in SPECS below (label, type, limits).
* The value the bot starts with comes from the environment variables, exactly
  as before (credit_system/settings.py, autopost/settings.py). That is the
  DEFAULT.
* When an admin changes a value in the bot (/settings or /set), it is saved in
  MongoDB (collection `bot_settings`) and written straight into the running
  settings module, so it is used from the very next message.
* At every start-up the saved values are loaded again (see bot.py), so changes
  survive restarts and redeploys. "Reset" removes the saved value and brings
  the default back.

Nothing else in the bot had to be edited for this: all the code reads its
values as `settings.NAME` at the moment it needs them.

Secrets (bot token, API hash, session string, database URL) are NOT editable
from the bot on purpose - keep them in the host's environment variables.
"""
import re
from dataclasses import dataclass
from datetime import datetime, timezone

import motor.motor_asyncio

from config import CHANNEL_ID, DB_NAME, DB_URI, LOGGER
from credit_system import settings as credit_settings
from autopost import settings as autopost_settings

log = LOGGER("runtime_settings")

COLLECTION = "bot_settings"
DOC_ID = "overrides"

GROUPS = [
    ("credits", "💳 Credits"),
    ("referral", "🎁 Referral"),
    ("payment", "💰 Payment"),
    ("autopost", "📡 Auto-post"),
]

_TRUE = {"1", "true", "yes", "on", "enable", "enabled"}
_FALSE = {"0", "false", "no", "off", "disable", "disabled"}
_UPI_RE = re.compile(r"[\w.\-]{2,256}@[A-Za-z][\w.\-]{1,63}")


@dataclass(frozen=True)
class Spec:
    key: str
    group: str
    label: str
    kind: str           # bool | int | text | upi | packages | template | channel
    module: object
    help: str
    lo: int = 0
    hi: int = 0
    example: str = ""
    allow_clear: bool = False
    max_len: int = 300

    @property
    def attr(self) -> str:
        return self.key


def _specs() -> list:
    cs, ap = credit_settings, autopost_settings
    S = Spec
    return [
        # ------------------------------------------------------------ credits
        S("CREDITS_ENABLED", "credits", "Credit system", "bool", cs,
          "ON: users pay credits to open file links. OFF: links are free for everyone."),
        S("FREE_CREDITS", "credits", "Free credits for new users", "int", cs,
          "Given once to every new user.", 0, 100000, "5"),
        S("CREDIT_COST_PER_ACCESS", "credits", "Cost per file link", "int", cs,
          "Credits taken each time a user opens a link.", 1, 1000, "1"),
        S("DAILY_CREDITS", "credits", "Daily bonus", "int", cs,
          "Credits for /daily. 0 turns the daily bonus off.", 0, 100000, "2"),
        S("DAILY_COOLDOWN_HOURS", "credits", "Daily bonus cooldown (hours)", "int", cs,
          "Hours a user must wait between /daily claims.", 1, 720, "24"),
        S("ADMINS_FREE", "credits", "Admins open links free", "bool", cs,
          "ON: admins are never charged."),
        S("MAX_FILES_PER_LINK", "credits", "Max files per link", "int", cs,
          "Safety cap for batch links. 0 = no cap.", 0, 100000, "500"),
        S("NO_CREDITS_TEXT", "credits", "'No credits' message", "template", cs,
          "Shown when a user has no credits. HTML allowed. Placeholders: "
          "{balance} {cost} {hint}", max_len=1000),
        # ----------------------------------------------------------- referral
        S("REFERRAL_ENABLED", "referral", "Referral system", "bool", cs,
          "ON: users can invite friends with /refer and earn credits."),
        S("REFERRAL_BONUS", "referral", "Inviter reward", "int", cs,
          "Credits the inviter earns for every NEW user.", 0, 100000, "3"),
        S("REFERRED_BONUS", "referral", "New user bonus", "int", cs,
          "Extra credits the invited user gets.", 0, 100000, "2"),
        S("REFERRAL_MAX_PER_USER", "referral", "Max rewarded invites per user", "int", cs,
          "Stops farming with fake accounts. 0 = no cap.", 0, 100000, "50"),
        # ------------------------------------------------------------ payment
        S("PAYMENT_ENABLED", "payment", "Payments", "bool", cs,
          "ON: users can buy credits with /buy."),
        S("UPI_ID", "payment", "UPI ID", "upi", cs,
          "Where users pay. Payments stay off while this is empty. "
          "Send - to clear it.", example="name@upi", allow_clear=True),
        S("UPI_NAME", "payment", "UPI payee name", "text", cs,
          "Name the payer sees in their UPI app.", example="My Store", max_len=40),
        S("PAYMENT_PACKAGES", "payment", "Credit packages (prices)", "packages", cs,
          "Pairs of price(Rs):credits separated by commas, up to 8. "
          "Example: 10:10,25:30,50:75", example="10:10,25:30,50:75,100:170"),
        S("PAYMENT_SUPPORT", "payment", "Support contact", "text", cs,
          "Shown to users in payment messages. Send - to clear it.",
          example="@youradmin", allow_clear=True, max_len=60),
        S("PAYMENT_MAX_PENDING", "payment", "Max pending payments per user", "int", cs,
          "Payments one user may have waiting for approval.", 1, 20, "3"),
        S("PAYMENT_PROOF_MINUTES", "payment", "Minutes to send the UTR", "int", cs,
          "Time a user has to send the UTR after tapping 'I've Paid'.", 1, 1440, "15"),
        # ----------------------------------------------------------- autopost
        S("PUBLIC_CHANNEL", "autopost", "Public channel", "channel", ap,
          "Our public channel id (-100...). Every mirrored post is stored in the "
          "bot (share link) and also posted here with a Get File button. 0 = off.",
          example="-1001234567890"),
        S("PUBLIC_BUTTON_TEXT", "autopost", "Get File button text", "text", ap,
          "Text of the button under public posts.", example="📥 Get File", max_len=40),
        S("POLL_SECONDS", "autopost", "Check every (seconds)", "int", ap,
          "How often target channels are re-checked. New posts normally appear "
          "in seconds; this is the safety net (10-50).", 10, 50, "20"),
        S("CATCHUP_LIMIT", "autopost", "Catch-up limit", "int", ap,
          "After downtime, at most this many missed posts per channel are posted.",
          1, 100, "20"),
        S("MAX_FILE_MB", "autopost", "Max file size (MB)", "int", ap,
          "Biggest file the bot will download and re-upload.", 1, 4000, "1900"),
        S("FORCE_BOT_UPLOAD", "autopost", "Always bot-upload", "bool", ap,
          "ON: never let the helper account copy posts, the bot uploads every file."),
    ]


SPECS = {s.key: s for s in _specs()}
# The value each setting has when nothing was changed in the bot (= from env).
DEFAULTS = {key: getattr(spec.module, spec.attr) for key, spec in SPECS.items()}


def in_group(group: str) -> list:
    return [s for s in SPECS.values() if s.group == group]


def get(key: str):
    spec = SPECS[key]
    return getattr(spec.module, spec.attr)


def is_changed(key: str) -> bool:
    return get(key) != DEFAULTS[key]


# --------------------------------------------------------------------------- #
# showing values
# --------------------------------------------------------------------------- #


def _short(text: str, limit: int = 28) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def show(spec: Spec, value=None) -> str:
    """Plain-text version of a value (for buttons and messages)."""
    if value is None:
        value = get(spec.key)
    if spec.kind == "bool":
        return "ON ✅" if value else "OFF ❌"
    if spec.kind == "packages":
        return ", ".join(f"₹{price:g}={credits}" for price, credits in value) or "none"
    if spec.kind == "template":
        return "default" if value == DEFAULTS[spec.key] else "custom"
    if spec.kind == "channel":
        return str(value) if value else "off"
    if value in ("", None):
        return "—"
    return _short(value)


def show_full(spec: Spec, value=None) -> str:
    """Longer version, for the detail screen (not HTML-escaped)."""
    if value is None:
        value = get(spec.key)
    if spec.kind in ("template", "text", "upi") and value not in ("", None):
        return str(value)
    return show(spec, value)


# --------------------------------------------------------------------------- #
# parsing what the admin typed
# --------------------------------------------------------------------------- #


def parse(spec: Spec, raw: str):
    """Turn the admin's text into a value, or raise ValueError(message)."""
    raw = (raw or "").strip()
    kind = spec.kind
    if kind == "bool":
        word = raw.lower()
        if word in _TRUE:
            return True
        if word in _FALSE:
            return False
        raise ValueError("Send on or off.")
    if kind == "int":
        try:
            number = int(raw)
        except ValueError:
            raise ValueError("Send a whole number.")
        if not spec.lo <= number <= spec.hi:
            raise ValueError(f"The number must be between {spec.lo} and {spec.hi}.")
        return number
    if kind == "channel":
        try:
            number = int(raw)
        except ValueError:
            raise ValueError("Send the channel id, like -1001234567890 (or 0 to turn it off).")
        if number != 0 and not (number < -1000000000000):
            raise ValueError("A channel id starts with -100 and is 13 digits long. Send 0 to turn it off.")
        return number
    if kind == "upi":
        if raw == "-":
            return ""
        if not _UPI_RE.fullmatch(raw):
            raise ValueError("That is not a valid UPI ID. It looks like name@bank.")
        return raw
    if kind == "text":
        if raw == "-" and spec.allow_clear:
            return ""
        if not raw or raw == "-":
            raise ValueError("The value can't be empty.")
        if len(raw) > spec.max_len:
            raise ValueError(f"Too long (max {spec.max_len} characters).")
        return raw
    if kind == "packages":
        return _parse_packages(raw)
    if kind == "template":
        return _check_template(raw, spec)
    raise ValueError("Unsupported setting.")


def _parse_packages(raw: str) -> list:
    items = [part.strip() for part in raw.split(",") if part.strip()]
    if not items:
        raise ValueError("Send at least one package, like 10:10")
    if len(items) > 8:
        raise ValueError("At most 8 packages.")
    packages = []
    for item in items:
        try:
            price, credits = item.split(":")
            price, credits = round(float(price), 2), int(credits)
        except ValueError:
            raise ValueError(f"'{item}' is wrong. Use price:credits, like 25:30")
        if not (0 < price <= 100000 and credits > 0):
            raise ValueError(f"'{item}' is out of range.")
        packages.append((price, credits))
    return packages


def _check_template(raw: str, spec: Spec) -> str:
    if not raw:
        raise ValueError("The text can't be empty.")
    if len(raw) > spec.max_len:
        raise ValueError(f"Too long (max {spec.max_len} characters).")
    try:
        raw.format(balance=0, cost=1, hint="hint")
    except (KeyError, IndexError, ValueError) as e:
        raise ValueError(
            f"Bad placeholder {e}. Only {{balance}}, {{cost}} and {{hint}} are allowed "
            "(use {{ and }} for curly brackets)."
        )
    return raw


async def check_async(spec: Spec, value, client) -> None:
    """Checks that need Telegram. Raises ValueError(message)."""
    if spec.key != "PUBLIC_CHANNEL" or not value:
        return
    if value == CHANNEL_ID:
        raise ValueError("That is the bot's DB channel. Use a different (public) channel, or 0 to turn it off.")
    from autopost import get_engine
    engine = get_engine()
    if engine is not None and value in engine.sources:
        raise ValueError("That channel is on the watch list. Remove it with /delsource first.")
    from pyrogram.enums import ChatMemberStatus
    try:
        chat = await client.get_chat(value)
        member = await client.get_chat_member(value, "me")
    except Exception:
        raise ValueError("The bot can't see that channel. Add the bot as an admin there first.")
    if member.status == ChatMemberStatus.OWNER:
        return
    if member.status != ChatMemberStatus.ADMINISTRATOR or not (
        member.privileges and member.privileges.can_post_messages
    ):
        raise ValueError(f"The bot must be an admin of “{chat.title}” with the Post messages right.")


# --------------------------------------------------------------------------- #
# storage (MongoDB) and applying values
# --------------------------------------------------------------------------- #

_cache = {}


def _col():
    # Created lazily inside the running event loop (Motor binds to it).
    if "col" not in _cache:
        _cache["col"] = motor.motor_asyncio.AsyncIOMotorClient(DB_URI)[DB_NAME][COLLECTION]
    return _cache["col"]


def _to_store(spec: Spec, value):
    if spec.kind == "packages":
        return ",".join(f"{price:g}:{credits}" for price, credits in value)
    return value


def _apply(spec: Spec, value) -> None:
    setattr(spec.module, spec.attr, value)


async def _after_change(key: str) -> None:
    """Make running components notice the new value."""
    if key == "FORCE_BOT_UPLOAD":
        from autopost import get_engine
        engine = get_engine()
        if engine is not None and engine.running:
            await engine._check_dest()


async def load() -> int:
    """Apply every saved value (called once at start-up). Returns how many."""
    doc = await _col().find_one({"_id": DOC_ID}) or {}
    applied = 0
    for key, stored in (doc.get("values") or {}).items():
        spec = SPECS.get(key)
        if spec is None:
            continue
        try:
            value = _restore(spec, stored)
        except ValueError as e:
            log.warning(f"Ignoring saved setting {key}: {e}")
            continue
        _apply(spec, value)
        applied += 1
    if applied:
        log.info(f"Loaded {applied} saved setting(s) from the database.")
    return applied


def _restore(spec: Spec, stored):
    """Saved value -> runtime value (re-validated, so bad data is ignored)."""
    if spec.kind == "bool":
        if isinstance(stored, bool):
            return stored
        raise ValueError("not a boolean")
    if spec.kind in ("int", "channel"):
        return parse(spec, str(stored))
    return parse(spec, stored if stored != "" else "-")


async def set_value(key: str, value) -> None:
    """Save and apply a new (already parsed) value."""
    spec = SPECS[key]
    await _col().update_one(
        {"_id": DOC_ID},
        {"$set": {f"values.{key}": _to_store(spec, value), "updated": datetime.now(timezone.utc)}},
        upsert=True,
    )
    _apply(spec, value)
    await _after_change(key)


async def reset(key: str) -> None:
    """Forget the saved value and go back to the default."""
    spec = SPECS[key]
    await _col().update_one({"_id": DOC_ID}, {"$unset": {f"values.{key}": ""}})
    _apply(spec, DEFAULTS[key])
    await _after_change(key)
