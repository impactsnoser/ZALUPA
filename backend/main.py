import json
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from urllib.parse import parse_qs

from config import (
    SELL_COEF, STARS_PER_TON, TELEGRAM_VAULT_OWNER_ID, WELCOME_STARS,
    VAULT_RESERVE_REQUIRED, VAULT_TRANSFER_STAR_LIMIT,
)
from craft_data import (
    CRAFT_MAX_ITEMS,
    CRAFT_MAX_MULTIPLIER,
    CRAFT_MIN_ITEMS,
    CRAFT_MIN_MULTIPLIER,
    CRAFT_MULTIPLIERS,
    CRAFT_WEIGHT_TOTAL,
)
from craft_pool import craft_outcomes, pick_craft_outcome
from game_settings import get_global_return_factor
from deploy_services import router as deploy_router
from database import (
    GiftWithdrawal,
    Gift,
    InventoryItem,
    TelegramBusinessConnection,
    Upgrade,
    User,
    VaultGift,
    WalletTransaction,
    close_db,
    get_session,
    init_db,
    seed_db,
)
from telegram_auth import get_init_data, verify_telegram_id
import telegram_bot
import gift_vault
import gift_userbot
import live_feed
from admin import router as admin_router
from games import router as games_router
from wallet import _add_transaction, _user_by_telegram_id, configure_webhook, router as wallet_router, stars_to_ton

MARGIN_COEF = 0.92          # маржа 8%
RNG_PRECISION = 1_000_000   # точность броска


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    await seed_db()
    await configure_webhook()
    # Автоматический вывод подарков из банка: очередь разбирается фоном.
    gift_vault.start_worker()
    yield
    await gift_vault.stop_worker()
    await gift_userbot.stop()
    await close_db()


app = FastAPI(title="Gifts Mini App API", lifespan=lifespan)

# Mini App может открываться из Telegram Web, native WebView, или прямого домена.
# CORS не является авторизацией: изменения баланса и игры отдельно проверяют initData.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(wallet_router)
app.include_router(games_router)
app.include_router(admin_router)
app.include_router(deploy_router)


@app.middleware("http")
async def track_online(request: Request, call_next):
    """Счётчик онлайна: помечаем запросы реальных игроков."""
    live_feed.touch_from_headers(
        request.headers.get("X-Telegram-Init-Data"),
        request.query_params.get("telegram_id"),
    )
    return await call_next(request)


@app.get("/api/stats/online")
async def stats_online():
    """Сколько игроков в игре прямо сейчас (с небольшим бонусом)."""
    online, real = live_feed.online_counts()
    return {"online": online, "real": real, "bonus": live_feed.ONLINE_BONUS}


@app.get("/api/feed/live")
async def feed_live(
    limit: int = 24,
    session: AsyncSession = Depends(get_session),
):
    """Последние выигрыши: реальные ники Telegram и призы."""
    wins = await live_feed.recent_wins(session, limit)
    return {"wins": wins}


class UpgradeRequest(BaseModel):
    telegram_id: int
    inventory_ids: list[int] | None = Field(default=None, min_length=1, max_length=6)
    # Backward compatibility with previously cached Mini App clients.
    inventory_id: int | None = None
    target_gift_id: int | None = None
    mystery: bool = False


class RegisterRequest(BaseModel):
    telegram_id: int
    username: str | None = None


class CraftRequest(BaseModel):
    telegram_id: int
    inventory_ids: list[int] = Field(
        min_length=CRAFT_MIN_ITEMS, max_length=CRAFT_MAX_ITEMS
    )


class StarterRequest(BaseModel):
    telegram_id: int


def _gift_dict(gift: Gift) -> dict:
    return {
        "id": gift.id,
        "name": gift.name,
        "price_stars": gift.price_stars,
        "image_url": gift.image_url,
        "is_nft": bool(gift.is_nft),
    }


def _inventory_dict(item: InventoryItem, nft_names: set[str] | None = None) -> dict:
    if item.gift is not None:
        return {
            "inventory_id": item.id,
            "gift_id": item.gift.id,
            "name": item.gift.name,
            "price_stars": item.gift.price_stars,
            "image_url": item.gift.image_url,
            "is_nft": bool(item.gift.is_nft),
            "kind": "gift",
            "emoji": None,
        }
    return {
        "inventory_id": item.id,
        "gift_id": None,
        "name": item.prize_name or "Приз",
        "price_stars": item.prize_value_stars or 0,
        "image_url": item.prize_image_url,
        "is_nft": bool(
            item.prize_name
            and nft_names
            and item.prize_name.strip().casefold() in nft_names
        ),
        "kind": "prize",
        "emoji": item.prize_emoji,
    }


