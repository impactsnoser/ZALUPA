#!/usr/bin/env python3
"""Управляющие команды для проекта.
Запуск: python -m backend.manage <command>

Commands:
  reset-users  - Полный сброс пользовательских данных (инвентарь, балансы, история, сессии)
                Сохраняет каталог подарков (Gift) и настройки игр (AppSetting).
"""
import asyncio
import sys
import os

sys.path.insert(0, os.path.dirname(__file__))

from sqlalchemy import delete, text
from database import (
    get_engine, User, Gift, VaultGift, LiveWin, Upgrade, WalletTransaction,
    AppSetting, Payment, MinesSession, RocketSession, RocketRound,
    RocketBet, SnowfallSession, CaseBattle, InventoryItem,
    TelegramBusinessConnection, GiftWithdrawal
)

async def reset_users():
    """Полный сброс пользовательских данных перед релизом."""
    engine = get_engine()
    
    async with engine.begin() as conn:
        # Отключаем FK для SQLite
        if conn.dialect.name == "sqlite":
            await conn.execute(text("PRAGMA foreign_keys = OFF"))
        
        # Удаляем все пользовательские данные (в порядке зависимостей)
        tables_to_clear = [
            WalletTransaction,
            InventoryItem,
            LiveWin,
            Upgrade,
            Payment,
            MinesSession,
            RocketRound,
            RocketBet,
            RocketSession,
            SnowfallSession,
            CaseBattle,
            GiftWithdrawal,
            TelegramBusinessConnection,
            VaultGift,
            User,
        ]
        
        for table in tables_to_clear:
            await conn.execute(delete(table))
            print(f"  Очищено: {table.__tablename__}")
        
        # Сбрасываем автоинкремент для SQLite
        if conn.dialect.name == "sqlite":
            for table in tables_to_clear:
                await conn.execute(text(f"DELETE FROM sqlite_sequence WHERE name = '{table.__tablename__}'"))
            await conn.execute(text("PRAGMA foreign_keys = ON"))
        
        print("\n✓ Пользовательские данные полностью сброшены")
        print("  Сохранены: Gift (каталог), AppSetting (настройки игр)")

async def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    
    command = sys.argv[1]
    
    if command == "reset-users":
        confirm = input("⚠️  Это УДАЛИТ ВСЕ данные пользователей (балансы, инвентарь, историю). Каталог подарков и настройки сохранятся. Продолжить? (yes/no): ")
        if confirm.lower() == "yes":
            await reset_users()
        else:
            print("Отменено.")
    else:
        print(f"Неизвестная команда: {command}")
        print(__doc__)
        sys.exit(1)

if __name__ == "__main__":
    asyncio.run(main())
