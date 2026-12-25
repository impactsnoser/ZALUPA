"""Тесты механики розыгрыша: билеты, подписки, депозиты и выбор победителей."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import giveaway
from database import (
    AdminAction,
    Base,
    FreeCaseOpen,
    Gift,
    Giveaway,
    GiveawayPrize,
    GiveawayTicket,
    GiveawayWinner,
    User,
    WalletTransaction,
)


@pytest.fixture(autouse=True)
def no_rate_limit(monkeypatch):
    monkeypatch.setattr(giveaway.limiter, "enabled", False)


@pytest.fixture
async def session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'giveaway.db'}")
    tables = [
        User.__table__,
        WalletTransaction.__table__,
        FreeCaseOpen.__table__,
        Gift.__table__,
        Giveaway.__table__,
        GiveawayPrize.__table__,
        GiveawayTicket.__table__,
        GiveawayWinner.__table__,
        AdminAction.__table__,
    ]

    def create(sync_conn):
        Base.metadata.create_all(sync_conn, tables=tables)

    async with engine.begin() as conn:
        await conn.run_sync(create)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        yield db
    await engine.dispose()


async def _user(session, telegram_id: int, **kwargs) -> User:
    user = User(
        telegram_id=telegram_id,
        username=kwargs.pop("username", f"u{telegram_id}"),
        ref_code=f"ref{telegram_id}",
        **kwargs,
    )
    session.add(user)
    await session.flush()
    return user


async def _gift(
    session, name: str, price_stars: int = 1000, *, is_nft: bool = True
) -> Gift:
    gift = Gift(
        name=name,
        price_stars=price_stars,
        image_url=f"/prizes/{name.lower().replace(' ', '-')}.png",
        is_nft=is_nft,
    )
    session.add(gift)
    await session.flush()
    return gift


async def _giveaway(
    session,
    title: str = "Тест",
    *,
    places: int = 1,
    gift_count: int = 1,
    pool: list[Gift] | None = None,
) -> Giveaway:
    row = Giveaway(title=title, status="active", created_by=1, places=places)
    session.add(row)
    await session.flush()
    if pool is None:
        pool = [
            await _gift(session, f"NFT {index}", price_stars=1000 * index)
            for index in range(1, gift_count + 1)
        ]
    for place, gift in enumerate(pool, start=1):
        session.add(
            GiveawayPrize(
                giveaway_id=row.id,
                place=place,
                gift_id=gift.id,
                title=gift.name,
                image_url=gift.image_url,
                amount_stars=gift.price_stars,
            )
        )
    await session.commit()
    return row


async def _payment(amount_stars: int, payment_id: int = 1):
    payment = MagicMock()
    payment.id = payment_id
    payment.amount_stars = amount_stars
    return payment


async def test_award_ticket_deduplicates_source(session):
    user = await _user(session, 101)
    row = await _giveaway(session)

    assert await giveaway._award_ticket(
        session, row.id, user.id, giveaway.TICKET_PARTICIPATION, "self"
    )
    assert not await giveaway._award_ticket(
        session, row.id, user.id, giveaway.TICKET_PARTICIPATION, "self"
    )
    await session.commit()

    tickets = (
        await session.scalars(
            select_tickets(user.id, giveaway.TICKET_PARTICIPATION)
        )
    ).all()
    assert len(tickets) == 1


def select_tickets(user_id: int, kind: str):
    return select(GiveawayTicket).where(
        GiveawayTicket.user_id == user_id, GiveawayTicket.kind == kind
    )


async def test_deposit_ticket_only_from_3_ton_equivalent(session, monkeypatch):
    monkeypatch.setattr(giveaway, "STARS_PER_TON", 100)
    user = await _user(session, 102)
    await _giveaway(session)
    subscribed = AsyncMock(return_value=True)
    monkeypatch.setattr(giveaway.telegram_bot, "is_subscribed", subscribed)

    small = await giveaway.record_deposit_activity(
        session, user, await _payment(299, 1)
    )
    assert small is False

    first = await giveaway.record_deposit_activity(
        session, user, await _payment(300, 2)
    )
    assert first is True
    duplicate = await giveaway.record_deposit_activity(
        session, user, await _payment(300, 2)
    )
    assert duplicate is False
    second = await giveaway.record_deposit_activity(
        session, user, await _payment(5000, 3)
    )
    assert second is True
    await session.commit()

    count = len(
        (await session.scalars(select_tickets(user.id, giveaway.TICKET_DEPOSIT))).all()
    )
    assert count == 2


async def test_deposit_ticket_requires_active_giveaway_and_subscription(session, monkeypatch):
    user = await _user(session, 103)
    monkeypatch.setattr(giveaway.telegram_bot, "is_subscribed", AsyncMock(return_value=True))
    payment = await _payment(1000, 10)

    # Нет активного розыгрыша — билета нет.
    assert not await giveaway.record_deposit_activity(session, user, payment)

    row = await _giveaway(session)
    row.ends_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    await session.commit()
    # Срок вышел — приём билетов закрыт.
    assert not await giveaway.record_deposit_activity(session, user, payment)

    row.ends_at = None
    row.status = "active"
    await session.commit()
    monkeypatch.setattr(
        giveaway.telegram_bot, "is_subscribed", AsyncMock(return_value=False)
    )
    assert not await giveaway.record_deposit_activity(session, user, payment)


async def test_friend_ticket_once_for_referrer_after_subscription(session, monkeypatch):
    referrer = await _user(session, 201)
    friend = await _user(session, 202, referred_by=referrer.id)
    await _giveaway(session)

    subscribe = AsyncMock(return_value=False)
    monkeypatch.setattr(giveaway.telegram_bot, "is_subscribed", subscribe)
    assert not await giveaway.record_friend_activity(session, friend)

    subscribe.return_value = True
    assert await giveaway.record_friend_activity(session, friend)
    assert not await giveaway.record_friend_activity(session, friend)
    await session.commit()

    tickets = (
        await session.scalars(select_tickets(referrer.id, giveaway.TICKET_FRIEND))
    ).all()
    assert len(tickets) == 1
    assert tickets[0].reference == str(friend.id)


async def test_join_requires_all_channel_subscriptions(session, monkeypatch):
    user = await _user(session, 301)
    row = await _giveaway(session)

    subscribe = AsyncMock(return_value=False)
    monkeypatch.setattr(giveaway.telegram_bot, "is_subscribed", subscribe)
    with pytest.raises(HTTPException) as excinfo:
        await giveaway.giveaway_join(
            request=MagicMock(), user=user, session=session
        )
    assert excinfo.value.status_code == 403
    assert "Подпишись" in excinfo.value.detail

    subscribe.return_value = True
    result = await giveaway.giveaway_join(
        request=MagicMock(), user=user, session=session
    )
    assert result["ok"] is True
    assert result["already_joined"] is False
    assert result["me"]["joined"] is True
    assert result["me"]["tickets"]["participation"] == 1
    assert result["active"]["tickets_total"] == 1

    again = await giveaway.giveaway_join(
        request=MagicMock(), user=user, session=session
    )
    assert again["already_joined"] is True
    assert again["active"]["tickets_total"] == 1

    row_row = await session.get(Giveaway, row.id)
    assert row_row.status == "active"


async def test_draw_picks_distinct_winners_and_assigns_nft_gifts(session, monkeypatch):
    admin = await _user(session, 9001, is_admin=True)
    first = await _user(session, 401)
    second = await _user(session, 402)
    gifts = [
        await _gift(session, "Plush Pepe", 699_900),
        await _gift(session, "Heart Locket", 155_000),
    ]
    row = await _giveaway(
        session, title="Новый год", places=30, pool=gifts
    )
    session.add_all(
        [
            GiveawayTicket(giveaway_id=row.id, user_id=first.id, kind="participation", reference="self"),
            GiveawayTicket(giveaway_id=row.id, user_id=first.id, kind="friend", reference="f1"),
            GiveawayTicket(giveaway_id=row.id, user_id=second.id, kind="participation", reference="self"),
        ]
    )
    await session.commit()
    notify = AsyncMock()
    monkeypatch.setattr(giveaway.telegram_bot, "notify_user", notify)

    result = await giveaway.admin_draw_giveaway(
        request=MagicMock(),
        giveaway_id=row.id,
        telegram_id=admin.telegram_id,
        session=session,
        init_data=None,
    )

    assert result["ok"] is True
    assert result["giveaway"]["status"] == "finished"
    # Мест 30, но уникальных участников двое — победителей двое.
    winners = result["giveaway"]["winners"]
    assert len(winners) == 2
    assert {winner["user_id"] for winner in winners} == {first.id, second.id}
    assert {winner["place"] for winner in winners} == {1, 2}
    assert notify.await_count == 2

    gifts_by_id = {gift.id: gift for gift in gifts}
    for winner in winners:
        gift = gifts_by_id[winner["gift_id"]]
        assert winner["title"] == gift.name
        assert winner["image_url"] == gift.image_url
        assert winner["amount_stars"] == gift.price_stars
        assert "закреплён в твоём профиле" in notify.await_args_list[0].args[1]

    # NFT-подарки только фиксируются в профиле: баланс и история не меняются.
    for user in (first, second):
        await session.refresh(user)
        assert user.balance_stars == 0
    tx_count = len((await session.scalars(select(WalletTransaction))).all())
    assert tx_count == 0

    first_wins = await giveaway.giveaway_my_wins(user=first, session=session)
    assert len(first_wins["wins"]) == 1
    win = first_wins["wins"][0]
    assert win["giveaway_title"] == "Новый год"
    assert win["gift_id"] in gifts_by_id
    assert win["title"] == gifts_by_id[win["gift_id"]].name
    assert win["image_url"] == gifts_by_id[win["gift_id"]].image_url

    # Повторный розыгрыш завершённого запрещён.
    with pytest.raises(HTTPException) as excinfo:
        await giveaway.admin_draw_giveaway(
            request=MagicMock(),
            giveaway_id=row.id,
            telegram_id=admin.telegram_id,
            session=session,
            init_data=None,
        )
    assert excinfo.value.status_code == 400


async def test_draw_respects_places_limit(session, monkeypatch):
    admin = await _user(session, 9005, is_admin=True)
    users = [await _user(session, 410 + index) for index in range(3)]
    gifts = [await _gift(session, "Scared Cat", 28_970)]
    row = await _giveaway(session, title="Два места", places=2, pool=gifts)
    session.add_all(
        GiveawayTicket(
            giveaway_id=row.id,
            user_id=user.id,
            kind="participation",
            reference="self",
        )
        for user in users
    )
    await session.commit()
    monkeypatch.setattr(giveaway.telegram_bot, "notify_user", AsyncMock())

    result = await giveaway.admin_draw_giveaway(
        request=MagicMock(),
        giveaway_id=row.id,
        telegram_id=admin.telegram_id,
        session=session,
        init_data=None,
    )

    winners = result["giveaway"]["winners"]
    assert len(winners) == 2
    assert {winner["place"] for winner in winners} == {1, 2}
    assert len({winner["user_id"] for winner in winners}) == 2
    assert all(winner["title"] == "Scared Cat" for winner in winners)


async def test_draw_without_tickets_is_rejected(session):
    admin = await _user(session, 9002, is_admin=True)
    row = await _giveaway(session)
    with pytest.raises(HTTPException) as excinfo:
        await giveaway.admin_draw_giveaway(
            request=MagicMock(),
            giveaway_id=row.id,
            telegram_id=admin.telegram_id,
            session=session,
            init_data=None,
        )
    assert excinfo.value.status_code == 400
    assert "участников" in excinfo.value.detail


async def test_admin_create_rejects_second_active(session):
    admin = await _user(session, 9003, is_admin=True)
    nft = await _gift(session, "Plush Pepe", 699_900)
    req = giveaway.GiveawayCreateRequest(
        title="Первый",
        description="",
        ends_at=None,
        prizes=[giveaway.GiveawayPrizeInput(gift_id=nft.id)],
    )
    created = await giveaway.admin_create_giveaway(
        request=MagicMock(),
        req=req,
        telegram_id=admin.telegram_id,
        session=session,
        init_data=None,
    )
    assert created["ok"] is True
    assert created["giveaway"]["places"] == 30
    prize = created["giveaway"]["prizes"][0]
    assert prize["gift_id"] == nft.id
    assert prize["title"] == "Plush Pepe"
    assert prize["image_url"] == nft.image_url
    assert prize["amount_stars"] == 699_900

    with pytest.raises(HTTPException) as excinfo:
        await giveaway.admin_create_giveaway(
            request=MagicMock(),
            req=req,
            telegram_id=admin.telegram_id,
            session=session,
            init_data=None,
        )
    assert excinfo.value.status_code == 409


async def test_admin_create_validates_nft_gifts_and_custom_places(session):
    admin = await _user(session, 9004, is_admin=True)
    nft = await _gift(session, "Heart Locket", 155_000)
    plain = await _gift(session, "Мишка", 1_500, is_nft=False)

    missing = giveaway.GiveawayCreateRequest(
        title="Нет подарка",
        places=5,
        prizes=[giveaway.GiveawayPrizeInput(gift_id=999_999)],
    )
    with pytest.raises(HTTPException) as excinfo:
        await giveaway.admin_create_giveaway(
            request=MagicMock(),
            req=missing,
            telegram_id=admin.telegram_id,
            session=session,
            init_data=None,
        )
    assert excinfo.value.status_code == 400
    assert "не найден" in excinfo.value.detail

    not_nft = giveaway.GiveawayCreateRequest(
        title="Не NFT",
        places=5,
        prizes=[giveaway.GiveawayPrizeInput(gift_id=plain.id)],
    )
    with pytest.raises(HTTPException) as excinfo:
        await giveaway.admin_create_giveaway(
            request=MagicMock(),
            req=not_nft,
            telegram_id=admin.telegram_id,
            session=session,
            init_data=None,
        )
    assert excinfo.value.status_code == 400
    assert "NFT" in excinfo.value.detail

    custom = giveaway.GiveawayCreateRequest(
        title="Пять мест",
        description=" Конкурс на NFT ",
        places=5,
        prizes=[giveaway.GiveawayPrizeInput(gift_id=nft.id)],
    )
    created = await giveaway.admin_create_giveaway(
        request=MagicMock(),
        req=custom,
        telegram_id=admin.telegram_id,
        session=session,
        init_data=None,
    )
    assert created["giveaway"]["places"] == 5
    assert created["giveaway"]["description"] == "Конкурс на NFT"
    assert created["giveaway"]["prizes"][0]["title"] == "Heart Locket"


async def test_has_prior_activity_checks_case_and_deposit_history(session):
    fresh = await _user(session, 501)
    assert not await giveaway.has_prior_activity(session, fresh.id)

    session.add(
        WalletTransaction(
            user_id=fresh.id,
            amount=100,
            kind="welcome",
            balance_after=100,
        )
    )
    await session.commit()
    # Приветственный бонус не считается активностью.
    assert not await giveaway.has_prior_activity(session, fresh.id)

    session.add(
        WalletTransaction(
            user_id=fresh.id,
            amount=-10,
            kind="case_bet",
            balance_after=90,
        )
    )
    await session.commit()
    assert await giveaway.has_prior_activity(session, fresh.id)
