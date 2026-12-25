# Credits + Referral + UPI Payment system (add-on)

Added **without modifying any original bot file** (only `requirements.txt` got one new line: `segno`, the QR library).
Everything is loaded automatically by Pyrogram's plugin loader.

## Quick setup (payments)
1. Set the environment variable `UPI_ID=yourname@upi` (and optionally `UPI_NAME`, `PAYMENT_SUPPORT`).
2. Redeploy (installs `segno`). Done. Users now see a **Buy Credits** button when they run out.

## Files
| File | Purpose |
|---|---|
| `credit_system/settings.py` | all settings (environment variables) |
| `credit_system/db.py` | MongoDB storage, atomic balance logic |
| `credit_system/referral.py` | referral rules + rewards |
| `credit_system/payment.py` | UPI orders, UTR check, approval, QR code |
| `plugins/credit_handlers.py` | credit commands + the file-link gate |
| `plugins/referral_handlers.py` | invite links, `/refer`, `/refstats` |
| `plugins/payment_handlers.py` | `/buy`, QR screen, admin approve/reject |

## How it works
**Credits** - a file link costs `CREDIT_COST_PER_ACCESS`. New users get `FREE_CREDITS`; `/daily` gives a bonus.
No credits -> files are NOT sent and the user gets a **Buy Credits** button. Users are never charged for
invalid links, deleted files or Telegram errors.

**Referrals** - `/refer` gives a personal link. A new user who joins through it earns the inviter
`REFERRAL_BONUS` and themselves `REFERRED_BONUS` credits. Self-invites, existing users, repeat claims and
fake inviters are blocked.

**UPI / QR payments**
1. User taps **Buy Credits** (or sends `/buy`) and picks a package.
2. Bot shows a UPI QR code with the exact amount (and your UPI ID as a fallback).
3. User pays, taps **I've Paid** and sends the 12-digit UTR / Ref No.
4. Every admin gets a message with **Approve / Reject** buttons. Check the money in your UPI/bank app, then tap.
5. Approve -> credits are added and the user is notified.

Safety: approval is one atomic database update (an order can never be paid twice, even if two admins tap at once);
one UTR can only be used on one order; credits are only added after an admin confirms the money arrived.

## Commands
User: `/credits` (`/balance`), `/daily`, `/history`, `/refer` (`/invite`), `/buy` (`/topup`, `/recharge`), `/orders`
Admin: `/addcredits <id> <amount> [note]`, `/removecredits <id> <amount> [note]`, `/checkcredits <id>`,
`/creditstats`, `/refstats`, `/pending` (orders waiting), `/paystats` (revenue)

## Environment variables (all optional except `UPI_ID` for payments)
| Variable | Default | Meaning |
|---|---|---|
| `CREDITS_ENABLED` | True | master switch for the credit gate |
| `FREE_CREDITS` | 5 | given once to every new user |
| `CREDIT_COST_PER_ACCESS` | 1 | cost of one file link |
| `DAILY_CREDITS` | 2 | `/daily` amount (0 = off) |
| `DAILY_COOLDOWN_HOURS` | 24 | cooldown for `/daily` |
| `ADMINS_FREE` | True | admins skip charges |
| `MAX_FILES_PER_LINK` | 500 | blocks forged giant ranges (0 = no cap) |
| `REFERRAL_ENABLED` | True | master switch for referrals |
| `REFERRAL_BONUS` | 3 | credits the inviter earns |
| `REFERRED_BONUS` | 2 | extra credits for the invited user |
| `REFERRAL_MAX_PER_USER` | 50 | max rewarded invites per user (0 = no cap) |
| `UPI_ID` | *(empty)* | **your UPI ID; payments stay off until set** |
| `UPI_NAME` | Credits | payee name shown in the UPI app |
| `PAYMENT_ENABLED` | True | master switch for payments |
| `PAYMENT_PACKAGES` | `10:10,25:30,50:75,100:170` | `price(Rs):credits` pairs, max 8 |
| `PAYMENT_SUPPORT` | *(empty)* | support contact shown in messages, e.g. `@youradmin` |
| `PAYMENT_MAX_PENDING` | 3 | max payments per user waiting for approval |
| `PAYMENT_PROOF_MINUTES` | 15 | time to send the UTR after tapping "I've Paid" |
| `CREDITS_COLLECTION` / `CREDIT_LEDGER_COLLECTION` / `REFERRALS_COLLECTION` / `PAYMENTS_COLLECTION` | credits / credit_ledger / referrals / payments | collection names |
| `NO_CREDITS_TEXT` | built-in | custom "no credits" HTML text |

## Technical notes
- Handler groups: `-3` invite links, `-2` commands/payments, `-1` file-link gate, `0` original bot.
- All balance changes are single atomic Mongo operations: no double spend, never below 0.
- Every credit change is written to the `credit_ledger` collection (audit trail); payments live in `payments`.
- If `segno` is missing the bot still works: users see your UPI ID and amount as text instead of a QR.
