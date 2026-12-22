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
    connection = MagicMock()
    connection.id = "business_conn_1"

    # Мокаем telegram_bot.transfer_business_gift
    with patch("gift_vault.telegram_bot.transfer_business_gift", new=AsyncMock()):
        status = await gift_vault._deliver(
            session, withdrawal, "business", connection, recipient_id=123,
            recipient_username=None,
        )

    assert status == gift_vault.WITHDRAWAL_DELIVERED
    assert withdrawal.owned_gift_id == "owned_abc"
    assert vg.status == gift_vault.VAULT_DELIVERED


# ---------------------------------------------------------------------------
# Тесты sync_vault_stock

async def test_sync_vault_stock_upserts(session):
    """Синхронизация создаёт новые и обновляет существующие записи."""
    # Новых подарков в локальной БД нет; список всех VaultGift пуст.
    session.scalar.return_value = None
    all_result = MagicMock()
    all_result.all.return_value = []
    session.scalars.return_value = all_result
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
    uncertain_result = MagicMock()
    uncertain_result.all.return_value = []
    session.scalars.side_effect = [result, uncertain_result]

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
    uncertain_result = MagicMock()
    uncertain_result.all.return_value = []
    session.scalars.side_effect = [result, uncertain_result]

    with patch("gift_vault.backend", new=AsyncMock(return_value=("business", None))):
        with patch(
            "gift_vault._fetch_business_stock",
            new=AsyncMock(return_value=[]),
        ):
            result = await gift_vault.reconcile(session)

    assert result["fixed"] == 1
    assert vg.status == gift_vault.VAULT_AVAILABLE
    assert vg.inventory_id is None


# ---------------------------------------------------------------------------
# Регрессии: userbot-формат с живым Telethon-объектом "saved" не должен
# ронять _normalize_owned_gift (прод падал на json.dumps в raw_json).

def test_normalize_userbot_with_saved_object():
    import json as _json

    class FakeSaved:
        pass

    owned = {
        "kind": "unique",
        "gift": {"title": "Swiss Watch #42", "base_name": "Swiss Watch"},
        "owned_gift_id": "123",
        "next_transfer_date": 0,
        "transfer_star_count": 0,
        "msg_id": 123,
        "slug": "swisswatch-42",
        "saved": FakeSaved(),
    }
    norm = gift_vault._normalize_owned_gift(owned)
    assert norm is not None
    assert norm["base_name"] == "Swiss Watch"
    raw = _json.loads(norm["raw_json"])  # не должно падать
    assert "saved" not in raw


# ---------------------------------------------------------------------------
# Регрессии: предметы из очереди вывода залочены от апгрейда/продажи/крафта

async def test_locked_inventory_ids_from_withdrawals_and_reserved(session):
    session.scalars = AsyncMock(side_effect=[[5], [7]])
    locked = await gift_vault.locked_inventory_ids(session, [5, 7, 9])
    assert locked == {5, 7}


async def test_locked_inventory_ids_empty_input(session):
    assert await gift_vault.locked_inventory_ids(session, []) == set()
    session.scalars.assert_not_called()


# ---------------------------------------------------------------------------
# Отмена заявки игроком: только queued, резерв возвращается в банк

async def test_cancel_withdrawal_queued_releases_gift(session):
    wd = MagicMock()
    wd.status = gift_vault.WITHDRAWAL_QUEUED
    wd.vault_gift_id = 42
    session.scalar.return_value = wd
    vg = VaultGift(
        owned_gift_id="g1", kind="unique", base_name="Swiss Watch",
        status="reserved", inventory_id=100,
    )
    session.get.return_value = vg

    cancelled, error = await gift_vault.cancel_withdrawal(session, 1, user_id=10)
    assert error is None
    assert cancelled is wd
    assert wd.status == gift_vault.WITHDRAWAL_CANCELLED
    assert vg.status == gift_vault.VAULT_AVAILABLE
    assert vg.inventory_id is None


async def test_cancel_withdrawal_processing_rejected(session):
    wd = MagicMock()
    wd.status = gift_vault.WITHDRAWAL_PROCESSING
    wd.vault_gift_id = None
    session.scalar.return_value = wd

    cancelled, error = await gift_vault.cancel_withdrawal(session, 1, user_id=10)
    assert cancelled is wd
    assert error is not None
    assert wd.status == gift_vault.WITHDRAWAL_PROCESSING


async def test_cancel_withdrawal_not_found(session):
    session.scalar.return_value = None
    cancelled, error = await gift_vault.cancel_withdrawal(session, 404, user_id=10)
    assert cancelled is None
    assert error is None


