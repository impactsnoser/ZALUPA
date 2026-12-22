"""Банк подарков и автоматический вывод.

«Банк» — личный Telegram-аккаунт проекта (через Telegram Business или
MTProto userbot), на котором лежат реальные подарки. Игрок выигрывает NFT в
кейсе/крафте/апгрейде/игре → конкретный owned_gift_id резервируется в банке
за этим игроком → при нажатии «Получить» бот передаёт именно этот
owned_gift_id через transferGift.

Архитектура:
1. sync_vault_stock() — сток банка ↔ локальная таблица VaultGift.
2. reserve_gift() — атомарный резерв available-подарка по base_name
   (SELECT ... FOR UPDATE SKIP LOCKED), статус reserved, привязка к инвентарю.
3. _deliver() — transferGift с конкретным owned_gift_id из VaultGift.
4. run_pass() / worker_loop() — очередь с ретраями, backoff, без двойных отправок.
5. reconcile() — сверка reserved/uncertain с реальным банком.

Обычные подарки (regular) через transferGift передать нельзя — Telegram
возвращает STARGIFT_NOT_UNIQUE. Для них отдельный путь: продажа за звёзды или
апгрейд до unique (upgradeGift) с явным лимитом Stars.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

import gift_userbot
import telegram_bot
from config import (
    DIGEST_CHAT_IDS,
    TELEGRAM_VAULT_OWNER_ID,
    VAULT_ALERTS_ENABLED,
    VAULT_LOW_STARS_THRESHOLD,
    VAULT_TRANSFER_STAR_LIMIT,
    VAULT_SYNC_INTERVAL_SECONDS,
    VAULT_WORKER_START_DELAY_SECONDS,
    VAULT_RESERVE_REQUIRED,
)
from database import (
    DATABASE_URL,
    Gift,
    GiftWithdrawal,
    InventoryItem,
    SessionLocal,
    TelegramBusinessConnection,
    User,
    VaultGift,
)

log = logging.getLogger(__name__)

POLL_SECONDS = max(2, int(os.getenv("VAULT_POLL_SECONDS", "6")))
BATCH_SIZE = max(1, int(os.getenv("VAULT_BATCH_SIZE", "10")))
STOCK_PAGE_SIZE = 100
FIRST_BACKOFF_SECONDS = 30
MAX_BACKOFF_SECONDS = 900

# --- Статусы VaultGift ---
VAULT_AVAILABLE = "available"
VAULT_RESERVED = "reserved"
VAULT_DELIVERED = "delivered"
VAULT_MISSING = "missing"

# --- Статусы заявок на вывод ---
WITHDRAWAL_QUEUED = "queued"
WITHDRAWAL_PROCESSING = "processing"
WITHDRAWAL_DELIVERED = "delivered"
WITHDRAWAL_FAILED = "failed"
WITHDRAWAL_UNCERTAIN = "uncertain"
WITHDRAWAL_CANCELLED = "cancelled"

_worker_task: asyncio.Task | None = None
_worker_last_pass: float = 0.0
_pass_lock = asyncio.Lock()
# Старт «в прошлом», чтобы первый синк не ждал интервал на свежем хосте,
# где monotonic() ещё мал и сентинел 0.0 сравнивается некорректно.
_last_sync: float = time.monotonic() - VAULT_SYNC_INTERVAL_SECONDS

# SQLite (локальная разработка) не умеет FOR UPDATE / SKIP LOCKED —
# такие запросы там просто не нужны, поэтому блокировку строк включаем
# только на Postgres.
_ROW_LOCKS = DATABASE_URL.startswith("postgresql")


def _row_lock(stmt, *, skip_locked: bool = False):
    if not _ROW_LOCKS:
        return stmt
    return stmt.with_for_update(skip_locked=skip_locked)


# ---------------------------------------------------------------- статус банка

def vault_owner_id() -> int:
    return int(TELEGRAM_VAULT_OWNER_ID or 0)


def vault_configured() -> bool:
    """Настроен ли банк хотя бы на уровне переменных окружения."""
    return gift_userbot.configured() or vault_owner_id() > 0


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


async def backend(
    session: AsyncSession,
) -> tuple[str | None, TelegramBusinessConnection | None]:
    """Чем выдаём: userbot (MTProto) или Business-бот.

    Userbot приоритетнее: он не зависит от прав Telegram Business.
    """
    if gift_userbot.configured():
        return "userbot", None
    connection = await active_connection(session)
    if (
        connection is not None
        and connection.can_view_gifts
        and connection.can_transfer_gifts
    ):
        return "business", connection
    return None, None


# ---------------------------------------------------------------- нормализация

def _slug(text: str) -> str:
    """Приводит название к виду slug: «Plush Pepe» -> «plushpepe»."""
    return "".join(ch for ch in (text or "").casefold() if ch.isalnum())


_TRAILING_NUMBER_RE = re.compile(r"\s*#\s*\d+\s*$")


def _base_title(text: str) -> str:
    """Убирает номер экземпляра из названия: «Plush Pepe #42» -> «Plush Pepe»."""
    return _TRAILING_NUMBER_RE.sub("", (text or "").strip()).strip()


def _name_keys(text: str | None) -> set[str]:
    """Варианты написания названия для сопоставления банка с каталогом."""
    raw = (text or "").strip().casefold()
    base = _base_title(raw)
    keys: set[str] = set()
    for value in (raw, base):
        if not value:
            continue
        keys.add(value)
        slug = _slug(value)
        if slug:
            keys.add(slug)
    return keys


def _ts_to_datetime(ts) -> datetime | None:
    """Unix timestamp (int/str) -> aware datetime или None."""
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc)
    except (TypeError, ValueError):
        return None


