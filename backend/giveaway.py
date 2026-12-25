"""Розыгрыш внутри бота: билеты за действия и ручной выбор победителей админом.

Правила:
* 1 билет — кнопка «Участвовать» (один раз за розыгрыш);
* +1 билет — за первого приглашённого друга, который совершил первое
  действие в боте (открыл кейс или пополнил баланс);
* +1 билет — за каждое пополнение, эквивалентное 3 TON и больше
  (TON или Telegram Stars).

Все билеты начисляются только при активном розыгрыше и только после
подписки на обязательные каналы проекта (как у бесплатного кейса).
Победителей выбирает админ в панели. Каждый победитель получает случайный
NFT-подарок из списка призов; подарок закрепляется в профиле без инвентаря,
продажи и вывода.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections import Counter
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from config import REQUIRED_SUBSCRIPTION_CHANNELS, STARS_PER_TON
from database import (
    FreeCaseOpen,
    Giveaway,
    GiveawayPrize,
    GiveawayTicket,
    GiveawayWinner,
    Gift,
    User,
    WalletTransaction,
    get_session,
)
import telegram_bot
from telegram_auth import get_init_data, get_user

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api")
limiter = Limiter(key_func=get_remote_address)

# Минимальный депозит для билета: 3 TON в звёздах (TON и Stars).
DEPOSIT_MIN_TON = 3

TICKET_PARTICIPATION = "participation"
TICKET_FRIEND = "friend"
TICKET_DEPOSIT = "deposit"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _stars_to_ton(stars: int) -> float:
    return round(int(stars) / STARS_PER_TON, 2)


def _iso(value: datetime | None) -> str | None:
    return _as_utc(value).isoformat() if value is not None else None


def _accepts_entries(giveaway: Giveaway, now: datetime | None = None) -> bool:
    """Принимает ли розыгрыш новые билеты (активен и не истёк срок)."""
    if giveaway.status != "active":
        return False
    ends_at = _as_utc(giveaway.ends_at)
    if ends_at is not None and (now or _now()) >= ends_at:
        return False
    return True


async def _active_giveaway(
    session: AsyncSession, *, lock: bool = False
) -> Giveaway | None:
    statement = (
        select(Giveaway)
        .where(Giveaway.status == "active")
        .order_by(Giveaway.id.desc())
        .limit(1)
    )
    if lock:
        statement = statement.with_for_update()
    return await session.scalar(statement)


async def _is_subscribed_safe(channel: str, telegram_id: int) -> bool:
    try:
        return bool(await telegram_bot.is_subscribed(channel, telegram_id))
    except Exception as exc:  # noqa: BLE001 — сбой проверки не должен ломать запрос
        log.warning("giveaway subscription check @%s failed: %s", channel, exc)
        return False


async def _channels_status(telegram_id: int) -> list[dict]:
    channels = list(REQUIRED_SUBSCRIPTION_CHANNELS)
    if channels:
        flags = await asyncio.gather(
            *(_is_subscribed_safe(ch, telegram_id) for ch in channels)
        )
    else:
        flags = []
    return [
        {
            "username": channel,
            "url": f"https://t.me/{channel}",
            "subscribed": bool(ok),
        }
        for channel, ok in zip(channels, flags)
    ]


async def has_prior_activity(session: AsyncSession, user_id: int) -> bool:
    """Было ли у игрока действие до текущего (кейс/депозит).

    Вызывать ДО записи текущей транзакции/открытия кейса, чтобы понять,
    что текущее действие — первое.
    """
    prior_tx = await session.scalar(
        select(WalletTransaction.id)
        .where(
            WalletTransaction.user_id == user_id,
            WalletTransaction.kind.in_(("case_bet", "deposit_ton", "deposit_stars")),
        )
        .limit(1)
    )
    if prior_tx is not None:
        return True
    prior_free = await session.scalar(
        select(FreeCaseOpen.id).where(FreeCaseOpen.user_id == user_id).limit(1)
    )
    return prior_free is not None


async def _award_ticket(
    session: AsyncSession, giveaway_id: int, user_id: int, kind: str, reference: str
) -> bool:
    """Добавляет билет, если такого источника ещё нет. True — билет новый."""
    existing = await session.scalar(
        select(GiveawayTicket.id).where(
            GiveawayTicket.giveaway_id == giveaway_id,
            GiveawayTicket.user_id == user_id,
            GiveawayTicket.kind == kind,
            GiveawayTicket.reference == reference,
        )
    )
    if existing is not None:
        return False
    session.add(
        GiveawayTicket(
            giveaway_id=giveaway_id,
            user_id=user_id,
            kind=kind,
            reference=reference,
        )
    )
    await session.flush()
    return True


async def record_friend_activity(session: AsyncSession, friend: User) -> bool:
    """Билет пригласившему за первое действие друга (кейс или депозит)."""
    if friend is None or friend.referred_by is None:
        return False
    giveaway = await _active_giveaway(session)
    if giveaway is None or not _accepts_entries(giveaway):
        return False
    referrer = await session.get(User, friend.referred_by)
    if referrer is None or referrer.id == friend.id:
        return False
    channels = await _channels_status(referrer.telegram_id)
    if not all(channel["subscribed"] for channel in channels):
        return False
    return await _award_ticket(
        session, giveaway.id, referrer.id, TICKET_FRIEND, str(friend.id)
    )


async def record_deposit_activity(
    session: AsyncSession, user: User, payment
) -> bool:
    """Билет за пополнение от 3 TON (TON или Stars) в период розыгрыша."""
    amount_stars = int(getattr(payment, "amount_stars", 0) or 0)
    if amount_stars < DEPOSIT_MIN_TON * STARS_PER_TON:
        return False
    giveaway = await _active_giveaway(session)
    if giveaway is None or not _accepts_entries(giveaway):
        return False
    channels = await _channels_status(user.telegram_id)
    if not all(channel["subscribed"] for channel in channels):
        return False
    return await _award_ticket(
        session, giveaway.id, user.id, TICKET_DEPOSIT, str(payment.id)
    )


# ---------------------------------------------------------------- сериализация


def _prize_dict(prize: GiveawayPrize) -> dict:
    return {
        "id": prize.id,
        "place": prize.place,
        "gift_id": prize.gift_id,
        "title": prize.title,
        "image_url": prize.image_url,
        "amount_stars": prize.amount_stars,
        "amount_ton": _stars_to_ton(prize.amount_stars),
    }


async def _prizes(session: AsyncSession, giveaway_id: int) -> list[dict]:
    rows = (
        await session.scalars(
            select(GiveawayPrize)
            .where(GiveawayPrize.giveaway_id == giveaway_id)
            .order_by(GiveawayPrize.place.asc(), GiveawayPrize.id.asc())
        )
    ).all()
    return [_prize_dict(row) for row in rows]


async def _ticket_stats(session: AsyncSession, giveaway_id: int) -> dict:
    total = await session.scalar(
        select(func.count(GiveawayTicket.id)).where(
            GiveawayTicket.giveaway_id == giveaway_id
        )
    )
    participants = await session.scalar(
        select(func.count(func.distinct(GiveawayTicket.user_id))).where(
            GiveawayTicket.giveaway_id == giveaway_id
        )
    )
    kind_rows = (
        await session.execute(
            select(GiveawayTicket.kind, func.count(GiveawayTicket.id))
            .where(GiveawayTicket.giveaway_id == giveaway_id)
            .group_by(GiveawayTicket.kind)
        )
    ).all()
    breakdown = {
        TICKET_PARTICIPATION: 0,
        TICKET_FRIEND: 0,
        TICKET_DEPOSIT: 0,
    }
    for kind, count in kind_rows:
        breakdown[kind] = int(count)
    return {
        "participants": int(participants or 0),
        "tickets_total": int(total or 0),
        "tickets": breakdown,
    }


async def _my_tickets(session: AsyncSession, giveaway_id: int, user_id: int) -> dict:
    rows = (
        await session.execute(
            select(GiveawayTicket.kind, func.count(GiveawayTicket.id))
            .where(
                GiveawayTicket.giveaway_id == giveaway_id,
                GiveawayTicket.user_id == user_id,
            )
            .group_by(GiveawayTicket.kind)
        )
    ).all()
    breakdown = {
        TICKET_PARTICIPATION: 0,
        TICKET_FRIEND: 0,
        TICKET_DEPOSIT: 0,
    }
    for kind, count in rows:
        breakdown[kind] = int(count)
    breakdown["total"] = sum(breakdown.values())
    return {"joined": breakdown[TICKET_PARTICIPATION] > 0, "tickets": breakdown}


def _winner_public_dict(winner: GiveawayWinner) -> dict:
    return {
        "place": winner.place,
        "gift_id": winner.gift_id,
        "title": winner.prize_title,
        "image_url": winner.prize_image_url,
        "amount_stars": winner.amount_stars,
        "amount_ton": _stars_to_ton(winner.amount_stars),
        "username": winner.username,
        "tickets_count": winner.tickets_count,
    }


def _winner_admin_dict(winner: GiveawayWinner) -> dict:
    return {
        **_winner_public_dict(winner),
        "user_id": winner.user_id,
        "telegram_id": winner.telegram_id,
    }


async def _winners(
    session: AsyncSession, giveaway_id: int, *, public: bool = True
) -> list[dict]:
    rows = (
        await session.scalars(
            select(GiveawayWinner)
            .where(GiveawayWinner.giveaway_id == giveaway_id)
            .order_by(GiveawayWinner.place.asc(), GiveawayWinner.id.asc())
        )
    ).all()
    convert = _winner_public_dict if public else _winner_admin_dict
    return [convert(row) for row in rows]


async def _giveaway_dict(session: AsyncSession, giveaway: Giveaway) -> dict:
    stats = await _ticket_stats(session, giveaway.id)
    return {
        "id": giveaway.id,
        "title": giveaway.title,
        "description": giveaway.description,
        "status": giveaway.status,
        "places": giveaway.places,
        "accepting": _accepts_entries(giveaway),
        "ends_at": _iso(giveaway.ends_at),
        "created_at": _iso(giveaway.created_at),
        "finished_at": _iso(giveaway.finished_at),
        "prizes": await _prizes(session, giveaway.id),
        **stats,
    }


async def _admin_giveaway_dict(session: AsyncSession, giveaway: Giveaway) -> dict:
    row = await _giveaway_dict(session, giveaway)
    row["winners"] = await _winners(session, giveaway.id, public=False)
    return row


async def _last_finished(session: AsyncSession) -> Giveaway | None:
    return await session.scalar(
        select(Giveaway)
        .where(Giveaway.status == "finished")
        .order_by(Giveaway.id.desc())
        .limit(1)
    )


async def build_status(
    session: AsyncSession, user: User, *, channels: list[dict] | None = None
) -> dict:
    active = await _active_giveaway(session)
    active_dict = await _giveaway_dict(session, active) if active is not None else None
    me = (
        await _my_tickets(session, active.id, user.id)
        if active is not None
        else {
            "joined": False,
            "tickets": {
                TICKET_PARTICIPATION: 0,
                TICKET_FRIEND: 0,
                TICKET_DEPOSIT: 0,
                "total": 0,
            },
        }
    )
    last = await _last_finished(session)
    last_dict = None
    if last is not None:
        last_dict = await _giveaway_dict(session, last)
        last_dict["winners"] = await _winners(session, last.id, public=True)
    if channels is None:
        channels = await _channels_status(user.telegram_id)
    return {
        "active": active_dict,
        "last": last_dict,
        "me": me,
        "channels": channels,
        "all_subscribed": all(channel["subscribed"] for channel in channels),
    }


# ---------------------------------------------------------------- API игрока


@router.get("/giveaway/status")
async def giveaway_status(
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Текущий розыгрыш, билеты игрока, подписки и прошлые итоги."""
    return await build_status(session, user)


