"""Серверные игры: кейсы, мины и ракета.

Главный принцип: клиент присылает только действие (открыть кейс, открыть
клетку, забрать выигрыш), а все случайные числа, ставки и начисления считает
сервер. Поэтому результат нельзя подделать через консоль браузера.
"""

from __future__ import annotations

import asyncio
import logging
import math
import json
import secrets
from datetime import datetime, timezone
from math import comb

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from slowapi import Limiter
from slowapi.util import get_remote_address

from config import (
    MAX_LUCK, SELL_COEF, STARS_PER_TON, VAULT_RESERVE_REQUIRED,
    REQUIRED_SUBSCRIPTION_CHANNELS,
)
import getgems_prices
import giveaway
import live_feed
import telegram_bot
from craft_data import (
    CRAFT_MAX_ITEMS,
    CRAFT_MAX_MULTIPLIER,
    CRAFT_MIN_ITEMS,
    CRAFT_MIN_MULTIPLIER,
    CRAFT_MULTIPLIERS,
    CRAFT_WEIGHT_TOTAL,
)
from game_settings import get_global_return_factor
from database import (
    AppSetting,
    CaseBattle,
    FreeCaseOpen,
    Gift,
    InventoryItem,
    MinesSession,
    RocketBet,
    RocketRound,
    SessionLocal,
    User,
    get_session,
)
import gift_vault
from telegram_auth import get_init_data, verify_telegram_id, get_user
from wallet import _add_transaction, _user_by_telegram_id, stars_to_ton

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api")

# Rate limiter для критических эндпоинтов (по IP)
limiter = Limiter(key_func=get_remote_address)

TOTAL_WEIGHT = 10_000


