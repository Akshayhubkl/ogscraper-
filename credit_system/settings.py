"""Credit system settings. All values come from environment variables
so nothing needs to be edited in config.py."""
import os


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


# Master switch. Set CREDITS_ENABLED=False to turn the whole gate off.
CREDITS_ENABLED = _bool("CREDITS_ENABLED", True)

# Credits given once to every new user.
FREE_CREDITS = max(0, _int("FREE_CREDITS", 5))

# Credits taken each time a user opens a file link (one /start <link>).
CREDIT_COST_PER_ACCESS = max(1, _int("CREDIT_COST_PER_ACCESS", 1))

# Credits a user can claim with /daily (0 disables the command).
DAILY_CREDITS = max(0, _int("DAILY_CREDITS", 2))
DAILY_COOLDOWN_HOURS = max(1, _int("DAILY_COOLDOWN_HOURS", 24))

# Bot admins (config.ADMINS) skip the credit charge.
ADMINS_FREE = _bool("ADMINS_FREE", True)

# Safety cap on a single link. A link can contain a range of files
# (get-<first>-<last>) and anyone can forge one, so without a cap one credit
# could unlock a whole channel. Raise it if you sell bigger batches. 0 = no cap.
MAX_FILES_PER_LINK = max(0, _int("MAX_FILES_PER_LINK", 500))

# --------------------------------------------------------------------------- #
# Referral system (invite links that earn credits)
# --------------------------------------------------------------------------- #

# Master switch for the referral system.
REFERRAL_ENABLED = _bool("REFERRAL_ENABLED", True)

# Credits the inviter earns for every NEW user who joins through their link.
REFERRAL_BONUS = max(0, _int("REFERRAL_BONUS", 3))

# Extra credits the invited user gets on top of FREE_CREDITS.
REFERRED_BONUS = max(0, _int("REFERRED_BONUS", 2))

# Max rewarded invites per user (stops farming with fake accounts). 0 = no cap.
REFERRAL_MAX_PER_USER = max(0, _int("REFERRAL_MAX_PER_USER", 50))

# --------------------------------------------------------------------------- #
# Payments (UPI / QR top-up, approved by an admin)
# --------------------------------------------------------------------------- #

# Your UPI ID (VPA), e.g. "name@upi". Payments stay OFF until this is set.
UPI_ID = os.environ.get("UPI_ID", "").strip()

# Name shown to the payer in their UPI app.
UPI_NAME = os.environ.get("UPI_NAME", "Credits").strip() or "Credits"

# Master switch for the payment system.
PAYMENT_ENABLED = _bool("PAYMENT_ENABLED", True)

# Credit packages as "price:credits" pairs, price in rupees.
# Example: "10:10,25:30,50:75"  ->  Rs10 = 10 credits, Rs25 = 30 credits, ...
def _packages(raw: str) -> list:
    packages = []
    for item in raw.split(","):
        try:
            price, credits = item.strip().split(":")
            price, credits = round(float(price), 2), int(credits)
        except ValueError:
            continue
        if 0 < price <= 100000 and credits > 0:
            packages.append((price, credits))
    return packages[:8]  # keeps the Telegram button menu tidy


PAYMENT_PACKAGES = _packages(os.environ.get("PAYMENT_PACKAGES", "10:10,25:30,50:75,100:170"))

# Where users get help with payments (shown in messages). Example: "@youradmin"
PAYMENT_SUPPORT = os.environ.get("PAYMENT_SUPPORT", "").strip()

# A user may have at most this many payments waiting for admin review.
PAYMENT_MAX_PENDING = max(1, _int("PAYMENT_MAX_PENDING", 3))

# Minutes a user has to send the UTR after tapping "I've Paid".
PAYMENT_PROOF_MINUTES = max(1, _int("PAYMENT_PROOF_MINUTES", 15))


def payments_available() -> bool:
    return bool(PAYMENT_ENABLED and UPI_ID and PAYMENT_PACKAGES)


# MongoDB collection names (same database as the rest of the bot).
CREDITS_COLLECTION = os.environ.get("CREDITS_COLLECTION", "credits")
LEDGER_COLLECTION = os.environ.get("CREDIT_LEDGER_COLLECTION", "credit_ledger")
REFERRALS_COLLECTION = os.environ.get("REFERRALS_COLLECTION", "referrals")
PAYMENTS_COLLECTION = os.environ.get("PAYMENTS_COLLECTION", "payments")

# Shown when a user has no credits left.
NO_CREDITS_TEXT = os.environ.get(
    "NO_CREDITS_TEXT",
    "<b>❌ You don't have enough credits.</b>\n\n"
    "Balance: <code>{balance}</code>\n"
    "Needed: <code>{cost}</code>\n\n"
    "{hint}",
)