async def _nft_gift_names(session: AsyncSession) -> set[str]:
    """Названия подарков каталога, помеченных как коллекционные (NFT)."""
    rows = await session.scalars(select(Gift.name).where(Gift.is_nft.is_(True)))
    return {name.strip().casefold() for name in rows if name}


async def _cheapest_gift(session: AsyncSession) -> Gift | None:
    return await session.scalar(select(Gift).order_by(Gift.price_stars.asc()).limit(1))


async def _grant_starter(session: AsyncSession, user_id: int) -> dict | None:
    """Кладёт самый дешёвый подарок в инвентарь и возвращает его описание."""
    gift = await _cheapest_gift(session)
    if gift is None:
        return None

    item = InventoryItem(user_id=user_id, gift_id=gift.id)
    session.add(item)
    await session.flush()

    return {
        "inventory_id": item.id,
        "gift_id": gift.id,
        "name": gift.name,
        "price_stars": gift.price_stars,
        "image_url": gift.image_url,
        "is_nft": bool(gift.is_nft),
    }


@app.get("/api/health")
async def health(session: AsyncSession = Depends(get_session)):
    """Проверка живости: Railway healthcheck и ручная диагностика."""
    try:
        await session.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 — healthcheck должен вернуть понятный статус
        raise HTTPException(status_code=503, detail="База данных недоступна") from exc
    return {
        "status": "ok",
        # Диагностика банка без походов в Telegram: видно, подключён ли вывод.
        **await gift_vault.vault_flags(session),
    }


@app.get("/api/gifts")
async def list_gifts(session: AsyncSession = Depends(get_session)):
    gifts = (
        await session.scalars(select(Gift).order_by(Gift.price_stars.asc()))
    ).all()
    return [_gift_dict(gift) for gift in gifts]


