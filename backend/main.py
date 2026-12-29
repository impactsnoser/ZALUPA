import json
import logging
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from urllib.parse import parse_qs

from config import (
    CORS_ORIGINS, SELL_COEF, STARS_PER_TON, TELEGRAM_VAULT_OWNER_ID,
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
from craft_pool import CRAFT_POOL, craft_outcomes, pick_craft_outcome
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
from telegram_auth import (
    generate_ref_code,
    get_init_data,
    get_user,
    resolve_referrer,
    start_param_from_init_data,
    verify_telegram_id,
)
import telegram_bot
import gift_vault
import gift_userbot
import getgems_prices
import live_feed
import daily_digest
from admin import router as admin_router
from games import router as games_router, start_rocket_ticker, stop_rocket_ticker
from giveaway import router as giveaway_router
from wallet import _add_transaction, _user_by_telegram_id, configure_webhook, router as wallet_router, stars_to_ton, _cache_invalidate

MARGIN_COEF = 0.92          # маржа 8%
RNG_PRECISION = 1_000_000   # точность броска

log = logging.getLogger(__name__)


def _init_sentry() -> bool:
    """Опциональный Sentry: работает только если задан SENTRY_DSN.

    Без DSN (локально/CI) — полный no-op. Ошибки инициализации не должны
    ронять старт приложения.
    """
    dsn = os.getenv("SENTRY_DSN", "").strip()
    if not dsn:
        return False
    try:
        import sentry_sdk
        from sentry_sdk.integrations.fastapi import FastApiIntegration

        sentry_sdk.init(
            dsn=dsn,
            integrations=[FastApiIntegration()],
            traces_sample_rate=0.0,
            environment=(
                os.getenv("SENTRY_ENVIRONMENT")
                or os.getenv("RAILWAY_ENVIRONMENT")
                or "production"
            ),
        )
    except Exception as exc:  # noqa: BLE001 — Sentry не критичен для старта
        log.warning("sentry init failed: %s", exc)
        return False
    return True


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    await seed_db()
    await configure_webhook()
    # Автоматический вывод подарков из банка: очередь разбирается фоном.
    await gift_vault.start_worker()
    # Дневная сводка админу в бота.
    await daily_digest.start_worker()
    # Актуальные floor-цены подарков из Getgems Public API.
    await getgems_prices.start_worker()
    # Ракета: фазы раунда продвигаются фоном по таймеру, а не поллингом.
    await start_rocket_ticker()
    yield
    await stop_rocket_ticker()
    await daily_digest.stop_worker()
    await getgems_prices.stop_worker()
    await gift_vault.stop_worker()
    await gift_userbot.stop()
    await close_db()


_init_sentry()

app = FastAPI(title="Gifts Mini App API", lifespan=lifespan)

# Rate limiting: по IP, с Redis если есть, иначе in-memory
limiter = Limiter(key_func=get_remote_address)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# Mini App может открываться из Telegram Web, native WebView, или прямого домена.
# CORS не является авторизацией: изменения баланса и игры отдельно проверяют initData.
# CORS_ORIGINS из config — явный список разрешённых доменов.
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(CORS_ORIGINS),
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-Telegram-Init-Data"],
)
app.include_router(wallet_router)
app.include_router(games_router)
app.include_router(giveaway_router)
app.include_router(admin_router)
app.include_router(deploy_router)


MAX_REQUEST_BODY_BYTES = 2_000_000


def _apply_security_headers(request: Request, response) -> None:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
    )
    response.headers.setdefault(
        "Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'"
    )
    forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    if request.url.scheme == "https" or forwarded_proto == "https":
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    """Ограничивает размер тела запроса и добавляет защитные заголовки."""
    raw_length = request.headers.get("content-length")
    if raw_length is not None:
        try:
            content_length = int(raw_length)
        except ValueError:
            response = JSONResponse(
                {"detail": "Некорректный Content-Length"}, status_code=400
            )
            _apply_security_headers(request, response)
            return response
        if content_length > MAX_REQUEST_BODY_BYTES:
            response = JSONResponse(
                {"detail": "Слишком большое тело запроса"}, status_code=413
            )
            _apply_security_headers(request, response)
            return response
    response = await call_next(request)
    _apply_security_headers(request, response)
    return response


