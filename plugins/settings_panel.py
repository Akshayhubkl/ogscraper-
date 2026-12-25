"""Admin settings panel: change any important value from inside the bot.

  /settings            button menu (Credits, Referral, Payment, Auto-post)
  /set KEY value       quick way, e.g.  /set REFERRAL_BONUS 5
  /cancel              stop a change you started in the panel

Changes are saved in MongoDB and used immediately; see runtime_settings.py.
Everything is in handler group -2 and stops propagation, so the original
bot's catch-all handlers (plugins/channel_post.py, plugins/useless.py) never
see these messages.
"""
import html
import time

from pyrogram import filters
from pyrogram.errors import MessageNotModified
from pyrogram.types import (
    CallbackQuery, InlineKeyboardButton as Button,
    InlineKeyboardMarkup as Markup, Message,
)

import runtime_settings as rs
from autopost import get_engine
from bot import Bot
from config import ADMINS

_ADMIN = filters.private & filters.user(ADMINS)
EDIT_MINUTES = 5

# admin_id -> (setting key, expires_at). The admin tapped "Change" and now owes
# us the new value. Kept in memory on purpose (a restart simply cancels it).
_PENDING = {}


def _esc(value) -> str:
    return html.escape(str(value))


# --------------------------------------------------------------------------- #
# screens
# --------------------------------------------------------------------------- #


def _home():
    rows = [[Button(title, callback_data=f"st:g:{gid}")] for gid, title in rs.GROUPS]
    rows.append([Button("🔒 Close", callback_data="st:x")])
    text = (
        "<b>⚙️ Bot Settings</b>\n\n"
        "Change values any time. They work immediately and are remembered "
        "after restarts.\n\nChoose a section:"
    )
    return text, Markup(rows)


def _group(gid: str):
    title = dict(rs.GROUPS)[gid]
    rows, extra = [], ""
    if gid == "autopost":
        engine = get_engine()
        if engine is not None and engine.running:
            state = "⏸ Paused" if engine.paused else "▶️ Running"
            rows.append([Button(f"Auto-post: {state} (tap to switch)", callback_data="st:p")])
        else:
            extra += "\n\n⚠️ Auto-post is not running. It needs the AUTOPOST_SESSION variable."
        extra += "\n\nTarget channels: /addsource · /delsource · /sources"
    for spec in rs.in_group(gid):
        mark = "✏️ " if rs.is_changed(spec.key) else ""
        rows.append([Button(f"{mark}{spec.label}: {rs.show(spec)}"[:60],
                            callback_data=f"st:k:{spec.key}")])
    rows.append([Button("⬅️ Back", callback_data="st:h")])
    text = f"<b>{title}</b>\n\nTap a value to change it. ✏️ = changed from the default.{extra}"
    return text, Markup(rows)


def _key(spec: rs.Spec, saved: bool = False):
    head = "✅ <b>Saved.</b>\n\n" if saved else ""
    text = (
        f"{head}<b>{_esc(spec.label)}</b>\n{_esc(spec.help)}\n\n"
        f"Current: <code>{_esc(rs.show_full(spec))}</code>\n"
        f"Default: <code>{_esc(rs.show_full(spec, rs.DEFAULTS[spec.key]))}</code>"
    )
    rows = []
    if spec.kind == "bool":
        label = "🔴 Turn OFF" if rs.get(spec.key) else "🟢 Turn ON"
        rows.append([Button(label, callback_data=f"st:t:{spec.key}")])
    else:
        rows.append([Button("✏️ Change", callback_data=f"st:e:{spec.key}")])
    if rs.is_changed(spec.key):
        rows.append([Button("↩️ Reset to default", callback_data=f"st:r:{spec.key}")])
    rows.append([Button("⬅️ Back", callback_data=f"st:g:{spec.group}")])
    return text, Markup(rows)


def _prompt(spec: rs.Spec):
    lines = [f"<b>{_esc(spec.label)}</b>", "", "Send the new value now."]
    if spec.kind == "int":
        lines.append(f"A whole number from {spec.lo} to {spec.hi}.")
    elif spec.kind == "channel":
        lines.append("The channel id (0 = off). The bot must be an admin there.")
    if spec.example:
        lines.append(f"Example: <code>{_esc(spec.example)}</code>")
    if spec.allow_clear:
        lines.append("Send <code>-</code> to clear it.")
    lines.append("\n/cancel to stop.")
    return "\n".join(lines), Markup([[Button("❌ Cancel", callback_data=f"st:k:{spec.key}")]])


async def _edit(query: CallbackQuery, view) -> None:
    text, markup = view
    try:
        await query.message.edit_text(text, reply_markup=markup, disable_web_page_preview=True)
    except MessageNotModified:
        pass


# --------------------------------------------------------------------------- #
# saving
# --------------------------------------------------------------------------- #


