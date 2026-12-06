"""Тесты для gift_vault: резерв, релиз, реконциляция.

Запуск:  pytest backend/tests/test_gift_vault.py
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select

from database import VaultGift
import gift_vault


# ---------------------------------------------------------------------------
# Фикстуры

@pytest.fixture
def session():
    """AsyncSession мок с необходимыми методами."""
    s = AsyncMock()
    s.scalar = AsyncMock()
    s.scalars = AsyncMock()
    s.execute = AsyncMock()
    s.flush = AsyncMock()
    s.commit = AsyncMock()
    s.rollback = AsyncMock()
    s.get = AsyncMock()
    s.add = MagicMock()
    s.delete = MagicMock()
    return s


# ---------------------------------------------------------------------------
# Тесты reserve_gift

async def test_reserve_gift_finds_available(session):
    """Резервирует первый подходящий available-подарок."""
    now = datetime.now(timezone.utc)
    vg = VaultGift(
        owned_gift_id="gift_123",
        kind="unique",
        base_name="Plush Pepe",
        title="Plush Pepe #1",
        can_be_transferred=True,
        transfer_star_count=0,
        next_transfer_date=None,
        status="available",
    )
    result = MagicMock()
    result.all.return_value = [vg]
    session.scalars.return_value = result

    reserved = await gift_vault.reserve_gift(session, user_id=1, base_name="Plush Pepe")
    assert reserved is vg
    assert vg.status == gift_vault.VAULT_RESERVED
    assert vg.reserved_at is not None


async def test_reserve_gift_skips_not_transferable(session):
    """Пропускает подарки без can_be_transferred."""
    vg = VaultGift(
        owned_gift_id="gift_123",
        kind="unique",
        base_name="Plush Pepe",
        can_be_transferred=False,
        transfer_star_count=0,
        next_transfer_date=None,
        status="available",
    )
    result = MagicMock()
    result.all.return_value = [vg]
    session.scalars.return_value = result

    reserved = await gift_vault.reserve_gift(session, user_id=1, base_name="Plush Pepe")
    assert reserved is None


async def test_reserve_gift_skips_future_transfer_date(session):
    """Пропускает подарки с next_transfer_date в будущем."""
    future = datetime.now(timezone.utc) + timedelta(days=7)
    vg = VaultGift(
        owned_gift_id="gift_123",
        kind="unique",
        base_name="Plush Pepe",
        can_be_transferred=True,
        transfer_star_count=0,
        next_transfer_date=future,
        status="available",
    )
    result = MagicMock()
    result.all.return_value = [vg]
    session.scalars.return_value = result

    reserved = await gift_vault.reserve_gift(session, user_id=1, base_name="Plush Pepe")
    assert reserved is None


async def test_reserve_gift_skips_star_cost_over_limit(session):
    """Пропускает подарки, передача которых стоит больше лимита."""
    vg = VaultGift(
        owned_gift_id="gift_123",
        kind="unique",
        base_name="Plush Pepe",
        can_be_transferred=True,
        transfer_star_count=50,
        next_transfer_date=None,
        status="available",
    )
    result = MagicMock()
    result.all.return_value = [vg]
    session.scalars.return_value = result

    # Лимит 0 по умолчанию — любой transfer_star_count > 0 пропускается
    reserved = await gift_vault.reserve_gift(session, user_id=1, base_name="Plush Pepe")
    assert reserved is None


async def test_reserve_gift_none_available(session):
    """Возвращает None если нет подходящих подарков."""
    result = MagicMock()
    result.all.return_value = []
    session.scalars.return_value = result

    reserved = await gift_vault.reserve_gift(session, user_id=1, base_name="Nonexistent")
    assert reserved is None


# ---------------------------------------------------------------------------
# Тесты _matches_base_name

def test_matches_base_name_exact():
    vg = VaultGift(base_name="Plush Pepe")
    assert gift_vault._matches_base_name(vg, "plush pepe") is True


def test_matches_base_name_slug():
    vg = VaultGift(base_name="Plush Pepe")
    assert gift_vault._matches_base_name(vg, "plushpepe") is True


def test_matches_base_name_title():
    vg = VaultGift(base_name="plush pepe", title="Plush Pepe #42")
    assert gift_vault._matches_base_name(vg, "plush pepe #42") is True


def test_matches_base_name_no_match():
    vg = VaultGift(base_name="Plush Pepe")
    assert gift_vault._matches_base_name(vg, "Heart Locket") is False


# ---------------------------------------------------------------------------
# Тесты normalize

def test_normalize_bot_api_unique():
    owned = {
        "type": "unique",
        "owned_gift_id": "owned_456",
        "gift": {
            "base_name": "Plush Pepe",
            "name": "Plush Pepe #1",
            "star_count": 100,
        },
        "can_be_transferred": True,
        "transfer_star_count": 0,
        "next_transfer_date": None,
    }
    norm = gift_vault._normalize_owned_gift(owned)
    assert norm is not None
    assert norm["owned_gift_id"] == "owned_456"
    assert norm["kind"] == "unique"
    assert norm["base_name"] == "Plush Pepe"
    assert norm["title"] == "Plush Pepe #1"
    assert norm["can_be_transferred"] is True


def test_normalize_bot_api_regular():
    owned = {
        "type": "regular",
        "owned_gift_id": "owned_789",
        "gift": {
            "title": "Мишка",
            "star_count": 15,
        },
        "can_be_transferred": False,
    }
    norm = gift_vault._normalize_owned_gift(owned)
    assert norm is not None
    assert norm["kind"] == "regular"
    assert norm["base_name"] == "Мишка"
    assert norm["can_be_transferred"] is False


def test_normalize_no_owned_gift_id():
    owned = {"type": "unique", "gift": {"base_name": "Test"}}
    assert gift_vault._normalize_owned_gift(owned) is None


# ---------------------------------------------------------------------------
# Тесты backoff

def test_backoff_grows():
    assert gift_vault._backoff(1) == 30
    assert gift_vault._backoff(2) == 60
    assert gift_vault._backoff(30) == gift_vault.MAX_BACKOFF_SECONDS


# ---------------------------------------------------------------------------
# Тесты enqueue идемпотентности

async def test_enqueue_creates_new(session):
    """Создаёт новую заявку если её нет."""
    item = MagicMock(id=1)
    session.scalar.return_value = None

    w = await gift_vault.enqueue(session, item, user_id=1, gift_name="Test")
    assert w.status == gift_vault.WITHDRAWAL_QUEUED
    assert w.inventory_id == 1
    session.add.assert_called()


async def test_enqueue_idempotent_delivered(session):
    """Не пересоздаёт доставленную заявку."""
    item = MagicMock(id=1)
    existing = MagicMock(status=gift_vault.WITHDRAWAL_DELIVERED)
    session.scalar.return_value = existing

    w = await gift_vault.enqueue(session, item, user_id=1, gift_name="Test")
    assert w is existing
    assert w.status == gift_vault.WITHDRAWAL_DELIVERED


# ---------------------------------------------------------------------------
# Тесты release_gift

async def test_release_gift_returns_to_available(session):
    vg = VaultGift(status="reserved", inventory_id=5)
    await gift_vault.release_gift(session, vg)
    assert vg.status == gift_vault.VAULT_AVAILABLE
    assert vg.inventory_id is None


# ---------------------------------------------------------------------------
# Тесты get_reserved_for_item

async def test_get_reserved_for_item(session):
    vg = VaultGift(status="reserved", inventory_id=10)
    session.scalar.return_value = vg

    result = await gift_vault.get_reserved_for_item(session, 10)
    assert result is vg


# ---------------------------------------------------------------------------
# Тесты _deliver с конкретным owned_gift_id

async def test_deliver_uses_vault_gift(session):
    """_deliver использует owned_gift_id из VaultGift, а не ищет по имени."""
    withdrawal = MagicMock()
    withdrawal.vault_gift_id = 42
    withdrawal.user_id = 1
    withdrawal.gift_name = "Plush Pepe"
    withdrawal.inventory_id = 100
    withdrawal.attempts = 0
    withdrawal.status = gift_vault.WITHDRAWAL_QUEUED

    vg = VaultGift(
        owned_gift_id="owned_abc",
        kind="unique",
        base_name="Plush Pepe",
        can_be_transferred=True,
        transfer_star_count=0,
        next_transfer_date=None,
        status="reserved",
    )
    session.get.return_value = vg

    # Мокаем telegram_bot.transfer_business_gift
    with patch("gift_vault.telegram_bot.transfer_business_gift", new=AsyncMock()):
        status = await gift_vault._deliver(
            session, withdrawal, "business", None, recipient_id=123,
            recipient_username=None,
        )

    assert status == gift_vault.WITHDRAWAL_DELIVERED
    assert withdrawal.owned_gift_id == "owned_abc"
    assert vg.status == gift_vault.VAULT_DELIVERED


# ---------------------------------------------------------------------------
# Тесты sync_vault_stock

async def test_sync_vault_stock_upserts(session):
    """Синхронизация создаёт новые и обновляет существующие записи."""
    # Мокаем backend
    with patch("gift_vault.backend", new=AsyncMock(return_value=("business", None))):
        with patch(
            "gift_vault._fetch_business_stock",
            new=AsyncMock(return_value=[
                {
                    "type": "unique",
                    "owned_gift_id": "g1",
                    "gift": {"base_name": "Plush Pepe", "name": "Plush Pepe #1", "star_count": 100},
                    "can_be_transferred": True,
                    "transfer_star_count": 0,
                    "next_transfer_date": None,
                },
            ])
        ):
            result = await gift_vault.sync_vault_stock(session)

    assert result["synced"] == 1
    assert result["error"] == ""
    session.add.assert_called()
    session.commit.assert_called()


# ---------------------------------------------------------------------------
# Тесты reconcile

async def test_reconcile_marks_delivered_when_gift_gone(session):
    """Если reserved-подарок пропал из банка и инвентаря нет → delivered."""
    vg = VaultGift(
        owned_gift_id="g1",
        status="reserved",
        inventory_id=None,
    )
    result = MagicMock()
    result.all.return_value = [vg]
    session.scalars.return_value = result

    with patch("gift_vault.backend", new=AsyncMock(return_value=("business", None))):
        with patch(
            "gift_vault._fetch_business_stock",
            new=AsyncMock(return_value=[]),
        ):
            result = await gift_vault.reconcile(session)

    assert result["fixed"] == 1
    assert vg.status == gift_vault.VAULT_DELIVERED


async def test_reconcile_frees_reserved_when_gift_gone_with_inventory(session):
    """Если reserved-подарок пропал из банка, но инвентарь есть → available."""
    vg = VaultGift(
        owned_gift_id="g1",
        status="reserved",
        inventory_id=99,
    )
    result = MagicMock()
    result.all.return_value = [vg]
    session.scalars.return_value = result

    with patch("gift_vault.backend", new=AsyncMock(return_value=("business", None))):
        with patch(
            "gift_vault._fetch_business_stock",
            new=AsyncMock(return_value=[]),
        ):
            result = await gift_vault.reconcile(session)

    assert result["fixed"] == 1
    assert vg.status == gift_vault.VAULT_AVAILABLE
    assert vg.inventory_id is None

