"""Апгрейд: ставка либо подарками, либо балансом — смешивать нельзя."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

import main


@pytest.fixture(autouse=True)
def no_rate_limit(monkeypatch):
    monkeypatch.setattr(main.limiter, "enabled", False)


def _request(payload: dict) -> MagicMock:
    request = MagicMock()
    request.headers = {"content-type": "application/json"}
    request.json = AsyncMock(return_value=payload)
    return request


async def test_upgrade_rejects_gifts_plus_balance():
    payload = {
        "telegram_id": 1,
        "inventory_ids": [10],
        "bet_stars": 500,
        "target_gift_id": 2,
    }
    with pytest.raises(HTTPException) as excinfo:
        await main.upgrade(
            request=_request(payload),
            user=MagicMock(telegram_id=1),
            session=AsyncMock(),
        )
    assert excinfo.value.status_code == 400
    assert "подарки и баланс" in excinfo.value.detail


async def test_upgrade_rejects_empty_stake():
    payload = {"telegram_id": 1, "target_gift_id": 2}
    with pytest.raises(HTTPException) as excinfo:
        await main.upgrade(
            request=_request(payload),
            user=MagicMock(telegram_id=1),
            session=AsyncMock(),
        )
    assert excinfo.value.status_code == 422