# ---------------------------------------------------------------------------
# Регрессия: заявка, чей предмет исчез из инвентаря, отменяется сама
# и освобождает резерв вместо второй доставки

async def test_deliver_cancels_when_item_gone(session):
    wd = MagicMock()
    wd.vault_gift_id = 42
    wd.user_id = 1
    wd.gift_name = "Swiss Watch"
    wd.inventory_id = 100
    wd.attempts = 0
    vg = VaultGift(
        owned_gift_id="g1", kind="unique", base_name="Swiss Watch",
        can_be_transferred=True, transfer_star_count=0,
        next_transfer_date=None, status="reserved", inventory_id=100,
    )
    session.get.return_value = vg
    session.scalar.return_value = None  # предмета в инвентаре больше нет

    status = await gift_vault._deliver(
        session, wd, "userbot", None, recipient_id=123, recipient_username="player",
    )
    assert status == gift_vault.WITHDRAWAL_FAILED
    assert "не в инвентаре" in wd.detail
    assert vg.status == gift_vault.VAULT_AVAILABLE
    assert vg.inventory_id is None


# ---------------------------------------------------------------------------
# Уведомление игроку о результате вывода в бота

async def test_notify_result_delivered_sends_message():
    send = AsyncMock()
    with patch("gift_vault.telegram_bot.send_message", new=send):
        await gift_vault._notify_result(123, "Swiss Watch", gift_vault.WITHDRAWAL_DELIVERED, None)
    assert send.call_count == 1
    chat_id, text = send.call_args.args
    assert chat_id == 123
    assert "Swiss Watch" in text


async def test_notify_result_failed_includes_detail():
    send = AsyncMock()
    with patch("gift_vault.telegram_bot.send_message", new=send):
        await gift_vault._notify_result(
            123, "Swiss Watch", gift_vault.WITHDRAWAL_FAILED, "платная передача"
        )
    assert "платная передача" in send.call_args.args[1]


async def test_notify_result_queued_sends_nothing():
    send = AsyncMock()
    with patch("gift_vault.telegram_bot.send_message", new=send):
        await gift_vault._notify_result(123, "Swiss Watch", gift_vault.WITHDRAWAL_QUEUED, None)
    send.assert_not_called()


async def test_notify_result_swallows_send_errors():
    send = AsyncMock(side_effect=RuntimeError("bot down"))
    with patch("gift_vault.telegram_bot.send_message", new=send):
        # Не должно бросать: уведомление не роняет проход очереди.
        await gift_vault._notify_result(123, "Swiss Watch", gift_vault.WITHDRAWAL_DELIVERED, None)


# ---------------------------------------------------------------------------
# Алерты админам: троттлинг и детект мёртвой сессии

async def test_send_alert_throttles_same_key(monkeypatch):
    monkeypatch.setattr(gift_vault, "DIGEST_CHAT_IDS", {111})
    monkeypatch.setattr(gift_vault, "_alert_last_sent", {})
    send = AsyncMock()
    with patch("gift_vault.telegram_bot.send_message", new=send):
        assert await gift_vault._send_alert("session_dead", "текст") is True
        # Второй такой же алерт в пределах часа не уходит.
        assert await gift_vault._send_alert("session_dead", "текст") is False
        # Другой ключ — уходит.
        assert await gift_vault._send_alert("low_stars", "текст") is True
    assert send.call_count == 2


async def test_send_alert_fresh_host_small_monotonic(monkeypatch):
    # Регрессия CI: на свежем раннере monotonic() < окна троттлинга,
    # и сентинел 0.0 ложно считался «только что отправляли».
    monkeypatch.setattr(gift_vault, "DIGEST_CHAT_IDS", {111})
    monkeypatch.setattr(gift_vault, "_alert_last_sent", {})
    send = AsyncMock()
    with patch("gift_vault.telegram_bot.send_message", new=send), \
        patch.object(gift_vault.time, "monotonic", return_value=100.0):
        assert await gift_vault._send_alert("session_dead", "текст") is True
    assert send.call_count == 1


async def test_send_alert_no_recipients(monkeypatch):
    monkeypatch.setattr(gift_vault, "DIGEST_CHAT_IDS", set())
    monkeypatch.setattr(gift_vault, "_alert_last_sent", {})
    send = AsyncMock()
    with patch("gift_vault.telegram_bot.send_message", new=send):
        assert await gift_vault._send_alert("session_dead", "текст") is False
    send.assert_not_called()


