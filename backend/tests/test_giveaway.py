"""Тесты механики розыгрыша: билеты, подписки, депозиты, выбор и отчёт в ЛС."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError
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


async def _giveaway(
    session,
    title: str = "Тест",
    *,
    places: int = 1,
) -> Giveaway:
    row = Giveaway(title=title, status="active", created_by=1, places=places)
    session.add(row)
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


async def test_draw_picks_distinct_winners_and_sends_report_to_dm(session, monkeypatch):
    admin = await _user(session, 9001, is_admin=True)
    first = await _user(session, 401)
    second = await _user(session, 402)
    row = await _giveaway(session, title="Новый год", places=30)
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
    monkeypatch.setattr(giveaway, "ADMIN_IDS", {admin.telegram_id})

    result = await giveaway.admin_draw_giveaway(
        request=MagicMock(),
        giveaway_id=row.id,
        telegram_id=admin.telegram_id,
        session=session,
        init_data=None,
    )

    assert result["ok"] is True
    assert result["giveaway"]["status"] == "finished"
    assert "prizes" not in result["giveaway"]
    # Мест 30, но уникальных участников двое — победителей двое.
    winners = result["giveaway"]["winners"]
    assert len(winners) == 2
    assert {winner["user_id"] for winner in winners} == {first.id, second.id}
    assert {winner["place"] for winner in winners} == {1, 2}
    assert set(winners[0]) == {
        "place",
        "username",
        "tickets_count",
        "user_id",
        "telegram_id",
    }

    calls = notify.await_args_list
    reports = [
        call.args[1]
        for call in calls
        if call.args[0] == admin.telegram_id and "Список победителей" in call.args[1]
    ]
    assert len(reports) == 1
    report = reports[0]
    assert "«Новый год»" in report
    assert "@u401 (ID 401) — 2 бил." in report
    assert "@u402 (ID 402) — 1 бил." in report

    # Победители получают поздравление, но без обещания NFT-подарка.
    congrats = [call for call in calls if "ты занял" in call.args[1]]
    assert {call.args[0] for call in congrats} == {401, 402}
    for call in congrats:
        assert "NFT" not in call.args[1]
        assert "свяжется администратор" in call.args[1]
    assert notify.await_count == 3  # 1 отчёт + 2 поздравления

    # Призы никуда не зачисляются: баланс, история и пул призов не меняются.
    for user in (first, second):
        await session.refresh(user)
        assert user.balance_stars == 0
    tx_count = len((await session.scalars(select(WalletTransaction))).all())
    assert tx_count == 0
    prize_count = len((await session.scalars(select(GiveawayPrize))).all())
    assert prize_count == 0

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


async def test_draw_report_goes_to_admins_and_requester(session, monkeypatch):
    owner_id = 777
    admin = await _user(session, 9006, is_admin=True)
    player = await _user(session, 420)
    row = await _giveaway(session, title="Отчёт", places=1)
    session.add(
        GiveawayTicket(
            giveaway_id=row.id,
            user_id=player.id,
            kind="participation",
            reference="self",
        )
    )
    await session.commit()
    notify = AsyncMock()
    monkeypatch.setattr(giveaway.telegram_bot, "notify_user", notify)
    monkeypatch.setattr(giveaway, "ADMIN_IDS", {owner_id})

    await giveaway.admin_draw_giveaway(
        request=MagicMock(),
        giveaway_id=row.id,
        telegram_id=admin.telegram_id,
        session=session,
        init_data=None,
    )

    report_chats = [
        call.args[0]
        for call in notify.await_args_list
        if "Список победителей" in call.args[1]
    ]
    assert set(report_chats) == {owner_id, admin.telegram_id}
    assert len(report_chats) == 2
    congrats = [call for call in notify.await_args_list if "ты занял" in call.args[1]]
    assert [call.args[0] for call in congrats] == [player.telegram_id]


async def test_draw_respects_places_limit(session, monkeypatch):
    admin = await _user(session, 9005, is_admin=True)
    users = [await _user(session, 410 + index) for index in range(3)]
    row = await _giveaway(session, title="Два места", places=2)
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
    monkeypatch.setattr(giveaway, "ADMIN_IDS", {admin.telegram_id})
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


def test_weighted_pick_follows_ticket_counts(monkeypatch):
    weights = {1: 1, 2: 3}
    monkeypatch.setattr(giveaway.secrets, "randbelow", lambda total: 0)
    assert giveaway._pick_weighted(weights) == 1
    # Даже с одним билетом против тысячи шанс есть.
    monkeypatch.setattr(giveaway.secrets, "randbelow", lambda total: 0)
    assert giveaway._pick_weighted({1: 1, 2: 1000}) == 1
    # Три из четырёх исходов при 3 билетах против 1 билета — у второго.
    for roll in (1, 2, 3):
        monkeypatch.setattr(giveaway.secrets, "randbelow", lambda total, r=roll: r)
        assert giveaway._pick_weighted(weights) == 2


def test_winner_report_splits_long_list():
    row = Giveaway(id=1, title="Длинный", status="finished", created_by=1, places=200)
    winners = [
        GiveawayWinner(
            giveaway_id=1,
            prize_id=None,
            gift_id=None,
            user_id=index,
            telegram_id=10_000 + index,
            username=f"player{index}",
            place=index,
            prize_title=giveaway.WINNER_TITLE,
            prize_image_url=None,
            amount_stars=0,
            tickets_count=index,
        )
        for index in range(1, 151)
    ]
    chunks = giveaway._winner_report_messages(
        row,
        {"participants": 150, "tickets_total": 1000},
        winners,
    )
    assert len(chunks) > 1
    assert all(len(chunk) <= 4096 for chunk in chunks)
    assert "Список победителей" in chunks[0]
    assert "продолжение списка" in chunks[1]
    joined = "\n".join(chunks)
    for place in (1, 75, 150):
        assert f"\n{place}. " in joined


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
    req = giveaway.GiveawayCreateRequest(title="Первый")
    created = await giveaway.admin_create_giveaway(
        request=MagicMock(),
        req=req,
        telegram_id=admin.telegram_id,
        session=session,
        init_data=None,
    )
    assert created["ok"] is True
    assert created["giveaway"]["places"] == 30
    assert "prizes" not in created["giveaway"]

    with pytest.raises(HTTPException) as excinfo:
        await giveaway.admin_create_giveaway(
            request=MagicMock(),
            req=req,
            telegram_id=admin.telegram_id,
            session=session,
            init_data=None,
        )
    assert excinfo.value.status_code == 409


async def test_admin_create_custom_places_and_validates_bounds(session):
    admin = await _user(session, 9004, is_admin=True)
    custom = giveaway.GiveawayCreateRequest(
        title="Пять мест",
        description=" Конкурс на подарки ",
        places=5,
    )
    created = await giveaway.admin_create_giveaway(
        request=MagicMock(),
        req=custom,
        telegram_id=admin.telegram_id,
        session=session,
        init_data=None,
    )
    assert created["giveaway"]["places"] == 5
    assert created["giveaway"]["description"] == "Конкурс на подарки"

    with pytest.raises(ValidationError):
        giveaway.GiveawayCreateRequest(title="Ноль мест", places=0)
    with pytest.raises(ValidationError):
        giveaway.GiveawayCreateRequest(title="Слишком много мест", places=201)


async def test_admin_create_rejects_past_end_date(session):
    admin = await _user(session, 9007, is_admin=True)
    req = giveaway.GiveawayCreateRequest(
        title="Прошлое",
        ends_at=datetime.now(timezone.utc) - timedelta(minutes=1),
    )
    with pytest.raises(HTTPException) as excinfo:
        await giveaway.admin_create_giveaway(
            request=MagicMock(),
            req=req,
            telegram_id=admin.telegram_id,
            session=session,
            init_data=None,
        )
    assert excinfo.value.status_code == 400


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