@app.get("/api/stats/online")
@limiter.limit("120/minute")
async def stats_online(request: Request):
    """Сколько игроков в игре прямо сейчас (с небольшим бонусом)."""
    online, real = live_feed.online_counts()
    return {"online": online, "real": real, "bonus": live_feed.ONLINE_BONUS}


@app.get("/api/feed/live")
@limiter.limit("60/minute")
async def feed_live(
    request: Request,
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
    bet_stars: int = Field(default=0, ge=0)


class RegisterRequest(BaseModel):
    telegram_id: int
    username: str | None = None


class CraftRequest(BaseModel):
    telegram_id: int
    inventory_ids: list[int] = Field(
        min_length=CRAFT_MIN_ITEMS, max_length=CRAFT_MAX_ITEMS
    )


def _ensure_same_user(user: User, telegram_id: int) -> None:
    """Тело запроса не должно ссылаться на чужой telegram_id."""
    try:
        requested = int(telegram_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Некорректный telegram_id") from None
    if requested != int(user.telegram_id):
        raise HTTPException(
            status_code=403,
            detail="telegram_id не совпадает с авторизованным пользователем",
        )


def _gift_dict(gift: Gift) -> dict:
    return {
        "id": gift.id,
        "name": gift.name,
        "price_stars": gift.price_stars,
        "image_url": gift.image_url,
        "is_nft": bool(gift.is_nft),
    }


def _inventory_value_stars(
    item: InventoryItem, price_map: dict[str, int] | None = None
) -> int:
    """Актуальная стоимость предмета инвентаря в звёздах.

    Подарки каталога уже хранят живую цену Getgems в Gift.price_stars.
    Кейсовые призы без gift_id сопоставляются с каталогом по названию,
    чтобы в интерфейсе и при продаже/апгрейде/крафте была одна цена.
    """
    if item.gift is not None:
        return int(item.gift.price_stars or 0)
    return getgems_prices.lookup_price_stars(
        price_map or {}, item.prize_name, int(item.prize_value_stars or 0)
    )


def _inventory_dict(
    item: InventoryItem,
    nft_names: set[str] | None = None,
    price_map: dict[str, int] | None = None,
) -> dict:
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
        "price_stars": _inventory_value_stars(item, price_map),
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


@app.get("/api/health")
@limiter.limit("120/minute")
async def health(request: Request, session: AsyncSession = Depends(get_session)):
    """Проверка живости: Railway healthcheck без раскрытия внутренних деталей."""
    try:
        await session.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 — healthcheck должен вернуть понятный статус
        raise HTTPException(status_code=503, detail="База данных недоступна") from exc
    return {
        "status": "ok",
        "version": (
            os.getenv("RAILWAY_GIT_COMMIT_SHA")
            or os.getenv("GIT_COMMIT_SHA")
            or "unknown"
        )[:12],
    }


@app.get("/api/gifts")
@limiter.limit("120/minute")
async def list_gifts(
    request: Request, session: AsyncSession = Depends(get_session)
):
    gifts = (
        await session.scalars(select(Gift).order_by(Gift.price_stars.asc()))
    ).all()
    return [_gift_dict(gift) for gift in gifts]


@app.get("/api/user/{telegram_id}")
@limiter.limit("120/minute")
async def get_user_profile(
    request: Request,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    # user уже проверен на доступ через get_user
    # Нужно подгрузить инвентарь
    await session.refresh(user, attribute_names=["inventory"])
    for item in user.inventory:
        await session.refresh(item, attribute_names=["gift"])

    nft_names = await _nft_gift_names(session)
    price_map = await getgems_prices.load_price_map(session)
    return {
        "id": user.id,
        "telegram_id": user.telegram_id,
        "username": user.username,
        "balance_stars": user.balance_stars,
        "balance_ton": round(user.balance_stars / STARS_PER_TON, 2),
        "stars_per_ton": STARS_PER_TON,
        "created_at": user.created_at,
        "ref_code": user.ref_code,
        "ref_link": f"https://t.me/PresentKleinbot?start={user.ref_code}" if user.ref_code else None,
        "referred_by": user.referred_by,
        "inventory": [
            _inventory_dict(item, nft_names, price_map)
            for item in sorted(user.inventory, key=lambda item: item.id)
        ],
    }


@app.post("/api/register")
@limiter.limit("10/minute")
async def register(
    request: Request,
    req: RegisterRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    """Идемпотентная регистрация: создаёт юзера и выдаёт стартовый подарок.

    Нужна, чтобы новый Telegram-пользователь не получал 404 и не уходил в демо-режим.
    Также обрабатывает реферальный код из start_param (приглашение друга).
    """
    verify_telegram_id(req.telegram_id, init_data)
    start_param = start_param_from_init_data(init_data)
    clean_username = (req.username or "").strip().lstrip("@") or None

    try:
        async with session.begin():
            referrer = await resolve_referrer(session, req.telegram_id, start_param)
            existing = await session.scalar(
                select(User).where(User.telegram_id == req.telegram_id)
            )
            if existing is not None:
                # Username мог появиться или смениться после регистрации —
                # он нужен userbot'у, чтобы найти получателя подарка.
                if clean_username and clean_username != existing.username:
                    existing.username = clean_username
                if (
                    existing.referred_by is None
                    and referrer is not None
                    and referrer.id != existing.id
                ):
                    existing.referred_by = referrer.id
                return {"telegram_id": req.telegram_id, "created": False}

            user = User(
                telegram_id=req.telegram_id,
                username=clean_username,
                ref_code=await generate_ref_code(session),
                referred_by=referrer.id if referrer is not None else None,
            )
            session.add(user)
            await session.flush()
    except IntegrityError:
        # параллельный запрос уже создал этого пользователя
        await session.rollback()
        return {"telegram_id": req.telegram_id, "created": False}

    return {"telegram_id": req.telegram_id, "created": True}





class SellItemRequest(BaseModel):
    # telegram_id — в query (зависимость get_user), не в теле.
    inventory_id: int


class SellAllRequest(BaseModel):
    # telegram_id — в query; теловая модель пустая, но тело {} принимаем.
    pass


@app.get("/api/inventory/{telegram_id}")
@limiter.limit("120/minute")
async def get_inventory(
    request: Request,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Список предметов в инвентаре пользователя (подарки и призы из кейсов)."""
    items = (
        await session.scalars(
            select(InventoryItem)
            .options(selectinload(InventoryItem.gift))
            .where(InventoryItem.user_id == user.id)
            .order_by(InventoryItem.id.desc())
        )
    ).all()
    nft_names = await _nft_gift_names(session)
    price_map = await getgems_prices.load_price_map(session)
    return {"items": [_inventory_dict(item, nft_names, price_map) for item in items]}


@app.post("/api/inventory/sell-item")
@limiter.limit("20/minute")
async def sell_inventory_item(
    request: Request,
    req: SellItemRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Продать предмет из инвентаря за звёзды (по курсу SELL_COEF)."""
    # Сессия уже в транзакции (get_user сделал SELECT) —
    # вложенный begin() падал с InvalidRequestError, коммитим явно.
    # Перезагружаем юзера с блокировкой
    user = await _user_by_telegram_id(session, user.telegram_id, lock=True)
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

    if await gift_vault.locked_inventory_ids(session, [item.id]):
        raise HTTPException(
            status_code=400,
            detail="Этот подарок уже стоит в очереди на вывод и не может быть продан",
        )

    price_map = await getgems_prices.load_price_map(session)
    value = _inventory_value_stars(item, price_map)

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
    await session.commit()

    _cache_invalidate(user.telegram_id)
    return {
        "sold_stars": sell_stars,
        "sold_ton": stars_to_ton(sell_stars),
        "balance_stars": user.balance_stars,
        "balance_ton": stars_to_ton(user.balance_stars),
    }


@app.post("/api/inventory/sell-all")
@limiter.limit("5/minute")
async def sell_all_inventory(
    request: Request,
    req: SellAllRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Продать весь инвентарь одной атомарной операцией."""
    # Сессия уже в транзакции (get_user сделал SELECT) —
    # вложенный begin() падал с InvalidRequestError, коммитим явно.
    user = await _user_by_telegram_id(session, user.telegram_id, lock=True)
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

    # Предметы из очереди вывода не продаём — иначе заявка доставит второй подарок.
    locked_ids = await gift_vault.locked_inventory_ids(
        session, [item.id for item in items]
    )
    sellable = [item for item in items if item.id not in locked_ids]
    if not sellable:
        raise HTTPException(
            status_code=400,
            detail="Все подарки уже стоят в очереди на вывод и не могут быть проданы",
        )

    price_map = await getgems_prices.load_price_map(session)
    sold_stars = 0
    for item in sellable:
        value = _inventory_value_stars(item, price_map)
        sold_stars += max(1, int(round(value * SELL_COEF)))

    await session.execute(
        delete(InventoryItem).where(
            InventoryItem.id.in_([item.id for item in sellable]),
            InventoryItem.user_id == user.id,
        )
    )
    user.balance_stars += sold_stars
    _add_transaction(
        session,
        user,
        amount=sold_stars,
        kind="inventory_sell",
        label=f"Продажа всего инвентаря ({len(sellable)} предметов)",
    )
    await session.commit()

    _cache_invalidate(user.telegram_id)
    return {
        "sold_count": len(sellable),
        "sold_stars": sold_stars,
        "sold_ton": stars_to_ton(sold_stars),
        "balance_stars": user.balance_stars,
        "balance_ton": stars_to_ton(user.balance_stars),
    }


@app.post("/api/inventory/withdraw-item")
@limiter.limit("5/minute")
async def withdraw_inventory_item(
    request: Request,
    req: SellItemRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Вывод настоящего подарка из банка в Telegram игрока.

    Нажатие «Получить» ставит предмет в очередь; если банк подключён и в нём
    есть зарезервированный подарок — передаём сразу. Иначе предмет остаётся
    в инвентаре и уходит автоматически, когда банк пополнят (см. gift_vault).
    """
    if not gift_vault.vault_configured():
        raise HTTPException(
            status_code=503,
            detail=(
                "Банк подарков не подключён. Задайте TELEGRAM_API_ID, "
                "TELEGRAM_API_HASH и TELEGRAM_USER_SESSION (userbot) "
                "или подключите аккаунт в Telegram Business."
            ),
        )

    # Сессия уже в транзакции (get_user сделал SELECT) —
    # вложенный begin() падал с InvalidRequestError, коммитим явно.
    user = await _user_by_telegram_id(session, user.telegram_id, lock=True)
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
            # Сток банка мог устареть: обновляем по требованию и пробуем ещё раз.
            await gift_vault.refresh_stock_if_stale()
            vault_gift = await gift_vault.reserve_gift(session, user.id, gift_name)
        if vault_gift is not None:
            await gift_vault.bind_gift_to_inventory(session, vault_gift, item.id)
        else:
            # Понятная причина, почему подарок из банка нельзя отдать сейчас.
            now = datetime.now(timezone.utc)
            available = (
                await session.scalars(
                    select(VaultGift)
                    .where(
                        VaultGift.status == gift_vault.VAULT_AVAILABLE,
                    )
                    .execution_options(populate_existing=True)
                )
            ).all()
            candidates = [
                cand
                for cand in available
                if gift_vault.matches_base_name(cand, gift_name)
            ]
            for cand in candidates:
                if not cand.can_be_transferred:
                    raise HTTPException(
                        status_code=400,
                        detail="Этот подарок нельзя передать: ограничение Telegram.",
                    )
                if cand.next_transfer_date and cand.next_transfer_date > now:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            f"Подарок можно передать после "
                            f"{cand.next_transfer_date.strftime('%d.%m.%Y %H:%M')}."
                        ),
                    )
                if int(cand.transfer_star_count or 0) > VAULT_TRANSFER_STAR_LIMIT:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            f"Передача стоит {cand.transfer_star_count} Stars. "
                            f"Лимит банка: {VAULT_TRANSFER_STAR_LIMIT}."
                        ),
                    )
            # Подарка нет в банке — это не ошибка: заявка встанет в очередь
            # и уйдёт автоматически, когда банк пополнят (см. gift_vault).

    withdrawal = await gift_vault.enqueue(
        session, item, user.id, gift_name,
        vault_gift_id=vault_gift.id if vault_gift else None,
    )
    withdrawal_id = withdrawal.id
    status = withdrawal.status
    await session.commit()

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
@limiter.limit("120/minute")
async def get_withdrawals(
    request: Request,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Статусы вывода игрока + готовность банка."""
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


@app.post("/api/inventory/withdrawals/{withdrawal_id}/cancel")
@limiter.limit("10/minute")
async def cancel_withdrawal(
    request: Request,
    withdrawal_id: int,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Отменить свою заявку на вывод, пока она ждёт в очереди.

    Предмет остаётся в инвентаре и снова доступен для апгрейда/продажи,
    зарезервированный подарок банка возвращается в сток.
    """
    withdrawal, error = await gift_vault.cancel_withdrawal(
        session, withdrawal_id, user.id
    )
    if withdrawal is None:
        raise HTTPException(status_code=404, detail="Заявка на вывод не найдена")
    if error:
        raise HTTPException(status_code=400, detail=error)
    await session.commit()
    return {
        "id": withdrawal.id,
        "status": withdrawal.status,
        "inventory_id": withdrawal.inventory_id,
        "message": "Вывод отменён: подарок снова доступен в инвентаре.",
    }


def _display_upgrade_roll(
    roll: float, chance: float, display_chance: float, is_win: bool
) -> float:
    """Позиция стрелки на колесе апгрейда (0..1), которую видит игрок.

    Серверный шанс ниже номинального (маржа + глобальный return factor),
    поэтому сырой бросок при проигрыше мог попасть внутрь нарисованного
    сектора победы — визуально «должно было выиграть». Пересчитываем позицию
    так, чтобы она всегда лежала в своей зоне: победа останавливает стрелку
    до порога, проигрыш докручивает её за порог. Зазор 1,2% (~4°) не даёт
    стрелке застыть ровно на границе сектора.
    """

    display = min(1.0, max(0.0, display_chance))
    if display <= 0.0:
        return min(0.999, max(0.0, roll))

    gap = 0.012
    if is_win:
        if chance <= 0.0:
            return 0.0
        position = (roll / chance) * max(0.0, display - gap)
        return min(display - gap, max(0.0, position))

    if display >= 1.0:
        return 0.9999
    position = display + gap + ((roll - chance) / (1.0 - chance)) * (1.0 - display - gap)
    return min(0.9999, max(display + gap, position))


@app.post("/api/upgrade")
@limiter.limit("10/minute")
async def upgrade(
    request: Request,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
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

    _ensure_same_user(user, req.telegram_id)

    if req.inventory_ids is not None and req.inventory_id is not None:
        raise HTTPException(status_code=400, detail="Укажите один способ выбора подарков")
    inventory_ids = (
        req.inventory_ids
        if req.inventory_ids is not None
        else ([req.inventory_id] if req.inventory_id is not None else [])
    )
    bet_stars = req.bet_stars or 0
    # Ставка — либо подарки, либо баланс. Смешивать нельзя: баланс не
    # «докидывается» к подаркам, это отдельные режимы апгрейда.
    if inventory_ids and bet_stars > 0:
        raise HTTPException(
            status_code=400,
            detail="Нельзя одновременно ставить подарки и баланс: выберите что-то одно",
        )
    if not inventory_ids and bet_stars <= 0:
        raise HTTPException(status_code=422, detail="Выберите подарки из инвентаря или укажите ставку в TON")
    if len(inventory_ids) > 6:
        raise HTTPException(status_code=422, detail="Выберите не более 6 подарков")

    # telegram_id уже проверен в get_user
    # req.telegram_id должен совпадать с user.telegram_id (проверено в зависимости)

    async with session.begin():
        # Блокировка пользователя сериализует параллельные апгрейды его предметов.
        user = await session.scalar(
            select(User)
            .where(User.telegram_id == user.telegram_id)
            .with_for_update()
        )
        if user is None:
            raise HTTPException(status_code=404, detail="Пользователь не найден")

        if bet_stars > 0:
            if user.balance_stars < bet_stars:
                raise HTTPException(status_code=400, detail="Недостаточно средств")
            user.balance_stars -= bet_stars
            _add_transaction(
                session,
                user,
                amount=-bet_stars,
                kind="upgrade_bet",
                label="Апгрейд: ставка",
            )

        if inventory_ids:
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

            # Предметы из очереди вывода (или с reserved-привязкой банка)
            # нельзя тратить в апгрейде: заявка потом доставит второй подарок.
            if await gift_vault.locked_inventory_ids(session, inventory_ids):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "Один из выбранных подарков уже стоит в очереди "
                        "на вывод и не может быть использован в апгрейде"
                    ),
                )
        else:
            items = []

        source_gifts: list[Gift] = []
        from_price = bet_stars
        catalog_by_name = {
            getgems_prices.normalize_name(gift.name): gift
            for gift in (await session.scalars(select(Gift))).all()
        }
        for item in items:
            # Кейсовые предметы хранятся как prize_* без gift_id. Если предмет
            # есть в каталоге, связываем его по имени и берём живую цену.
            source_gift = item.gift
            if source_gift is None and item.prize_name:
                source_gift = catalog_by_name.get(
                    getgems_prices.normalize_name(item.prize_name)
                )
            if source_gift is None:
                raise HTTPException(status_code=400, detail="Один из выбранных предметов нельзя улучшить")
            source_gifts.append(source_gift)
            from_price += int(source_gift.price_stars or 0)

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
            # На колесе показан средний номинальный шанс по всему пулу NFT.
            display_chance = sum(
                min(1.0, from_price / t.price_stars) if t.price_stars > 0 else 1.0
                for t in targets
            ) / len(targets)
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

        if not req.mystery:
            # Игрок видит номинальный шанс «ставка / цель» (2x = 50%),
            # сервер разыгрывает его со скрытой маржой.
            display_chance = min(1.0, from_price / to_price)

        chance = (from_price / to_price) * MARGIN_COEF * await get_global_return_factor(session)
        if req.mystery:
            chance = min(1.0, chance)
        roll = secrets.randbelow(RNG_PRECISION) / RNG_PRECISION  # [0, 1)
        is_win = roll < chance
        display_roll = _display_upgrade_roll(roll, chance, display_chance, is_win)

        if inventory_ids:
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
            # Подарок остаётся в инвентаре даже при пустом банке.
            if VAULT_RESERVE_REQUIRED and target.is_nft:
                vault_gift = await gift_vault.reserve_gift(
                    session, user.id, target.name
                )
                if vault_gift is not None:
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

        if source_gifts:
            session.add_all(
                [Upgrade(
                    user_id=user.id,
                    from_gift_id=source_gift.id,
                    to_gift_id=target.id,
                    chance=chance,
                    is_win=is_win,
                ) for source_gift in source_gifts]
            )
        else:
            session.add(
                Upgrade(
                    user_id=user.id,
                    from_gift_id=None,
                    to_gift_id=target.id,
                    chance=chance,
                    is_win=is_win,
                )
            )

    return {
        "win": is_win,
        # Позиция стрелки 0..1 в зоне игрока: при победе < chance,
        # при проигрыше > chance. Сырой серверный бросок наружу не отдаём.
        "roll": round(display_roll, 6),
        "chance": round(display_chance, 6),  # номинальный шанс, который видит игрок
        "new_inventory_id": new_inventory_id,
        "consumed_count": len(items),
        "balance_stars": user.balance_stars,
        "balance_ton": stars_to_ton(user.balance_stars),
        "reward": {
            "name": target.name,
            "price_stars": target.price_stars,
            "image_url": target.image_url,
            "is_nft": bool(target.is_nft),
        } if is_win else None,
    }


def _craft_item_value(
    item: InventoryItem, price_map: dict[str, int] | None = None
) -> int:
    """Цена предмета в звёздах: подарок из каталога или приз из кейса."""
    return _inventory_value_stars(item, price_map)


def _craft_outcomes_live(
    total_stars: int, price_map: dict[str, int]
) -> list[list]:
    """Исходы крафта с живыми ценами каталога Getgems."""
    floors = {
        key: stars / STARS_PER_TON
        for key, stars in price_map.items()
    }
    pool = getgems_prices.apply_floors_to_pool(CRAFT_POOL, floors)
    values = [gift["ton"] for gift in pool]
    return craft_outcomes(total_stars, pool=pool, values=values)


async def _craft_items(
    session: AsyncSession,
    user: User,
    inventory_ids: list[int],
    price_map: dict[str, int],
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
    if any(_craft_item_value(item, price_map) <= 0 for item in items):
        raise HTTPException(400, "Один из выбранных предметов нельзя скрафтить")
    # Предметы из очереди вывода нельзя переплавлять: заявка потом
    # доставит второй подарок за уже потраченный предмет.
    if await gift_vault.locked_inventory_ids(session, inventory_ids):
        raise HTTPException(
            status_code=400,
            detail=(
                "Один из выбранных предметов уже стоит в очереди "
                "на вывод и не может быть использован в крафте"
            ),
        )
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
@limiter.limit("60/minute")
async def craft_quote(
    request: Request,
    req: CraftRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Диапазон выпадения для набора предметов, без изменений в базе."""
    _ensure_same_user(user, req.telegram_id)

    if len(set(req.inventory_ids)) != len(req.inventory_ids):
        raise HTTPException(status_code=400, detail="Предметы не должны повторяться")

    price_map = await getgems_prices.load_price_map(session)
    items = await _craft_items(session, user, req.inventory_ids, price_map)
    total_stars = sum(_craft_item_value(item, price_map) for item in items)
    outcomes = _craft_outcomes_live(total_stars, price_map)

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
@limiter.limit("10/minute")
async def craft_inventory(
    request: Request,
    req: CraftRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Переплавить 3–10 предметов в один подарок из каталога.

    Сумма предметов умножается на случайный множитель (0,2×–4×), а итог
    выдаётся ближайшим по цене реальным подарком. Может выпасть как дороже
    ставки, так и дешевле. Всё считается на сервере.
    """
    _ensure_same_user(user, req.telegram_id)
    if len(set(req.inventory_ids)) != len(req.inventory_ids):
        raise HTTPException(status_code=400, detail="Предметы не должны повторяться")

    async with session.begin():
        # Блокировка пользователя сериализует параллельные крафты.
        user = await _user_by_telegram_id(session, user.telegram_id, lock=True)

        price_map = await getgems_prices.load_price_map(session)
        items = await _craft_items(session, user, req.inventory_ids, price_map)
        total_stars = sum(_craft_item_value(item, price_map) for item in items)

        outcomes = _craft_outcomes_live(total_stars, price_map)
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
        catalog_by_name = {
            getgems_prices.normalize_name(row.name): row
            for row in (await session.scalars(select(Gift))).all()
        }
        catalog_gift = catalog_by_name.get(
            getgems_prices.normalize_name(gift["name"])
        )
        if catalog_gift is not None and int(catalog_gift.price_stars or 0) == result_stars:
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
                if vault_gift is not None:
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