def _normalize_owned_gift(owned: dict) -> dict | None:
    """Приводит OwnedGift (Bot API) или userbot-сущность к общему виду для VaultGift.

    Bot API формат:
        {"type": "unique", "gift": {...UniqueGift...}, "owned_gift_id": "...",
         "can_be_transferred": true, "transfer_star_count": 0,
         "next_transfer_date": 1234567890}
    Userbot формат (из gift_userbot._normalize):
        {"kind": "unique", "gift": {"title": "...", "base_name": "..."},
         "owned_gift_id": "...", "next_transfer_date": ...,
         "transfer_star_count": ...}
    """
    # --- Userbot формат ---
    if owned.get("kind") and isinstance(owned.get("gift"), dict):
        kind = owned.get("kind")
        gift_info = owned.get("gift") or {}
        title = gift_info.get("title") or gift_info.get("base_name") or ""
        base_name = _base_title(gift_info.get("base_name") or title)
        owned_gift_id = str(owned.get("owned_gift_id") or "")
        if not owned_gift_id:
            return None
        return {
            "owned_gift_id": owned_gift_id,
            "kind": kind,  # "unique" | "regular"
            "base_name": base_name,
            "title": title,
            "model": None,
            "symbol": None,
            "backdrop": None,
            "number": None,
            "price_stars": 0,
            "can_be_transferred": bool(owned.get("can_be_transferred", kind == "unique")),
            "transfer_star_count": int(owned.get("transfer_star_count") or 0),
            "next_transfer_date": _ts_to_datetime(owned.get("next_transfer_date")),
            # В owned от userbot лежит живой Telethon-объект "saved" —
            # он не JSON-сериализуем и в БД не нужен, выкидываем его.
            "raw_json": json.dumps(
                {k: v for k, v in owned.items() if k != "saved"},
                ensure_ascii=False,
                default=str,
            ),
        }

    # --- Bot API формат ---
    gift_type = owned.get("type")
    gift_info = owned.get("gift") if isinstance(owned.get("gift"), dict) else {}

    if gift_type == "unique":
        # UniqueGift
        title = gift_info.get("name") or gift_info.get("base_name") or ""
        base_name = _base_title(gift_info.get("base_name") or title)
        model = gift_info.get("model")
        symbol = gift_info.get("symbol")
        backdrop = gift_info.get("backdrop")
        number = gift_info.get("number")
    elif gift_type == "regular":
        title = gift_info.get("title") or ""
        base_name = _base_title(title)
        model = symbol = backdrop = number = None
    else:
        return None

    if not base_name:
        return None

    owned_gift_id = str(owned.get("owned_gift_id") or "")
    if not owned_gift_id:
        return None

    return {
        "owned_gift_id": owned_gift_id,
        "kind": gift_type,
        "base_name": base_name,
        "title": title,
        "model": json.dumps(model, ensure_ascii=False) if isinstance(model, dict) else None,
        "symbol": json.dumps(symbol, ensure_ascii=False) if isinstance(symbol, dict) else None,
        "backdrop": json.dumps(backdrop, ensure_ascii=False) if isinstance(backdrop, dict) else None,
        "number": number,
        "price_stars": int(gift_info.get("star_count") or 0),
        "can_be_transferred": bool(owned.get("can_be_transferred")),
        "transfer_star_count": int(owned.get("transfer_star_count") or 0),
        "next_transfer_date": _ts_to_datetime(owned.get("next_transfer_date")),
        "raw_json": json.dumps(owned, ensure_ascii=False),
    }


def _matches_base_name(vault_gift: VaultGift, wanted_lc: str) -> bool:
    """Проверяет, подходит ли VaultGift по базовому названию.

    Сравнивает с учётом регистра, пробелов, пунктуации (апострофы/дефисы),
    номеров экземпляров вида «#42» и альтернативного title подарка.
    """
    wanted_keys = _name_keys(wanted_lc)
    if not wanted_keys:
        return False
    gift_keys = _name_keys(vault_gift.base_name) | _name_keys(vault_gift.title)
    return bool(wanted_keys & gift_keys)


def matches_base_name(vault_gift: VaultGift, name: str | None) -> bool:
    """Публичная проверка соответствия подарка банка названию из каталога."""
    return _matches_base_name(vault_gift, (name or "").casefold())


# ---------------------------------------------------------------- сток банка

async def refresh_stock_if_stale(max_age_seconds: int = 10) -> dict | None:
    """Обновить сток банка по требованию (например, при нажатии «Получить»).

    Не чаще раза в ``max_age_seconds``, чтобы повторные клики не дёргали
    Telegram. Работает в отдельной сессии: вызывающий запрос может держать
    свою транзакцию и блокировки строк.
    """
    global _last_sync
    if not vault_configured():
        return None
    if time.monotonic() - _last_sync < max_age_seconds:
        return None
    try:
        async with SessionLocal() as session:
            return await sync_vault_stock(session)
    except Exception as exc:  # noqa: BLE001 — вывод не должен падать из-за синка
        log.warning("vault: on-demand sync failed: %s", exc)
        return {"synced": 0, "error": str(exc)}
    finally:
        _last_sync = time.monotonic()


async def _fetch_business_stock(connection, limit: int = STOCK_PAGE_SIZE) -> list[dict]:
    """Все подарки банка через Business API с пагинацией по next_offset."""
    gifts: list[dict] = []
    offset = ""
    while True:
        payload = await telegram_bot.get_business_account_gifts(
            connection.id, limit=limit, offset=offset
        )
        batch = payload.get("gifts") if isinstance(payload, dict) else None
        if not isinstance(batch, list) or not batch:
            break
        gifts.extend(gift for gift in batch if isinstance(gift, dict))
        next_offset = payload.get("next_offset") or ""
        if not next_offset or len(batch) < limit:
            break
        offset = next_offset
    return gifts


async def sync_vault_stock(
    session: AsyncSession,
    backend_name: str | None = None,
    connection: TelegramBusinessConnection | None = None,
) -> dict:
    """Синхронизировать сток банка с локальной таблицей VaultGift.

    Подарки из банка upsert'ятся по owned_gift_id. Пропавшие из банка
    (available/missing) помечаются missing. Зарезервированные и доставленные
    не трогаются.
    """
    global _last_sync
    if backend_name is None:
        backend_name, connection = await backend(session)
    if backend_name is None:
        return {"synced": 0, "error": "банк не настроен"}

    try:
        if backend_name == "userbot":
            raw_stock = await gift_userbot.stock(force=True)
        else:
            raw_stock = await _fetch_business_stock(connection)
    except (telegram_bot.BotApiError, gift_userbot.UserbotError) as exc:
        log.warning("vault: не удалось загрузить банк: %s", exc)
        return {"synced": 0, "error": str(exc)}

    now = datetime.now(timezone.utc)
    seen_ids: set[str] = set()
    synced = 0

    for raw in raw_stock:
        norm = _normalize_owned_gift(raw)
        if norm is None:
            continue
        owned_gift_id = norm["owned_gift_id"]
        seen_ids.add(owned_gift_id)

        existing = await session.scalar(
            select(VaultGift).where(VaultGift.owned_gift_id == owned_gift_id)
        )

        if existing is None:
            vg = VaultGift(**norm, status=VAULT_AVAILABLE, synced_at=now)
            session.add(vg)
            synced += 1
        else:
            # Обновляем поля из банка, но не трогаем status registered/delivered
            # и инвентарную привязку.
            existing.kind = norm["kind"]
            existing.base_name = norm["base_name"]
            existing.title = norm["title"]
            existing.model = norm["model"]
            existing.symbol = norm["symbol"]
            existing.backdrop = norm["backdrop"]
            existing.number = norm["number"]
            existing.price_stars = norm["price_stars"]
            existing.can_be_transferred = norm["can_be_transferred"]
            existing.transfer_star_count = norm["transfer_star_count"]
            existing.next_transfer_date = norm["next_transfer_date"]
            existing.raw_json = norm["raw_json"]
            existing.synced_at = now
            synced += 1

    # Помечаем пропавшие из банка как missing (только available/missing)
    all_db = await session.scalars(select(VaultGift))
    for vg in all_db.all():
        if (
            vg.owned_gift_id not in seen_ids
            and vg.status in (VAULT_AVAILABLE, VAULT_MISSING)
        ):
            vg.status = VAULT_MISSING
            vg.synced_at = now

    await session.commit()
    _last_sync = time.monotonic()
    return {"synced": synced, "error": ""}


