# Kuchu bot - complete setup in 10 minutes

One bot, four systems that work together:

| System | What it does for you |
|---|---|
| **Auto-post** | Watches other channels. When they post, the bot stores the same post in our DB channel (this creates the **share link**) and, if you want, posts it in our public channel with a **Get File** button - within seconds (never later than ~1 minute). |
| **Credits** | Every file link costs credits. New users get free credits, `/daily` gives a bonus. |
| **Referral** | `/refer` gives each user an invite link. Every new user who joins earns the inviter credits. |
| **Payments** | `/buy` shows a UPI QR code. User pays and sends the UTR, an admin taps **Approve** and the credits are added. |

Everything can be changed later **from inside the bot** with `/settings` - no code, no redeploy.

## 1. Variables to set on your host (once)

| Variable | Needed | What |
|---|---|---|
| `TG_BOT_TOKEN`, `APP_ID`, `API_HASH`, `CHANNEL_ID`, `DATABASE_URL`, `OWNER_ID` | yes | as before (see the security note in `FIXES.md`) |
| `AUTOPOST_SESSION` | for auto-post | text from `python3 generate_session.py` (step 2) |
| `UPI_ID` | for payments | e.g. `name@upi` (can also be set in the bot) |

Everything else has a good default and can be changed in the bot.

## 2. Turn on auto-post
1. On your own computer: `pip install pyrogram TgCrypto`, then `python3 generate_session.py`, log in with a **spare** Telegram account and copy the long text it prints.
2. Put it in the `AUTOPOST_SESSION` variable and redeploy.
3. In our channel: make the **bot** an admin (Post messages). If you also make the spare account an admin there, copying becomes instant for any file size.

## 3. Add the channels to copy (in the bot, as admin)
```
/addsource @channelusername
/addsource https://t.me/+InviteLinkHash
```
Only posts made **after** you add a channel are copied. Check with `/autopost`.

## 4. (Optional) post in our public channel too
1. Make the bot an admin of the public channel (Post messages).
2. In the bot: `/settings` -> **Auto-post** -> **Public channel** -> send the channel id.

Flow: *target channel -> our DB channel (share link made) -> public channel with a Get File button.*
Leave it at `0` and the DB channel itself is "our channel" (its posts carry the Share URL button).

## 5. Admin cheat sheet
| Command | What |
|---|---|
| `/settings` | button panel: Credits, Referral, Payment, Auto-post |
| `/set KEY value` | quick change, e.g. `/set REFERRAL_BONUS 5`, `/set UPI_ID shop@upi` |
| `/autopost` `/autopost on` `/autopost off` | status / resume / pause |
| `/addsource` `/delsource` `/sources` | manage target channels |
| `/pending` `/paystats` | payments waiting / revenue |
| `/addcredits id n` `/removecredits id n` `/checkcredits id` `/creditstats` `/refstats` | manage credits |
| `/genlink` `/batch` `/broadcast` `/users` `/stats` | original bot tools |

## 6. Good to know
- Run **one** copy of the bot (two copies would both post).
- Mirror only channels you have the right to repost from.
- Whoever has `AUTOPOST_SESSION` controls that account. Never put it on GitHub.
- Tests: `pip install pytest` then `python -m pytest tests` (Python 3.10).
