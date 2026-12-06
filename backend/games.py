"""Серверные игры: кейсы, мины и ракета.

Главный принцип: клиент присылает только действие (открыть кейс, открыть
клетку, забрать выигрыш), а все случайные числа, ставки и начисления считает
сервер. Поэтому результат нельзя подделать через консоль браузера.
"""

from __future__ import annotations

import asyncio
import math
import json
import secrets
from datetime import datetime, timezone
from math import comb

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from config import MAX_LUCK, SELL_COEF, STARS_PER_TON, VAULT_RESERVE_REQUIRED
import live_feed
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
    Gift,
    InventoryItem,
    MinesSession,
    RocketBet,
    RocketRound,
    SnowfallSession,
    User,
    get_session,
)
import gift_vault
from telegram_auth import get_init_data, verify_telegram_id
from wallet import _add_transaction, _user_by_telegram_id, stars_to_ton

router = APIRouter(prefix="/api")

TOTAL_WEIGHT = 10_000


@router.get("/game-settings")
async def public_game_settings(session: AsyncSession = Depends(get_session)):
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
ROCKET_RTP = 0.95
ROCKET_GROWTH = 0.044445
ROCKET_MAX_MULTIPLIER = 100.0

SNOWFALL_TOOLS = [
    {"name": "Ледяная кирка", "emoji": "🪓", "rarity": "Обычная", "durability": 8},
    {"name": "Ледяной молот", "emoji": "🔨", "rarity": "Необычная", "durability": 10},
    {"name": "Полярная кирка", "emoji": "⛏️", "rarity": "Редкая", "durability": 12},
    {"name": "Кристальный бур", "emoji": "💎", "rarity": "Эпическая", "durability": 14},
    {"name": "Северная звезда", "emoji": "🌟", "rarity": "Легендарная", "durability": 16},
]
SNOWFALL_BLOCKS = [
    {"name": "Хрупкий лёд", "emoji": "◇", "hp": 1, "kind": "ice"},
    {"name": "Голубой лёд", "emoji": "🔹", "hp": 2, "kind": "ice"},
    {"name": "Кристальная жила", "emoji": "🔷", "hp": 3, "kind": "crystal"},
    {"name": "Древний лёд", "emoji": "◈", "hp": 4, "kind": "stone"},
]
SNOWFALL_RTP = 0.9


# ---------------------------------------------------------------- кейсы

# Веса и состав кейсов лежат в cases_data.py (генерируется из таблицы).
from cases_data import CASES

TOTAL_WEIGHT = 10_000


def _case(case_id: str) -> dict:
    for case in CASES:
        if case["id"] == case_id:
            return case
    raise HTTPException(status_code=404, detail="Кейс не найден")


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
            if roll < prize["weight"]:
                return prize
            roll -= prize["weight"]
        return prizes[-1]
    else:
        weights = [
            prize["weight"] * (1.0 + (luck - 1.0) * (prize["value"] / max_value))
            for prize in prizes
        ]
    roll = secrets.randbelow(1_000_000) / 1_000_000 * sum(weights)
    for prize, weight in zip(prizes, weights):
        if roll < weight:
            return prize
        roll -= weight
    return prizes[-1]


@router.get("/cases")
async def list_cases():
    """Публичный каталог. Цены и призы всё равно проверяются на сервере."""
    return CASES


class CaseOpenRequest(BaseModel):
    telegram_id: int
    case_id: str = Field(min_length=1, max_length=64)