# ---------------------------------------------------------------- резерв

async def reserve_gift(
    session: AsyncSession, user_id: int, base_name: str
) -> VaultGift | None:
    """Зарезервировать конкретный подарок из банка по base_name.

    Aтомарно: SELECT ... FOR UPDATE SKIP LOCKED — несколько воркеров или
    параллельных вызовов не зарезервируют один подарок дважды.
    Возвращает VaultGift (статус reserved) или None, если нет подходящего.
    """
    wanted = (base_name or "").strip()
    if not wanted:
        return None
    wanted_lc = wanted.casefold()

    # Фаза 1: подбор кандидатов БЕЗ блокировки. SQL-точное сравнение имён
    # бесполезно (пунктуация «Durov’s»/«Durov's», номера «#42» и прочее
    # не совпадают с каталогом), поэтому фильтруем в Python.
    rows = await session.scalars(
        select(VaultGift)
        .where(VaultGift.status == VAULT_AVAILABLE)
        .execution_options(populate_existing=True)
    )
    candidate_ids = [
        vg.id
        for vg in rows.all()
        if vg.kind == "unique" and _matches_base_name(vg, wanted_lc)
    ]
    if not candidate_ids:
        return None

    # Фаза 2: блокируем ТОЛЬКО кандидатов. Параллельный резерв (воркер или
    # другой игрок) не увидит занятые строки, а не весь банк целиком.
    now = datetime.now(timezone.utc)
    locked_rows = await session.scalars(
        _row_lock(
            select(VaultGift)
            .where(
                VaultGift.id.in_(candidate_ids),
                VaultGift.status == VAULT_AVAILABLE,
            )
            .order_by(VaultGift.created_at.asc())
            .execution_options(populate_existing=True),
            skip_locked=True,
        )
    )

    for vg in locked_rows.all():
        if vg.kind != "unique":
            continue
        if not _matches_base_name(vg, wanted_lc):
            continue
        if not vg.can_be_transferred:
            continue
        if vg.next_transfer_date and vg.next_transfer_date > now:
            continue
        if vg.transfer_star_count > VAULT_TRANSFER_STAR_LIMIT:
            continue

        vg.status = VAULT_RESERVED
        vg.reserved_at = now
        await session.flush()
        log.info(
            "vault: reserved %s (base=%s) for user %s",
            vg.owned_gift_id,
            wanted,
            user_id,
        )
        return vg

    return None


async def release_gift(session: AsyncSession, vault_gift: VaultGift) -> None:
    """Освободить зарезервированный подарок обратно в available."""
    vault_gift.status = VAULT_AVAILABLE
    vault_gift.inventory_id = None
    await session.flush()


async def get_reserved_for_item(
    session: AsyncSession, inventory_id: int
) -> VaultGift | None:
    """Найти зарезервированный VaultGift, привязанный к предмету инвентаря."""
    return await session.scalar(
        select(VaultGift).where(
            VaultGift.inventory_id == inventory_id,
            VaultGift.status == VAULT_RESERVED,
        )
    )


async def bind_gift_to_inventory(
    session: AsyncSession, vault_gift: VaultGift, inventory_id: int
) -> None:
    """Привязать зарезервированный подарок к предмету инвентаря."""
    vault_gift.inventory_id = inventory_id
    await session.flush()


# Статусы заявок, при которых предмет уже обещан выводом и не должен
# расходоваться в апгрейде/продаже/крафте (иначе заявка потом доставит
# второй подарок за уже потраченный предмет).
ACTIVE_WITHDRAWAL_STATUSES = (
    WITHDRAWAL_QUEUED,
    WITHDRAWAL_PROCESSING,
    WITHDRAWAL_UNCERTAIN,
)


async def locked_inventory_ids(
    session: AsyncSession, inventory_ids: list[int]
) -> set[int]:
    """Предметы, залоченные под вывод: активная заявка или reserved-привязка."""
    if not inventory_ids:
        return set()
    locked = set(
        await session.scalars(
            select(GiftWithdrawal.inventory_id).where(
                GiftWithdrawal.inventory_id.in_(inventory_ids),
                GiftWithdrawal.status.in_(ACTIVE_WITHDRAWAL_STATUSES),
            )
        )
    )
    locked.update(
        await session.scalars(
            select(VaultGift.inventory_id).where(
                VaultGift.inventory_id.in_(inventory_ids),
                VaultGift.status == VAULT_RESERVED,
            )
        )
    )
    return {item_id for item_id in locked if item_id is not None}


# ---------------------------------------------------------------- реконциляция

