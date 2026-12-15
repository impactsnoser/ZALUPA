"""Bulk-open кейсов: гарды бесплатного кейса, баланса и количества."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

import games


@pytest.fixture(autouse=True)
def no_rate_limit(monkeypatch):
    monkeypatch.setattr(games.limiter, "enabled", False)


async def test_bulk_rejects_free_case():
    user = MagicMock()
    user.telegram_id = 111
    with pytest.raises(HTTPException) as excinfo:
        await games.open_cases_many(
            request=MagicMock(),
            req=games.CaseOpenManyRequest(case_id="daily", count=3),
            user=user,
            session=AsyncMock(),
        )
    assert excinfo.value.status_code == 400
    assert "по одному" in excinfo.value.detail


async def test_bulk_rejects_insufficient_total_balance():
    user = MagicMock()
    user.telegram_id = 111
    user.balance_stars = 50  # кейс ×10 за 1 TON стоит 1000 stars
    with patch.object(
        games, "_user_by_telegram_id", new=AsyncMock(return_value=user)
    ):
        with pytest.raises(HTTPException) as excinfo:
            await games.open_cases_many(
                request=MagicMock(),
                req=games.CaseOpenManyRequest(case_id="start", count=10),
                user=user,
                session=AsyncMock(),
            )
    assert excinfo.value.status_code == 400
    assert "Недостаточно средств" in excinfo.value.detail


def test_bulk_count_bounds():
    with pytest.raises(ValidationError):
        games.CaseOpenManyRequest(case_id="start", count=11)
    with pytest.raises(ValidationError):
        games.CaseOpenManyRequest(case_id="start", count=1)
