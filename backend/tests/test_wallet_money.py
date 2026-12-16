"""Тесты денежных сценариев кошелька: идемпотентность платежей,
реферальный бонус и парсер промокод-команд.

Запуск: pytest (из папки backend, нужен pytest-asyncio с asyncio_mode=auto).
"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import wallet


@pytest.fixture
def session():
    s = AsyncMock()
    s.scalar = AsyncMock()
    s.scalars = AsyncMock()
    s.flush = AsyncMock()
    s.commit = AsyncMock()
    s.rollback = AsyncMock()
    s.get = AsyncMock()
    s.add = MagicMock()
    return s


# ---------------------------------------------------------------------------
# _credit_payment: уже оплаченный платёж повторно не зачисляется

async def test_credit_payment_skips_already_paid(session):
    payment = MagicMock()
    payment.status = "paid"
    result = await wallet._credit_payment(session, payment, external_id="ext-1")
    assert result is None
    session.scalar.assert_not_called()


async def test_notify_deposit_sends_deposit_and_referral():
    notify = AsyncMock()
    with patch.object(wallet.telegram_bot, "notify_user", new=notify):
        await wallet._notify_deposit(
            {"telegram_id": 555, "amount_stars": 250, "referral": (999, 25, "friend")}
        )
    assert notify.call_count == 2
    first_chat, first_text = notify.call_args_list[0].args
    assert first_chat == 555 and "250" in first_text
    second_chat, second_text = notify.call_args_list[1].args
    assert second_chat == 999 and "@friend" in second_text and "25" in second_text


async def test_notify_deposit_without_referral_sends_one():
    notify = AsyncMock()
    with patch.object(wallet.telegram_bot, "notify_user", new=notify):
        await wallet._notify_deposit(
            {"telegram_id": 555, "amount_stars": 250, "referral": None}
        )
    assert notify.call_count == 1


# ---------------------------------------------------------------------------
# _credit_referral: процент с пополнения, без пригласившего — ничего

async def test_credit_referral_pays_percent(session, monkeypatch):
    monkeypatch.setattr(wallet, "REFERRAL_PERCENT", 10)
    referrer = MagicMock()
    referrer.id = 2
    referrer.telegram_id = 999
    referrer.balance_stars = 0
    session.scalar.return_value = referrer

    user = MagicMock()
    user.id = 3
    user.referred_by = 2
    payment = MagicMock()
    payment.id = 77
    payment.amount_stars = 1000

    referral_info = await wallet._credit_referral(session, user, payment)

    assert referral_info[0] == 999
    assert referral_info[1] == 100
    assert referrer.balance_stars == 100
    tx = session.add.call_args.args[0]
    assert tx.kind == "referral"
    assert tx.amount == 100
    assert tx.reference == "payment:77"


async def test_credit_referral_without_referrer_is_noop(session, monkeypatch):
    monkeypatch.setattr(wallet, "REFERRAL_PERCENT", 10)
    user = MagicMock()
    user.referred_by = None
    payment = MagicMock()
    payment.amount_stars = 1000

    await wallet._credit_referral(session, user, payment)
    session.scalar.assert_not_called()
    session.add.assert_not_called()


async def test_credit_referral_zero_percent_is_noop(session, monkeypatch):
    monkeypatch.setattr(wallet, "REFERRAL_PERCENT", 0)
    user = MagicMock()
    user.referred_by = 2
    payment = MagicMock()
    payment.amount_stars = 1000

    await wallet._credit_referral(session, user, payment)
    session.scalar.assert_not_called()


# ---------------------------------------------------------------------------
# Парсер промокод-команд: слитный и пробельный форматы, суффикс @Bot

def test_parse_promo_command_fused():
    parsed = wallet._parse_promo_command("/add_promo_OPEN_24h_10000_10")
    assert parsed is not None
    code, uses, ton, duration = parsed
    assert code == "OPEN"
    assert uses == 10000
    assert ton == 10.0
    assert duration == timedelta(hours=24)


def test_parse_promo_command_spaced_with_bot_suffix():
    parsed = wallet._parse_promo_command("/add_promo@PresentKleinBot MY_CODE 7d 5 2.5")
    assert parsed is not None
    code, uses, ton, duration = parsed
    assert code == "MY_CODE"
    assert uses == 5
    assert ton == 2.5
    assert duration == timedelta(days=7)


def test_parse_promo_command_rejects_bad_duration():
    assert wallet._parse_promo_command("/add_promo_OPEN_24_100_10") is None


# ---------------------------------------------------------------------------
# Приветствие на /start

def test_welcome_text_plain_and_referred():
    plain = wallet._welcome_text("Иван", referred=False)
    assert "Иван" in plain
    assert "PresentKlein" in plain
    assert "пригласил друг" not in plain

    referred = wallet._welcome_text("", referred=True)
    assert "пригласил друг" in referred

    battle = wallet._welcome_text("", referred=False, battle_invite=True)
    assert "битву кейсов" in battle


def test_welcome_markup(monkeypatch):
    monkeypatch.setattr(wallet, "WEBAPP_URL", "https://example.com/app")
    markup = wallet._welcome_markup()
    assert markup["inline_keyboard"][0][0]["web_app"]["url"] == "https://example.com/app"
    monkeypatch.setattr(wallet, "WEBAPP_URL", "")
    assert wallet._welcome_markup() is None


async def test_send_welcome_uses_referral_state(session, monkeypatch):
    monkeypatch.setattr(wallet, "WEBAPP_URL", "https://example.com/app")
    user = MagicMock()
    user.referred_by = 42
    session.scalar.return_value = user
    sent = AsyncMock()
    with patch.object(wallet.telegram_bot, "send_message", new=sent):
        await wallet._send_welcome(session, 777, "Иван")
    assert sent.call_count == 1
    chat_id, text = sent.call_args.args
    assert chat_id == 777
    assert "пригласил друг" in text
    assert sent.call_args.kwargs["reply_markup"] is not None


# ---------------------------------------------------------------------------
# Зимний ивент: снежинки и обмен

def test_winter_status_shape():
    user = MagicMock()
    user.snowflakes = 42
    status = wallet._winter_status(user)
    assert status["snowflakes"] == 42
    assert status["rate_stars_per_flake"] == wallet.WINTER_STARS_PER_FLAKE
    assert status["min_exchange"] == wallet.WINTER_MIN_EXCHANGE


def test_award_snowflake_increments():
    import games as games_module

    user = MagicMock()
    user.snowflakes = None
    games_module._award_snowflake(user)
    assert user.snowflakes == 1
    games_module._award_snowflake(user, 4)
    assert user.snowflakes == 5


async def test_winter_exchange_below_min_rejected(monkeypatch):
    monkeypatch.setattr(wallet.limiter, "enabled", False)
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as excinfo:
        await wallet.winter_exchange(
            request=MagicMock(),
            req=wallet.WinterExchangeRequest(telegram_id=111, snowflakes=5),
            user=MagicMock(telegram_id=111),
            session=AsyncMock(),
        )
    assert excinfo.value.status_code == 400


async def test_winter_exchange_insufficient_flakes(monkeypatch):
    monkeypatch.setattr(wallet.limiter, "enabled", False)
    from fastapi import HTTPException

    user = MagicMock()
    user.telegram_id = 111
    user.snowflakes = 5
    session = AsyncMock()
    cm = MagicMock()
    cm.__aenter__ = AsyncMock()
    cm.__aexit__ = AsyncMock(return_value=False)
    session.begin = MagicMock(return_value=cm)
    with patch.object(
        wallet, "_user_by_telegram_id", new=AsyncMock(return_value=user)
    ):
        with pytest.raises(HTTPException) as excinfo:
            await wallet.winter_exchange(
                request=MagicMock(),
                req=wallet.WinterExchangeRequest(telegram_id=111, snowflakes=20),
                user=user,
                session=session,
            )
    assert excinfo.value.status_code == 400


def test_parse_promo_duration_bounds():
    assert wallet._parse_promo_duration("24h") == timedelta(hours=24)
    assert wallet._parse_promo_duration("7d") == timedelta(days=7)
    assert wallet._parse_promo_duration("0h") is None
    assert wallet._parse_promo_duration("999d") is None
    assert wallet._parse_promo_duration("24x") is None