async def reconcile(session: AsyncSession) -> dict:
    """Сверять зарезервированные/неопределённые подарки с реальным банком.

    - reserved подарок исчез из банка и инвентаря нет → помечаем delivered
      (подарок уже ушёл, статус не обновился).
    - reserved подарок исчез из банка, но инвентарь есть → освобождаем back
      в available (подарок удалён без передачи).
    - uncertain заявка: подарок больше нет в банке → delivered.
    """
    backend_name, connection = await backend(session)
    if backend_name is None:
        return {"checked": 0, "fixed": 0, "error": "банк не настроен"}

    try:
        if backend_name == "userbot":
            raw_stock = await gift_userbot.stock(force=True)
        else:
            raw_stock = await _fetch_business_stock(connection)
    except (telegram_bot.BotApiError, gift_userbot.UserbotError) as exc:
        return {"checked": 0, "fixed": 0, "error": str(exc)}

    bank_ids: set[str] = set()
    for raw in raw_stock:
        norm = _normalize_owned_gift(raw)
        if norm:
            bank_ids.add(norm["owned_gift_id"])

    now = datetime.now(timezone.utc)
    checked = 0
    fixed = 0

    # reserved подарки, которых больше нет в банке
    reserved = await session.scalars(select(VaultGift).where(VaultGift.status == VAULT_RESERVED))
    for vg in reserved.all():
        checked += 1
        if vg.owned_gift_id not in bank_ids:
            if vg.inventory_id is None:
                # Нет инвентаря — значит, подарок уже выдан, но статус не обновился
                vg.status = VAULT_DELIVERED
                fixed += 1
            else:
                # Есть инвентарь — подарок исчез без передачи, освобождаем
                vg.status = VAULT_AVAILABLE
                vg.inventory_id = None
                vg.reserved_at = None
                fixed += 1
        elif vg.inventory_id is None:
            # Резерв без инвентаря дольше 24 ч — освобождаем (клиент не нажал «Получить»)
            if vg.reserved_at and (now - vg.reserved_at).total_seconds() > 86400:
                vg.status = VAULT_AVAILABLE
                vg.reserved_at = None
                fixed += 1

    # uncertain заявки
    uncertain = await session.scalars(
        select(GiftWithdrawal).where(GiftWithdrawal.status == WITHDRAWAL_UNCERTAIN)
    )
    for wd in uncertain.all():
        checked += 1
        if wd.vault_gift_id:
            vg = await session.get(VaultGift, wd.vault_gift_id)
            if vg and vg.owned_gift_id not in bank_ids:
                wd.status = WITHDRAWAL_DELIVERED
                wd.detail = None
                wd.next_attempt_at = None
                vg.status = VAULT_DELIVERED
                await session.execute(
                    delete(InventoryItem).where(InventoryItem.id == wd.inventory_id)
                )
                fixed += 1

    await session.commit()
    return {"checked": checked, "fixed": fixed, "error": ""}


# ---------------------------------------------------------------- очередь

def _backoff(attempts: int) -> int:
    return min(FIRST_BACKOFF_SECONDS * max(attempts, 1), MAX_BACKOFF_SECONDS)


async def enqueue(
    session: AsyncSession,
    item,
    user_id: int,
    gift_name: str,
    vault_gift_id: int | None = None,
) -> GiftWithdrawal:
    """Поставить предмет в очередь на вывод (идемпотентно по inventory_id).

    Если передан vault_gift_id — привязываем конкретный зарезервированный
    подарок к заявке.
    """
    withdrawal = await session.scalar(
        select(GiftWithdrawal)
        .where(GiftWithdrawal.inventory_id == item.id)
        .with_for_update()
    )
    if withdrawal is None:
        withdrawal = GiftWithdrawal(
            inventory_id=item.id,
            user_id=user_id,
            vault_gift_id=vault_gift_id,
            owned_gift_id="",
            gift_name=gift_name,
            status=WITHDRAWAL_QUEUED,
        )
        session.add(withdrawal)
    elif withdrawal.status == WITHDRAWAL_DELIVERED:
        return withdrawal
    else:
        withdrawal.gift_name = gift_name
        withdrawal.status = WITHDRAWAL_QUEUED
        withdrawal.detail = None
        if vault_gift_id is not None:
            withdrawal.vault_gift_id = vault_gift_id
        withdrawal.owned_gift_id = ""
        withdrawal.attempts = 0
        withdrawal.next_attempt_at = None
    await session.flush()
    return withdrawal


async def cancel_withdrawal(
    session: AsyncSession, withdrawal_id: int, user_id: int
) -> tuple[GiftWithdrawal | None, str | None]:
    """Отменить заявку игрока, пока она ждёт в очереди (queued).

    Возвращает (заявка, None) при успехе, (None, None) если заявки нет или
    она не принадлежит пользователю, (заявка, текст) если отменить уже нельзя.
    Зарезервированный подарок возвращается в available, предмет инвентаря
    разлочивается и снова доступен для апгрейда/продажи/крафта.
    """
    withdrawal = await session.scalar(
        select(GiftWithdrawal)
        .where(
            GiftWithdrawal.id == withdrawal_id,
            GiftWithdrawal.user_id == user_id,
        )
        .with_for_update()
    )
    if withdrawal is None:
        return None, None
    if withdrawal.status != WITHDRAWAL_QUEUED:
        return withdrawal, (
            "Отменить можно только заявку, которая ещё ждёт в очереди. "
            f"Текущий статус: {withdrawal.status}."
        )
    if withdrawal.vault_gift_id:
        vault_gift = await session.get(VaultGift, withdrawal.vault_gift_id)
        if vault_gift is not None and vault_gift.status == VAULT_RESERVED:
            await release_gift(session, vault_gift)
            vault_gift.reserved_at = None
    withdrawal.status = WITHDRAWAL_CANCELLED
    withdrawal.detail = None
    withdrawal.next_attempt_at = None
    await session.flush()
    return withdrawal, None


async def _claim(session: AsyncSession, withdrawal_id: int) -> GiftWithdrawal | None:
    """Занять строку очереди. Вернуть её или None, если занята/ждёт."""
    now = datetime.now(timezone.utc)
    withdrawal = await session.scalar(
        select(GiftWithdrawal)
        .where(GiftWithdrawal.id == withdrawal_id)
        .with_for_update()
    )
    if withdrawal is None:
        return None
    if withdrawal.status != WITHDRAWAL_QUEUED:
        return None
    if withdrawal.next_attempt_at is not None and withdrawal.next_attempt_at > now:
        return None
    withdrawal.status = WITHDRAWAL_PROCESSING
    withdrawal.attempts = (withdrawal.attempts or 0) + 1
    withdrawal.updated_at = now
    await session.flush()
    return withdrawal


async def _find_userbot_gift(owned_gift_id: str) -> dict | None:
    """Найти подарок в стоке userbot по owned_gift_id (msg_id)."""
    stock = await gift_userbot.stock(force=True)
    for item in stock:
        if (
            item.get("owned_gift_id") == owned_gift_id
            and item.get("kind") == "unique"
        ):
            return item
    return None