async def _save(client, spec: rs.Spec, raw: str):
    """Validate and store a value typed by an admin. Raises ValueError(message)."""
    value = rs.parse(spec, raw)
    await rs.check_async(spec, value, client)
    try:
        await rs.set_value(spec.key, value)
    except Exception as e:
        rs.log.error(f"could not save {spec.key}: {e}")
        raise ValueError("Could not save (database error). Nothing was changed.")
    return value


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #


@Bot.on_message(_ADMIN & filters.command(["settings", "panel", "config"]), group=-2)
async def settings_command(client, message: Message):
    _PENDING.pop(message.from_user.id, None)
    text, markup = _home()
    await message.reply_text(text, reply_markup=markup, quote=True)
    message.stop_propagation()


@Bot.on_message(_ADMIN & filters.command("set"), group=-2)
async def set_command(client, message: Message):
    parts = (message.text or "").split(None, 2)
    if len(parts) < 3 or parts[1].upper() not in rs.SPECS:
        lines = ["<b>Usage:</b> <code>/set KEY value</code>   (or use /settings)\n"]
        for spec in rs.SPECS.values():
            lines.append(f"<code>{spec.key}</code> = {_esc(rs.show(spec))}")
        await message.reply_text("\n".join(lines), quote=True)
    else:
        spec = rs.SPECS[parts[1].upper()]
        try:
            await _save(client, spec, parts[2])
        except ValueError as e:
            await message.reply_text(f"❌ {_esc(e)}", quote=True)
        else:
            await message.reply_text(
                f"✅ <b>{_esc(spec.label)}</b> is now <code>{_esc(rs.show_full(spec))}</code>",
                quote=True)
    message.stop_propagation()


@Bot.on_message(_ADMIN & filters.command("cancel"), group=-2)
async def cancel_command(client, message: Message):
    had = _PENDING.pop(message.from_user.id, None)
    await message.reply_text(
        "Cancelled. Nothing was changed." if had else "Nothing to cancel.", quote=True)
    message.stop_propagation()   # otherwise channel_post.py would store "/cancel" as a file


# --------------------------------------------------------------------------- #
# the value the admin types after tapping "Change"
# --------------------------------------------------------------------------- #


async def _is_editing(_, __, message: Message) -> bool:
    if not message.from_user or not message.text or message.text.startswith("/"):
        return False
    item = _PENDING.get(message.from_user.id)
    if not item:
        return False
    if item[1] < time.time():
        _PENDING.pop(message.from_user.id, None)
        return False
    return True


@Bot.on_message(_ADMIN & filters.create(_is_editing), group=-2)
async def receive_value(client, message: Message):
    item = _PENDING.get(message.from_user.id)
    if not item:
        message.stop_propagation()
        return
    spec = rs.SPECS[item[0]]
    try:
        await _save(client, spec, message.text)
    except ValueError as e:
        await message.reply_text(f"❌ {_esc(e)}\n\nTry again, or send /cancel.", quote=True)
    else:
        _PENDING.pop(message.from_user.id, None)
        text, markup = _key(spec, saved=True)
        await message.reply_text(text, reply_markup=markup, quote=True)
    message.stop_propagation()


# --------------------------------------------------------------------------- #
# buttons
# --------------------------------------------------------------------------- #


@Bot.on_callback_query(filters.regex(r"^st:") & filters.user(ADMINS), group=-2)
async def panel_buttons(client, query: CallbackQuery):
    admin_id = query.from_user.id
    _, op, *rest = query.data.split(":", 2)
    arg = rest[0] if rest else ""

    if op == "x":
        _PENDING.pop(admin_id, None)
        try:
            await query.message.delete()
        except Exception:
            pass
        return
    if op == "h":
        _PENDING.pop(admin_id, None)
        await _edit(query, _home())
    elif op == "g" and arg in dict(rs.GROUPS):
        _PENDING.pop(admin_id, None)
        await _edit(query, _group(arg))
    elif op == "p":
        engine = get_engine()
        if engine is None or not engine.running:
            await query.answer("Auto-post is not running.", show_alert=True)
            return
        await engine.set_paused(not engine.paused)
        await _edit(query, _group("autopost"))
    elif arg in rs.SPECS:
        spec = rs.SPECS[arg]
        if op == "k":
            _PENDING.pop(admin_id, None)
            await _edit(query, _key(spec))
        elif op == "e":
            _PENDING[admin_id] = (spec.key, time.time() + EDIT_MINUTES * 60)
            await _edit(query, _prompt(spec))
        elif op in ("t", "r"):
            try:
                if op == "t":
                    await rs.set_value(spec.key, not rs.get(spec.key))
                else:
                    await rs.reset(spec.key)
            except Exception as e:
                rs.log.error(f"settings button failed for {spec.key}: {e}")
                await query.answer("Database error. Nothing was changed.", show_alert=True)
                return
            await _edit(query, _key(spec, saved=True))
    await query.answer()