@router.post("/cases/open")
async def open_case(
    req: CaseOpenRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    verify_telegram_id(req.telegram_id, init_data)
    case = _case(req.case_id)
    bet_stars = _ton_to_stars(case["price"])

    async with session.begin():
        user = await _user_by_telegram_id(session, req.telegram_id, lock=True)
        if user.balance_stars < bet_stars:
            raise HTTPException(status_code=400, detail="Недостаточно средств")

        # Удача складывается: общая на кейс + персональная для игрока.
        case_luck = await _case_luck(session, case["id"])
        user_luck = max(1.0, min(MAX_LUCK, float(user.luck_multiplier or 1.0)))
        luck = min(MAX_LUCK, case_luck * user_luck)
        return_factor = await get_global_return_factor(session)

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
        prize_stars = _ton_to_stars(prize["value"])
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
        # Нельзя обещать игроку подарка, которого физически нет в банке.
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
                if vault_gift is None:
                    # Нет в банке — возвращаем ставку, забираем предмет обратно.
                    user.balance_stars += bet_stars
                    _add_transaction(
                        session,
                        user,
                        amount=bet_stars,
                        kind="case_refund",
                        label=f"Возврат: нет подарка в банке «{prize['name']}»",
                    )
                    await session.delete(inventory_item)
                    await session.flush()
                    return {
                        "case_id": case["id"],
                        "case_title": case["title"],
                        "prize": prize,
                        "bet_stars": bet_stars,
                        "bet_ton": stars_to_ton(bet_stars),
                        "prize_stars": prize_stars,
                        "sell_value_stars": max(
                            1, int(round(prize_stars * SELL_COEF))
                        ),
                        "prize_ton": stars_to_ton(prize_stars),
                        "balance_stars": user.balance_stars,
                        "balance_ton": stars_to_ton(user.balance_stars),
                        "inventory_added": False,
                        "inventory_id": None,
                        "error": (
                            "Этот подарок временно недоступен в банке. "
                            "Ставка возвращена."
                        ),
                    }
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

    return {
        "case_id": case["id"],
        "case_title": case["title"],
        "prize": prize,
        "bet_stars": bet_stars,
        "bet_ton": stars_to_ton(bet_stars),
        "prize_stars": prize_stars,
        "sell_value_stars": max(1, int(round(prize_stars * SELL_COEF))),
        "prize_ton": stars_to_ton(prize_stars),
        "balance_stars": user.balance_stars,
        "balance_ton": stars_to_ton(user.balance_stars),
        "inventory_added": True,
        "inventory_id": inventory_item.id,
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
    case = _case(battle.case_id)
    result = None
    if battle.status == "completed":
        creator_item = await session.get(InventoryItem, battle.creator_inventory_id)
        opponent_item = await session.get(InventoryItem, battle.opponent_inventory_id)

        def prize_view(item: InventoryItem | None) -> dict | None:
            if item is None:
                return None
            return {
                "name": item.prize_name or "Подарок",
                "value_stars": item.prize_value_stars or 0,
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
async def battle_cases():
    return [_battle_card(case) for case in CASES]


@router.get("/battles/lobby")
async def battle_lobby(
    telegram_id: int,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    verify_telegram_id(telegram_id, init_data)
    now = int(datetime.now(timezone.utc).timestamp())
    rooms = (await session.scalars(
        select(CaseBattle).where(
            CaseBattle.status == "waiting",
            CaseBattle.creator_id != (await _user_by_telegram_id(session, telegram_id)).id,
            CaseBattle.expires_at > now,
        ).order_by(CaseBattle.created_at.desc()).limit(30)
    )).all()
    result = []
    for room in rooms:
        owner = await session.get(User, room.creator_id)
        result.append({
            "battle_id": room.id,
            "username": owner.username if owner and owner.username else "Игрок",
            "case": _battle_card(_case(room.case_id)),
            "bet_stars": room.bet_stars,
            "bet_ton": stars_to_ton(room.bet_stars),
            "expires_at": room.expires_at,
        })
    return {"rooms": result}


@router.get("/battles/mine")
async def my_battle(
    telegram_id: int,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    verify_telegram_id(telegram_id, init_data)
    user = await _user_by_telegram_id(session, telegram_id)
    room = await session.scalar(
        select(CaseBattle).where(
            CaseBattle.creator_id == user.id,
            CaseBattle.status == "waiting",
        ).order_by(CaseBattle.created_at.desc())
    )
    if room is None:
        return {"battle": None}
    return {"battle": await _battle_view(session, room, telegram_id)}


@router.post("/battles")
async def create_battle(
    req: BattleCreateRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    verify_telegram_id(req.telegram_id, init_data)
    case = _case(req.case_id)
    bet_stars = _ton_to_stars(case["price"])
    async with session.begin():
        user = await _user_by_telegram_id(session, req.telegram_id, lock=True)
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
        view = await _battle_view(session, battle, req.telegram_id)
    return view


@router.post("/battles/{battle_id}/join")
async def join_battle(
    battle_id: str,
    req: BattleJoinRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    verify_telegram_id(req.telegram_id, init_data)
    async with session.begin():
        battle = await session.scalar(select(CaseBattle).where(CaseBattle.id == battle_id).with_for_update())
        if battle is None:
            raise HTTPException(status_code=404, detail="Комната не найдена")
        user = await _user_by_telegram_id(session, req.telegram_id, lock=True)
        if battle.status != "waiting":
            raise HTTPException(status_code=409, detail="Комната уже занята или закрыта")
        if battle.creator_id == user.id:
            raise HTTPException(status_code=400, detail="Нельзя присоединиться к своей комнате")
        if battle.expires_at <= int(datetime.now(timezone.utc).timestamp()):
            owner = await session.scalar(select(User).where(User.id == battle.creator_id).with_for_update())
            if owner:
                owner.balance_stars += battle.bet_stars
                _add_transaction(session, owner, amount=battle.bet_stars, kind="case_battle_refund", label="Возврат за незапущенную битву", reference=f"battle:{battle.id}")
            battle.status = "expired"
            view = await _battle_view(session, battle, req.telegram_id)
        else:
            owner = await session.scalar(select(User).where(User.id == battle.creator_id).with_for_update())
            if owner is None:
                raise HTTPException(status_code=404, detail="Создатель комнаты не найден")
            if user.balance_stars < battle.bet_stars:
                raise HTTPException(status_code=400, detail="Недостаточно средств")
            user.balance_stars -= battle.bet_stars
            _add_transaction(session, user, amount=-battle.bet_stars, kind="case_battle_bet", label=f"Битва кейсов «{_case(battle.case_id)['title']}»")

            case = _case(battle.case_id)
            case_luck = await _case_luck(session, case["id"])
            creator_luck = min(MAX_LUCK, case_luck * max(1.0, min(MAX_LUCK, float(owner.luck_multiplier or 1.0))))
            opponent_luck = min(MAX_LUCK, case_luck * max(1.0, min(MAX_LUCK, float(user.luck_multiplier or 1.0))))
            return_factor = await get_global_return_factor(session)
            creator_prize = _draw_prize(case, creator_luck, return_factor)
            opponent_prize = _draw_prize(case, opponent_luck, return_factor)
            creator_item = _battle_prize_item(owner.id, creator_prize)
            opponent_item = _battle_prize_item(user.id, opponent_prize)
            session.add_all([creator_item, opponent_item])
            await session.flush()
            creator_value = float(creator_prize["value"])
            opponent_value = float(opponent_prize["value"])
            if creator_value == opponent_value:
                winner_id = None
            elif creator_value > opponent_value:
                winner_id = owner.id
                opponent_item.user_id = owner.id
            else:
                winner_id = user.id
                creator_item.user_id = user.id
            battle.opponent_id = user.id
            battle.winner_id = winner_id
            battle.creator_inventory_id = creator_item.id
            battle.opponent_inventory_id = opponent_item.id
            battle.status = "completed"
            battle.finished_at = datetime.now(timezone.utc)
            _add_transaction(session, owner, amount=0, kind="case_battle_result", label="Битва кейсов: победа" if winner_id == owner.id else ("Битва кейсов: ничья" if winner_id is None else "Битва кейсов"), reference=f"battle:{battle.id}")
            _add_transaction(session, user, amount=0, kind="case_battle_result", label="Битва кейсов: победа" if winner_id == user.id else ("Битва кейсов: ничья" if winner_id is None else "Битва кейсов"), reference=f"battle:{battle.id}")
            view = await _battle_view(session, battle, req.telegram_id)
    return view


@router.get("/battles/{battle_id}")
async def get_battle(
    battle_id: str,
    telegram_id: int,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    verify_telegram_id(telegram_id, init_data)
    async with session.begin():
        battle = await session.scalar(select(CaseBattle).where(CaseBattle.id == battle_id).with_for_update())
        if battle is None:
            raise HTTPException(status_code=404, detail="Комната не найдена")
        user = await _user_by_telegram_id(session, telegram_id)
        if user.id not in (battle.creator_id, battle.opponent_id):
            raise HTTPException(status_code=403, detail="Это не твоя битва")
        if battle.status == "waiting" and battle.expires_at <= int(datetime.now(timezone.utc).timestamp()):
            owner = await session.scalar(select(User).where(User.id == battle.creator_id).with_for_update())
            if owner:
                owner.balance_stars += battle.bet_stars
                _add_transaction(session, owner, amount=battle.bet_stars, kind="case_battle_refund", label="Возврат за незапущенную битву", reference=f"battle:{battle.id}")
            battle.status = "expired"
        view = await _battle_view(session, battle, telegram_id)
    return view


@router.post("/battles/{battle_id}/cancel")
async def cancel_battle(
    battle_id: str,
    req: BattleJoinRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    verify_telegram_id(req.telegram_id, init_data)
    async with session.begin():
        battle = await session.scalar(select(CaseBattle).where(CaseBattle.id == battle_id).with_for_update())
        if battle is None:
            raise HTTPException(status_code=404, detail="Комната не найдена")
        user = await _user_by_telegram_id(session, req.telegram_id, lock=True)
        if battle.creator_id != user.id or battle.status != "waiting":
            raise HTTPException(status_code=409, detail="Эту битву нельзя отменить")
        user.balance_stars += battle.bet_stars
        _add_transaction(session, user, amount=battle.bet_stars, kind="case_battle_refund", label="Возврат за отменённую битву", reference=f"battle:{battle.id}")
        battle.status = "cancelled"
        view = await _battle_view(session, battle, req.telegram_id)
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
async def start_mines(
    req: MinesStartRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    verify_telegram_id(req.telegram_id, init_data)

    async with session.begin():
        user = await _user_by_telegram_id(session, req.telegram_id, lock=True)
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
async def open_mine(
    req: MinesOpenRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    verify_telegram_id(req.telegram_id, init_data)

    async with session.begin():
        user = await _user_by_telegram_id(session, req.telegram_id, lock=True)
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
async def cashout_mines(
    req: MinesActionRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    verify_telegram_id(req.telegram_id, init_data)

    async with session.begin():
        user = await _user_by_telegram_id(session, req.telegram_id, lock=True)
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
    """Плавная кривая множителя: 6·e^(growth·t) − 5 (одинаково на сервере и клиенте)."""
    if elapsed <= 0:
        return 1.0
    return max(1.0, 6 * math.exp(ROCKET_GROWTH * elapsed) - 5)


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
async def rocket_round(
    telegram_id: int,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    """Текущий раунд: стадия, множитель, ставки всех игроков и ваша ставка."""
    verify_telegram_id(telegram_id, init_data)

    round_id = await _advance_round_state_tx(session)

    async with session.begin():
        user = await _user_by_telegram_id(session, telegram_id, lock=True)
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
async def rocket_bet(
    req: RocketBetRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    """Сделать ставку в текущем раунде (до начала полёта)."""
    verify_telegram_id(req.telegram_id, init_data)

    round_id = await _advance_round_state_tx(session)

    async with session.begin():
        user = await _user_by_telegram_id(session, req.telegram_id, lock=True)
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
async def rocket_cashout(
    req: RocketCashoutRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    """Забрать выигрыш по текущему множителю (во время полёта)."""
    verify_telegram_id(req.telegram_id, init_data)

    round_id = await _advance_round_state_tx(session)

    async with session.begin():
        user = await _user_by_telegram_id(session, req.telegram_id, lock=True)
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
async def rocket_history(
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

SNOWFALL_TARGET = 8


def _snowfall_state(game: SnowfallSession, user: User) -> dict:
    return {
        "session_id": game.id,
        "status": game.status,
        "bet_stars": game.bet_stars,
        "bet_ton": stars_to_ton(game.bet_stars),
        "tool": {
            "name": game.tool_name,
            "emoji": game.tool_emoji,
            "rarity": game.tool_rarity,
            "durability": game.durability,
            "max_durability": game.max_durability,
        },
        "progress": game.progress,
        "target": game.target,
        "blocks": json.loads(game.block_data),
        "reward": {
            "kind": game.reward_kind,
            "name": game.reward_name,
            "emoji": game.reward_emoji,
            "stars": game.reward_stars,
            "inventory_id": game.inventory_id,
        } if game.status == "opened" else None,
        "balance_stars": user.balance_stars,
        "balance_ton": stars_to_ton(user.balance_stars),
    }


def _snowfall_restore_durability(game: SnowfallSession, blocks: list[dict]) -> None:
    """Keep legacy and new rounds playable until every remaining block is broken."""
    remaining_hits = sum(
        max(0, int(block.get("hp", 0)))
        for block in blocks
        if not block.get("destroyed", False)
    )
    if game.durability < remaining_hits:
        extra = remaining_hits - game.durability
        game.durability += extra
        game.max_durability += extra


def _snowfall_make_blocks(tool_durability: int) -> list[dict]:
    """Generate eight blocks whose total hit points fit the pickaxe's durability."""
    blocks: list[dict] = []
    remaining_hits = tool_durability
    for index in range(SNOWFALL_TARGET):
        blocks_after = SNOWFALL_TARGET - index - 1
        max_hp = remaining_hits - blocks_after
        options = [block for block in SNOWFALL_BLOCKS if block["hp"] <= max_hp]
        template = secrets.choice(options)
        blocks.append({**template, "hp": template["hp"], "max_hp": template["hp"], "destroyed": False})
        remaining_hits -= template["hp"]
    return blocks


class SnowfallRequest(BaseModel):
    telegram_id: int
    session_id: int | None = None
    bet_stars: int | None = Field(default=None, ge=1, le=10_000_000)


@router.get("/snowfall/current")
async def current_snowfall(
    telegram_id: int,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    verify_telegram_id(telegram_id, init_data)
    async with session.begin():
        user = await _user_by_telegram_id(session, telegram_id)
        game = await session.scalar(
            select(SnowfallSession)
            .where(SnowfallSession.user_id == user.id, SnowfallSession.status.in_(["active", "chest"]))
            .order_by(SnowfallSession.id.desc())
            .with_for_update()
        )
        if game and game.status == "chest" and game.progress < game.target:
            blocks = json.loads(game.block_data)
            _snowfall_restore_durability(game, blocks)
            game.status = "active"
            game.finished_at = None
    return {"game": _snowfall_state(game, user) if game else None}


@router.post("/snowfall/start")
async def start_snowfall(
    req: SnowfallRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    verify_telegram_id(req.telegram_id, init_data)
    if req.bet_stars is None:
        raise HTTPException(status_code=422, detail="Укажите ставку")

    async with session.begin():
        user = await _user_by_telegram_id(session, req.telegram_id, lock=True)
        existing = await session.scalar(
            select(SnowfallSession).where(
                SnowfallSession.user_id == user.id,
                SnowfallSession.status.in_(["active", "chest"]),
            ).order_by(SnowfallSession.id.desc()).with_for_update()
        )
        if existing:
            return _snowfall_state(existing, user)
        if user.balance_stars < req.bet_stars:
            raise HTTPException(status_code=400, detail="Недостаточно средств")

        return_factor = await get_global_return_factor(session)
        tool_weights = [weight * (return_factor ** index) for index, weight in enumerate([520, 280, 140, 50, 10])]
        tool_roll = secrets.randbelow(1_000_000) / 1_000_000 * sum(tool_weights)
        tool = SNOWFALL_TOOLS[-1]
        for candidate, weight in zip(SNOWFALL_TOOLS, tool_weights):
            if tool_roll < weight:
                tool = candidate
                break
            tool_roll -= weight

        blocks = _snowfall_make_blocks(tool["durability"])

        user.balance_stars -= req.bet_stars
        _add_transaction(
            session, user, amount=-req.bet_stars, kind="snowfall_bet",
            label="Зимняя шахта: ставка",
        )
        game = SnowfallSession(
            user_id=user.id,
            round_key=secrets.token_urlsafe(18),
            bet_stars=req.bet_stars,
            return_factor=return_factor,
            tool_name=tool["name"],
            tool_emoji=tool["emoji"],
            tool_rarity=tool["rarity"],
            durability=tool["durability"],
            max_durability=tool["durability"],
            progress=0,
            target=SNOWFALL_TARGET,
            block_data=json.dumps(blocks, ensure_ascii=False),
            status="active",
        )
        session.add(game)
        await session.flush()
        result = _snowfall_state(game, user)

    return result


@router.post("/snowfall/hit")
async def hit_snowfall(
    req: SnowfallRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    verify_telegram_id(req.telegram_id, init_data)
    if req.session_id is None:
        raise HTTPException(status_code=422, detail="Партия не указана")
    async with session.begin():
        user = await _user_by_telegram_id(session, req.telegram_id, lock=True)
        game = await session.scalar(
            select(SnowfallSession).where(
                SnowfallSession.id == req.session_id,
                SnowfallSession.user_id == user.id,
            ).with_for_update()
        )
        if game is None:
            raise HTTPException(status_code=404, detail="Партия не найдена")
        if game.status != "active":
            raise HTTPException(status_code=409, detail="Раунд уже завершён")

        blocks = json.loads(game.block_data)
        _snowfall_restore_durability(game, blocks)
        block = next((item for item in blocks if not item["destroyed"]), None)
        if block is not None:
            game.durability -= 1
            block["hp"] -= 1
            if block["hp"] <= 0:
                block["hp"] = 0
                block["destroyed"] = True
                game.progress += 1
            game.block_data = json.dumps(blocks, ensure_ascii=False)

        if game.progress >= game.target:
            game.status = "chest"
            game.finished_at = datetime.now(timezone.utc)
        result = _snowfall_state(game, user)

    return result


@router.post("/snowfall/open")
async def open_snowfall_chest(
    req: SnowfallRequest,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    verify_telegram_id(req.telegram_id, init_data)
    if req.session_id is None:
        raise HTTPException(status_code=422, detail="Сундук не указан")
    async with session.begin():
        user = await _user_by_telegram_id(session, req.telegram_id, lock=True)
        game = await session.scalar(
            select(SnowfallSession).where(
                SnowfallSession.id == req.session_id,
                SnowfallSession.user_id == user.id,
            ).with_for_update()
        )
        if game is None:
            raise HTTPException(status_code=404, detail="Сундук не найден")
        if game.status == "opened":
            return _snowfall_state(game, user)
        if game.status == "chest" and game.progress < game.target:
            blocks = json.loads(game.block_data)
            _snowfall_restore_durability(game, blocks)
            game.status = "active"
            game.finished_at = None
            return _snowfall_state(game, user)
        if game.status != "chest":
            raise HTTPException(status_code=409, detail="Сначала завершите раунд")

        gifts = (await session.scalars(select(Gift))).all()
        nft_gifts = [gift for gift in gifts if gift.is_nft]
        rare_gifts = [gift for gift in gifts if not gift.is_nft and gift.price_stars <= 250]
        full_run = game.progress >= game.target
        roll = secrets.randbelow(10_000)
        nft_threshold = int(round(50 * game.return_factor))
        rare_threshold = int(round(450 * game.return_factor))
        if full_run and nft_gifts and roll < nft_threshold:
            gift = secrets.choice(nft_gifts)
            item = InventoryItem(user_id=user.id, gift_id=gift.id)
            session.add(item)
            await session.flush()

            # Резервируем NFT-подарок в банке (если требуется).
            if VAULT_RESERVE_REQUIRED and gift.is_nft:
                vault_gift = await gift_vault.reserve_gift(
                    session, user.id, gift.name
                )
                if vault_gift is None:
                    # Нет в банке — забираем предмет, начисляем звёзды вместо NFT.
                    await session.delete(item)
                    game.reward_kind = "stars"
                    game.reward_name = "Звёзды (заменено)"
                    game.reward_emoji = "⭐"
                    game.reward_stars = gift.price_stars
                    game.inventory_id = None
                    user.balance_stars += gift.price_stars
                    _add_transaction(
                        session, user, amount=gift.price_stars,
                        kind="snowfall_nft_unavailable",
                        label=f"NFT недоступен в банке, начислено вместо {gift.name}",
                    )
                else:
                    await gift_vault.bind_gift_to_inventory(
                        session, vault_gift, item.id
                    )
                    game.reward_kind = "nft"
                    game.reward_name = gift.name
                    game.reward_emoji = "💎"
                    game.reward_stars = 0
                    game.inventory_id = item.id
            else:
                game.reward_kind = "nft"
                game.reward_name = gift.name
                game.reward_emoji = "💎"
                game.reward_stars = 0
                game.inventory_id = item.id

            live_feed.record_win(
                session, user_id=user.id, username=user.username, kind="game",
                item_name=game.reward_name, value_stars=game.reward_stars or gift.price_stars,
                image_url=gift.image_url, emoji=game.reward_emoji,
            )
        elif game.progress >= 5 and rare_gifts and roll < rare_threshold:
            gift = secrets.choice(rare_gifts)
            item = InventoryItem(user_id=user.id, gift_id=gift.id)
            session.add(item)
            await session.flush()
            game.reward_kind = "gift"
            game.reward_name = gift.name
            game.reward_emoji = "🎁"
            game.reward_stars = 0
            game.inventory_id = item.id
            live_feed.record_win(
                session, user_id=user.id, username=user.username, kind="game",
                item_name=gift.name, value_stars=gift.price_stars,
                image_url=gift.image_url, emoji="🎁",
            )
        else:
            ratio = game.progress / max(1, game.target)
            payout = max(1, int(round(game.bet_stars * (0.12 + 0.88 * ratio) * game.return_factor)))
            user.balance_stars += payout
            game.reward_kind = "stars"
            game.reward_name = "Звёзды"
            game.reward_emoji = "⭐"
            game.reward_stars = payout
            _add_transaction(
                session, user, amount=payout, kind="snowfall_reward",
                label=f"Зимняя шахта: сундук ({game.progress}/{game.target})",
                reference=f"snowfall:{game.id}",
            )
            live_feed.record_win(
                session, user_id=user.id, username=user.username, kind="game",
                item_name="Зимняя шахта", value_stars=payout, emoji="⛏️",
            )
        game.status = "opened"
        result = _snowfall_state(game, user)

    return result