async def _deliver(
    session: AsyncSession,
    withdrawal: GiftWithdrawal,
    backend_name: str,
    connection: TelegramBusinessConnection | None,
    recipient_id: int,
    recipient_username: str | None,
) -> str:
    """Передать зарезервированный подарок игроку. Вернуть новый статус.

    Использует конкретный owned_gift_id из VaultGift — не ищет по названию.
    """
    vault_gift = None
    if withdrawal.vault_gift_id:
        vault_gift = await session.get(VaultGift, withdrawal.vault_gift_id)

    # Предмет мог исчезнуть из инвентаря (апгрейд/продажа/крафт до фикса
    # блокировки). Доставлять нечего и нельзя: освобождаем резерв и
    # закрываем заявку, иначе игрок получит второй подарок за потраченный.
    item_exists = await session.scalar(
        select(InventoryItem.id).where(InventoryItem.id == withdrawal.inventory_id)
    )
    if item_exists is None:
        if vault_gift is not None and vault_gift.status == VAULT_RESERVED:
            await release_gift(session, vault_gift)
            vault_gift.reserved_at = None
        withdrawal.status = WITHDRAWAL_FAILED
        withdrawal.detail = (
            "Предмет больше не в инвентаре: заявка отменена автоматически."
        )
        withdrawal.next_attempt_at = None
        await session.flush()
        log.info(
            "vault: withdrawal %s cancelled — inventory item %s is gone",
            withdrawal.id,
            withdrawal.inventory_id,
        )
        return WITHDRAWAL_FAILED

    if vault_gift is None:
        # Нет зарезервированного подарка — пробуем зарезервировать сейчас
        vault_gift = await reserve_gift(session, withdrawal.user_id, withdrawal.gift_name)
        if vault_gift is None:
            withdrawal.status = WITHDRAWAL_QUEUED
            withdrawal.detail = (
                "Нет этого подарка в банке. Ожидайте пополнения стока."
            )
            withdrawal.next_attempt_at = datetime.now(timezone.utc) + timedelta(
                seconds=_backoff(withdrawal.attempts)
            )
            await session.flush()
            return WITHDRAWAL_QUEUED
        withdrawal.vault_gift_id = vault_gift.id
        await bind_gift_to_inventory(session, vault_gift, withdrawal.inventory_id)

    owned_gift_id = vault_gift.owned_gift_id
    now = datetime.now(timezone.utc)

    # Проверяем возможность передачи
    if not vault_gift.can_be_transferred:
        withdrawal.status = WITHDRAWAL_FAILED
        withdrawal.detail = (
            "Этот подарок нельзя передать: ограничение Telegram "
            "(не коллекционный или заблокирован для передачи)."
        )
        await session.flush()
        return WITHDRAWAL_FAILED

    if vault_gift.next_transfer_date and vault_gift.next_transfer_date > now:
        withdrawal.status = WITHDRAWAL_QUEUED
        withdrawal.detail = (
            f"Подарок можно передать после "
            f"{vault_gift.next_transfer_date.strftime('%d.%m.%Y %H:%M')}."
        )
        withdrawal.next_attempt_at = now + timedelta(
            seconds=_backoff(withdrawal.attempts)
        )
        await session.flush()
        return WITHDRAWAL_QUEUED

    transfer_star_count = int(vault_gift.transfer_star_count or 0)
    if transfer_star_count > VAULT_TRANSFER_STAR_LIMIT:
        withdrawal.status = WITHDRAWAL_FAILED
        withdrawal.detail = (
            f"Передача стоит {transfer_star_count} Stars. "
            f"Лимит банка: {VAULT_TRANSFER_STAR_LIMIT}. "
            "Тратить звёзды банка не разрешено без явной настройки."
        )
        await session.flush()
        return WITHDRAWAL_FAILED

    withdrawal.owned_gift_id = owned_gift_id
    await session.flush()

    try:
        if backend_name == "userbot":
            item = await _find_userbot_gift(owned_gift_id)
            if item is None:
                raise gift_userbot.UserbotError(
                    "Подарок не найден в стоке userbot", permanent=True
                )
            await gift_userbot.transfer(item, recipient_username or recipient_id)
        else:
            await telegram_bot.transfer_business_gift(
                business_connection_id=connection.id,
                owned_gift_id=owned_gift_id,
                recipient_id=recipient_id,
                star_count=transfer_star_count if transfer_star_count > 0 else 0,
            )
    except (telegram_bot.BotApiError, gift_userbot.UserbotError) as exc:
        # Таймаут мог случиться уже после передачи: не повторяем вслепую.
        permanent = bool(getattr(exc, "permanent", False))
        if permanent:
            status = WITHDRAWAL_FAILED
        elif exc.uncertain:
            status = WITHDRAWAL_UNCERTAIN
        else:
            status = WITHDRAWAL_QUEUED
        withdrawal.status = status
        withdrawal.detail = str(exc)[:500]
        withdrawal.next_attempt_at = (
            None
            if (exc.uncertain or permanent)
            else datetime.now(timezone.utc) + timedelta(
                seconds=_backoff(withdrawal.attempts)
            )
        )
        await session.flush()
        log.warning(
            "vault: transfer %s -> %s failed: %s (status=%s)",
            owned_gift_id,
            recipient_id,
            exc,
            status,
        )
        return status

    # Подарок ушёл к игроку
    if transfer_star_count > 0:
        log.info(
            "vault: spent %d Stars for transfer of %s to %s",
            transfer_star_count,
            owned_gift_id,
            recipient_id,
        )

    vault_gift.status = VAULT_DELIVERED
    await session.execute(
        delete(InventoryItem).where(InventoryItem.id == withdrawal.inventory_id)
    )
    withdrawal.status = WITHDRAWAL_DELIVERED
    withdrawal.detail = None
    withdrawal.next_attempt_at = None
    await session.flush()
    log.info(
        "vault: delivered %s to %s", owned_gift_id, recipient_id
    )
    return WITHDRAWAL_DELIVERED


async def _notify_result(
    telegram_id: int, gift_name: str, status: str, detail: str | None
) -> None:
    """Сообщить игроку в бота итог вывода (доставлено/ошибка).

    Вызывать только после commit: иначе можно уведомить о результате,
    который транзакция откатит. Ошибки отправки глушим — уведомление
    не должно ронять проход очереди.
    """
    if status == WITHDRAWAL_DELIVERED:
        text = f"🎁 Подарок «{gift_name}» доставлен вам в Telegram."
    elif status == WITHDRAWAL_FAILED:
        reason = (detail or "Попробуйте ещё раз из приложения.")[:300]
        text = (
            f"⚠️ Не удалось доставить подарок «{gift_name}».\n"
            f"{reason}\n"
            "Подробности — в профиле приложения, раздел инвентаря."
        )
    else:
        return
    try:
        await telegram_bot.send_message(int(telegram_id), text)
    except Exception as exc:  # noqa: BLE001 — уведомление не критично
        log.warning("vault: notify %s failed: %s", telegram_id, exc)


