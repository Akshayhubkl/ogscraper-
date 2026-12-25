# Bug fixes made while merging

Credits, referrals, payments and the file-store core were already merged in the
zip; they were checked, loaded and tested together with the new auto-post module.
Bugs found and fixed (smallest possible edits):

| File | Bug | Effect | Fix |
|---|---|---|---|
| `plugins/start.py`, `plugins/channel_post.py`, `helper_func.py` | `FloodWait.x` does not exist in Pyrogram 2.x | every Telegram flood-wait crashed the handler (file delivery, broadcast, uploads) | use `e.value` |
| `helper_func.get_messages` | `msgs` undefined when Telegram errors | crash / wrong files sent | failed batch is skipped |
| `plugins/start.py` | link that decodes to neither 1 nor 2 numbers left `ids` undefined | `NameError` on forged/old links (admins, or credits switched off) | such links are ignored |
| `plugins/start.py` | auto-delete task ignored its delay and could raise | log spam, wrong timer source | uses the delay, ignores already-deleted messages |
| `plugins/start.py` | "Something went wrong" left the "Please wait" message behind | clutter | it is deleted |
| `plugins/start.py` | broadcast reply text was rude; `/broadcast` without a reply did nothing | unprofessional / confusing | proper wording + usage hint |
| `database/join_reqs.py` | a new MongoDB client was created on **every** message | connection leak under load | one shared client |
| `plugins/useless.py` | `/stats` uptime wrapped after 24 h | wrong uptime | uses total seconds |
| `bot.py` | the two force-sub error messages printed each other's channel id | misleading logs | swapped back |
| `config.py` | `PORT` was a string | works by luck | int |
| `helper_func.py` | regex without `r""` | warning on newer Python | raw string |
| `Dockerfile` | Python 3.8 on an end-of-life Debian image | outdated | `python:3.10-slim` (matches `runtime.txt`) |
| `requirements.txt` | unpinned `pyrogram` / `pymongo` | a new release could break the bot | `pyrogram==2.0.106`, `pymongo<4` (as `motor==2.5.1` needs) |
| `database/database.py` | the user list used the synchronous MongoDB driver inside async handlers | the whole bot froze for the length of every database call (every /start, broadcast) | calls run in a worker thread (`asyncio.to_thread`) |
| `autopost/engine.py` | mirrored posts had no way to reach a public channel with a bot link | link only existed inside the private DB channel | optional public post with a **Get File** button; failures there never repost or block |

New code (nothing else changed): `runtime_settings.py`, `plugins/settings_panel.py` (live settings from the bot, see `SETTINGS_README.md`), `SETUP.md`, `autopost/`, `plugins/autopost_handlers.py`,
`generate_session.py`, `tests/`, plus small optional hooks in
`bot.py` `start()` / `stop()` (load saved settings, start auto-post).

## Still to do on your side (not changed on purpose)
`config.py` contains a real **MongoDB password, API hash and owner ids as
defaults**. Anyone who has this code has your database. Change the MongoDB user
password in Atlas, then set `DATABASE_URL`, `API_HASH` etc. as environment
variables on the host and remove them from the file.

## Tests
`pip install pytest` then `python -m pytest tests` (Python 3.10, as in `runtime.txt`).
