"""Ракета: сервер отдаёт время для синхронизации часов, тикер двигает фазы."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import games


def test_round_state_dict_sync_fields():
    started = datetime.now(timezone.utc) - timedelta(seconds=2.5)
    round_ = MagicMock()
    round_.id = 7
    round_.status = "flying"
    round_.created_at = None
    round_.countdown_started_at = None
    round_.flying_started_at = started
    round_.crash_milli = 100000
    before_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

    state = games._round_state_dict(round_, None)

    assert state["status"] == "flying"
    assert 2.4 < state["elapsed"] < 3.5
    assert state["flying_started_at_ms"] == int(started.timestamp() * 1000)
    assert abs(state["server_time_ms"] - before_ms) < 5000


async def test_rocket_ticker_advances_state(monkeypatch):
    advance = AsyncMock()
    monkeypatch.setattr(games, "_advance_round_state_tx", advance)
    await games.start_rocket_ticker()
    try:
        await asyncio.sleep(0.1)
    finally:
        await games.stop_rocket_ticker()
    assert advance.await_count >= 1
