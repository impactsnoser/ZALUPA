"""Тесты админ-эндпоинтов промокодов (создание/удаление/сериализация)."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

import admin


@pytest.fixture
def session():
    s = AsyncMock()
    s.scalar = AsyncMock()
    s.scalars = AsyncMock()
    s.flush = AsyncMock()
    s.commit = AsyncMock()
    s.add = MagicMock()
    s.delete = AsyncMock()
    return s


@pytest.fixture(autouse=True)
def no_rate_limit(monkeypatch):
    monkeypatch.setattr(admin.limiter, "enabled", False)


def _fake_promo(**overrides):
    promo = MagicMock()
    promo.code = "OPEN"
    promo.amount_stars = 1000
    promo.uses_total = 10
    promo.uses_left = 4
    promo.expires_at = None
    promo.created_by = 111
    promo.created_at = datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc)
    for key, value in overrides.items():
        setattr(promo, key, value)
    return promo


def test_promo_dict_shape():
    data = admin._promo_dict(_fake_promo())
    assert data["code"] == "OPEN"
    assert data["used"] == 6
    assert data["uses_left"] == 4
    assert data["expires_at"] is None
    assert data["created_at"].startswith("2026-01-02T03:04")


async def test_create_promo_ok(session):
    session.scalar.return_value = None  # кода ещё нет
    req = admin.PromoCreateRequest(
        code=" open ", amount_stars=1000, uses_total=10, expires_in_hours=24
    )
    with patch.object(admin, "_load_admin", new=AsyncMock(return_value=None)):
        result = await admin.admin_create_promo(
            request=MagicMock(), telegram_id=111, req=req,
            session=session, init_data=None,
        )
    assert result["ok"] is True
    assert result["promo"]["code"] == "OPEN"
    assert result["promo"]["uses_left"] == 10
    assert result["promo"]["expires_at"] is not None
    session.commit.assert_awaited()


async def test_create_promo_duplicate_rejected(session):
    session.scalar.return_value = 5  # такой код уже существует
    req = admin.PromoCreateRequest(code="OPEN", amount_stars=1000, uses_total=10)
    with patch.object(admin, "_load_admin", new=AsyncMock(return_value=None)):
        with pytest.raises(HTTPException) as excinfo:
            await admin.admin_create_promo(
                request=MagicMock(), telegram_id=111, req=req,
                session=session, init_data=None,
            )
    assert excinfo.value.status_code == 409


async def test_delete_promo_ok(session):
    session.scalar.return_value = _fake_promo()
    with patch.object(admin, "_load_admin", new=AsyncMock(return_value=None)):
        result = await admin.admin_delete_promo(
            request=MagicMock(), telegram_id=111, code="open",
            session=session, init_data=None,
        )
    assert result == {"ok": True, "code": "OPEN", "used": 6, "uses_total": 10}
    session.delete.assert_awaited()
    session.commit.assert_awaited()


async def test_delete_promo_not_found(session):
    session.scalar.return_value = None
    with patch.object(admin, "_load_admin", new=AsyncMock(return_value=None)):
        with pytest.raises(HTTPException) as excinfo:
            await admin.admin_delete_promo(
                request=MagicMock(), telegram_id=111, code="NOPE",
                session=session, init_data=None,
            )
    assert excinfo.value.status_code == 404
