#!/usr/bin/env python3
"""Управляющие команды проекта.

Запуск из корня репозитория:
    python backend/manage.py reset-users        # с подтверждением
    python backend/manage.py reset-users --yes  # без вопросов (скрипты)

reset-users — полный сброс пользовательских данных перед релизом:
игроки, балансы, инвентарь, история игр, платежи, активации промокодов,
заявки на вывод. Сохраняются каталог подарков, настройки игр,
промокоды и банк подарков. Тот же список таблиц чистит кнопка в
админ-панели (POST /api/admin/reset-users).
"""

from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from database import SessionLocal
from reset_users import reset_user_data


async def reset_users() -> None:
    async with SessionLocal() as session:
        cleared = await reset_user_data(session)
        await session.commit()
    for name in cleared:
        print(f"  Очищено: {name}")
    print()
    print("✓ Пользовательские данные полностью сброшены")
    print("  Сохранены: каталог подарков, настройки игр, промокоды, банк подарков")


async def main() -> None:
    args = sys.argv[1:]
    if not args or args[0] != "reset-users":
        print(__doc__)
        sys.exit(1)
    if "--yes" not in args:
        answer = input(
            "⚠️  Это удалит ВСЁ: игроков, балансы, инвентарь, историю игр. "
            "Продолжить? (yes/no): "
        )
        if answer.strip().lower() != "yes":
            print("Отменено.")
            return
    await reset_users()


if __name__ == "__main__":
    asyncio.run(main())
