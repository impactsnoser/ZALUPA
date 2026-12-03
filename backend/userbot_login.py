"""Одноразовый вход в аккаунт-банк и печать StringSession.

Запуск локально из папки backend:
    .\\.venv\\Scripts\\python.exe userbot_login.py

Скрипт спросит телефон, код из Telegram и пароль 2FA (если включён), затем
напечатает строку TELEGRAM_USER_SESSION. Скопируйте её в Railway → Variables.
Строка даёт полный доступ к аккаунту — не коммитьте её и не показывайте.
"""

from __future__ import annotations

import asyncio
import os

from telethon import TelegramClient, functions, types
from telethon.sessions import StringSession


def _ask(name: str) -> str:
    value = os.getenv(name, "").strip()
    if value:
        return value
    return input(f"{name}: ").strip()


async def main() -> None:
    api_id = int(_ask("TELEGRAM_API_ID"))
    api_hash = _ask("TELEGRAM_API_HASH")

    async with TelegramClient(StringSession(), api_id, api_hash) as client:
        await client.start()
        me = await client.get_me()
        username = f"@{me.username}" if me.username else str(me.id)
        print(f"\nВошли как {username} ({me.id})")
        print("\n=== TELEGRAM_USER_SESSION ===")
        print(client.session.save())
        print("=============================\n")

        result = await client(
            functions.payments.GetSavedStarGiftsRequest(
                peer=types.InputPeerSelf(),
                offset="",
                limit=20,
            )
        )
        print("Подарки в аккаунте (первые 20):")
        if not result.gifts:
            print("  пусто — сначала заведите NFT-подарки на этот аккаунт.")
        for saved in result.gifts:
            gift = saved.gift
            title = getattr(gift, "title", None) or getattr(gift, "slug", "?")
            kind = "NFT" if isinstance(gift, types.StarGiftUnique) else "обычный"
            print(
                f"  {kind:7} {title}  "
                f"msg_id={saved.msg_id}  transfer_stars={saved.transfer_stars}"
            )


if __name__ == "__main__":
    asyncio.run(main())
