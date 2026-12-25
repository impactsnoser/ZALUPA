#!/usr/bin/env python3
"""Полный сброс пользовательских данных перед релизом.

Используется из CLI (``python backend/manage.py reset-users``) и из
админ-панели (``POST /api/admin/reset-users``) — один и тот же список
таблиц, чтобы кнопка в панели и скрипт чистили одно и то же.

Удаляет всё, что относится к игрокам: самих пользователей и их балансы,
инвентарь, транзакции, ленту выигрышей (лучший дроп, любимый кейс),
апгрейды, сессии «Мин» и «Ракетки», битвы кейсов, платежи, активации
промокодов, отметки о бесплатных кейсах, заявки на вывод подарков,
розыгрыши (билеты и победителей) и журнал действий админки.

Сохраняет: каталог подарков (``gifts``), настройки игр
(``app_settings``), промокоды (``promo_codes``), сток банка подарков
(``vault_gifts``) и подключение Telegram Business
(``telegram_business_connections``). Админ-права владельцев живут в
``ADMIN_IDS`` и переживают сброс; права, выданные через панель
(``users.is_admin``), удаляются вместе с пользователями.
"""

from __future__ import annotations

from sqlalchemy import delete, inspect, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from database import (
    AdminAction,
    CaseBattle,
    FreeCaseOpen,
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
    RocketBet,
    RocketRound,
    RocketSession,
    Upgrade,
    User,
    WalletTransaction,
)

# Порядок важен: сначала дочерние таблицы, в конце сами пользователи.
# LiveWin и AdminAction хранят telegram_id без FK — чистим явно.
USER_DATA_TABLES = (
    WalletTransaction,   # история баланса
    InventoryItem,       # инвентарь и подарки в профиле
    LiveWin,             # лента выигрышей: лучший дроп, любимый кейс
    Upgrade,             # история апгрейдов
    Payment,             # счета на пополнение
    MinesSession,        # партии «Мин»
    RocketBet,           # ставки «Ракетки» (дочерняя к rocket_rounds)
    RocketRound,         # мультиплеерные раунды «Ракетки»
    RocketSession,       # одиночные партии «Ракетки»
    CaseBattle,          # битвы кейсов 1v1
    GiftWithdrawal,      # заявки на вывод подарков
    PromoActivation,     # активации промокодов игроками
    FreeCaseOpen,        # отметки о бесплатных кейсах за сутки
    GiveawayWinner,      # победители розыгрышей (список для ЛС)
    GiveawayTicket,      # билеты розыгрышей
    GiveawayPrize,       # старый пул призов розыгрышей (совместимость)
    Giveaway,            # сами розыгрыши
    AdminAction,         # журнал действий админки
    User,                # сами игроки: балансы, рефералы
)


async def reset_user_data(db: AsyncSession | AsyncConnection) -> list[str]:
    """Удалить все пользовательские данные одной транзакцией.

    ``db`` — сессия или соединение SQLAlchemy; коммит делает вызывающий.
    Возвращает список очищенных таблиц в порядке удаления.
    Таблицы, которых ещё нет в БД (свежая миграция), пропускаются.
    """
    cleared: list[str] = []
    for model in USER_DATA_TABLES:
        try:
            await db.execute(delete(model))
        except OperationalError:
            # Таблица ещё не создана (свежая БД без миграций) — пропускаем.
            continue
        cleared.append(model.__tablename__)
    return cleared