async def _user_wins(session: AsyncSession, user_id: int) -> list[dict]:
    """NFT-подарки, закреплённые за игроком в профиле по итогам розыгрышей."""
    rows = (
        await session.execute(
            select(GiveawayWinner, Giveaway.title)
            .join(Giveaway, Giveaway.id == GiveawayWinner.giveaway_id)
            .where(GiveawayWinner.user_id == user_id)
            .order_by(GiveawayWinner.created_at.desc(), GiveawayWinner.id.desc())
        )
    ).all()
    return [
        {
            **_winner_public_dict(winner),
            "id": winner.id,
            "giveaway_id": winner.giveaway_id,
            "giveaway_title": title,
            "won_at": _iso(winner.created_at),
        }
        for winner, title in rows
    ]


@router.get("/giveaway/wins")
async def giveaway_my_wins(
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Закреплённые в профиле NFT-подарки, выигранные в розыгрышах."""
    return {"wins": await _user_wins(session, user.id)}


@router.post("/giveaway/join")
@limiter.limit("10/minute")
async def giveaway_join(
    request: Request,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Базовый билет за участие (кнопка «Участвовать») — один раз."""
    active = await _active_giveaway(session, lock=True)
    if active is None:
        raise HTTPException(status_code=404, detail="Сейчас нет активного розыгрыша")
    if not _accepts_entries(active):
        raise HTTPException(
            status_code=400, detail="Приём билетов завершён — скоро объявим победителей"
        )

    locked = await session.scalar(
        select(User).where(User.id == user.id).with_for_update()
    )
    if locked is None:
        raise HTTPException(status_code=404, detail="Пользователь не найден")

    channels = await _channels_status(locked.telegram_id)
    missing = [channel["username"] for channel in channels if not channel["subscribed"]]
    if missing:
        links = ", ".join(f"https://t.me/{channel}" for channel in missing)
        raise HTTPException(
            status_code=403,
            detail=(
                "Подпишись на каналы проекта, чтобы участвовать в розыгрыше: "
                + links
            ),
        )

    added = await _award_ticket(
        session, active.id, locked.id, TICKET_PARTICIPATION, "self"
    )
    await session.commit()
    payload = await build_status(session, locked, channels=channels)
    return {"ok": True, "already_joined": not added, **payload}


# ---------------------------------------------------------------- админ-панель


class GiveawayPrizeInput(BaseModel):
    gift_id: int = Field(ge=1)


class GiveawayCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    ends_at: datetime | None = None
    # Сколько победителей выбрать; по умолчанию 30.
    places: int = Field(default=30, ge=1, le=200)
    # Список NFT-подарков из каталога, из которого случайно выбирается приз.
    prizes: list[GiveawayPrizeInput] = Field(min_length=1, max_length=300)


async def _require_admin(
    session: AsyncSession, telegram_id: int, init_data: str | None
) -> None:
    # Локальный импорт: admin импортирует games/wallet, которые импортируют giveaway.
    from admin import _load_admin

    await _load_admin(session, telegram_id, init_data)


def _audit(
    session: AsyncSession, telegram_id: int, action: str, detail: str | None = None
) -> None:
    from admin import _log_admin

    _log_admin(session, telegram_id, action, detail=detail)


@router.get("/admin/giveaways")
async def admin_list_giveaways(
    telegram_id: int,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    """Последние розыгрыши с билетами, призами и победителями."""
    await _require_admin(session, telegram_id, init_data)
    rows = (
        await session.scalars(select(Giveaway).order_by(Giveaway.id.desc()).limit(20))
    ).all()
    return {
        "giveaways": [
            await _admin_giveaway_dict(session, giveaway) for giveaway in rows
        ]
    }


@router.post("/admin/giveaways")
@limiter.limit("10/minute")
async def admin_create_giveaway(
    request: Request,
    req: GiveawayCreateRequest,
    telegram_id: int,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    """Запустить розыгрыш с призовыми местами (один активный за раз)."""
    await _require_admin(session, telegram_id, init_data)
    title = req.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Введите название розыгрыша")
    if await _active_giveaway(session) is not None:
        raise HTTPException(
            status_code=409, detail="Сначала завершите активный розыгрыш"
        )
    now = _now()
    ends_at = _as_utc(req.ends_at)
    if ends_at is not None and ends_at <= now:
        raise HTTPException(
            status_code=400, detail="Дата окончания должна быть в будущем"
        )

    gift_ids = {item.gift_id for item in req.prizes}
    gifts = {
        gift.id: gift
        for gift in (
            await session.scalars(select(Gift).where(Gift.id.in_(gift_ids)))
        ).all()
    }
    pool: list[Gift] = []
    for item in req.prizes:
        gift = gifts.get(item.gift_id)
        if gift is None:
            raise HTTPException(
                status_code=400, detail=f"Подарок #{item.gift_id} не найден в каталоге"
            )
        if not gift.is_nft:
            raise HTTPException(
                status_code=400,
                detail=f"«{gift.name}» не является NFT-подарком",
            )
        pool.append(gift)

    giveaway = Giveaway(
        title=title[:120],
        description=(req.description or "").strip() or None,
        status="active",
        places=req.places,
        ends_at=ends_at,
        created_by=telegram_id,
    )
    session.add(giveaway)
    await session.flush()

    total_stars = 0
    for place, gift in enumerate(pool, start=1):
        session.add(
            GiveawayPrize(
                giveaway_id=giveaway.id,
                place=place,
                gift_id=gift.id,
                title=gift.name[:120],
                image_url=gift.image_url,
                amount_stars=int(gift.price_stars or 0),
            )
        )
        total_stars += int(gift.price_stars or 0)

    _audit(
        session,
        telegram_id,
        "giveaway_create",
        detail=(
            f"«{title}»: мест {req.places}, NFT в списке {len(pool)}, "
            f"номинал {_stars_to_ton(total_stars):g} TON"
        ),
    )
    await session.commit()
    return {"ok": True, "giveaway": await _admin_giveaway_dict(session, giveaway)}


@router.post("/admin/giveaways/{giveaway_id}/draw")
@limiter.limit("5/minute")
async def admin_draw_giveaway(
    request: Request,
    giveaway_id: int,
    telegram_id: int,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    """Завершить розыгрыш: выбрать победителей по билетам и выдать NFT-подарки.

    Победителей не больше, чем призовых мест (``giveaway.places``) и чем
    уникальных участников. Каждый получает случайный подарок из списка
    ``GiveawayPrize``; запись закрепляется за игроком в профиле. Баланс,
    инвентарь и банк подарков не затрагиваются.
    """
    await _require_admin(session, telegram_id, init_data)
    giveaway = await session.scalar(
        select(Giveaway).where(Giveaway.id == giveaway_id).with_for_update()
    )
    if giveaway is None:
        raise HTTPException(status_code=404, detail="Розыгрыш не найден")
    if giveaway.status != "active":
        raise HTTPException(status_code=400, detail="Розыгрыш уже завершён")

    prizes = (
        await session.scalars(
            select(GiveawayPrize)
            .where(GiveawayPrize.giveaway_id == giveaway.id)
            .order_by(GiveawayPrize.place.asc(), GiveawayPrize.id.asc())
        )
    ).all()
    if not prizes:
        raise HTTPException(status_code=400, detail="У розыгрыша нет призов")

    tickets = (
        await session.scalars(
            select(GiveawayTicket).where(GiveawayTicket.giveaway_id == giveaway.id)
        )
    ).all()
    if not tickets:
        raise HTTPException(status_code=400, detail="В розыгрыше пока нет участников")

    weights = Counter(ticket.user_id for ticket in tickets)
    users = (
        await session.scalars(
            select(User)
            .where(User.id.in_(sorted(weights)))
            .with_for_update()
        )
    ).all()
    users_by_id = {user.id: user for user in users}
    weights = Counter(
        {user_id: count for user_id, count in weights.items() if user_id in users_by_id}
    )
    if not weights:
        raise HTTPException(status_code=400, detail="В розыгрыше нет участников")

    winners: list[GiveawayWinner] = []
    winners_count = min(max(1, int(giveaway.places or 1)), len(weights))
    for place in range(1, winners_count + 1):
        total = sum(weights.values())
        roll = secrets.randbelow(total)
        chosen_id: int | None = None
        for user_id in sorted(weights):
            count = weights[user_id]
            if roll < count:
                chosen_id = user_id
                break
            roll -= count
        if chosen_id is None:
            chosen_id = min(weights)

        tickets_count = weights.pop(chosen_id)
        winner_user = users_by_id[chosen_id]
        gift = secrets.choice(prizes)
        winner = GiveawayWinner(
            giveaway_id=giveaway.id,
            prize_id=gift.id,
            gift_id=gift.gift_id,
            user_id=winner_user.id,
            telegram_id=winner_user.telegram_id,
            username=winner_user.username,
            place=place,
            prize_title=gift.title,
            prize_image_url=gift.image_url,
            amount_stars=gift.amount_stars,
            tickets_count=tickets_count,
        )
        session.add(winner)
        winners.append(winner)

    giveaway.status = "finished"
    giveaway.finished_at = _now()
    _audit(
        session,
        telegram_id,
        "giveaway_draw",
        detail=(
            f"«{giveaway.title}»: победителей {len(winners)} "
            f"из {giveaway.places} мест"
        ),
    )
    await session.commit()

    for winner in winners:
        await telegram_bot.notify_user(
            winner.telegram_id,
            (
                f"🏆 Розыгрыш «{giveaway.title}»: {winner.place} место — "
                f"«{winner.prize_title}». NFT-подарок закреплён в твоём профиле."
            ),
        )

    return {"ok": True, "giveaway": await _admin_giveaway_dict(session, giveaway)}


@router.post("/admin/giveaways/{giveaway_id}/cancel")
@limiter.limit("5/minute")
async def admin_cancel_giveaway(
    request: Request,
    giveaway_id: int,
    telegram_id: int,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
):
    """Отменить активный розыгрыш без выбора победителей."""
    await _require_admin(session, telegram_id, init_data)
    giveaway = await session.scalar(
        select(Giveaway).where(Giveaway.id == giveaway_id).with_for_update()
    )
    if giveaway is None:
        raise HTTPException(status_code=404, detail="Розыгрыш не найден")
    if giveaway.status != "active":
        raise HTTPException(status_code=400, detail="Розыгрыш уже завершён")
    giveaway.status = "cancelled"
    giveaway.finished_at = _now()
    _audit(
        session,
        telegram_id,
        "giveaway_cancel",
        detail=f"«{giveaway.title}» отменён",
    )
    await session.commit()
    return {"ok": True, "giveaway": await _admin_giveaway_dict(session, giveaway)}