async def test_check_alerts_detects_dead_session(session):
    # stuck=0, failed=0, pending=0, available=0 — проблем кроме сессии нет.
    session.scalar = AsyncMock(side_effect=[0, 0, 0, 0])
    send_alert = AsyncMock(return_value=True)
    with patch("gift_vault.backend", new=AsyncMock(return_value=(None, None))), \
        patch.object(gift_vault, "_send_alert", new=send_alert):
        sent = await gift_vault.check_vault_alerts(
            session,
            "The authorization key (session file) was used under two "
            "different IP addresses simultaneously",
        )
    assert sent.get("session_dead") is True
    assert send_alert.call_args.args[0] == "session_dead"


def test_worker_status_not_started(monkeypatch):
    monkeypatch.setattr(gift_vault, "_worker_task", None)
    monkeypatch.setattr(gift_vault, "_worker_last_pass", 0.0)
    status = gift_vault.worker_status()
    assert status["alive"] is False
    assert status["last_pass_seconds_ago"] is None


def test_worker_status_running(monkeypatch):
    task = MagicMock()
    task.done.return_value = False
    monkeypatch.setattr(gift_vault, "_worker_task", task)
    monkeypatch.setattr(
        gift_vault, "_worker_last_pass", gift_vault.time.monotonic() - 5
    )
    status = gift_vault.worker_status()
    assert status["alive"] is True
    assert 4.0 <= status["last_pass_seconds_ago"] <= 10.0


async def test_check_alerts_quiet_when_healthy(session):
    session.scalar = AsyncMock(side_effect=[0, 0, 0, 0])
    send_alert = AsyncMock(return_value=True)
    with patch("gift_vault.backend", new=AsyncMock(return_value=(None, None))), \
        patch.object(gift_vault, "_send_alert", new=send_alert):
        sent = await gift_vault.check_vault_alerts(session, None)
    assert sent == {}
    send_alert.assert_not_called()


async def test_worker_start_delay_before_first_pass(monkeypatch):
    import asyncio

    monkeypatch.setattr(gift_vault, "VAULT_WORKER_START_DELAY_SECONDS", 0.25)
    run_pass = AsyncMock()
    with patch.object(gift_vault, "run_pass", new=run_pass), \
        patch.object(gift_vault, "sync_vault_stock", new=AsyncMock(return_value={"error": ""})), \
        patch.object(gift_vault, "check_vault_alerts", new=AsyncMock()):
        await gift_vault.start_worker()
        try:
            await asyncio.sleep(0.05)
            run_pass.assert_not_called()
            await asyncio.sleep(0.35)
            assert run_pass.await_count >= 1
        finally:
            await gift_vault.stop_worker()


async def test_vault_status_includes_bank_stars(session):
    def exec_result(rows):
        result = MagicMock()
        result.all.return_value = rows
        return result

    session.execute = AsyncMock(
        side_effect=[exec_result([]) for _ in range(5)]
    )
    with patch("gift_vault.backend", new=AsyncMock(return_value=("userbot", None))), \
        patch.object(gift_vault.gift_userbot, "stock", new=AsyncMock(return_value=[])), \
        patch.object(
            gift_vault.gift_userbot, "stars_balance", new=AsyncMock(return_value=4242)
        ):
        status = await gift_vault.vault_status(session)
    assert status["bank_stars_balance"] == 4242
    assert status["gifts_in_bank"] == 0


async def test_vault_status_missing_gifts_shortfall(session):
    def exec_result(rows):
        result = MagicMock()
        result.all.return_value = rows
        return result

    session.execute = AsyncMock(
        side_effect=[
            exec_result([]),  # queue stats
            exec_result([]),  # vault gift counts
            exec_result([("Heart Locket", 2), ("Durov's Cap", 1)]),  # pending по названию
            exec_result([("Heart Locket", 5), ("Swiss Watch", 3)]),  # у игроков
            # available в банке: типографский апостроф и номер экземпляра
            # не должны мешать сопоставлению с заявкой «Durov's Cap».
            exec_result([("Durov’s Cap", "Durov’s Cap #42", 1)]),
        ]
    )
    with patch("gift_vault.backend", new=AsyncMock(return_value=("userbot", None))), \
        patch.object(gift_vault.gift_userbot, "stock", new=AsyncMock(return_value=[])), \
        patch.object(
            gift_vault.gift_userbot, "stars_balance", new=AsyncMock(return_value=None)
        ):
        status = await gift_vault.vault_status(session)

    assert status["missing_gifts"] == [
        {"name": "Heart Locket", "pending": 2, "available": 0, "shortfall": 2, "in_inventories": 5}
    ]


