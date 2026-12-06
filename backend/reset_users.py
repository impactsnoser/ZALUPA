#!/usr/bin/env python3
"""Полный сброс пользовательских данных перед релизом.
Сохраняет: каталог подарков (Gift), настройки кейсов, настройки игр, админов.
Удаляет: пользователей, инвентарь, транзакции, выигрыши, ставки, сессии, платежи и т.д.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from sqlalchemy import delete, text
from database import (
    Base, User, Gift, VaultGift, LiveWin, Upgrade, WalletTransaction,
    AppSetting, Payment, MinesSession, RocketSession, RocketRound,
    RocketBet, SnowfallSession, CaseBattle, InventoryItem,
    TelegramBusinessConnection, GiftWithdrawal, get_engine
)

async def reset_users():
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
        
        # Сохраняем AppSetting (настройки игр, return factor)
        # и Gift (каталог подарков) - они не трогаются
        
        print("\n✓ Пользовательские данные полностью сброшены")
        print("  Сохранены: Gift (каталог), AppSetting (настройки игр)")

if __name__ == "__main__":
    asyncio.run(reset_users())