def _ensure_same_user(user: User, telegram_id: int) -> None:
    """Тело запроса не должно подменять владельца сессии."""
    try:
        requested = int(telegram_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Некорректный telegram_id") from None
    if requested != int(user.telegram_id):
        raise HTTPException(
            status_code=403,
            detail="telegram_id не совпадает с авторизованным пользователем",
        )


@router.get("/game-settings")
@limiter.limit("120/minute")
async def public_game_settings(
    request: Request, session: AsyncSession = Depends(get_session)
):
    """Expose active payout policy so players can see the configured factor."""
    return {
        "global_return_factor": await get_global_return_factor(session),
        "craft": {
            "min_items": CRAFT_MIN_ITEMS,
            "max_items": CRAFT_MAX_ITEMS,
            "min_multiplier": CRAFT_MIN_MULTIPLIER,
            "max_multiplier": CRAFT_MAX_MULTIPLIER,
            "tiers": [
                {
                    "multiplier": multiplier,
                    "chance": weight / CRAFT_WEIGHT_TOTAL,
                }
                for multiplier, weight in CRAFT_MULTIPLIERS
            ],
        },
    }
MINES_CELLS = 25
MINES_RTP = 0.95
ROCKET_RTP = 0.97  # базовый RTP ракетки; с global_return_factor=0.8 → 0.776, медиана краша ~1.55x
ROCKET_GROWTH = 0.044445
ROCKET_MAX_MULTIPLIER = 100.0


# ---------------------------------------------------------------- кейсы

# Веса и состав кейсов лежат в cases_data.py (генерируется из таблицы).
from cases_data import CASES

TOTAL_WEIGHT = 10_000


def _case(case_id: str) -> dict:
    for case in CASES:
        if case["id"] == case_id:
            return case
    raise HTTPException(status_code=404, detail="Кейс не найден")


async def _live_cases(session: AsyncSession) -> list[dict]:
    """Кейсы с ценами подарков из актуального каталога Getgems."""
    floors = await getgems_prices.load_ton_floors(session)
    return getgems_prices.apply_floors_to_cases(CASES, floors)


async def _with_live_prices(session: AsyncSession, case: dict) -> dict:
    floors = await getgems_prices.load_ton_floors(session)
    return getgems_prices.apply_floors_to_cases([case], floors)[0]


async def _live_case(session: AsyncSession, case_id: str) -> dict:
    return await _with_live_prices(session, _case(case_id))


def _ton_to_stars(value: float) -> int:
    return max(1, int(round(value * STARS_PER_TON)))


CASE_LUCK_PREFIX = "case_luck:"


async def _case_luck(session: AsyncSession, case_id: str) -> float:
    """Глобальный множитель удачи кейса, заданный в админ-панели."""
    setting = await session.get(AppSetting, f"{CASE_LUCK_PREFIX}{case_id}")
    if setting is None:
        return 1.0
    try:
        return max(1.0, min(MAX_LUCK, float(setting.value)))
    except (TypeError, ValueError):
        return 1.0


def _draw_prize(case: dict, luck: float = 1.0, return_factor: float = 1.0) -> dict:
    """Взвешенный розыгрыш.

    luck = 1 — обычные веса. При luck > 1 вес дорогих призов растёт сильнее,
    чем дешёвых: это и есть «повышенные шансы» для партнёров и рекламы.
    """
    luck = max(1.0, min(MAX_LUCK, luck))
    prizes = case["prizes"]

    max_value = max(prize["value"] for prize in prizes) or 1.0
    if return_factor < 1.0:
        # Global policy has priority over per-case or per-user luck boosts.
        weights = [
            prize["weight"] * (return_factor ** (prize["value"] / max_value))
            for prize in prizes
        ]
    elif luck <= 1.0:
        roll = secrets.randbelow(TOTAL_WEIGHT)
        for prize in prizes:
            # Призы с весом 0 участвуют только в превью — никогда не выпадают.
            if prize["weight"] <= 0:
                continue
            if roll < prize["weight"]:
                return prize
            roll -= prize["weight"]
        # Fallback: никогда не возвращаем нулевой вес (иначе «невыпадающий» приз выпадет).
        for prize in reversed(prizes):
            if prize["weight"] > 0:
                return prize
        return prizes[0]
    else:
        weights = [
            prize["weight"] * (1.0 + (luck - 1.0) * (prize["value"] / max_value))
            for prize in prizes
        ]
    total = sum(weights)
    # Защита от деления на ноль: если все веса нулевые, берём первый приз.
    if total <= 0:
        return prizes[0]
    roll = secrets.randbelow(1_000_000) / 1_000_000 * total
    for prize, weight in zip(prizes, weights):
        if weight <= 0:
            continue
        if roll < weight:
            return prize
        roll -= weight
    # Fallback — только приз с ненулевым весом.
    for prize, weight in zip(reversed(prizes), reversed(weights)):
        if weight > 0:
            return prize
    return prizes[0]


@router.get("/cases")
@limiter.limit("120/minute")
async def list_cases(
    request: Request, session: AsyncSession = Depends(get_session)
):
    """Публичный каталог с живыми ценами подарков из каталога."""
    return await _live_cases(session)


@router.get("/free-case-status")
@limiter.limit("120/minute")
async def free_case_status(
    request: Request,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Какие бесплатные кейсы уже открыты сегодня (по UTC)."""
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    rows = (
        await session.scalars(
            select(FreeCaseOpen.case_id).where(
                FreeCaseOpen.user_id == user.id, FreeCaseOpen.day == day
            )
        )
    ).all()
    return {"cases": {case_id: True for case_id in rows}}


@router.get("/case-subscriptions")
@limiter.limit("30/minute")
async def case_subscriptions(
    request: Request,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Статус подписки на обязательные каналы (для бесплатного кейса)."""
    channels = [
        {
            "username": ch,
            "url": f"https://t.me/{ch}",
            "subscribed": await telegram_bot.is_subscribed(ch, user.telegram_id),
        }
        for ch in REQUIRED_SUBSCRIPTION_CHANNELS
    ]
    return {"channels": channels, "all": all(c["subscribed"] for c in channels)}


class CaseOpenRequest(BaseModel):
    case_id: str = Field(min_length=1, max_length=64)


@router.post("/cases/open")
@limiter.limit("30/minute")
async def open_case(
    request: Request,
    req: CaseOpenRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    case = await _live_case(session, req.case_id)
    is_free = bool(case.get("free") or case["price"] <= 0)
    bet_stars = 0 if is_free else _ton_to_stars(case["price"])

    # Сессия уже в транзакции от get_session dependency
    user = await _user_by_telegram_id(session, user.telegram_id, lock=True)
    prior_activity = await giveaway.has_prior_activity(session, user.id)

    # Бесплатный кейс требует подписки на все каналы проекта.
    if is_free:
        missing = [
            ch for ch in REQUIRED_SUBSCRIPTION_CHANNELS
            if not await telegram_bot.is_subscribed(ch, user.telegram_id)
        ]
        if missing:
            raise HTTPException(
                status_code=403,
                detail=(
                    "Подпишись на каналы проекта, чтобы открывать "
                    "ежедневный кейс: " + ", ".join(f"https://t.me/{ch}" for ch in missing)
                ),
            )
        # Бесплатный кейс — не чаще одного раза в сутки (UTC).
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        already = await session.scalar(
            select(FreeCaseOpen.id).where(
                FreeCaseOpen.user_id == user.id,
                FreeCaseOpen.case_id == case["id"],
                FreeCaseOpen.day == day,
            )
        )
        if already:
            raise HTTPException(
                status_code=429,
                detail="Бесплатный кейс можно открывать только раз в сутки. Заходи завтра!",
            )

    if not is_free and user.balance_stars < bet_stars:
        raise HTTPException(status_code=400, detail="Недостаточно средств")

    # Удача складывается: общая на кейс + персональная для игрока.
    case_luck = await _case_luck(session, case["id"])
    user_luck = max(1.0, min(MAX_LUCK, float(user.luck_multiplier or 1.0)))
    luck = min(MAX_LUCK, case_luck * user_luck)
    return_factor = await get_global_return_factor(session)

    if not is_free:
        user.balance_stars -= bet_stars
        _add_transaction(
            session,
            user,
            amount=-bet_stars,
            kind="case_bet",
            label=f"Кейс «{case['title']}»",
            reference=case["id"],
        )

    prize = _draw_prize(case, luck, return_factor)
    # «Ничего» — проигрышный исход: ставка уже списана, больше ничего не начисляем.
    is_nothing = prize.get("kind") == "nothing"
    prize_stars = 0 if is_nothing else _ton_to_stars(prize["value"])

    inventory_item = None
    if not is_nothing:
        # Приз именуем как в каталоге: запасной emoji не нужен, есть картинка.
        inventory_item = InventoryItem(
            user_id=user.id,
            prize_name=prize["name"],
            prize_value_stars=prize_stars,
            prize_image_url=f"/prizes/{prize['image']}",
            prize_emoji=None,
        )
        session.add(inventory_item)
        await session.flush()

        # Резервируем NFT-подарок в банке при выигрыше (если требуется).
        # Подарок всё равно остаётся в инвентаре: если его сейчас нет в банке,
        # игрок сможет продать его или дождаться пополнения стока.
        if VAULT_RESERVE_REQUIRED:
            catalog_gift = await session.scalar(
                select(Gift).where(
                    func.lower(Gift.name) == prize["name"].strip().lower()
                )
            )
            if catalog_gift and catalog_gift.is_nft:
                vault_gift = await gift_vault.reserve_gift(
                    session, user.id, prize["name"]
                )
                if vault_gift is not None:
                    await gift_vault.bind_gift_to_inventory(
                        session, vault_gift, inventory_item.id
                    )

        live_feed.record_win(
            session,
            user_id=user.id,
            username=user.username,
            kind="case",
            item_name=prize["name"],
            value_stars=prize_stars,
            image_url=f"/prizes/{prize['image']}",
        )

    if is_free:
        session.add(
            FreeCaseOpen(
                user_id=user.id,
                case_id=case["id"],
                day=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            )
        )

    if not prior_activity:
        await giveaway.record_friend_activity(session, user)

    await session.commit()

    return {
        "case_id": case["id"],
        "case_title": case["title"],
        "prize": prize,
        "bet_stars": bet_stars,
        "bet_ton": stars_to_ton(bet_stars),
        "prize_stars": prize_stars,
        "sell_value_stars": 0 if is_nothing else max(1, int(round(prize_stars * SELL_COEF))),
        "prize_ton": stars_to_ton(prize_stars),
        "balance_stars": user.balance_stars,
        "balance_ton": stars_to_ton(user.balance_stars),
        "inventory_added": not is_nothing,
        "inventory_id": inventory_item.id if inventory_item else None,
    }


class CaseOpenManyRequest(BaseModel):
    case_id: str = Field(min_length=1, max_length=64)
    count: int = Field(ge=2, le=10)


@router.post("/cases/open-many")
@limiter.limit("10/minute")
async def open_cases_many(
    request: Request,
    req: CaseOpenManyRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Пакетное открытие кейса: N розыгрышей одной транзакцией.

    Ставка списывается один раз за всю пачку, предметы/резервы/лента
    выигрышей создаются по каждому розыгрышу. Бесплатные кейсы — только
    по одному (лимит раз в сутки на сервере одиночного открытия).
    """
    case = _case(req.case_id)
    if case.get("free") or case["price"] <= 0:
        raise HTTPException(
            status_code=400, detail="Бесплатные кейсы открываются только по одному"
        )
    bet_stars = _ton_to_stars(case["price"])
    total_bet_stars = bet_stars * req.count

    user = await _user_by_telegram_id(session, user.telegram_id, lock=True)
    if user.balance_stars < total_bet_stars:
        raise HTTPException(status_code=400, detail="Недостаточно средств")
    prior_activity = await giveaway.has_prior_activity(session, user.id)

    # Цены призов — актуальные floor из каталога (веса не меняются).
    case = await _with_live_prices(session, case)

    case_luck = await _case_luck(session, case["id"])
    user_luck = max(1.0, min(MAX_LUCK, float(user.luck_multiplier or 1.0)))
    luck = min(MAX_LUCK, case_luck * user_luck)
    return_factor = await get_global_return_factor(session)

    user.balance_stars -= total_bet_stars
    _add_transaction(
        session,
        user,
        amount=-total_bet_stars,
        kind="case_bet",
        label=f"Кейс «{case['title']}» ×{req.count}",
        reference=case["id"],
    )

    results: list[dict] = []
    total_prize_stars = 0
    for _ in range(req.count):
        prize = _draw_prize(case, luck, return_factor)
        is_nothing = prize.get("kind") == "nothing"
        prize_stars = 0 if is_nothing else _ton_to_stars(prize["value"])
        inventory_item = None
        if not is_nothing:
            inventory_item = InventoryItem(
                user_id=user.id,
                prize_name=prize["name"],
                prize_value_stars=prize_stars,
                prize_image_url=f"/prizes/{prize['image']}",
                prize_emoji=None,
            )
            session.add(inventory_item)
            await session.flush()
            if VAULT_RESERVE_REQUIRED:
                catalog_gift = await session.scalar(
                    select(Gift).where(
                        func.lower(Gift.name) == prize["name"].strip().lower()
                    )
                )
                if catalog_gift and catalog_gift.is_nft:
                    vault_gift = await gift_vault.reserve_gift(
                        session, user.id, prize["name"]
                    )
                    if vault_gift is not None:
                        await gift_vault.bind_gift_to_inventory(
                            session, vault_gift, inventory_item.id
                        )
            live_feed.record_win(
                session,
                user_id=user.id,
                username=user.username,
                kind="case",
                item_name=prize["name"],
                value_stars=prize_stars,
                image_url=f"/prizes/{prize['image']}",
            )
        total_prize_stars += prize_stars
        results.append(
            {
                "prize": prize,
                "prize_stars": prize_stars,
                "inventory_id": inventory_item.id if inventory_item else None,
            }
        )

    if not prior_activity:
        await giveaway.record_friend_activity(session, user)

    await session.commit()
    return {
        "case_id": case["id"],
        "case_title": case["title"],
        "count": req.count,
        "results": results,
        "total_bet_stars": total_bet_stars,
        "total_bet_ton": stars_to_ton(total_bet_stars),
        "total_prize_stars": total_prize_stars,
        "total_prize_ton": stars_to_ton(total_prize_stars),
        "balance_stars": user.balance_stars,
        "balance_ton": stars_to_ton(user.balance_stars),
    }


# ------------------------------------------------------ битвы кейсов 1v1

def _battle_prize_item(user_id: int, prize: dict) -> InventoryItem:
    return InventoryItem(
        user_id=user_id,
        prize_name=prize["name"],
        prize_value_stars=_ton_to_stars(prize["value"]),
        prize_image_url=f"/prizes/{prize['image']}",
    )


def _battle_card(case: dict, *, with_previews: bool = False) -> dict:
    card = {"id": case["id"], "title": case["title"], "price": case["price"]}
    if with_previews:
        prizes = case["prizes"]
        count = min(12, len(prizes))
        indexes = {round(i * (len(prizes) - 1) / max(1, count - 1)) for i in range(count)}
        card["prizes"] = [
            {"name": prizes[i]["name"], "value": prizes[i]["value"], "image_url": f"/prizes/{prizes[i]['image']}"}
            for i in sorted(indexes)
        ]
    return card


async def _battle_view(session: AsyncSession, battle: CaseBattle, viewer_id: int) -> dict:
    viewer = await session.scalar(select(User).where(User.telegram_id == viewer_id))
    owner = await session.get(User, battle.creator_id)
    opponent = await session.get(User, battle.opponent_id) if battle.opponent_id else None
    viewer_user_id = viewer.id if viewer else None
    mine_is_creator = viewer_user_id == battle.creator_id
    other_player = opponent if mine_is_creator else owner
    case = await _live_case(session, battle.case_id)
    result = None
    if battle.status == "completed":
        creator_item = await session.get(InventoryItem, battle.creator_inventory_id)
        opponent_item = await session.get(InventoryItem, battle.opponent_inventory_id)
        price_map = await getgems_prices.load_price_map(session)

        def prize_view(item: InventoryItem | None) -> dict | None:
            if item is None:
                return None
            name = item.prize_name or "Подарок"
            value = price_map.get(
                getgems_prices.normalize_name(item.prize_name or ""),
                item.prize_value_stars or 0,
            )
            return {
                "name": name,
                "value_stars": value,
                "image_url": item.prize_image_url,
            }

        result = {
            "you": prize_view(creator_item if mine_is_creator else opponent_item),
            "opponent": prize_view(opponent_item if mine_is_creator else creator_item),
            "won": battle.winner_id == viewer_user_id,
            "draw": battle.winner_id is None,
            "winner_username": (owner if battle.winner_id == battle.creator_id else opponent).username
            if battle.winner_id is not None else None,
            "opponent_username": other_player.username if other_player and other_player.username else "Игрок",
            "you_receive_both": battle.winner_id == viewer_user_id,
        }
    return {
        "battle_id": battle.id,
        "status": battle.status,
        "case": _battle_card(case, with_previews=battle.status == "completed"),
        "bet_stars": battle.bet_stars,
        "bet_ton": stars_to_ton(battle.bet_stars),
        "creator_username": owner.username if owner and owner.username else "Игрок",
        "opponent_username": opponent.username if opponent and opponent.username else None,
        "expires_at": battle.expires_at,
        "reveal_at": int(battle.finished_at.replace(tzinfo=battle.finished_at.tzinfo or timezone.utc).timestamp() * 1000) + 3200
        if battle.status == "completed" and battle.finished_at else None,
        "result": result,
        "balance_stars": viewer.balance_stars if viewer else 0,
        "balance_ton": stars_to_ton(viewer.balance_stars) if viewer else 0,
    }


class BattleCreateRequest(BaseModel):
    telegram_id: int
    case_id: str = Field(min_length=1, max_length=64)


class BattleJoinRequest(BaseModel):
    telegram_id: int


@router.get("/battles/cases")
@limiter.limit("120/minute")
async def battle_cases(
    request: Request, session: AsyncSession = Depends(get_session)
):
    # Бесплатный ежедневный кейс не участвует в битвах (там обязательна ставка).
    return [
        _battle_card(case)
        for case in await _live_cases(session)
        if not (case.get("free") or case["price"] <= 0)
    ]


@router.get("/battles/lobby")
@limiter.limit("60/minute")
async def battle_lobby(
    request: Request,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    now = int(datetime.now(timezone.utc).timestamp())
    rooms = (await session.scalars(
        select(CaseBattle).where(
            CaseBattle.status == "waiting",
            CaseBattle.creator_id != user.id,
            CaseBattle.expires_at > now,
        ).order_by(CaseBattle.created_at.desc()).limit(30)
    )).all()
    result = []
    live_cases = {case["id"]: case for case in await _live_cases(session)}
    for room in rooms:
        owner = await session.get(User, room.creator_id)
        case = live_cases.get(room.case_id) or _case(room.case_id)
        result.append({
            "battle_id": room.id,
            "username": owner.username if owner and owner.username else "Игрок",
            "case": _battle_card(case),
            "bet_stars": room.bet_stars,
            "bet_ton": stars_to_ton(room.bet_stars),
            "expires_at": room.expires_at,
        })
    return {"rooms": result}


@router.get("/battles/mine")
@limiter.limit("60/minute")
async def my_battle(
    request: Request,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    room = await session.scalar(
        select(CaseBattle).where(
            CaseBattle.creator_id == user.id,
            CaseBattle.status == "waiting",
        ).order_by(CaseBattle.created_at.desc())
    )
    if room is None:
        return {"battle": None}
    return {"battle": await _battle_view(session, room, user.telegram_id)}


@router.post("/battles")
@limiter.limit("10/minute")
async def create_battle(
    request: Request,
    req: BattleCreateRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_same_user(user, req.telegram_id)
    case = _case(req.case_id)
    if case.get("free") or case["price"] <= 0:
        raise HTTPException(status_code=400, detail="Бесплатный кейс нельзя использовать в битве")
    bet_stars = _ton_to_stars(case["price"])
    async with session.begin():
        user = await _user_by_telegram_id(session, user.telegram_id, lock=True)
        pending = await session.scalar(select(CaseBattle).where(
            CaseBattle.creator_id == user.id, CaseBattle.status == "waiting"
        ).with_for_update())
        if pending is not None:
            now = int(datetime.now(timezone.utc).timestamp())
            if pending.expires_at > now:
                raise HTTPException(status_code=409, detail="У тебя уже есть открытая комната")
            user.balance_stars += pending.bet_stars
            _add_transaction(session, user, amount=pending.bet_stars, kind="case_battle_refund", label="Возврат за незапущенную битву", reference=f"battle:{pending.id}")
            pending.status = "expired"
        if user.balance_stars < bet_stars:
            raise HTTPException(status_code=400, detail="Недостаточно средств")
        user.balance_stars -= bet_stars
        _add_transaction(session, user, amount=-bet_stars, kind="case_battle_bet", label=f"Битва кейсов «{case['title']}»")
        battle = CaseBattle(
            id=secrets.token_hex(6), creator_id=user.id, case_id=case["id"],
            bet_stars=bet_stars, status="waiting",
            expires_at=int(datetime.now(timezone.utc).timestamp()) + 180,
        )
        session.add(battle)
        await session.flush()
        view = await _battle_view(session, battle, user.telegram_id)
    return view


@router.post("/battles/{battle_id}/join")
@limiter.limit("10/minute")
async def join_battle(
    request: Request,
    battle_id: str,
    req: BattleJoinRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_same_user(user, req.telegram_id)
    notifications: list[tuple[int, str]] = []
    async with session.begin():
        battle = await session.scalar(select(CaseBattle).where(CaseBattle.id == battle_id).with_for_update())
        if battle is None:
            raise HTTPException(status_code=404, detail="Комната не найдена")
        user = await _user_by_telegram_id(session, user.telegram_id, lock=True)
        if battle.status != "waiting":
            raise HTTPException(status_code=409, detail="Комната уже занята или закрыта")
        if battle.creator_id == user.id:
            raise HTTPException(status_code=400, detail="Нельзя присоединиться к своей комнате")
        if battle.expires_at <= int(datetime.now(timezone.utc).timestamp()):
            owner = await session.scalar(select(User).where(User.id == battle.creator_id).with_for_update())
            if owner:
                owner.balance_stars += battle.bet_stars
                _add_transaction(session, owner, amount=battle.bet_stars, kind="case_battle_refund", label="Возврат за незапущенную битву", reference=f"battle:{battle.id}")
                notifications.append((
                    int(owner.telegram_id),
                    "⏰ Ваша комната битвы кейсов истекла — ставка возвращена на баланс.",
                ))
            battle.status = "expired"
            view = await _battle_view(session, battle, user.telegram_id)
        else:
            owner = await session.scalar(select(User).where(User.id == battle.creator_id).with_for_update())
            if owner is None:
                raise HTTPException(status_code=404, detail="Создатель комнаты не найден")
            if user.balance_stars < battle.bet_stars:
                raise HTTPException(status_code=400, detail="Недостаточно средств")
            user.balance_stars -= battle.bet_stars
            _add_transaction(session, user, amount=-battle.bet_stars, kind="case_battle_bet", label=f"Битва кейсов «{_case(battle.case_id)['title']}»")

            case = await _live_case(session, battle.case_id)
            case_luck = await _case_luck(session, case["id"])
            creator_luck = min(MAX_LUCK, case_luck * max(1.0, min(MAX_LUCK, float(owner.luck_multiplier or 1.0))))
            opponent_luck = min(MAX_LUCK, case_luck * max(1.0, min(MAX_LUCK, float(user.luck_multiplier or 1.0))))
            return_factor = await get_global_return_factor(session)
            creator_prize = _draw_prize(case, creator_luck, return_factor)
            opponent_prize = _draw_prize(case, opponent_luck, return_factor)
            # «Ничего» не создаёт предмет в инвентаре (стоимость 0).
            creator_item = None if creator_prize.get("kind") == "nothing" else _battle_prize_item(owner.id, creator_prize)
            opponent_item = None if opponent_prize.get("kind") == "nothing" else _battle_prize_item(user.id, opponent_prize)
            items = [item for item in (creator_item, opponent_item) if item is not None]
            if items:
                session.add_all(items)
                await session.flush()
            creator_value = 0.0 if creator_item is None else float(creator_prize["value"])
            opponent_value = 0.0 if opponent_item is None else float(opponent_prize["value"])
            if creator_value == opponent_value:
                winner_id = None
            elif creator_value > opponent_value:
                winner_id = owner.id
                if opponent_item is not None:
                    opponent_item.user_id = owner.id
            else:
                winner_id = user.id
                if creator_item is not None:
                    creator_item.user_id = user.id
            battle.opponent_id = user.id
            battle.winner_id = winner_id
            battle.creator_inventory_id = creator_item.id if creator_item is not None else None
            battle.opponent_inventory_id = opponent_item.id if opponent_item is not None else None
            battle.status = "completed"
            battle.finished_at = datetime.now(timezone.utc)
            _add_transaction(session, owner, amount=0, kind="case_battle_result", label="Битва кейсов: победа" if winner_id == owner.id else ("Битва кейсов: ничья" if winner_id is None else "Битва кейсов"), reference=f"battle:{battle.id}")
            _add_transaction(session, user, amount=0, kind="case_battle_result", label="Битва кейсов: победа" if winner_id == user.id else ("Битва кейсов: ничья" if winner_id is None else "Битва кейсов"), reference=f"battle:{battle.id}")
            opponent_label = f"@{user.username}" if user.username else "другой игрок"
            creator_label = f"@{owner.username}" if owner.username else "создатель комнаты"
            if winner_id is None:
                creator_result = "Ничья — каждый оставил свой приз."
                opponent_result = "Ничья — каждый оставил свой приз."
            elif winner_id == owner.id:
                creator_result = "Ты победил и забрал оба подарка! 🎉"
                opponent_result = f"Победил {creator_label}."
            else:
                creator_result = f"Победил {opponent_label}."
                opponent_result = "Ты победил и забрал оба подарка! 🎉"
            notifications.append((
                int(owner.telegram_id),
                f"⚔️ В вашу битву кейсов «{case['title']}» присоединился {opponent_label}.\n{creator_result}",
            ))
            notifications.append((
                int(user.telegram_id),
                f"⚔️ Битва кейсов «{case['title']}» с {creator_label} разыграна.\n{opponent_result}",
            ))
            view = await _battle_view(session, battle, user.telegram_id)
    for chat_id, text in notifications:
        await telegram_bot.notify_user(chat_id, text)
    return view


@router.post("/battles/{battle_id}/rematch")
@limiter.limit("10/minute")
async def rematch_battle(
    request: Request,
    battle_id: str,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Рематч после завершённой битвы: новая комната с теми же кейсом и ставкой.

    Запрашивающий становится создателем и платит ставку как при создании;
    сопернику уходит DM в бота. Расплачивается обычным join — если за
    3 минуты никто не зайдёт, ставка вернётся по истечении комнаты.
    """
    notify: tuple[int, str, str] | None = None
    async with session.begin():
        original = await session.scalar(
            select(CaseBattle).where(CaseBattle.id == battle_id).with_for_update()
        )
        if original is None:
            raise HTTPException(status_code=404, detail="Комната не найдена")
        if user.id not in (original.creator_id, original.opponent_id):
            raise HTTPException(status_code=403, detail="Это не твоя битва")
        if original.status != "completed":
            raise HTTPException(
                status_code=409, detail="Рематч доступен только после завершённой битвы"
            )
        case = _case(original.case_id)
        bet_stars = int(original.bet_stars)
        other_id = (
            original.creator_id if user.id == original.opponent_id else original.opponent_id
        )
        user = await _user_by_telegram_id(session, user.telegram_id, lock=True)
        pending = await session.scalar(select(CaseBattle).where(
            CaseBattle.creator_id == user.id, CaseBattle.status == "waiting"
        ).with_for_update())
        if pending is not None:
            now = int(datetime.now(timezone.utc).timestamp())
            if pending.expires_at > now:
                raise HTTPException(status_code=409, detail="У тебя уже есть открытая комната")
            user.balance_stars += pending.bet_stars
            _add_transaction(session, user, amount=pending.bet_stars, kind="case_battle_refund", label="Возврат за незапущенную битву", reference=f"battle:{pending.id}")
            pending.status = "expired"
        if user.balance_stars < bet_stars:
            raise HTTPException(status_code=400, detail="Недостаточно средств")
        user.balance_stars -= bet_stars
        _add_transaction(session, user, amount=-bet_stars, kind="case_battle_bet", label=f"Битва кейсов «{case['title']}» (рематч)")
        battle = CaseBattle(
            id=secrets.token_hex(6), creator_id=user.id, case_id=case["id"],
            bet_stars=bet_stars, status="waiting",
            expires_at=int(datetime.now(timezone.utc).timestamp()) + 180,
        )
        session.add(battle)
        await session.flush()
        if other_id is not None and other_id != user.id:
            other = await session.get(User, other_id)
            if other is not None:
                label = f"@{user.username}" if user.username else "Соперник"
                notify = (int(other.telegram_id), str(case["title"]), label)
        view = await _battle_view(session, battle, user.telegram_id)
    if notify:
        other_tid, case_title, label = notify
        await telegram_bot.notify_user(
            other_tid,
            f"⚔️ {label} предлагает рематч в битве кейсов «{case_title}». "
            "Комната открыта 3 минуты — зайдите в приложение, чтобы принять.",
        )
    return view


@router.get("/battles/{battle_id}")
@limiter.limit("120/minute")
async def get_battle(
    request: Request,
    battle_id: str,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    async with session.begin():
        battle = await session.scalar(select(CaseBattle).where(CaseBattle.id == battle_id).with_for_update())
        if battle is None:
            raise HTTPException(status_code=404, detail="Комната не найдена")
        if user.id not in (battle.creator_id, battle.opponent_id):
            raise HTTPException(status_code=403, detail="Это не твоя битва")
        if battle.status == "waiting" and battle.expires_at <= int(datetime.now(timezone.utc).timestamp()):
            owner = await session.scalar(select(User).where(User.id == battle.creator_id).with_for_update())
            if owner:
                owner.balance_stars += battle.bet_stars
                _add_transaction(session, owner, amount=battle.bet_stars, kind="case_battle_refund", label="Возврат за незапущенную битву", reference=f"battle:{battle.id}")
            battle.status = "expired"
        view = await _battle_view(session, battle, user.telegram_id)
    return view


@router.post("/battles/{battle_id}/cancel")
@limiter.limit("10/minute")
async def cancel_battle(
    request: Request,
    battle_id: str,
    req: BattleJoinRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_same_user(user, req.telegram_id)
    async with session.begin():
        battle = await session.scalar(select(CaseBattle).where(CaseBattle.id == battle_id).with_for_update())
        if battle is None:
            raise HTTPException(status_code=404, detail="Комната не найдена")
        user = await _user_by_telegram_id(session, user.telegram_id, lock=True)
        if battle.creator_id != user.id or battle.status != "waiting":
            raise HTTPException(status_code=409, detail="Эту битву нельзя отменить")
        user.balance_stars += battle.bet_stars
        _add_transaction(session, user, amount=battle.bet_stars, kind="case_battle_refund", label="Возврат за отменённую битву", reference=f"battle:{battle.id}")
        battle.status = "cancelled"
        view = await _battle_view(session, battle, user.telegram_id)
    return view


# ---------------------------------------------------------------- мины


def _parse_positions(raw: str) -> list[int]:
    return [int(part) for part in raw.split(",") if part.strip()]


def _join_positions(positions: list[int]) -> str:
    return ",".join(str(position) for position in sorted(set(positions)))


def _mines_multiplier(mines_count: int, opened: int, return_factor: float = 1.0) -> float:
    """Честный множитель: 1 / вероятность открыть opened безопасных клеток.

    Домножен на RTP (0.95), то есть у проекта остаётся 5% преимущества.
    """
    if opened <= 0:
        return 1.0
    safe_cells = MINES_CELLS - mines_count
    probability = comb(safe_cells, opened) / comb(MINES_CELLS, opened)
    return round(MINES_RTP * return_factor / probability, 2)


def _mines_state(
    game: MinesSession, user: User, *, reveal_mines: bool = False
) -> dict:
    opened = _parse_positions(game.opened_positions)
    multiplier = (
        _mines_multiplier(game.mines_count, len(opened), game.return_factor)
        if game.status in {"active", "won"}
        else 0.0
    )
    return {
        "session_id": game.id,
        "status": game.status,
        "bet_stars": game.bet_stars,
        "bet_ton": stars_to_ton(game.bet_stars),
        "mines_count": game.mines_count,
        "opened": opened,
        "mines": _parse_positions(game.mine_positions) if reveal_mines else None,
        "multiplier": multiplier,
        "payout_stars": game.payout_stars,
        "payout_ton": stars_to_ton(game.payout_stars),
        "balance_stars": user.balance_stars,
        "balance_ton": stars_to_ton(user.balance_stars),
    }


async def _finish_mines(game: MinesSession, status: str) -> None:
    game.status = status
    game.finished_at = datetime.now(timezone.utc)


class MinesStartRequest(BaseModel):
    telegram_id: int
    bet_stars: int = Field(ge=1, le=10_000_000)
    mines: int = Field(ge=1, le=10)


@router.post("/mines/start")
@limiter.limit("20/minute")
async def start_mines(
    request: Request,
    req: MinesStartRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_same_user(user, req.telegram_id)
    async with session.begin():
        user = await _user_by_telegram_id(session, user.telegram_id, lock=True)
        return_factor = await get_global_return_factor(session)

        # Незавершённая партия сгорает: нельзя копить активные игры.
        active_games = (
            await session.scalars(
                select(MinesSession).where(
                    MinesSession.user_id == user.id,
                    MinesSession.status == "active",
                )
            )
        ).all()
        for active in active_games:
            await _finish_mines(active, "abandoned")

        if user.balance_stars < req.bet_stars:
            raise HTTPException(status_code=400, detail="Недостаточно средств")

        user.balance_stars -= req.bet_stars
        _add_transaction(
            session,
            user,
            amount=-req.bet_stars,
            kind="mines_bet",
            label="Мины: ставка",
        )

        mines = sorted(secrets.SystemRandom().sample(range(MINES_CELLS), req.mines))
        game = MinesSession(
            user_id=user.id,
            bet_stars=req.bet_stars,
            return_factor=return_factor,
            mines_count=req.mines,
            mine_positions=_join_positions(mines),
            opened_positions="",
            status="active",
            payout_stars=0,
        )
        session.add(game)
        await session.flush()

        result = _mines_state(game, user)

    return result


class MinesActionRequest(BaseModel):
    telegram_id: int
    session_id: int


class MinesOpenRequest(MinesActionRequest):
    cell: int = Field(ge=0, le=MINES_CELLS - 1)


@router.post("/mines/open")
@limiter.limit("60/minute")
async def open_mine(
    request: Request,
    req: MinesOpenRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_same_user(user, req.telegram_id)
    async with session.begin():
        user = await _user_by_telegram_id(session, user.telegram_id, lock=True)
        game = await session.scalar(
            select(MinesSession)
            .where(
                MinesSession.id == req.session_id,
                MinesSession.user_id == user.id,
            )
            .with_for_update()
        )
        if game is None:
            raise HTTPException(status_code=404, detail="Партия не найдена")
        if game.status != "active":
            raise HTTPException(status_code=409, detail="Партия уже завершена")

        opened = _parse_positions(game.opened_positions)
        if req.cell in opened:
            raise HTTPException(status_code=409, detail="Клетка уже открыта")

        mines = _parse_positions(game.mine_positions)
        if req.cell in mines:
            await _finish_mines(game, "lost")
            result = _mines_state(game, user, reveal_mines=True)
        else:
            opened.append(req.cell)
            game.opened_positions = _join_positions(opened)

            safe_cells = MINES_CELLS - game.mines_count
            if len(opened) >= safe_cells:
                multiplier = _mines_multiplier(game.mines_count, len(opened), game.return_factor)
                payout = max(1, int(round(game.bet_stars * multiplier)))
                user.balance_stars += payout
                game.payout_stars = payout
                await _finish_mines(game, "won")
                _add_transaction(
                    session,
                    user,
                    amount=payout,
                    kind="mines_win",
                    label="Мины: выигрыш",
                    reference=f"mines:{game.id}",
                )
                live_feed.record_win(
                    session,
                    user_id=user.id,
                    username=user.username,
                    kind="game",
                    item_name=f"Мины ×{round(multiplier, 2)}",
                    value_stars=payout,
                    emoji="💣",
                )
                result = _mines_state(game, user)
            else:
                result = _mines_state(game, user)

    return result


@router.post("/mines/cashout")
@limiter.limit("20/minute")
async def cashout_mines(
    request: Request,
    req: MinesActionRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_same_user(user, req.telegram_id)
    async with session.begin():
        user = await _user_by_telegram_id(session, user.telegram_id, lock=True)
        game = await session.scalar(
            select(MinesSession)
            .where(
                MinesSession.id == req.session_id,
                MinesSession.user_id == user.id,
            )
            .with_for_update()
        )
        if game is None:
            raise HTTPException(status_code=404, detail="Партия не найдена")
        if game.status != "active":
            raise HTTPException(status_code=409, detail="Партия уже завершена")

        opened = _parse_positions(game.opened_positions)
        if not opened:
            raise HTTPException(
                status_code=400, detail="Сначала откройте хотя бы одну клетку"
            )

        multiplier = _mines_multiplier(game.mines_count, len(opened), game.return_factor)
        payout = max(1, int(round(game.bet_stars * multiplier)))
        user.balance_stars += payout
        game.payout_stars = payout
        await _finish_mines(game, "won")
        _add_transaction(
            session,
            user,
            amount=payout,
            kind="mines_win",
            label="Мины: выигрыш",
            reference=f"mines:{game.id}",
        )
        live_feed.record_win(
            session,
            user_id=user.id,
            username=user.username,
            kind="game",
            item_name=f"Мины ×{round(multiplier, 2)}",
            value_stars=payout,
            emoji="💣",
        )
        result = _mines_state(game, user)

    return result


# ---------------------------------------------------------------- ракета


def _to_utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _seconds_since(now: datetime, moment: datetime | None) -> float:
    if moment is None:
        return 0.0
    return (now - _to_utc(moment)).total_seconds()


# ------------------------------ ракета (мультиплеер, общие раунды) ------------------------------

ROCKET_WAITING_SEC = 5      # сколько секунд принимаются ставки перед стартом раунда
ROCKET_COUNTDOWN_SEC = 3    # обратный отсчёт 3 → 2 → 1
ROCKET_INTER_ROUND_SEC = 2  # пауза между раундами

# Сериализует переходы состояний раунда: параллельные запросы не создадут два раунда.
_ROUND_LOCK = asyncio.Lock()


def _rocket_multiplier(elapsed: float) -> float:
    """Плавная кривая множителя: 6·e^(growth·t) − 5 (одинаково на сервере и клиенте).

    Кламп экспоненты обязателен: раунд, который никто не продвигал часами
    (до появления тикера), уводит math.exp в OverflowError — и исключение
    падало ДО проверки краша, заклинивая раунд в flying навсегда.
    """
    if elapsed <= 0:
        return 1.0
    exponent = ROCKET_GROWTH * elapsed
    if exponent > 50:
        return float("inf")
    return max(1.0, 6 * math.exp(exponent) - 5)


async def _advance_round_state(session: AsyncSession) -> RocketRound:
    """Продвигает автомат состояний текущего раунда (ожидание → отсчёт → полёт → finished)."""
    round_ = (
        await session.scalars(select(RocketRound).order_by(RocketRound.id.desc()).limit(1))
    ).first()

    now = datetime.now(timezone.utc)

    if round_ is None:
        round_ = RocketRound(status="waiting", created_at=now)
        session.add(round_)
        await session.flush()
        return round_

    if round_.status == "waiting":
        if _seconds_since(now, round_.created_at) >= ROCKET_WAITING_SEC:
            round_.status = "countdown"
            round_.countdown_started_at = now

    elif round_.status == "countdown" and round_.countdown_started_at:
        if _seconds_since(now, round_.countdown_started_at) >= ROCKET_COUNTDOWN_SEC:
            round_.status = "flying"
            round_.flying_started_at = now
            roll = secrets.randbelow(1_000_000) / 1_000_000
            return_factor = await get_global_return_factor(session)
            crash = min(ROCKET_MAX_MULTIPLIER, max(1.01, ROCKET_RTP * return_factor / (1 - roll)))
            round_.crash_milli = max(1010, int(round(crash * 1000)))

    elif round_.status == "flying" and round_.flying_started_at and round_.crash_milli:
        elapsed = _seconds_since(now, round_.flying_started_at)
        current = _rocket_multiplier(elapsed)
        crash = round_.crash_milli / 1000
        if current >= crash:
            bets = (
                await session.scalars(
                    select(RocketBet).where(
                        RocketBet.round_id == round_.id,
                        RocketBet.status == "active",
                    )
                )
            ).all()
            for bet in bets:
                bet.status = "lost"
            round_.status = "finished"
            round_.finished_at = now

    elif round_.status == "finished" and round_.finished_at:
        if _seconds_since(now, round_.finished_at) >= ROCKET_INTER_ROUND_SEC:
            new_round = RocketRound(status="waiting", created_at=now)
            session.add(new_round)
            await session.flush()
            return new_round

    await session.flush()
    return round_


async def _advance_round_state_tx(session: AsyncSession) -> int:
    """Продвигает раунд в отдельной короткой транзакции. Возвращает id актуального раунда.

    Лок держится только на время перехода фаз, поэтому параллельные опросы
    не создают по два раунда и не перезаписывают точки краша.
    """
    async with _ROUND_LOCK:
        async with session.begin():
            round_ = await _advance_round_state(session)
            return round_.id


# Фоновый тикер: фазы раунда продвигаются по таймеру, а не только когда
# кто-то опрашивает API. Без него переходы опаздывали на интервал поллинга
# и накапливали задержку от раунда к раунду.
_ROCKET_TICKER_TASK: asyncio.Task | None = None
ROCKET_TICKER_INTERVAL_SECONDS = 0.25


async def _rocket_ticker_loop() -> None:
    log.info("rocket ticker started")
    while True:
        try:
            async with SessionLocal() as session:
                await _advance_round_state_tx(session)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — тикер не должен умирать
            log.exception("rocket ticker pass failed")
        await asyncio.sleep(ROCKET_TICKER_INTERVAL_SECONDS)


async def start_rocket_ticker() -> asyncio.Task:
    global _ROCKET_TICKER_TASK
    if _ROCKET_TICKER_TASK is None or _ROCKET_TICKER_TASK.done():
        _ROCKET_TICKER_TASK = asyncio.create_task(_rocket_ticker_loop())
    return _ROCKET_TICKER_TASK


async def stop_rocket_ticker() -> None:
    global _ROCKET_TICKER_TASK
    if _ROCKET_TICKER_TASK is not None:
        _ROCKET_TICKER_TASK.cancel()
        try:
            await _ROCKET_TICKER_TASK
        except asyncio.CancelledError:
            pass
        _ROCKET_TICKER_TASK = None


def _round_state_dict(round_: RocketRound, my_bet: RocketBet | None) -> dict:
    now = datetime.now(timezone.utc)
    status = round_.status
    multiplier = 1.0
    elapsed = None
    countdown_left = None
    waiting_left = None

    if status == "waiting" and round_.created_at:
        waiting_left = max(0.0, ROCKET_WAITING_SEC - _seconds_since(now, round_.created_at))

    elif status == "countdown" and round_.countdown_started_at:
        left = ROCKET_COUNTDOWN_SEC - _seconds_since(now, round_.countdown_started_at)
        countdown_left = max(0, int(left) + 1)  # 3, 2, 1

    elif status == "flying" and round_.flying_started_at:
        elapsed = _seconds_since(now, round_.flying_started_at)
        multiplier = _rocket_multiplier(elapsed)
        if round_.crash_milli and multiplier >= round_.crash_milli / 1000:
            multiplier = round_.crash_milli / 1000
        else:
            # Застрявший/legacy-раунд без crash_milli: не отдаём inf в JSON.
            multiplier = min(multiplier, ROCKET_MAX_MULTIPLIER)

    crash_multiplier = None
    if status == "finished" and round_.crash_milli:
        crash_multiplier = round(round_.crash_milli / 1000, 2)

    return {
        "round_id": round_.id,
        "status": status,
        "multiplier": round(multiplier, 2),
        "crash_multiplier": crash_multiplier,
        "countdown_seconds": countdown_left,
        "waiting_seconds": round(waiting_left, 1) if waiting_left is not None else None,
        "elapsed": round(elapsed, 3) if elapsed is not None else None,
        # Для синхронизации клиентских часов: клиент оценивает offset по RTT
        # и считает elapsed сам, без отставания на время доставки ответа.
        "server_time_ms": int(now.timestamp() * 1000),
        "flying_started_at_ms": (
            int(round_.flying_started_at.timestamp() * 1000)
            if round_.flying_started_at
            else None
        ),
        "my_bet": (
            {
                "bet_stars": my_bet.bet_stars,
                "status": my_bet.status,
                "cashout_milli": my_bet.cashout_milli,
                "payout_stars": my_bet.payout_stars,
            }
            if my_bet
            else None
        ),
    }


class RocketBetRequest(BaseModel):
    telegram_id: int
    bet_stars: int = Field(ge=1, le=10_000_000)


class RocketCashoutRequest(BaseModel):
    telegram_id: int
    round_id: int


@router.get("/rocket/round")
@limiter.limit("120/minute")
async def rocket_round(
    request: Request,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Текущий раунд: стадия, множитель, ставки всех игроков и ваша ставка."""

    round_id = await _advance_round_state_tx(session)

    async with session.begin():
        user = await _user_by_telegram_id(session, user.telegram_id, lock=True)
        round_ = await session.get(RocketRound, round_id)
        if round_ is None:
            raise HTTPException(status_code=500, detail="Раунд не найден")

        # Ставки всех игроков в этом раунде (одним запросом с именами)
        rows = (
            await session.execute(
                select(RocketBet, User)
                .join(User, User.id == RocketBet.user_id)
                .where(RocketBet.round_id == round_.id)
                .order_by(RocketBet.created_at.asc())
            )
        ).all()

        # Моя ставка в этом раунде
        my_bet = (
            await session.scalars(
                select(RocketBet).where(
                    RocketBet.round_id == round_.id,
                    RocketBet.user_id == user.id,
                )
            )
        ).first()

        bet_list = [
            {
                "user_id": bettor.telegram_id,
                "name": bettor.username or str(bettor.telegram_id),
                "bet_stars": bet.bet_stars,
                "status": bet.status,
            }
            for bet, bettor in rows
        ]

        result = {
            **_round_state_dict(round_, my_bet),
            "bets": bet_list,
            "balance_stars": user.balance_stars,
            "balance_ton": stars_to_ton(user.balance_stars),
        }

    return result


@router.post("/rocket/bet")
@limiter.limit("30/minute")
async def rocket_bet(
    request: Request,
    req: RocketBetRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Сделать ставку в текущем раунде (до начала полёта)."""

    _ensure_same_user(user, req.telegram_id)
    round_id = await _advance_round_state_tx(session)

    async with session.begin():
        user = await _user_by_telegram_id(session, user.telegram_id, lock=True)
        round_ = await session.get(RocketRound, round_id)
        if round_ is None:
            raise HTTPException(status_code=500, detail="Раунд не найден")

        if round_.status not in {"waiting", "countdown"}:
            raise HTTPException(status_code=409, detail="Раунд уже летит, ждите следующий")

        # Блокируем строку раунда, чтобы два запроса одного игрока не создали две ставки.
        existing = (
            await session.scalars(
                select(RocketBet).where(
                    RocketBet.round_id == round_.id,
                    RocketBet.user_id == user.id,
                )
            )
        ).first()
        if existing:
            raise HTTPException(status_code=409, detail="Вы уже сделали ставку в этом раунде")

        if user.balance_stars < req.bet_stars:
            raise HTTPException(status_code=400, detail="Недостаточно средств")

        user.balance_stars -= req.bet_stars
        _add_transaction(
            session,
            user,
            amount=-req.bet_stars,
            kind="rocket_bet",
            label="Ракетка: ставка",
        )

        bet = RocketBet(
            round_id=round_.id,
            user_id=user.id,
            bet_stars=req.bet_stars,
            status="active",
        )
        session.add(bet)
        await session.flush()

        result = {
            "round_id": round_.id,
            "status": round_.status,
            "bet_stars": req.bet_stars,
            "balance_stars": user.balance_stars,
            "balance_ton": stars_to_ton(user.balance_stars),
        }

    return result


@router.post("/rocket/cashout")
@limiter.limit("30/minute")
async def rocket_cashout(
    request: Request,
    req: RocketCashoutRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Забрать выигрыш по текущему множителю (во время полёта)."""

    _ensure_same_user(user, req.telegram_id)
    round_id = await _advance_round_state_tx(session)

    async with session.begin():
        user = await _user_by_telegram_id(session, user.telegram_id, lock=True)
        round_ = await session.get(RocketRound, round_id)
        if round_ is None:
            raise HTTPException(status_code=500, detail="Раунд не найден")

        if round_.status != "flying":
            raise HTTPException(status_code=409, detail="Раунд не в полёте")

        bet = (
            await session.scalars(
                select(RocketBet)
                .where(
                    RocketBet.round_id == round_.id,
                    RocketBet.user_id == user.id,
                    RocketBet.status == "active",
                )
                .with_for_update()
            )
        ).first()
        if bet is None:
            raise HTTPException(status_code=404, detail="Ваша ставка не найдена в этом раунде")

        now = datetime.now(timezone.utc)
        elapsed = (now - round_.flying_started_at).total_seconds() if round_.flying_started_at else 0
        multiplier = _rocket_multiplier(elapsed)
        crash = round_.crash_milli / 1000 if round_.crash_milli else float("inf")

        if multiplier >= crash:
            bet.status = "lost"
            round_.status = "finished"
            round_.finished_at = now
            result = _round_state_dict(round_, bet)
        else:
            payout = max(1, int(round(bet.bet_stars * multiplier)))
            user.balance_stars += payout
            bet.status = "won"
            bet.cashout_milli = int(round(multiplier * 1000))
            bet.payout_stars = payout
            _add_transaction(
                session,
                user,
                amount=payout,
                kind="rocket_win",
                label="Ракетка: выигрыш",
                reference=f"rocket:{round_.id}",
            )
            live_feed.record_win(
                session,
                user_id=user.id,
                username=user.username,
                kind="game",
                item_name=f"Ракетка ×{round(multiplier, 2)}",
                value_stars=payout,
                emoji="🚀",
            )
            result = _round_state_dict(round_, bet)

        result["balance_stars"] = user.balance_stars
        result["balance_ton"] = stars_to_ton(user.balance_stars)

    return result


@router.get("/rocket/history")
@limiter.limit("120/minute")
async def rocket_history(
    request: Request,
    limit: int = 14,
    session: AsyncSession = Depends(get_session),
):
    """Последние завершённые раунды: множитель, на котором улетела ракета."""
    rows = (
        await session.scalars(
            select(RocketRound)
            .where(RocketRound.status == "finished")
            .order_by(RocketRound.id.desc())
            .limit(max(1, min(limit, 30)))
        )
    ).all()
    return {"items": [round(row.crash_milli / 1000, 2) for row in rows if row.crash_milli]}


# ---------------------------------------------------------- зимняя шахта