# ---------------------------------------------------------------- проход очереди

async def run_pass(limit: int = BATCH_SIZE) -> dict:
    """Один проход очереди. Никогда не бросает исключений."""
    async with _pass_lock:
        counters = {
            "delivered": 0,
            "queued": 0,
            "failed": 0,
            "uncertain": 0,
            "skipped": 0,
        }
        if not vault_configured():
            return counters
        async with SessionLocal() as session:
            backend_name, connection = await backend(session)
            if backend_name is None:
                return counters

            rows = list(
                await session.scalars(
                    _row_lock(
                        select(GiftWithdrawal)
                        .where(GiftWithdrawal.status == WITHDRAWAL_QUEUED)
                        .order_by(GiftWithdrawal.created_at)
                        .limit(limit),
                        skip_locked=True,
                    )
                )
            )
            if not rows:
                return counters

            for withdrawal in rows:
                recipient = (
                    await session.execute(
                        select(User.telegram_id, User.username).where(
                            User.id == withdrawal.user_id
                        )
                    )
                ).first()
                if recipient is None:
                    withdrawal.status = WITHDRAWAL_FAILED
                    withdrawal.detail = "Игрок не найден"
                    withdrawal.updated_at = datetime.now(timezone.utc)
                    await session.commit()
                    counters["failed"] += 1
                    continue
                recipient_id, recipient_username = recipient
                claimed = await _claim(session, withdrawal.id)
                if claimed is None:
                    counters["skipped"] += 1
                    await session.rollback()
                    continue
                try:
                    status = await _deliver(
                        session,
                        claimed,
                        backend_name,
                        connection,
                        int(recipient_id),
                        recipient_username,
                    )
                    await session.commit()
                    if status in (WITHDRAWAL_DELIVERED, WITHDRAWAL_FAILED):
                        await _notify_result(
                            int(recipient_id), claimed.gift_name, status, claimed.detail
                        )
                except Exception:  # noqa: BLE001 — одна заявка не роняет проход
                    await session.rollback()
                    log.exception("vault: заявка %s не обработана", withdrawal.id)
                    counters["failed"] += 1
                    continue
                if status == WITHDRAWAL_DELIVERED:
                    counters["delivered"] += 1
                elif status == WITHDRAWAL_FAILED:
                    counters["failed"] += 1
                elif status == WITHDRAWAL_UNCERTAIN:
                    counters["uncertain"] += 1
                else:
                    counters["queued"] += 1
        return counters


async def process_one(withdrawal_id: int) -> str | None:
    """Пробует обработать одну заявку сразу (после нажатия «Получить»)."""
    if not vault_configured():
        return None
    async with SessionLocal() as session:
        backend_name, connection = await backend(session)
        if backend_name is None:
            return None
        current = await session.get(GiftWithdrawal, withdrawal_id)
        if current is None:
            return None
        recipient = (
            await session.execute(
                select(User.telegram_id, User.username).where(
                    User.id == current.user_id
                )
            )
        ).first()
        if recipient is None:
            return None
        recipient_id, recipient_username = recipient
        claimed = await _claim(session, withdrawal_id)
        if claimed is None:
            await session.rollback()
            current = await session.get(GiftWithdrawal, withdrawal_id)
            return current.status if current else None
        try:
            status = await _deliver(
                session,
                claimed,
                backend_name,
                connection,
                int(recipient_id),
                recipient_username,
            )
            await session.commit()
            if status in (WITHDRAWAL_DELIVERED, WITHDRAWAL_FAILED):
                await _notify_result(
                    int(recipient_id), claimed.gift_name, status, claimed.detail
                )
        except Exception:  # noqa: BLE001 — заявка останется в очереди
            await session.rollback()
            log.exception("vault: заявка %s не обработана сразу", withdrawal_id)
            return None
        return status


# ---------------------------------------------------------------- алерты админам

# Троттлинг алертов по ключу (in-memory): однотипное предупреждение не чаще
# раза в час, чтобы мёртвая сессия не спамила админов каждые 6 секунд.
ALERT_THROTTLE_SECONDS = 3600
_alert_last_sent: dict[str, float] = {}

# Очередь считается зависшей, если заявка ждёт дольше этого.
QUEUE_STUCK_MINUTES = 30
# Всплеск failed: столько failed за последний час — уже аномалия.
FAILED_SPIKE_THRESHOLD = 5
FAILED_SPIKE_WINDOW = timedelta(hours=1)

_SESSION_DEAD_MARKERS = (
    "authorization key",
    "two different ip",
    "session file",
    "not authorized",
    "сессия userbot не авторизована",
    "auth_key",
)


async def _send_alert(key: str, text: str) -> bool:
    """Отправить алерт получателям DIGEST_CHAT_IDS с троттлингом по ключу."""
    if not VAULT_ALERTS_ENABLED or not DIGEST_CHAT_IDS:
        return False
    now = time.monotonic()
    # NB: без сентинела 0.0 — на свежезагруженном хосте monotonic() может
    # быть меньше окна троттлинга, и «никогда не отправляли» ложно
    # срабатывало как «отправляли только что» (CI падал именно на этом).
    last_sent = _alert_last_sent.get(key)
    if last_sent is not None and now - last_sent < ALERT_THROTTLE_SECONDS:
        return False
    _alert_last_sent[key] = now
    sent = False
    for chat_id in sorted(DIGEST_CHAT_IDS):
        try:
            await telegram_bot.send_message(chat_id, text)
            sent = True
        except Exception as exc:  # noqa: BLE001 — один получатель не блокирует остальных
            log.warning("vault alert to %s failed: %s", chat_id, exc)
    return sent


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


async def _count_where(session: AsyncSession, stmt) -> int:
    return int(await session.scalar(stmt) or 0)


