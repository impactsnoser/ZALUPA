"""Рематч битвы: новая комната после завершённой, DM сопернику."""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from unittest.mock import AsyncMock, MagicMock, patch

import games
from database import CaseBattle


@pytest.fixture(autouse=True)
def no_rate_limit(monkeypatch):
    monkeypatch.setattr(games.limiter, "enabled", False)


def _session_with_original(original, scalar_side_effect):
    session = AsyncMock()
    cm = MagicMock()
    cm.__aenter__ = AsyncMock()
    cm.__aexit__ = AsyncMock(return_value=False)
    session.begin = MagicMock(return_value=cm)
    session.scalar = AsyncMock(side_effect=scalar_side_effect)
    session.get = AsyncMock()
    session.add = MagicMock()
    session.flush = AsyncMock()
    return session


def _original(status="completed"):
    original = MagicMock()
    original.id = "oldroom1"
    original.status = status
    original.creator_id = 1
    original.opponent_id = 2
    original.case_id = "start"
    original.bet_stars = 100
    return original


async def test_rematch_creates_new_room_and_notifies_opponent():
    user = MagicMock()
    user.id = 1
    user.telegram_id = 111
    user.username = "creator"
    user.balance_stars = 1000

    opponent = MagicMock()
    opponent.telegram_id = 222

    # scalar: сначала наш юзер (lock), потом проверка pending-комнаты.
    session = _session_with_original(_original(), [user, None])
    session.scalar = AsyncMock(side_effect=[_original(), user, None])
    session.get = AsyncMock(return_value=opponent)
    notify = AsyncMock()

    with patch.object(games, "_battle_view", new=AsyncMock(return_value={"battle_id": "new"})) as view, \
        patch.object(games.telegram_bot, "notify_user", new=notify):
        result = await games.rematch_battle(
            request=MagicMock(), battle_id="oldroom1", user=user, session=session
        )

    assert result == {"battle_id": "new"}
    assert user.balance_stars == 900
    created = session.add.call_args.args[0]
    assert isinstance(created, CaseBattle)
    assert created.creator_id == 1
    assert created.case_id == "start"
    assert created.bet_stars == 100
    assert created.status == "waiting"
    assert notify.call_count == 1
    assert notify.call_args.args[0] == 222
    assert "Старт" in notify.call_args.args[1]


async def test_rematch_rejects_unfinished_battle():
    user = MagicMock()
    user.id = 1
    user.telegram_id = 111
    unfinished = _original(status="waiting")
    session = _session_with_original(unfinished, [unfinished])

    with pytest.raises(HTTPException) as excinfo:
        await games.rematch_battle(
            request=MagicMock(), battle_id="oldroom1", user=user, session=session
        )
    assert excinfo.value.status_code == 409


async def test_rematch_rejects_non_participant():
    user = MagicMock()
    user.id = 99
    user.telegram_id = 999
    session = _session_with_original(_original(), [_original()])

    with pytest.raises(HTTPException) as excinfo:
        await games.rematch_battle(
            request=MagicMock(), battle_id="oldroom1", user=user, session=session
        )
    assert excinfo.value.status_code == 403
