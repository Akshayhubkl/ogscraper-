# Auto-post: mirror target channels into our channel

When a target channel publishes something, the bot posts the same thing in our
channel within seconds (never later than about a minute). Text, photos, videos,
files, audio, voice, GIFs, stickers, polls and **albums** are supported.

## Why a user account is needed
A Telegram bot can only read channels it is an admin of. To follow someone
else's channel, a normal (user) account that is a member of it must watch it.
That account is only a "reader"; all the credit / referral / payment features
keep working through the bot as before.

## Setup (5 minutes)
1. **Create the session** on your own computer (use a spare account, not your main one):
   ```
   pip install pyrogram TgCrypto
   python3 generate_session.py
   ```
   Log in with the phone number and copy the long text it prints.
2. **Set the variable** on your host: `AUTOPOST_SESSION=<that text>` and redeploy.
3. **Make our channel ready** - either:
   - make the same account an **admin of our channel** with *Post messages*
     (best: instant copy, any file size), **or**
   - do nothing: the bot will download and upload the files itself (the bot
     must be admin of our channel, as it already is for the DB channel).
4. **Add the target channels** by messaging the bot (admins only):
   ```
   /addsource @channelusername
   /addsource https://t.me/+InviteLinkHash     (private channels)
   /addsource -1001234567890
   ```
   The account joins the channel by itself. Only posts made **after** you add
   it are mirrored, so old history is not dumped into our channel.

Done. Check anything with `/autopost`.

## Commands (admins only, in private chat with the bot)
| Command | What it does |
|---|---|
| `/autopost` | status: running/paused, channels, posted count, last error |
| `/autopost off` / `on` | pause / resume (remembered after restarts) |
| `/addsource <channel>` | start watching a channel |
| `/delsource <@user or id>` | stop watching a channel |
| `/sources` | list watched channels |

## Where do the posts go?
Into `AUTOPOST_DEST`, which defaults to the bot's **DB channel** (`CHANNEL_ID`).
Posts there automatically get the usual **Share URL** button, so every mirrored
file instantly has a bot link (credit-gated like all other links). To post into
a different channel instead (for example your public channel), set
`AUTOPOST_DEST=-100...`; the bot (or the account) must be admin there.

## Public channel + share link (optional)
Keep `AUTOPOST_DEST` at its default (the DB channel): every mirrored post is stored there, which is what gives it its bot link.
Set `AUTOPOST_PUBLIC_CHANNEL=-100...` (or `/settings` -> Auto-post -> Public channel) and the bot **also** posts each item in that channel with a **Get File** button that opens the bot link (albums: the album plus one button for all files). The bot must be an admin there. If that public post ever fails, the item is not posted twice and the queue keeps moving; the error shows in `/autopost`.

## Change values from the bot
Poll interval, catch-up limit, max file size, the public channel, pause/resume and more can be changed live with `/settings` (see `SETTINGS_README.md`).

## Variables (all optional except `AUTOPOST_SESSION`)
| Variable | Default | Meaning |
|---|---|---|
| `AUTOPOST_SESSION` | *(empty)* | **session text from generate_session.py; system is off until set** |
| `AUTOPOST_ENABLED` | True | master switch |
| `AUTOPOST_SOURCES` | *(empty)* | starting channels, separated by comma/space (more via `/addsource`) |
| `AUTOPOST_PUBLIC_CHANNEL` | 0 (off) | public channel that also gets each post with a Get File button |
| `AUTOPOST_PUBLIC_BUTTON_TEXT` | 📥 Get File | text of that button |
| `AUTOPOST_DEST` | `CHANNEL_ID` | channel the posts are copied into |
| `AUTOPOST_POLL_SECONDS` | 20 | safety-net check interval (10-50). Live updates are handled in ~4 s |
| `AUTOPOST_CATCHUP_LIMIT` | 20 | after downtime, at most this many missed posts per channel are posted |
| `AUTOPOST_FORCE_BOT_UPLOAD` | False | always let the bot upload instead of the account copying |
| `AUTOPOST_MAX_FILE_MB` | 1900 | biggest file the bot-upload path will download |

## How it stays reliable
- **Two detectors**: live updates plus a poll loop. A missed update is caught by the next poll.
- **Restart-safe**: the newest handled post of every channel is saved in MongoDB
  (`autopost_sources`). Nothing is posted twice, missed posts are caught up.
- **Albums** are posted as one album; an album is only posted once all parts arrived.
- **Protected channels** (forwarding disabled): the file is downloaded and uploaded by the bot.
- **A failing post** is retried 3 times and then skipped, so one bad post never blocks the channel.
- **Loop guard**: our own channel can't be added as a target.
- A wrong/expired session never stops the bot; `/autopost` shows the error.

## Please note
- Mirror only channels you have the right to repost from.
- Whoever has the session text controls that account: keep it secret, never put it on GitHub.
- Run **one** copy of the bot (two copies would both post).
