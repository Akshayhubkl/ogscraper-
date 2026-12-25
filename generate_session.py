"""Create the string session the auto-post system needs.

Run this ONCE on your own computer (not on the server):

    pip install pyrogram TgCrypto
    python3 generate_session.py

Log in with the phone number of the account that should watch the target
channels, then copy the printed text into the AUTOPOST_SESSION variable.

Use a separate account for this, not your main one: whoever has this text
can use the account. Never share it or commit it to GitHub.
"""
import asyncio
import os

from pyrogram import Client


async def main() -> None:
    api_id = int(os.environ.get("APP_ID") or input("API ID (my.telegram.org): ").strip())
    api_hash = os.environ.get("API_HASH") or input("API HASH: ").strip()
    async with Client("session_maker", api_id=api_id, api_hash=api_hash, in_memory=True) as app:
        me = await app.get_me()
        session = await app.export_session_string()
    print(f"\nLogged in as {me.first_name} (id {me.id}).")
    print("\nYour AUTOPOST_SESSION value (keep it secret):\n")
    print(session)


if __name__ == "__main__":
    asyncio.run(main())