async def check_vault_alerts(
    session: AsyncSession, stock_error: str | None = None
) -> dict[str, bool]:
    """Проверить здоровье банка и послать алерты админам при проблемах.

    Вызывается воркером после очередной синхронизации стока. Каждая
    проверка изолирована: падение одной не должно ломать остальные.
    Возвращает {ключ_алерта: отправлен}.
    """
    sent: dict[str, bool] = {}
    now = datetime.now(timezone.utc)

    # Мёртвая сессия userbot (ключ отозван Telegram за два IP одновременно).
    err_lc = (stock_error or "").casefold()
    if any(marker in err_lc for marker in _SESSION_DEAD_MARKERS):
        sent["session_dead"] = await _send_alert(
            "session_dead",
            "🚨 Банк подарков недоступен: Telegram отозвал сессию userbot.\n"
            f"Ошибка: {stock_error}\n"
            "Перевыпустите TELEGRAM_USER_SESSION (backend/userbot_login.py) "
            "и замените переменную в Railway. Сессия должна использоваться "
            "только одним процессом и с одного места.",
        )

    # Зависшая очередь: заявки queued старше порога.
    try:
        stuck_cutoff = now - timedelta(minutes=QUEUE_STUCK_MINUTES)
        stuck_count = await _count_where(
            session,
            select(func.count(GiftWithdrawal.id)).where(
                GiftWithdrawal.status == WITHDRAWAL_QUEUED,
                GiftWithdrawal.created_at < stuck_cutoff,
            ),
        )
        if stuck_count:
            oldest = _aware(
                await session.scalar(
                    select(GiftWithdrawal.created_at)
                    .where(GiftWithdrawal.status == WITHDRAWAL_QUEUED)
                    .order_by(GiftWithdrawal.created_at.asc())
                    .limit(1)
                )
            )
            age_min = (
                int((now - oldest).total_seconds() // 60) if oldest else QUEUE_STUCK_MINUTES
            )
            sent["queue_stuck"] = await _send_alert(
                "queue_stuck",
                f"⏳ Зависшая очередь вывода: {stuck_count} заяв(ки) ждут "
                f"больше {QUEUE_STUCK_MINUTES} мин (самая старая — {age_min} мин).",
            )
    except Exception:  # noqa: BLE001
        log.exception("vault alert check: queue_stuck failed")

    # Всплеск неудачных доставок за последний час.
    try:
        failed_recent = await _count_where(
            session,
            select(func.count(GiftWithdrawal.id)).where(
                GiftWithdrawal.status == WITHDRAWAL_FAILED,
                GiftWithdrawal.updated_at >= now - FAILED_SPIKE_WINDOW,
            ),
        )
        if failed_recent >= FAILED_SPIKE_THRESHOLD:
            sent["failed_spike"] = await _send_alert(
                "failed_spike",
                f"⚠️ Всплеск ошибок вывода: {failed_recent} failed за последний час "
                f"(порог {FAILED_SPIKE_THRESHOLD}). Смотрите детали заявок в админ-панели.",
            )
    except Exception:  # noqa: BLE001
        log.exception("vault alert check: failed_spike failed")

    # Пустой сток при живой очереди: доставлять просто нечем.
    try:
        pending = await _count_where(
            session,
            select(func.count(GiftWithdrawal.id)).where(
                GiftWithdrawal.status.in_((WITHDRAWAL_QUEUED, WITHDRAWAL_PROCESSING))
            ),
        )
        available = await _count_where(
            session,
            select(func.count(VaultGift.id)).where(VaultGift.status == VAULT_AVAILABLE),
        )
        if pending > 0 and available == 0:
            sent["empty_stock"] = await _send_alert(
                "empty_stock",
                f"📦 В банке нет доступных подарков, а в очереди {pending} заяв(ки) "
                "на вывод. Пополните сток аккаунта-банка.",
            )
    except Exception:  # noqa: BLE001
        log.exception("vault alert check: empty_stock failed")

    # Низкий баланс Stars на аккаунте-банке (только userbot-бэкенд).
    try:
        backend_name, _connection = await backend(session)
        if backend_name == "userbot":
            balance = await gift_userbot.stars_balance()
            if balance is not None and balance < VAULT_LOW_STARS_THRESHOLD:
                sent["low_stars"] = await _send_alert(
                    "low_stars",
                    f"⭐ На аккаунте-банке мало Stars: {balance} "
                    f"(порог предупреждения {VAULT_LOW_STARS_THRESHOLD}). "
                    "Платные передачи могут остановиться.",
                )
    except Exception:  # noqa: BLE001
        log.exception("vault alert check: low_stars failed")

    return sent


# ---------------------------------------------------------------- воркер

async def worker_loop() -> None:
    """Фоновый воркер: разбирает очередь и периодически синхронизирует сток."""
    global _worker_last_pass
    log.info("vault worker started (poll=%ss)", POLL_SECONDS)
    if VAULT_WORKER_START_DELAY_SECONDS > 0:
        await asyncio.sleep(VAULT_WORKER_START_DELAY_SECONDS)
    while True:
        try:
            await run_pass()
            _worker_last_pass = time.monotonic()
            # Периодическая синхронизация стока банка
            global _last_sync
            now = time.monotonic()
            if now - _last_sync >= VAULT_SYNC_INTERVAL_SECONDS:
                try:
                    async with SessionLocal() as session:
                        sync_result = await sync_vault_stock(session)
                        try:
                            await check_vault_alerts(
                                session, sync_result.get("error") or None
                            )
                        except Exception:  # noqa: BLE001 — алерты не роняют воркер
                            log.exception("vault alert check failed")
                finally:
                    # И при ошибке: иначе при мёртвом userbot синк будет
                    # долбить Telegram каждые POLL_SECONDS, а не по интервалу.
                    _last_sync = time.monotonic()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — воркер не должен умирать
            log.exception("vault worker pass failed")
            _worker_last_pass = time.monotonic()
        await asyncio.sleep(POLL_SECONDS)


async def start_worker() -> asyncio.Task:
    global _worker_task
    if _worker_task is None or _worker_task.done():
        _worker_task = asyncio.create_task(worker_loop())
    return _worker_task


def worker_status() -> dict:
    """Жив ли фоновый воркер и когда был последний проход (для /api/health)."""
    alive = _worker_task is not None and not _worker_task.done()
    ago = (
        round(time.monotonic() - _worker_last_pass, 1) if _worker_last_pass else None
    )
    return {"alive": alive, "last_pass_seconds_ago": ago}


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
    stats = {
        "queued": 0,
        "processing": 0,
        "delivered": 0,
        "failed": 0,
        "uncertain": 0,
    }
    for status, count in rows.all():
        stats[status] = int(count)
    stats["pending"] = stats["queued"] + stats["processing"]
    return stats


async def vault_status(session: AsyncSession) -> dict:
    """Состояние банка для админ-панели и профиля."""
    backend_name, connection = await backend(session)
    stats = await queue_stats(session)
    ready = backend_name is not None

    # Статистика VaultGift
    vg_stats = await session.execute(
        select(VaultGift.status, func.count(VaultGift.id)).group_by(VaultGift.status)
    )
    vg_counts: dict[str, int] = {row[0]: int(row[1]) for row in vg_stats.all()}

    # Шопинг-лист банка: подарки, которых не хватает под живую очередь.
    # pending > available по названию — именно это надо докупить в банк.
    pending_rows = (
        await session.execute(
            select(GiftWithdrawal.gift_name, func.count(GiftWithdrawal.id))
            .where(GiftWithdrawal.status.in_((WITHDRAWAL_QUEUED, WITHDRAWAL_PROCESSING)))
            .group_by(GiftWithdrawal.gift_name)
        )
    ).all()
    held_rows = (
        await session.execute(
            select(Gift.name, func.count(InventoryItem.id))
            .join(InventoryItem, InventoryItem.gift_id == Gift.id)
            .where(Gift.is_nft.is_(True))
            .group_by(Gift.name)
        )
    ).all()
    avail_rows = (
        await session.execute(
            select(VaultGift.base_name, VaultGift.title, func.count(VaultGift.id))
            .where(
                VaultGift.status == VAULT_AVAILABLE,
                VaultGift.kind == "unique",
            )
            .group_by(VaultGift.base_name, VaultGift.title)
        )
    ).all()
    # Названия банка и каталога пишутся по-разному (пунктуация, «#42»),
    # поэтому считаем по всем вариантам написания, как в reserve_gift.
    held_by_key: dict[str, int] = {}
    for name, count in held_rows:
        for key in _name_keys(name):
            held_by_key[key] = held_by_key.get(key, 0) + int(count)
    avail_by_key: dict[str, int] = {}
    for base, title, count in avail_rows:
        for key in _name_keys(base) | _name_keys(title):
            avail_by_key[key] = avail_by_key.get(key, 0) + int(count)

    def _count_by_keys(counter: dict[str, int], name: str | None) -> int:
        return max((counter.get(key, 0) for key in _name_keys(name)), default=0)

    missing_gifts = []
    for gift_name, pending_count in pending_rows:
        available = _count_by_keys(avail_by_key, gift_name)
        shortfall = int(pending_count) - available
        if shortfall > 0:
            missing_gifts.append(
                {
                    "name": gift_name,
                    "pending": int(pending_count),
                    "available": available,
                    "shortfall": shortfall,
                    "in_inventories": _count_by_keys(held_by_key, gift_name),
                }
            )
    missing_gifts.sort(key=lambda item: (-item["shortfall"], item["name"] or ""))

    stock: list[dict] = []
    stock_error = ""
    if backend_name is not None:
        try:
            if backend_name == "userbot":
                stock = await gift_userbot.stock(force=True)
            else:
                stock = await _fetch_business_stock(connection)
        except (telegram_bot.BotApiError, gift_userbot.UserbotError) as exc:
            stock_error = str(exc)

    names: dict[str, int] = {}
    for owned in stock:
        norm = _normalize_owned_gift(owned)
        if norm is None or norm["kind"] != "unique":
            continue
        if not norm["can_be_transferred"]:
            continue
        if norm["transfer_star_count"] > VAULT_TRANSFER_STAR_LIMIT:
            continue
        nt = norm["next_transfer_date"]
        if nt and nt > datetime.now(timezone.utc):
            continue
        label = norm["title"] or norm["base_name"] or "—"
        names[label] = names.get(label, 0) + 1

    available = sorted(
        ({"name": name, "count": count} for name, count in names.items()),
        key=lambda entry: entry["name"],
    )

    last_sync_dt = (
        datetime.fromtimestamp(_last_sync, tz=timezone.utc) if _last_sync else None
    )

    # Баланс Stars аккаунта-банка (только userbot): админ видит, хватит ли
    # на платные передачи, не дожидаясь low_stars-алерта.
    bank_stars_balance: int | None = None
    if backend_name == "userbot":
        try:
            bank_stars_balance = await gift_userbot.stars_balance()
        except Exception:  # noqa: BLE001 — баланс не критичен для статуса
            bank_stars_balance = None

    return {
        "owner_configured": vault_configured(),
        "owner_id": vault_owner_id(),
        "backend": backend_name or "none",
        "userbot": gift_userbot.status(),
        "connected": ready,
        "ready": ready,
        "can_view_gifts": (
            True if backend_name == "userbot"
            else bool(connection.can_view_gifts) if connection else False
        ),
        "can_transfer_gifts": (
            True if backend_name == "userbot"
            else bool(connection.can_transfer_gifts) if connection else False
        ),
        "connection_enabled": (
            True if backend_name == "userbot"
            else bool(connection.is_enabled) if connection else False
        ),
        "connection_updated_at": (
            connection.updated_at.isoformat()
            if connection is not None and connection.updated_at
            else None
        ),
        "gifts_in_bank": len(stock),
        "bank_stars_balance": bank_stars_balance,
        "vault_gifts": {
            "available": vg_counts.get(VAULT_AVAILABLE, 0),
            "reserved": vg_counts.get(VAULT_RESERVED, 0),
            "delivered": vg_counts.get(VAULT_DELIVERED, 0),
            "missing": vg_counts.get(VAULT_MISSING, 0),
        },
        "available_gifts": available[:60],
        "missing_gifts": missing_gifts[:20],
        "stock_error": stock_error,
        "queue": stats,
        "worker": worker_status(),
        "poll_seconds": POLL_SECONDS,
        "last_sync_at": last_sync_dt.isoformat() if last_sync_dt else None,
        "sync_interval_seconds": VAULT_SYNC_INTERVAL_SECONDS,
        "transfer_star_limit": VAULT_TRANSFER_STAR_LIMIT,
    }


async def vault_flags(session: AsyncSession) -> dict:
    """Дешёвые флаги банка без обращений к Telegram — для healthcheck."""
    backend_name, _connection = await backend(session)
    stats = await queue_stats(session)
    # Синхронизируем сток если прошёл интервал (лёгкая операция, без Telegram)
    vg_total = await session.scalar(select(func.count(VaultGift.id)))
    return {
        "owner_configured": vault_configured(),
        "backend": backend_name or "none",
        "userbot_available": gift_userbot.status()["available"],
        "userbot_configured": gift_userbot.configured(),
        "bank_connected": backend_name is not None,
        "bank_ready": backend_name is not None,
        "queue_pending": stats["pending"],
        "vault_gifts_total": int(vg_total or 0),
        "worker": worker_status(),
        "last_sync_seconds_ago": (
            round(time.monotonic() - _last_sync, 1) if _last_sync else None
        ),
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
            "id": row.id,
            "inventory_id": row.inventory_id,
            "gift_name": row.gift_name,
            "status": row.status,
            "detail": row.detail,
            "attempts": int(row.attempts or 0),
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }
        for row in rows
    ]