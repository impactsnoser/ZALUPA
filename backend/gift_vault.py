"""Банк подарков и автоматический вывод.

«Банк» — это подключённый через Telegram Business личный аккаунт проекта:
бот видит его подарки и может передавать их игрокам. Подарок, который
получил игрок в кейсе или крафте, существует реально в банке, поэтому
вывод — это перенос настоящего подарка из банка в аккаунт игрока.

Как подключать:
1. Задать TELEGRAM_VAULT_OWNER_ID в Railway (числовой Telegram ID банка).
2. В Telegram этого аккаунта: Настройки → Telegram Business → Чаты-боты →
   включить бота с правами «Подарки» (просмотр и передача).

Вывод работает очередью: игрок жмёт «Получить», предмет помечается queued,
и фоновый воркер сам находит подходящий подарок в банке и передаёт его.
Если подарка в банке нет — предмет ждёт в очереди и уходит автоматически,
как только банк пополнят. Двойной отправки не будет: строку очереди
занимает ровно один воркер, а результат фиксируется сразу.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

import telegram_bot
from config import TELEGRAM_VAULT_OWNER_ID
from database import (
    GiftWithdrawal,
    InventoryItem,
    SessionLocal,
    TelegramBusinessConnection,
    User,
)

log = logging.getLogger(__name__)

POLL_SECONDS = max(2, int(os.getenv("VAULT_POLL_SECONDS", "6")))
BATCH_SIZE = max(1, int(os.getenv("VAULT_BATCH_SIZE", "10")))
STOCK_PAGES = 4  # страницы по 100 подарков в банке
FIRST_BACKOFF_SECONDS = 30
MAX_BACKOFF_SECONDS = 900

_worker_task: asyncio.Task | None = None
_pass_lock = asyncio.Lock()


# ---------------------------------------------------------------- статус

def vault_owner_id() -> int:
    return int(TELEGRAM_VAULT_OWNER_ID or 0)


def vault_configured() -> bool:
    """Настроен ли банк хотя бы на уровне переменных окружения."""
    return vault_owner_id() > 0


async def active_connection(session: AsyncSession) -> TelegramBusinessConnection | None:
    """Активная бизнес-сессия аккаунта-банка."""
    if not vault_configured():
        return None
    return await session.scalar(
        select(TelegramBusinessConnection)
        .where(
            TelegramBusinessConnection.owner_telegram_id == vault_owner_id(),
            TelegramBusinessConnection.is_enabled.is_(True),
        )
        .order_by(TelegramBusinessConnection.updated_at.desc())
        .limit(1)
    )


async def bank_stock(connection: TelegramBusinessConnection) -> list[dict]:
    """Все подарки банка: обычные и коллекционные."""
    gifts: list[dict] = []
    for page in range(STOCK_PAGES):
        payload = await telegram_bot.get_business_account_gifts(
            connection.id, limit=100, offset=page * 100
        )
        batch = payload.get("gifts") if isinstance(payload, dict) else None
        if not isinstance(batch, list) or not batch:
            break
        gifts.extend(gift for gift in batch if isinstance(gift, dict))
        if len(batch) < 100:
            break
    return gifts


def _gift_titles(owned: dict) -> list[str]:
    base = owned.get("gift")
    titles: list[str] = []
    if isinstance(base, dict):
        for key in ("title", "base_name"):
            value = base.get(key)
            if value:
                titles.append(str(value))
    return titles


def transferable_gift(stock: list[dict], gift_name: str) -> dict | None:
    """Ищет в банке подарок с таким названием, который можно передать.

    Сначала бесплатные (без Telegram Stars в цене передачи), затем любые:
    тратить звёзды банка на вывод по умолчанию нельзя.
    """
    wanted = (gift_name or "").strip().casefold()
    if not wanted:
        return None

    now = int(time.time())
    candidates: list[dict] = []
    for owned in stock:
        if int(owned.get("next_transfer_date") or 0) > now:
            continue
        if not any(
            title.strip().casefold() == wanted for title in _gift_titles(owned)
        ):
            continue
        candidates.append(owned)

    if not candidates:
        return None
    free = [
        gift for gift in candidates if not int(gift.get("transfer_star_count") or 0)
    ]
    pool = free or candidates
    # Стабильный порядок, чтобы банк не расходовался «последним» подарком.
    pool.sort(key=lambda gift: str(gift.get("owned_gift_id") or ""))
    return pool[0]


def gift_ready(owned: dict) -> bool:
    """Передача разрешена прямо сейчас и без Stars."""
    return (
        int(owned.get("transfer_star_count") or 0) == 0
        and int(owned.get("next_transfer_date") or 0) <= int(time.time())
    )


# ---------------------------------------------------------------- очередь

async def enqueue(session: AsyncSession, item, user_id: int, gift_name: str) -> GiftWithdrawal:
    """Ставит предмет в очередь на вывод (идемпотентно)."""
    withdrawal = await session.scalar(
        select(GiftWithdrawal)
        .where(GiftWithdrawal.inventory_id == item.id)
        .with_for_update()
    )
    if withdrawal is None:
        withdrawal = GiftWithdrawal(
            inventory_id=item.id,
            user_id=user_id,
            owned_gift_id="",
            gift_name=gift_name,
            status="queued",
        )
        session.add(withdrawal)
    elif withdrawal.status == "delivered":
        # Доставленный подарок повторно не выводится: предмет уже удалён.
        return withdrawal
    else:
        # Любой другой статус (ошибка, неопределённость) — снова в очередь.
        withdrawal.gift_name = gift_name
        withdrawal.status = "queued"
        withdrawal.detail = None
        withdrawal.owned_gift_id = ""
        withdrawal.attempts = 0
        withdrawal.next_attempt_at = None
    await session.flush()
    return withdrawal


def _backoff(attempts: int) -> int:
    return min(FIRST_BACKOFF_SECONDS * max(attempts, 1), MAX_BACKOFF_SECONDS)


async def _claim(session: AsyncSession, withdrawal_id: int) -> GiftWithdrawal | None:
    """Занимает строку очереди. Возвращает её или None, если занята/ждёт."""
    now = datetime.now(timezone.utc)
    withdrawal = await session.scalar(
        select(GiftWithdrawal)
        .where(GiftWithdrawal.id == withdrawal_id)
        .with_for_update()
    )
    if withdrawal is None:
        return None
    if withdrawal.status != "queued":
        return None
    if withdrawal.next_attempt_at is not None and withdrawal.next_attempt_at > now:
        return None
    withdrawal.status = "processing"
    withdrawal.attempts = (withdrawal.attempts or 0) + 1
    withdrawal.updated_at = now
    await session.flush()
    return withdrawal


async def _deliver(
    session: AsyncSession,
    withdrawal: GiftWithdrawal,
    connection: TelegramBusinessConnection,
    stock: list[dict],
    recipient_id: int,
) -> str:
    """Передаёт подарок из банка. Возвращает новый статус."""
    owned = transferable_gift(stock, withdrawal.gift_name)
    if owned is None or not gift_ready(owned):
        withdrawal.status = "queued"
        withdrawal.detail = None
        withdrawal.next_attempt_at = datetime.now(timezone.utc) + timedelta(
            seconds=_backoff(withdrawal.attempts)
        )
        withdrawal.updated_at = datetime.now(timezone.utc)
        await session.flush()
        return "queued"

    owned_gift_id = str(owned.get("owned_gift_id") or "")
    if not owned_gift_id:
        withdrawal.status = "queued"
        withdrawal.detail = "Telegram не вернул id подарка"
        withdrawal.next_attempt_at = datetime.now(timezone.utc) + timedelta(
            seconds=_backoff(withdrawal.attempts)
        )
        withdrawal.updated_at = datetime.now(timezone.utc)
        await session.flush()
        return "queued"

    withdrawal.owned_gift_id = owned_gift_id
    withdrawal.updated_at = datetime.now(timezone.utc)
    await session.flush()

    try:
        await telegram_bot.transfer_business_gift(
            business_connection_id=connection.id,
            owned_gift_id=owned_gift_id,
            recipient_id=recipient_id,
        )
    except telegram_bot.BotApiError as exc:
        # Таймаут мог случиться уже после передачи: не повторяем вслепую.
        status = "uncertain" if exc.uncertain else "queued"
        withdrawal.status = status
        withdrawal.detail = str(exc)[:500]
        withdrawal.owned_gift_id = ""
        withdrawal.next_attempt_at = (
            None
            if exc.uncertain
            else datetime.now(timezone.utc) + timedelta(seconds=_backoff(withdrawal.attempts))
        )
        withdrawal.updated_at = datetime.now(timezone.utc)
        await session.flush()
        return status

    # Подарок ушёл к игроку — предмет больше не принадлежит банку и нам.
    await session.execute(
        delete(InventoryItem).where(InventoryItem.id == withdrawal.inventory_id)
    )
    withdrawal.status = "delivered"
    withdrawal.detail = None
    withdrawal.next_attempt_at = None
    withdrawal.updated_at = datetime.now(timezone.utc)
    await session.flush()
    return "delivered"


async def run_pass(limit: int = BATCH_SIZE) -> dict:
    """Один проход очереди. Никогда не бросает исключений."""
    async with _pass_lock:
        counters = {"delivered": 0, "queued": 0, "failed": 0, "skipped": 0}
        if not vault_configured():
            return counters
        async with SessionLocal() as session:
            connection = await active_connection(session)
            if connection is None or not (
                connection.can_view_gifts and connection.can_transfer_gifts
            ):
                return counters
            try:
                stock = await bank_stock(connection)
            except telegram_bot.BotApiError as exc:
                log.warning("vault: не удалось загрузить банк: %s", exc)
                return counters

            rows = list(
                await session.scalars(
                    select(GiftWithdrawal)
                    .where(GiftWithdrawal.status == "queued")
                    .order_by(GiftWithdrawal.created_at)
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            )
            if not rows:
                return counters

            for withdrawal in rows:
                recipient_id = await session.scalar(
                    select(User.telegram_id).where(User.id == withdrawal.user_id)
                )
                if recipient_id is None:
                    withdrawal.status = "failed"
                    withdrawal.detail = "Игрок не найден"
                    withdrawal.updated_at = datetime.now(timezone.utc)
                    counters["failed"] += 1
                    await session.flush()
                    continue
                async with session.begin():
                    claimed = await _claim(session, withdrawal.id)
                    if claimed is None:
                        counters["skipped"] += 1
                        continue
                    status = await _deliver(
                        session, claimed, connection, stock, int(recipient_id)
                    )
                if status == "delivered":
                    counters["delivered"] += 1
                elif status == "failed":
                    counters["failed"] += 1
                else:
                    counters["queued"] += 1
        return counters


async def process_one(withdrawal_id: int) -> str | None:
    """Пробует обработать одну заявку сразу (после нажатия «Получить»)."""
    if not vault_configured():
        return None
    async with SessionLocal() as session:
        connection = await active_connection(session)
        if connection is None or not (
            connection.can_view_gifts and connection.can_transfer_gifts
        ):
            return None
        try:
            stock = await bank_stock(connection)
        except telegram_bot.BotApiError:
            return None
        recipient_id = await session.scalar(
            select(User.telegram_id).where(
                User.id == (await session.get(GiftWithdrawal, withdrawal_id)).user_id
            )
        )
        if recipient_id is None:
            return None
        async with session.begin():
            claimed = await _claim(session, withdrawal_id)
            if claimed is None:
                current = await session.get(GiftWithdrawal, withdrawal_id)
                return current.status if current else None
            status = await _deliver(session, claimed, connection, stock, int(recipient_id))
        return status


async def worker_loop() -> None:
    """Фоновый воркер: пока есть очередь — подарки уходят сами."""
    log.info("vault worker started (poll=%ss)", POLL_SECONDS)
    while True:
        try:
            await run_pass()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — воркер не должен умирать
            log.exception("vault worker pass failed")
        await asyncio.sleep(POLL_SECONDS)


def start_worker() -> asyncio.Task:
    global _worker_task
    if _worker_task is None or _worker_task.done():
        _worker_task = asyncio.create_task(worker_loop())
    return _worker_task


async def stop_worker() -> None:
    global _worker_task
    if _worker_task is not None:
        _worker_task.cancel()
        try:
            await _worker_task
        except asyncio.CancelledError:
            pass
        _worker_task = None


# ---------------------------------------------------------------- статусы

async def queue_stats(session: AsyncSession) -> dict:
    rows = await session.execute(
        select(GiftWithdrawal.status, func.count(GiftWithdrawal.id)).group_by(
            GiftWithdrawal.status
        )
    )
    stats = {"queued": 0, "processing": 0, "delivered": 0, "failed": 0, "uncertain": 0}
    for status, count in rows.all():
        stats[status] = int(count)
    stats["pending"] = stats["queued"] + stats["processing"]
    return stats


async def vault_status(session: AsyncSession) -> dict:
    """Состояние банка для админ-панели и профиля."""
    connection = await active_connection(session)
    stats = await queue_stats(session)
    ready = bool(
        connection is not None
        and connection.can_view_gifts
        and connection.can_transfer_gifts
    )

    stock: list[dict] = []
    stock_error = ""
    if connection is not None and connection.can_view_gifts:
        try:
            stock = await bank_stock(connection)
        except telegram_bot.BotApiError as exc:
            stock_error = str(exc)

    names: dict[str, int] = {}
    for owned in stock:
        titles = _gift_titles(owned) or ["—"]
        if transferable_gift([owned], titles[0]) is not None:
            names[titles[0]] = names.get(titles[0], 0) + 1

    available = sorted(
        ({"name": name, "count": count} for name, count in names.items()),
        key=lambda entry: entry["name"],
    )
    return {
        "owner_configured": vault_configured(),
        "owner_id": vault_owner_id(),
        "connected": connection is not None,
        "ready": ready,
        "can_view_gifts": bool(connection.can_view_gifts) if connection else False,
        "can_transfer_gifts": bool(connection.can_transfer_gifts) if connection else False,
        "connection_enabled": bool(connection.is_enabled) if connection else False,
        "connection_updated_at": (
            connection.updated_at.isoformat()
            if connection is not None and connection.updated_at
            else None
        ),
        "gifts_in_bank": len(stock),
        "available_gifts": available[:60],
        "stock_error": stock_error,
        "queue": stats,
        "poll_seconds": POLL_SECONDS,
    }


async def vault_flags(session: AsyncSession) -> dict:
    """Дешёвые флаки банка без обращений к Telegram — для healthcheck."""
    connection = await active_connection(session)
    stats = await queue_stats(session)
    return {
        "owner_configured": vault_configured(),
        "bank_connected": connection is not None,
        "bank_ready": bool(
            connection is not None
            and connection.can_view_gifts
            and connection.can_transfer_gifts
        ),
        "queue_pending": stats["pending"],
    }


async def user_withdrawals(session: AsyncSession, user_id: int) -> list[dict]:
    """Статусы выводов конкретного игрока."""
    rows = list(
        await session.scalars(
            select(GiftWithdrawal)
            .where(GiftWithdrawal.user_id == user_id)
            .order_by(GiftWithdrawal.updated_at.desc())
        )
    )
    return [
        {
            "inventory_id": row.inventory_id,
            "gift_name": row.gift_name,
            "status": row.status,
            "detail": row.detail,
            "attempts": int(row.attempts or 0),
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }
        for row in rows
    ]