@app.get("/api/user/{telegram_id}")
async def get_user(
    telegram_id: int,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    verify_telegram_id(telegram_id, init_data)

    user = await session.scalar(
        select(User)
        .options(selectinload(User.inventory).selectinload(InventoryItem.gift))
        .where(User.telegram_id == telegram_id)
    )
    if user is None:
        raise HTTPException(status_code=404, detail="Пользователь не найден")

    nft_names = await _nft_gift_names(session)
    return {
        "id": user.id,
        "telegram_id": user.telegram_id,
        "username": user.username,
        "balance_stars": user.balance_stars,
        "balance_ton": round(user.balance_stars / STARS_PER_TON, 2),
        "stars_per_ton": STARS_PER_TON,
        "created_at": user.created_at,
        "inventory": [
            _inventory_dict(item, nft_names)
            for item in sorted(user.inventory, key=lambda item: item.id)
        ],
    }


@app.post("/api/register")
async def register(
    req: RegisterRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    """Идемпотентная регистрация: создаёт юзера и выдаёт стартовый подарок.

    Нужна, чтобы новый Telegram-пользователь не получал 404 и не уходил в демо-режим.
    """
    verify_telegram_id(req.telegram_id, init_data)

    try:
        async with session.begin():
            existing_id = await session.scalar(
                select(User.id).where(User.telegram_id == req.telegram_id)
            )
            clean_username = (req.username or "").strip().lstrip("@") or None
            if existing_id is not None:
                # Username мог появиться или смениться после регистрации —
                # он нужен userbot'у, чтобы найти получателя подарка.
                existing = await session.get(User, existing_id)
                if existing is not None and clean_username != existing.username:
                    existing.username = clean_username
                return {"telegram_id": req.telegram_id, "created": False}

            user = User(
                telegram_id=req.telegram_id,
                username=clean_username,
                balance_stars=WELCOME_STARS,
            )
            session.add(user)
            await session.flush()
            if WELCOME_STARS:
                session.add(
                    WalletTransaction(
                        user_id=user.id,
                        amount=WELCOME_STARS,
                        kind="welcome",
                        label="Приветственный баланс",
                        balance_after=WELCOME_STARS,
                    )
                )
            await _grant_starter(session, user.id)
    except IntegrityError:
        # параллельный запрос уже создал этого пользователя
        await session.rollback()
        return {"telegram_id": req.telegram_id, "created": False}

    return {"telegram_id": req.telegram_id, "created": True}


@app.post("/api/starter")
async def claim_starter(
    req: StarterRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    """Выдаёт стартовый подарок, если инвентарь пуст.

    Игрок мог проиграть последний предмет в апгрейде — без этого он бы
    навсегда остался без возможности играть.
    """
    verify_telegram_id(req.telegram_id, init_data)
    if req.inventory_ids is not None and req.inventory_id is not None:
        raise HTTPException(status_code=400, detail="Укажите один способ выбора подарков")
    inventory_ids = req.inventory_ids if req.inventory_ids is not None else ([req.inventory_id] if req.inventory_id is not None else [])
    if not inventory_ids or len(inventory_ids) > 6:
        raise HTTPException(status_code=422, detail="Выберите от 1 до 6 подарков")

    async with session.begin():
        user = await session.scalar(
            select(User).where(User.telegram_id == req.telegram_id).with_for_update()
        )
        if user is None:
            raise HTTPException(status_code=404, detail="Пользователь не найден")

        inventory_count = await session.scalar(
            select(func.count())
            .select_from(InventoryItem)
            .where(InventoryItem.user_id == user.id)
        )
        if inventory_count > 0:
            raise HTTPException(
                status_code=409, detail="В инвентаре уже есть подарки"
            )

        gift = await _grant_starter(session, user.id)
        if gift is None:
            raise HTTPException(status_code=404, detail="Каталог подарков пуст")

    return gift


class SellItemRequest(BaseModel):
    telegram_id: int
    inventory_id: int


class SellAllRequest(BaseModel):
    telegram_id: int


@app.get("/api/inventory/{telegram_id}")
async def get_inventory(
    telegram_id: int,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    """Список предметов в инвентаре пользователя (подарки и призы из кейсов)."""
    verify_telegram_id(telegram_id, init_data)
    user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
    if user is None:
        raise HTTPException(status_code=404, detail="Пользователь не найден")

    items = (
        await session.scalars(
            select(InventoryItem)
            .options(selectinload(InventoryItem.gift))
            .where(InventoryItem.user_id == user.id)
            .order_by(InventoryItem.id.desc())
        )
    ).all()
    nft_names = await _nft_gift_names(session)
    return {"items": [_inventory_dict(item, nft_names) for item in items]}


@app.post("/api/inventory/sell-item")
async def sell_inventory_item(
    req: SellItemRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    """Продать предмет из инвентаря за звёзды (по курсу SELL_COEF)."""
    verify_telegram_id(req.telegram_id, init_data)

    async with session.begin():
        user = await _user_by_telegram_id(session, req.telegram_id, lock=True)
        item = await session.scalar(
            select(InventoryItem)
            .options(selectinload(InventoryItem.gift))
            .where(
                InventoryItem.id == req.inventory_id,
                InventoryItem.user_id == user.id,
            )
        )
        if item is None:
            raise HTTPException(status_code=404, detail="Предмет не найден в инвентаре")

        value = 0
        if item.gift is not None:
            value = item.gift.price_stars
        elif item.prize_value_stars is not None:
            value = item.prize_value_stars

        sell_stars = max(1, int(round(value * SELL_COEF)))
        item_name = item.prize_name or (item.gift.name if item.gift else "Предмет")
        await session.execute(
            delete(InventoryItem).where(InventoryItem.id == req.inventory_id)
        )
        user.balance_stars += sell_stars
        _add_transaction(
            session,
            user,
            amount=sell_stars,
            kind="inventory_sell",
            label=f"Продажа: {item_name}",
        )

    return {
        "sold_stars": sell_stars,
        "sold_ton": stars_to_ton(sell_stars),
        "balance_stars": user.balance_stars,
        "balance_ton": stars_to_ton(user.balance_stars),
    }


@app.post("/api/inventory/sell-all")
async def sell_all_inventory(
    req: SellAllRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    """Продать весь инвентарь одной атомарной операцией."""
    verify_telegram_id(req.telegram_id, init_data)

    async with session.begin():
        user = await _user_by_telegram_id(session, req.telegram_id, lock=True)
        items = (
            await session.scalars(
                select(InventoryItem)
                .options(selectinload(InventoryItem.gift))
                .where(InventoryItem.user_id == user.id)
                .with_for_update()
            )
        ).all()
        if not items:
            raise HTTPException(status_code=400, detail="Инвентарь уже пуст")

        sold_stars = 0
        for item in items:
            value = item.gift.price_stars if item.gift is not None else (item.prize_value_stars or 0)
            sold_stars += max(1, int(round(value * SELL_COEF)))

        await session.execute(
            delete(InventoryItem).where(InventoryItem.user_id == user.id)
        )
        user.balance_stars += sold_stars
        _add_transaction(
            session,
            user,
            amount=sold_stars,
            kind="inventory_sell",
            label=f"Продажа всего инвентаря ({len(items)} предметов)",
        )

    return {
        "sold_count": len(items),
        "sold_stars": sold_stars,
        "sold_ton": stars_to_ton(sold_stars),
        "balance_stars": user.balance_stars,
        "balance_ton": stars_to_ton(user.balance_stars),
    }


@app.post("/api/inventory/withdraw-item")
async def withdraw_inventory_item(
    req: SellItemRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    """Вывод настоящего подарка из банка в Telegram игрока.

    Нажатие «Получить» ставит предмет в очередь; если банк подключён и в нём
    есть зарезервированный подарок — передаём сразу. Иначе предмет остаётся
    в инвентаре и уходит автоматически, когда банк пополнят (см. gift_vault).
    """
    verify_telegram_id(req.telegram_id, init_data)

    if not gift_vault.vault_configured():
        raise HTTPException(
            status_code=503,
            detail=(
                "Банк подарков не подключён. Задайте TELEGRAM_API_ID, "
                "TELEGRAM_API_HASH и TELEGRAM_USER_SESSION (userbot) "
                "или подключите аккаунт в Telegram Business."
            ),
        )

    async with session.begin():
        user = await _user_by_telegram_id(session, req.telegram_id, lock=True)
        item = await session.scalar(
            select(InventoryItem)
            .options(selectinload(InventoryItem.gift))
            .where(
                InventoryItem.id == req.inventory_id,
                InventoryItem.user_id == user.id,
            )
            .with_for_update()
        )
        if item is None:
            raise HTTPException(status_code=404, detail="Предмет не найден в инвентаре")

        backend_name, _connection = await gift_vault.backend(session)
        if backend_name is None:
            raise HTTPException(
                status_code=503,
                detail=(
                    "Банк подарков не подключён. Задайте TELEGRAM_API_ID, "
                    "TELEGRAM_API_HASH и TELEGRAM_USER_SESSION (userbot) "
                    "или подключите аккаунт в Telegram Business."
                ),
            )

        if backend_name == "userbot" and not (user.username or "").strip():
            raise HTTPException(
                status_code=400,
                detail=(
                    "Для автоматической выдачи нужен @username в Telegram. "
                    "Задайте его в настройках профиля и попробуйте снова."
                ),
            )

        gift_name = item.prize_name or (item.gift.name if item.gift else "")
        if not gift_name:
            raise HTTPException(status_code=400, detail="Нечем заполнять вывод")

        item_gift = item.gift
        if item_gift is None and item.prize_name:
            item_gift = await session.scalar(
                select(Gift).where(
                    func.lower(Gift.name) == item.prize_name.strip().lower()
                )
            )
        if not (item_gift and item_gift.is_nft):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Вывести можно только коллекционные (NFT) подарки. "
                    "Обычный подарок можно продать за звёзды."
                ),
            )

        # Найти уже зарезервированный подарок или зарезервировать сейчас.
        vault_gift = await gift_vault.get_reserved_for_item(session, item.id)
        if vault_gift is None:
            vault_gift = await gift_vault.reserve_gift(session, user.id, gift_name)
            if vault_gift is None:
                # Понятная причина отсутствия подарка в банке.
                now = datetime.now(timezone.utc)
                candidates = (
                    await session.scalars(
                        select(VaultGift).where(
                            VaultGift.status == gift_vault.VAULT_AVAILABLE,
                            func.lower(VaultGift.base_name)
                            == gift_name.strip().casefold(),
                        )
                    )
                ).all()
                block_reason = None
                for cand in candidates:
                    if not cand.can_be_transferred:
                        block_reason = (
                            "Этот подарок нельзя передать: ограничение Telegram."
                        )
                        break
                    if cand.next_transfer_date and cand.next_transfer_date > now:
                        block_reason = (
                            f"Подарок можно передать после "
                            f"{cand.next_transfer_date.strftime('%d.%m.%Y %H:%M')}."
                        )
                        break
                    if int(cand.transfer_star_count or 0) > VAULT_TRANSFER_STAR_LIMIT:
                        block_reason = (
                            f"Передача стоит {cand.transfer_star_count} Stars. "
                            f"Лимит банка: {VAULT_TRANSFER_STAR_LIMIT}."
                        )
                        break
                if block_reason:
                    raise HTTPException(status_code=400, detail=block_reason)
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "Этот подарок пока нет в банке. "
                        "Ожидайте пополнения стока — заявка уйдёт автоматически."
                    ),
                )
            await gift_vault.bind_gift_to_inventory(session, vault_gift, item.id)

        withdrawal = await gift_vault.enqueue(
            session, item, user.id, gift_name,
            vault_gift_id=vault_gift.id,
        )
        withdrawal_id = withdrawal.id
        status = withdrawal.status

    # Пробуем передать сразу, чтобы игрок не ждал следующего прохода воркера.
    outcome = await gift_vault.process_one(withdrawal_id)
    if outcome:
        status = outcome

    item_left = await session.scalar(
        select(InventoryItem.id).where(InventoryItem.id == req.inventory_id)
    )

    delivered = status == "delivered"
    message = (
        "Подарок отправлен вам в Telegram."
        if delivered
        else "Подарок в очереди: уйдёт автоматически, как только появится в банке."
    )
    return {
        "delivered": delivered,
        "status": status,
        "inventory_id": req.inventory_id,
        "gift_name": gift_name,
        "item_removed": item_left is None,
        "message": message,
        "withdrawn": {
            "inventory_id": req.inventory_id,
            "name": gift_name,
            "image_url": item.prize_image_url or (item.gift.image_url if item.gift else None),
            "is_nft": bool(item_gift.is_nft) if item_gift else True,
        },
    }


@app.get("/api/inventory/withdrawals/{telegram_id}")
async def get_withdrawals(
    telegram_id: int,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    """Статусы вывода игрока + готовность банка."""
    verify_telegram_id(telegram_id, init_data)
    user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
    if user is None:
        raise HTTPException(status_code=404, detail="Пользователь не найден")

    withdrawals = await gift_vault.user_withdrawals(session, user.id)
    # Дешёвые флаги: профиль опрашивает этот эндпоинт часто, а vault_status
    # ходит в Telegram за стоком.
    vault = await gift_vault.vault_flags(session)
    return {
        "bank_ready": vault["bank_ready"],
        "bank_connected": vault["bank_connected"],
        "owner_configured": vault["owner_configured"],
        "backend": vault["backend"],
        "queue_size": vault["queue_pending"],
        "withdrawals": withdrawals,
    }


@app.post("/api/upgrade")
async def upgrade(
    request: Request,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    content_type = request.headers.get("content-type", "")
    try:
        if content_type.startswith("application/x-www-form-urlencoded"):
            values = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
            payload = {key: items[-1] for key, items in values.items() if items}
            if "inventory_ids" in payload:
                payload["inventory_ids"] = json.loads(payload["inventory_ids"])
        else:
            payload = await request.json()
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Некорректное тело запроса") from exc
    try:
        req = UpgradeRequest.parse_obj(payload)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="Некорректные параметры апгрейда") from exc

    if req.inventory_ids is not None and req.inventory_id is not None:
        raise HTTPException(status_code=400, detail="Укажите один способ выбора подарков")
    inventory_ids = (
        req.inventory_ids
        if req.inventory_ids is not None
        else ([req.inventory_id] if req.inventory_id is not None else [])
    )
    if not inventory_ids or len(inventory_ids) > 6:
        raise HTTPException(status_code=422, detail="Выберите от 1 до 6 подарков")

    init_data = init_data or payload.get("init_data")
    verify_telegram_id(req.telegram_id, init_data)

    async with session.begin():
        # Блокировка пользователя сериализует параллельные апгрейды его предметов.
        user = await session.scalar(
            select(User)
            .where(User.telegram_id == req.telegram_id)
            .with_for_update()
        )
        if user is None:
            raise HTTPException(status_code=404, detail="Пользователь не найден")

        if len(set(inventory_ids)) != len(inventory_ids):
            raise HTTPException(status_code=400, detail="Подарки не должны повторяться")

        # Все выбранные предметы должны принадлежать пользователю и блокируются
        # одной транзакцией, чтобы нельзя было потратить подарок дважды.
        items = list(await session.scalars(
            select(InventoryItem)
            .options(selectinload(InventoryItem.gift))
            .where(
                InventoryItem.id.in_(inventory_ids),
                InventoryItem.user_id == user.id,
            )
            .order_by(InventoryItem.id)
            .with_for_update()
        ))
        if len(items) != len(inventory_ids):
            raise HTTPException(status_code=404, detail="Один или несколько подарков не найдены в инвентаре")

        source_gifts: list[Gift] = []
        from_price = 0
        for item in items:
            # Кейсовые предметы хранятся как prize_* без gift_id. Если предмет
            # есть в каталоге, связываем его по имени.
            source_gift = item.gift
            if source_gift is None and item.prize_name:
                source_gift = await session.scalar(
                    select(Gift).where(Gift.name == item.prize_name)
                )
            if source_gift is None:
                raise HTTPException(status_code=400, detail="Один из выбранных предметов нельзя улучшить")
            source_gifts.append(source_gift)
            item_price = item.prize_value_stars if item.gift is None and item.prize_value_stars is not None else source_gift.price_stars
            from_price += item_price

        if req.mystery:
            if req.target_gift_id is not None:
                raise HTTPException(status_code=400, detail="Для мистери-апгрейда цель выбирается автоматически")
            targets = list(await session.scalars(
                select(Gift)
                .where(Gift.is_nft.is_(True))
                .order_by(Gift.id)
            ))
            if not targets:
                raise HTTPException(status_code=400, detail="В каталоге пока нет NFT для мистери-апгрейда")
            target = secrets.choice(targets)
        else:
            if req.target_gift_id is None:
                raise HTTPException(status_code=422, detail="Выберите целевой подарок")
            target = await session.get(Gift, req.target_gift_id)
            if target is None:
                raise HTTPException(status_code=404, detail="Целевой подарок не найден")

        to_price = target.price_stars
        if to_price <= from_price and not req.mystery:
            raise HTTPException(
                status_code=400, detail="Целевой подарок должен быть дороже общей стоимости ставки"
            )

        chance = (from_price / to_price) * MARGIN_COEF * await get_global_return_factor(session)
        if req.mystery:
            chance = min(1.0, chance)
        roll = secrets.randbelow(RNG_PRECISION) / RNG_PRECISION  # [0, 1)
        is_win = roll < chance

        await session.execute(delete(InventoryItem).where(
            InventoryItem.id.in_(inventory_ids), InventoryItem.user_id == user.id
        ))

        new_inventory_id = None
        if is_win:
            new_item = InventoryItem(user_id=user.id, gift_id=target.id)
            session.add(new_item)
            await session.flush()
            new_inventory_id = new_item.id

            # Резервируем NFT-подарок в банке при апгрейде (если требуется).
            if VAULT_RESERVE_REQUIRED and target.is_nft:
                vault_gift = await gift_vault.reserve_gift(
                    session, user.id, target.name
                )
                if vault_gift is None:
                    # Нет в банке — удаляем результат, возвращаем звёзды за сгоревшие предметы.
                    await session.delete(new_item)
                    user.balance_stars += from_price
                    _add_transaction(
                        session,
                        user,
                        amount=from_price,
                        kind="upgrade_refund",
                        label=f"Возврат: нет подарка в банке «{target.name}»",
                    )
                    await session.flush()
                    new_inventory_id = None
                else:
                    await gift_vault.bind_gift_to_inventory(
                        session, vault_gift, new_item.id
                    )
            live_feed.record_win(
                session,
                user_id=user.id,
                username=user.username,
                kind="upgrade",
                item_name=target.name,
                value_stars=target.price_stars,
                image_url=target.image_url,
            )

        session.add_all(
            [Upgrade(
                user_id=user.id,
                from_gift_id=source_gift.id,
                to_gift_id=target.id,
                chance=chance,
                is_win=is_win,
            ) for source_gift in source_gifts]
        )

    return {
        "win": is_win,
        "roll": round(roll, 6),      # бросок 0..1; победа, если roll < chance
        "chance": round(chance, 6),  # шанс 0..1
        "new_inventory_id": new_inventory_id,
        "consumed_count": len(items),
        "reward": {
            "name": target.name,
            "price_stars": target.price_stars,
            "image_url": target.image_url,
            "is_nft": bool(target.is_nft),
        } if is_win else None,
    }


def _craft_item_value(item: InventoryItem) -> int:
    """Цена предмета в звёздах: подарок из каталога или приз из кейса."""
    return (
        item.gift.price_stars
        if item.gift is not None
        else (item.prize_value_stars or 0)
    )


async def _craft_items(
    session: AsyncSession, user: User, inventory_ids: list[int]
) -> list[InventoryItem]:
    """Проверяет принадлежность предметов и возвращает их список."""
    items = list(await session.scalars(
        select(InventoryItem)
        .options(selectinload(InventoryItem.gift))
        .where(
            InventoryItem.id.in_(inventory_ids),
            InventoryItem.user_id == user.id,
        )
        .order_by(InventoryItem.id)
        .with_for_update()
    ))
    if len(items) != len(inventory_ids):
        raise HTTPException(
            status_code=404,
            detail="Один или несколько предметов не найдены в инвентаре",
        )
    if any(_craft_item_value(item) <= 0 for item in items):
        raise HTTPException(400, "Один из выбранных предметов нельзя скрафтить")
    return items


def _craft_gift(gift: dict, value_stars: int) -> dict:
    return {
        "id": gift["id"],
        "name": gift["name"],
        "price_stars": value_stars,
        "price_ton": stars_to_ton(value_stars),
        "image_url": gift["image_url"],
        "is_nft": False,
    }


@app.post("/api/craft/quote")
async def craft_quote(
    req: CraftRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    """Диапазон выпадения для набора предметов, без изменений в базе."""
    verify_telegram_id(req.telegram_id, init_data)

    if len(set(req.inventory_ids)) != len(req.inventory_ids):
        raise HTTPException(status_code=400, detail="Предметы не должны повторяться")

    user = await _user_by_telegram_id(session, req.telegram_id)
    items = await _craft_items(session, user, req.inventory_ids)
    total_stars = sum(_craft_item_value(item) for item in items)
    outcomes = craft_outcomes(total_stars)

    min_stars = max(1, int(round(outcomes[0][0]["ton"] * STARS_PER_TON)))
    max_stars = max(1, int(round(outcomes[-1][0]["ton"] * STARS_PER_TON)))
    if max_stars <= total_stars:
        raise HTTPException(
            status_code=400,
            detail="Сумма слишком большая: максимум каталога не больше ставки",
        )

    return {
        "total_stars": total_stars,
        "total_ton": stars_to_ton(total_stars),
        "min_stars": min_stars,
        "min_ton": stars_to_ton(min_stars),
        "max_stars": max_stars,
        "max_ton": stars_to_ton(max_stars),
        "outcomes": len(outcomes),
    }


@app.post("/api/craft")
async def craft_inventory(
    req: CraftRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    """Переплавить 3–10 предметов в один подарок из каталога.

    Сумма предметов умножается на случайный множитель (0,2×–4×), а итог
    выдаётся ближайшим по цене реальным подарком. Может выпасть как дороже
    ставки, так и дешевле. Всё считается на сервере.
    """
    verify_telegram_id(req.telegram_id, init_data)

    if len(set(req.inventory_ids)) != len(req.inventory_ids):
        raise HTTPException(status_code=400, detail="Предметы не должны повторяться")

    async with session.begin():
        # Блокировка пользователя сериализует параллельные крафты.
        user = await _user_by_telegram_id(session, req.telegram_id, lock=True)

        items = await _craft_items(session, user, req.inventory_ids)
        total_stars = sum(_craft_item_value(item) for item in items)

        outcomes = craft_outcomes(total_stars)
        if max(round(gift["ton"] * STARS_PER_TON) for gift, _w in outcomes) <= total_stars:
            raise HTTPException(
                status_code=400,
                detail="Сумма слишком большая: максимум каталога не больше ставки",
            )

        gift, chance = pick_craft_outcome(outcomes)
        result_stars = max(1, int(round(gift["ton"] * STARS_PER_TON)))

        # Исходные предметы сгорают, вместо них появляется подарок.
        await session.execute(
            delete(InventoryItem).where(
                InventoryItem.id.in_(req.inventory_ids),
                InventoryItem.user_id == user.id,
            )
        )
        # Если подарок есть в каталоге — кладём именно его, чтобы его можно
        # было улучшить. Иначе (классика кейсов) — приз с той же ценой.
        catalog_gift = await session.scalar(
            select(Gift).where(Gift.name == gift["name"])
        )
        if catalog_gift is not None and catalog_gift.price_stars == result_stars:
            result_item = InventoryItem(user_id=user.id, gift_id=catalog_gift.id)
        else:
            result_item = InventoryItem(
                user_id=user.id,
                prize_name=gift["name"],
                prize_value_stars=result_stars,
                prize_image_url=gift["image_url"],
            )
        session.add(result_item)
        await session.flush()
        result_id = result_item.id

        # Резервируем NFT-подарок в банке при крафте (если требуется).
        if VAULT_RESERVE_REQUIRED:
            result_name = gift["name"]
            result_nft = (
                catalog_gift
                if (catalog_gift is not None and catalog_gift.is_nft)
                else None
            )
            if result_nft is None:
                catalog_gift_by_name = await session.scalar(
                    select(Gift).where(
                        func.lower(Gift.name) == result_name.strip().lower()
                    )
                )
                if catalog_gift_by_name is not None and catalog_gift_by_name.is_nft:
                    result_nft = catalog_gift_by_name

            if result_nft is not None:
                vault_gift = await gift_vault.reserve_gift(
                    session, user.id, result_name
                )
                if vault_gift is None:
                    # Нет в банке — удаляем результат, возвращаем звёзды за сгоревшие предметы.
                    await session.delete(result_item)
                    user.balance_stars += total_stars
                    _add_transaction(
                        session,
                        user,
                        amount=total_stars,
                        kind="craft_refund",
                        label=f"Возврат: нет подарка в банке «{result_name}»",
                    )
                    await session.flush()
                    return {
                        "consumed_count": len(items),
                        "total_stars": total_stars,
                        "total_ton": stars_to_ton(total_stars),
                        "min_stars": min_stars,
                        "min_ton": stars_to_ton(min_stars),
                        "max_stars": max_stars,
                        "max_ton": stars_to_ton(max_stars),
                        "multiplier": round(result_stars / total_stars, 4),
                        "chance": chance,
                        "better": result_stars > total_stars,
                        "same": result_stars == total_stars,
                        "result": None,
                        "error": (
                            "Этот подарок временно недоступен в банке. "
                            "Ставка возвращена."
                        ),
                    }
                await gift_vault.bind_gift_to_inventory(
                    session, vault_gift, result_item.id
                )

        live_feed.record_win(
            session,
            user_id=user.id,
            username=user.username,
            kind="craft",
            item_name=gift["name"],
            value_stars=result_stars,
            image_url=gift["image_url"],
        )

    min_stars = max(1, int(round(outcomes[0][0]["ton"] * STARS_PER_TON)))
    max_stars = max(1, int(round(outcomes[-1][0]["ton"] * STARS_PER_TON)))

    return {
        "consumed_count": len(items),
        "total_stars": total_stars,
        "total_ton": stars_to_ton(total_stars),
        "min_stars": min_stars,
        "min_ton": stars_to_ton(min_stars),
        "max_stars": max_stars,
        "max_ton": stars_to_ton(max_stars),
        "multiplier": round(result_stars / total_stars, 4),
        "chance": chance,
        "better": result_stars > total_stars,
        "same": result_stars == total_stars,
        "result": {
            "inventory_id": result_id,
            **_craft_gift(gift, result_stars),
            "emoji": None,
        },
    }


if __name__ == "__main__":
    # Локальный запуск и любой хостинг с переменной PORT (Railway, Render и т.п.)
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
