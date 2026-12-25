# Change values from the bot (no redeploy)

Send **`/settings`** to the bot (admins only). Tap a section, tap a value, tap **Change** (or **Turn ON/OFF**) and send the new value. It works from the very next message and is remembered after restarts. **Reset to default** brings back the value from the host's variables.

Quick form: `/set KEY value`   (send `/set` alone to see every key and its value)

## What can be changed
**Credits** - `CREDITS_ENABLED`, `FREE_CREDITS`, `CREDIT_COST_PER_ACCESS`, `DAILY_CREDITS`, `DAILY_COOLDOWN_HOURS`, `ADMINS_FREE`, `MAX_FILES_PER_LINK`, `NO_CREDITS_TEXT`
**Referral** - `REFERRAL_ENABLED`, `REFERRAL_BONUS`, `REFERRED_BONUS`, `REFERRAL_MAX_PER_USER`
**Payment** - `PAYMENT_ENABLED`, `UPI_ID`, `UPI_NAME`, `PAYMENT_PACKAGES`, `PAYMENT_SUPPORT`, `PAYMENT_MAX_PENDING`, `PAYMENT_PROOF_MINUTES`
**Auto-post** - pause/resume, `PUBLIC_CHANNEL`, `PUBLIC_BUTTON_TEXT`, `POLL_SECONDS`, `CATCHUP_LIMIT`, `MAX_FILE_MB`, `FORCE_BOT_UPLOAD`

Examples
```
/set FREE_CREDITS 10
/set PAYMENT_PACKAGES 10:10,25:30,50:75,100:170     (price in Rs : credits)
/set UPI_ID shop@upi          /set UPI_ID -    (clears it: payments switch off)
/set PUBLIC_CHANNEL -1001234567890               (0 = off)
/set CREDITS_ENABLED off
```
Wrong values are refused with a clear message and nothing changes (numbers are range-checked, the UPI ID and packages are validated, a public channel is checked against Telegram: the bot must be admin there).

## Not editable here on purpose
Bot token, API hash, database URL and the auto-post session are secrets - keep them in the host's environment variables.

## How it works (for developers)
`runtime_settings.py` lists every editable value once. Saved values live in the MongoDB collection `bot_settings` and are written into `credit_system.settings` / `autopost.settings` at runtime. All the code reads `settings.NAME` when it needs a value, so no other file had to change. `bot.py` loads the saved values at start-up. The panel is `plugins/settings_panel.py`.
