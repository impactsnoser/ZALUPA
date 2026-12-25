"""Тесты сброса пользовательских данных (reset_users.py).

Запуск:  pytest backend/tests/test_reset_users.py
"""

from __future__ import annotations

from unittest.mock import AsyncMock

from database import (
    AdminAction,
    AppSetting,
    CaseBattle,
    FreeCaseOpen,
    Gift,
    GiftWithdrawal,
    Giveaway,
    GiveawayPrize,
    GiveawayTicket,
    GiveawayWinner,
    InventoryItem,
    LiveWin,
    MinesSession,
    Payment,
    PromoActivation,
    PromoCode,
    RocketBet,
    RocketRound,
    RocketSession,
    TelegramBusinessConnection,
    Upgrade,
    User,
    VaultGift,
    WalletTransaction,
)
from reset_users import USER_DATA_TABLES, reset_user_data


async def test_reset_user_data_clears_all_user_tables_in_order():
    """Удаляет все пользовательские таблицы, юзеры — последними."""
    session = AsyncMock()

    cleared = await reset_user_data(session)

    assert cleared == [model.__tablename__ for model in USER_DATA_TABLES]
    # Один DELETE на каждую таблицу, в правильном порядке.
    assert session.execute.await_count == len(USER_DATA_TABLES)
    assert User in USER_DATA_TABLES
    assert USER_DATA_TABLES[-1] is User
    # Все пользовательские таблицы покрыты.
    for model in (
        WalletTransaction,
        InventoryItem,
        LiveWin,
        Upgrade,
        Payment,
        MinesSession,
        RocketBet,
        RocketRound,
        RocketSession,
        CaseBattle,
        GiftWithdrawal,
        PromoActivation,
        FreeCaseOpen,
        GiveawayWinner,
        GiveawayTicket,
        GiveawayPrize,
        Giveaway,
        AdminAction,
        User,
    ):
        assert model in USER_DATA_TABLES, model.__tablename__


def test_reset_user_data_keeps_catalog_and_bank():
    """Каталог, настройки, промокоды и банк не должны удаляться."""
    protected = {
        Gift,
        AppSetting,
        PromoCode,
        VaultGift,
        TelegramBusinessConnection,
    }
    assert protected.isdisjoint(USER_DATA_TABLES)