# ---------------------------------------------------------------------------
# Регрессии вывода: названия банка и каталога могут отличаться пунктуацией,
# номером экземпляра или регистром; обычные (regular) подарки не резервируем.

async def test_reserve_gift_matches_punctuation_and_number(session):
    vg = VaultGift(
        owned_gift_id="gift_cap",
        kind="unique",
        base_name="Durov’s Cap",
        title="Durov’s Cap #42",
        can_be_transferred=True,
        transfer_star_count=0,
        next_transfer_date=None,
        status="available",
    )
    result = MagicMock()
    result.all.return_value = [vg]
    session.scalars.return_value = result

    reserved = await gift_vault.reserve_gift(
        session, user_id=1, base_name="Durov's Cap"
    )

    assert reserved is vg
    assert vg.status == gift_vault.VAULT_RESERVED


async def test_reserve_gift_skips_regular_gifts(session):
    regular = VaultGift(
        owned_gift_id="regular_1",
        kind="regular",
        base_name="Plush Pepe",
        title="Plush Pepe",
        can_be_transferred=True,
        transfer_star_count=0,
        next_transfer_date=None,
        status="available",
    )
    result = MagicMock()
    result.all.return_value = [regular]
    session.scalars.return_value = result

    reserved = await gift_vault.reserve_gift(
        session, user_id=1, base_name="Plush Pepe"
    )

    assert reserved is None
    assert regular.status == gift_vault.VAULT_AVAILABLE


def test_matches_base_name_handles_hyphens_and_dashes():
    vg = VaultGift(base_name="Jack in the Box", title="Jack in the Box #7")
    assert gift_vault.matches_base_name(vg, "Jack-in-the-Box") is True
    assert gift_vault.matches_base_name(vg, "jack in the box #7") is True


def test_normalize_userbot_strips_trailing_number_from_base_name():
    owned = {
        "kind": "unique",
        "gift": {"title": "Plush Pepe #77", "base_name": "Plush Pepe #77"},
        "owned_gift_id": "777",
        "next_transfer_date": 0,
        "transfer_star_count": 0,
        "msg_id": 777,
        "slug": "plushpepe-77",
    }
    norm = gift_vault._normalize_owned_gift(owned)
    assert norm is not None
    assert norm["base_name"] == "Plush Pepe"
    assert norm["title"] == "Plush Pepe #77"


async def test_reserve_gift_two_phase_skips_taken_candidates(session):
    """Фаза 1 подбирает кандидатов без блокировки; фаза 2 (FOR UPDATE
    SKIP LOCKED) может не увидеть кандидата, занятого параллельным
    резервом — тогда резервируется следующий, а не «нет в банке»."""
    first = VaultGift(
        owned_gift_id="gift_1",
        kind="unique",
        base_name="Plush Pepe",
        can_be_transferred=True,
        transfer_star_count=0,
        next_transfer_date=None,
        status="available",
    )
    second = VaultGift(
        owned_gift_id="gift_2",
        kind="unique",
        base_name="Plush Pepe",
        can_be_transferred=True,
        transfer_star_count=0,
        next_transfer_date=None,
        status="available",
    )
    first.id, second.id = 1, 2

    phase1 = MagicMock()
    phase1.all.return_value = [first, second]
    # Параллельная транзакция уже держит gift_1 — SKIP LOCKED его не отдаст.
    phase2 = MagicMock()
    phase2.all.return_value = [second]
    session.scalars.side_effect = [phase1, phase2]

    reserved = await gift_vault.reserve_gift(
        session, user_id=1, base_name="Plush Pepe"
    )

    assert reserved is second
    assert second.status == gift_vault.VAULT_RESERVED
    assert first.status == gift_vault.VAULT_AVAILABLE


async def test_refresh_stock_if_stale_is_throttled(monkeypatch):
    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(gift_vault, "vault_configured", lambda: True)
    monkeypatch.setattr(gift_vault, "SessionLocal", FakeSession)
    monkeypatch.setattr(gift_vault, "_last_sync", 0.0)
    sync = AsyncMock(return_value={"synced": 1, "error": ""})
    monkeypatch.setattr(gift_vault, "sync_vault_stock", sync)

    first = await gift_vault.refresh_stock_if_stale(max_age_seconds=60)
    assert first == {"synced": 1, "error": ""}
    assert sync.await_count == 1

    # Повторный вызов сразу после синка не дёргает Telegram/БД.
    second = await gift_vault.refresh_stock_if_stale(max_age_seconds=60)
    assert second is None
    assert sync.await_count == 1

