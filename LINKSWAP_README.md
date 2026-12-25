# Link-swap: replace approved bots' links with our own

When a mirrored post contains a link like `https://t.me/SomeBot?start=...`, the helper
account opens it, collects the files that bot sends, stores them in our DB channel, and
the post is published with **our** bot link instead.

**Only bots you approve are touched.** Use it only for bots you have permission to
re-host files from. Links to any other bot are left exactly as they are.

## Setup
1. Auto-post must be running (`AUTOPOST_SESSION`), with `AUTOPOST_DEST` = the DB channel (the default).
2. Approve bots: `/allowbot @SomeBot`
3. Switch on: `/linkswap on`  (it is OFF by default; or set `LINKSWAP_ENABLED=True`)

## Commands (admins, private chat)
| Command | Does |
|---|---|
| `/allowbot @bot` / `/denybot @bot` | approve / remove a bot |
| `/allowedbots` or `/linkswap` | status and approved list |
| `/linkswap on` / `off` | switch on / off (remembered) |
| `/swaplink <link>` | swap one link now and get our link back (good for testing) |

## What it does with a link
Links are found in post text, captions and URL buttons. Each one is swapped once
(remembered in MongoDB, so the same link is never requested twice). If the swap fails
(bot sends no files, asks to join/verify first, storing fails), the post is **not
published** and is retried, then skipped. Set `LINKSWAP_ON_FAIL=keep` to publish the
original link instead.

## Automatic mode (no commands needed)
Send a post that contains an approved bot's link **to the bot** (or to the helper account).
It is swapped, stored in the DB channel with **our** link, posted in the public channel
(`AUTOPOST_PUBLIC_CHANNEL`) with a Get File button, and you get our link back.
Posts from watched channels follow the same path automatically. Posts without an approved
link are handled exactly as before. Switch off with `LINKSWAP_INBOX=False`.

## Many swaps at the same time
- Different bots are opened **in parallel** (`LINKSWAP_CONCURRENCY`, default 3); several links in one post are swapped together.
- The same bot is never hit twice at once; the same link asked twice is fetched once.
- **More helper accounts:** put extra session strings in `LINKSWAP_SESSIONS` (comma separated). The least busy account takes the next link; an account hit by a FloodWait rests while the others work.
- Failed fetches are retried (`LINKSWAP_RETRIES`, `LINKSWAP_RETRY_DELAY`); a link that still fails is parked for `LINKSWAP_DEAD_SECONDS` so accounts are not wasted.
- `/linkswap` shows helper accounts, counters and the last error. `/swaplink` accepts several links.

## Variables
| Variable | Default | Meaning |
|---|---|---|
| `LINKSWAP_ENABLED` | False | start state (`/linkswap on\|off` overrides) |
| `LINKSWAP_ON_FAIL` | skip | `skip` or `keep` |
| `LINKSWAP_FIRST_WAIT` | 20 | seconds to wait for the bot's first reply |
| `LINKSWAP_QUIET_SECONDS` | 8 | files are complete after this many quiet seconds |
| `LINKSWAP_MAX_WAIT` | 180 | absolute limit per link |
| `LINKSWAP_COOLDOWN` | 5 | pause between requests to other bots |
| `LINKSWAP_MAX_FILES` | 50 | most files taken from one link |
| `LINKSWAP_CONCURRENCY` | 3 | links fetched in parallel |
| `LINKSWAP_SESSIONS` | *(empty)* | extra helper account sessions, comma separated |
| `LINKSWAP_PER_ACCOUNT` | 2 | parallel requests per helper account |
| `LINKSWAP_RETRIES` / `LINKSWAP_RETRY_DELAY` | 2 / 6 | extra tries / pause (grows each try) |
| `LINKSWAP_DEAD_SECONDS` | 600 | how long a failing link is parked |
| `LINKSWAP_INBOX` | True | auto-handle posts an admin sends to the bot / helper account |

## Not handled
Bots that need a button click, captcha or channel join before sending files.
