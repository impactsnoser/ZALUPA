"""Единый кошелёк: баланс, пополнение Stars/TON, история операций.

Внутренняя валюта — звёзды (целые числа). TON — это второй способ
пополнения и альтернативное отображение того же баланса по курсу
STARS_PER_TON. Благодаря этому баланс один, а не два независимых.
"""

from __future__ import annotations

import base64
import hmac
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import giveaway
import telegram_bot
from cases_data import CASES
from config import (
    ADMIN_IDS,
    MAX_STARS_DEPOSIT,
    MAX_TON_DEPOSIT,
    MIN_STARS_DEPOSIT,
    MIN_TON_DEPOSIT,
    PUBLIC_BASE_URL,
    REFERRAL_PERCENT,
    STARS_PER_TON,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_WEBHOOK_DISABLED,
    TELEGRAM_WEBHOOK_SECRET,
    TELEGRAM_VAULT_OWNER_ID,
    TONCENTER_API_KEY,
    TONCENTER_BASE,
    TON_DEPOSIT_ADDRESS,
    TON_DEPOSIT_TTL_SECONDS,
    WEBAPP_URL,
)
from database import (
    LiveWin,
    Payment,
    PromoActivation,
    PromoCode,
    TelegramBusinessConnection,
    User,
    WalletTransaction,
    get_session,
)
from telegram_auth import get_init_data, verify_telegram_id, get_user

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api")

# Rate limiter для критических эндпоинтов (по IP)
limiter = Limiter(key_func=get_remote_address)

WEBHOOK_PATH = "/telegram/webhook"

# Кэш кошелька отключён: баланс и история должны читаться из БД, чтобы
# ответ не содержал устаревшие данные и чужие снимки после смены сессии.
_wallet_cache: dict[int, tuple[dict, float]] = {}
_WALLET_CACHE_TTL = 0.0


def _require_admin(user: User) -> None:
    """Защита ручного начисления/списания: только админы.

    Эти эндпоинты остались от клиентских игр и не используются фронтендом.
    Без проверки любой авторизованный игрок мог начислить себе баланс.
    """

    if not (bool(user.is_admin) or int(user.telegram_id) in ADMIN_IDS):
        raise HTTPException(status_code=403, detail="Доступно только администраторам")


def _cache_invalidate(user_id: int) -> None:
    _wallet_cache.pop(user_id, None)


def _cache_get(user_id: int) -> dict | None:
    return None


def _cache_set(user_id: int, wallet: dict) -> None:
    return None


def _cache_clear_all() -> None:
    """Полная очистка кэша кошельков (сброс данных перед релизом).

    TTL всего 2 секунды, но при массовом удалении пользователей проще
    выкинуть кэш целиком, чем полагаться на самоочистку.
    """
    _wallet_cache.clear()


# ---------------------------------------------------------------- модели API


class StarsDepositRequest(BaseModel):
    telegram_id: int
    stars: int = Field(ge=MIN_STARS_DEPOSIT, le=MAX_STARS_DEPOSIT)


class TonDepositRequest(BaseModel):
    telegram_id: int
    ton: float = Field(ge=MIN_TON_DEPOSIT, le=MAX_TON_DEPOSIT)


class TonCheckRequest(BaseModel):
    telegram_id: int
    payment_id: int


class TonConnectDepositRequest(BaseModel):
    telegram_id: int
    amount: float = Field(ge=MIN_TON_DEPOSIT, le=MAX_TON_DEPOSIT)


class SpendRequest(BaseModel):
    telegram_id: int
    amount_stars: int = Field(ge=1, le=10_000_000)
    label: str = Field(default="Игра", max_length=120)


class CreditRequest(BaseModel):
    telegram_id: int
    amount_stars: int = Field(ge=1, le=10_000_000)
    label: str = Field(default="Выигрыш", max_length=120)


class PromoActivateRequest(BaseModel):
    telegram_id: int
    code: str = Field(min_length=2, max_length=64)


# ---------------------------------------------------------------- помощники


def stars_to_ton(stars: int) -> float:
    return round(stars / STARS_PER_TON, 2)


def _tx_dict(tx: WalletTransaction) -> dict:
    return {
        "id": tx.id,
        "amount_stars": tx.amount,
        "amount_ton": round(tx.amount / STARS_PER_TON, 2),
        "kind": tx.kind,
        "label": tx.label,
        "balance_after": tx.balance_after,
        "created_at": tx.created_at,
    }


async def _user_by_telegram_id(
    session: AsyncSession, telegram_id: int, *, lock: bool = False
) -> User:
    statement = select(User).where(User.telegram_id == telegram_id)
    if lock:
        statement = statement.with_for_update()
    user = await session.scalar(statement)
    if user is None:
        raise HTTPException(
            status_code=404,
            detail="Пользователь не найден. Откройте приложение заново.",
        )
    return user


def _add_transaction(
    session: AsyncSession,
    user: User,
    *,
    amount: int,
    kind: str,
    label: str | None,
    reference: str | None = None,
) -> None:
    session.add(
        WalletTransaction(
            user_id=user.id,
            amount=amount,
            kind=kind,
            label=label,
            reference=reference,
            balance_after=user.balance_stars,
        )
    )


async def _credit_referral(
    session: AsyncSession, user: User, payment: Payment
) -> tuple[int, int, str | None] | None:
    """Начисляет пригласившему процент с пополнения друга.

    Вызывается только из `_credit_payment`, который сам гарантирует
    однократное зачисление платежа — отдельная защита не нужна.
    Возвращает (telegram_id пригласившего, бонус, username друга) для DM
    уведомления после коммита или None, если бонуса не было.
    """
    if not user.referred_by or REFERRAL_PERCENT <= 0:
        return None

    bonus = payment.amount_stars * REFERRAL_PERCENT // 100
    if bonus <= 0:
        return None

    referrer = await session.scalar(
        select(User).where(User.id == user.referred_by).with_for_update()
    )
    if referrer is None or referrer.id == user.id:
        return None

    referrer.balance_stars += bonus
    _add_transaction(
        session,
        referrer,
        amount=bonus,
        kind="referral",
        label=f"Реферальный бонус: {REFERRAL_PERCENT}% с пополнения друга",
        reference=f"payment:{payment.id}",
    )
    _cache_invalidate(referrer.telegram_id)
    return int(referrer.telegram_id), int(bonus), user.username or None


async def _notify_deposit(info: dict) -> None:
    """DM о зачислении депозита (+ реферальный бонус пригласившему).

    Вызывать только ПОСЛЕ коммита транзакции начисления.
    """
    await telegram_bot.notify_user(
        int(info["telegram_id"]),
        f"💎 Пополнение зачислено: +{info['amount_stars']} ⭐\n"
        "Баланс уже обновлён в приложении.",
    )
    referral = info.get("referral")
    if referral:
        ref_tid, bonus, friend_username = referral
        who = f"@{friend_username}" if friend_username else "ваш друг"
        await telegram_bot.notify_user(
            int(ref_tid),
            f"👥 Реферальный бонус: +{bonus} ⭐ с пополнения {who}.",
        )


async def _credit_payment(
    session: AsyncSession, payment: Payment, external_id: str | None
) -> dict | None:
    """Зачисляет оплаченный счёт ровно один раз.

    Возвращает данные для DM-уведомления после коммита или None,
    если платёж уже был зачислен / пользователь не найден.
    """
    if payment.status == "paid":
        return None

    user = await session.scalar(
        select(User).where(User.id == payment.user_id).with_for_update()
    )
    if user is None:
        log.error("Платёж %s: пользователь %s не найден", payment.id, payment.user_id)
        return None

    # Важно до записи текущего пополнения: это первое действие друга?
    prior_activity = await giveaway.has_prior_activity(session, user.id)

    user.balance_stars += payment.amount_stars
    payment.status = "paid"
    payment.paid_at = datetime.now(timezone.utc)
    if external_id:
        payment.external_id = external_id

    label = (
        f"Пополнение Telegram Stars: {payment.amount_stars} ⭐"
        if payment.provider == "stars"
        else f"Пополнение TON: {payment.amount_native / 1_000_000_000:g} ◆"
    )
    _add_transaction(
        session,
        user,
        amount=payment.amount_stars,
        kind=f"deposit_{payment.provider}",
        label=label,
        reference=payment.payload,
    )
    if not prior_activity:
        await giveaway.record_friend_activity(session, user)
    await giveaway.record_deposit_activity(session, user, payment)
    referral_info = await _credit_referral(session, user, payment)
    _cache_invalidate(user.telegram_id)
    return {
        "telegram_id": int(user.telegram_id),
        "amount_stars": int(payment.amount_stars),
        "referral": referral_info,
    }


def _is_expired(payment: Payment) -> bool:
    created = payment.created_at
    if created is None:
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - created > timedelta(seconds=TON_DEPOSIT_TTL_SECONDS)


def _decode_comment(value: str) -> str:
    """TON-комментарии в toncenter бывают base64-строкой."""
    text = value.strip()
    if not text:
        return ""
    try:
        decoded = base64.b64decode(text, validate=True).decode("utf-8")
        if decoded.isprintable():
            return decoded.strip()
    except (ValueError, UnicodeDecodeError):
        pass
    return text


def _message_comment(message: dict) -> str:
    for key in ("message", "text"):
        value = message.get(key)
        if isinstance(value, str) and value.strip():
            return _decode_comment(value)
    msg_data = message.get("msg_data") or {}
    value = msg_data.get("text")
    if isinstance(value, str):
        return _decode_comment(value)
    return ""


async def _ensure_same_user(user: User, telegram_id: int) -> None:
    """Тело запроса не должно подменять владельца сессии."""
    try:
        requested = int(telegram_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Некорректный telegram_id") from None
    if requested != int(user.telegram_id):
        raise HTTPException(
            status_code=403, detail="telegram_id не совпадает с авторизованным пользователем"
        )


def _validate_invoice_link(link: str | None) -> str:
    value = (link or "").strip()
    allowed_prefixes = ("https://t.me/", "https://telegram.me/")
    if (
        len(value) > 2048
        or not value.startswith(allowed_prefixes)
        or any(ch.isspace() or ord(ch) < 0x20 for ch in value)
    ):
        raise HTTPException(status_code=502, detail="Некорректная ссылка на оплату")
    return value


async def _find_ton_transfer(
    address: str, comment: str, min_nano: int, created_ts: int
) -> dict | None:
    params: dict = {"address": address, "limit": 50}
    headers = {"Accept": "application/json"}
    # Ключ передаём только в заголовке: query-параметры попадают в логи.
    if TONCENTER_API_KEY:
        headers["X-API-Key"] = TONCENTER_API_KEY

    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(
                f"{TONCENTER_BASE}/getTransactions", params=params, headers=headers
            )
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.error("toncenter: %s", exc)
        raise HTTPException(
            status_code=502, detail="Не удалось проверить блокчейн TON. Попробуйте позже."
        ) from exc

    if not payload.get("ok"):
        error = payload.get("error") or payload.get("result") or "неизвестная ошибка"
        log.error("toncenter: %s", error)
        raise HTTPException(status_code=502, detail=f"TON API: {error}")

    for tx in payload.get("result") or []:
        in_msg = tx.get("in_msg") or {}
        if not in_msg:
            continue

        tx_comment = _message_comment(in_msg)
        if tx_comment != comment:
            continue

        try:
            value = int(str(in_msg.get("value", "0")))
        except ValueError:
            continue
        if value < int(min_nano * 0.99):
            continue

        try:
            utime = int(tx.get("utime") or 0)
        except (TypeError, ValueError):
            utime = 0
        if utime and utime < created_ts - 300:
            continue

        tx_hash = (tx.get("transaction_id") or {}).get("hash")
        return {"hash": str(tx_hash) if tx_hash else None, "value": value}

    return None


# ---------------------------------------------------------------- баланс


@router.get("/wallet/{telegram_id}")
@limiter.limit("120/minute")
async def get_wallet(
    request: Request,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):

    # Кэш: отдаём из памяти, если свежее 2 сек
    cached = _cache_get(user.id)
    if cached:
        return cached

    transactions = (
        await session.scalars(
            select(WalletTransaction)
            .where(WalletTransaction.user_id == user.id)
            .order_by(WalletTransaction.id.desc())
            .limit(25)
        )
    ).all()
    activity_count = await session.scalar(
        select(func.count(WalletTransaction.id)).where(
            WalletTransaction.user_id == user.id,
            WalletTransaction.amount < 0,
        )
    )

    # Лучший дроп за всё время: максимальный выигрыш из ленты побед.
    best_win = await session.scalar(
        select(LiveWin)
        .where(LiveWin.telegram_id == user.id, LiveWin.value_stars > 0)
        .order_by(LiveWin.value_stars.desc(), LiveWin.id.desc())
        .limit(1)
    )
    best_drop = (
        {
            "name": best_win.item_name,
            "value_stars": best_win.value_stars,
            "value_ton": round(best_win.value_stars / STARS_PER_TON, 2),
            "image_url": best_win.image_url,
            "emoji": best_win.emoji,
            "kind": best_win.kind,
        }
        if best_win
        else None
    )

    # Любимый кейс: чаще всего открытый. Старые записи хранят название
    # кейса в label, поэтому группируем по нему и сопоставляем с каталогом.
    case_row = (
        await session.execute(
            select(
                WalletTransaction.label,
                func.count(WalletTransaction.id).label("opens"),
            )
            .where(
                WalletTransaction.user_id == user.id,
                WalletTransaction.kind == "case_bet",
                WalletTransaction.label.is_not(None),
            )
            .group_by(WalletTransaction.label)
            .order_by(
                func.count(WalletTransaction.id).desc(),
                func.max(WalletTransaction.id).desc(),
            )
            .limit(1)
        )
    ).first()

    favorite_case = None
    if case_row and case_row.label:
        title = case_row.label
        if "«" in title and "»" in title:
            title = title.split("«", 1)[1].rsplit("»", 1)[0]
        case = next((c for c in CASES if c["title"] == title), None)
        if case:
            favorite_case = {
                "id": case["id"],
                "title": case["title"],
                "box": case["box"],
                "price": case["price"],
                "opens": int(case_row.opens),
            }

    result = {
        "telegram_id": user.telegram_id,
        "balance_stars": user.balance_stars,
        "balance_ton": stars_to_ton(user.balance_stars),
        "stars_per_ton": STARS_PER_TON,
        "ton_deposit_enabled": bool(TON_DEPOSIT_ADDRESS),
        "ton_address": TON_DEPOSIT_ADDRESS or None,
        "is_admin": bool(user.is_admin or user.telegram_id in ADMIN_IDS),
        "activity_count": int(activity_count or 0),
        "best_drop": best_drop,
        "favorite_case": favorite_case,
        "ref_code": user.ref_code,
        "ref_link": f"https://t.me/PresentKleinbot?start={user.ref_code}" if user.ref_code else None,
        "referred_by": user.referred_by,
        "transactions": [_tx_dict(tx) for tx in transactions],
    }
    _cache_set(user.id, result)
    return result


@router.post("/wallet/spend")
@limiter.limit("30/minute")
async def spend(
    request: Request,
    req: SpendRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Ручное списание с баланса. Только для админов."""
    _ensure_same_user(user, req.telegram_id)

    async with session.begin():
        user = await _user_by_telegram_id(session, user.telegram_id, lock=True)
        _require_admin(user)
        if user.balance_stars < req.amount_stars:
            raise HTTPException(status_code=400, detail="Недостаточно средств")
        user.balance_stars -= req.amount_stars
        _add_transaction(
            session,
            user,
            amount=-req.amount_stars,
            kind="bet",
            label=req.label,
        )

    _cache_invalidate(user.telegram_id)
    return {
        "balance_stars": user.balance_stars,
        "balance_ton": stars_to_ton(user.balance_stars),
    }


@router.post("/wallet/credit")
@limiter.limit("30/minute")
async def credit(
    request: Request,
    req: CreditRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Ручное начисление баланса. Только для админов."""
    _ensure_same_user(user, req.telegram_id)

    async with session.begin():
        user = await _user_by_telegram_id(session, user.telegram_id, lock=True)
        _require_admin(user)
        user.balance_stars += req.amount_stars
        _add_transaction(
            session,
            user,
            amount=req.amount_stars,
            kind="win",
            label=req.label,
        )

    _cache_invalidate(user.telegram_id)
    return {
        "balance_stars": user.balance_stars,
        "balance_ton": stars_to_ton(user.balance_stars),
    }


@router.get("/referrals/{telegram_id}")
@limiter.limit("60/minute")
async def referral_stats(
    request: Request,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Статистика приглашений: сколько друзей и сколько начислено бонусов."""
    invited = await session.scalar(
        select(func.count())
        .select_from(User)
        .where(User.referred_by == user.id)
    )
    earned = await session.scalar(
        select(func.coalesce(func.sum(WalletTransaction.amount), 0)).where(
            WalletTransaction.user_id == user.id,
            WalletTransaction.kind == "referral",
        )
    )
    earned_stars = int(earned or 0)

    ref_code = user.ref_code
    if not ref_code:
        # У старых аккаунтов кода может не быть — выдаём при первом открытии.
        for _ in range(10):
            candidate = secrets.token_urlsafe(8)[:10]
            exists = await session.scalar(
                select(User.id).where(User.ref_code == candidate)
            )
            if not exists:
                ref_code = candidate
                break
        if ref_code:
            user.ref_code = ref_code
            await session.commit()

    return {
        "invited": int(invited or 0),
        "earned_stars": earned_stars,
        "earned_ton": stars_to_ton(earned_stars),
        "percent": REFERRAL_PERCENT,
        "ref_code": ref_code,
        "ref_link": (
            f"https://t.me/PresentKleinbot?start={ref_code}" if ref_code else None
        ),
    }


@router.post("/promo/activate")
@limiter.limit("10/minute")
async def activate_promo(
    request: Request,
    req: PromoActivateRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Активирует промокод: списывает одну активацию и зачисляет звёзды."""
    _ensure_same_user(user, req.telegram_id)
    code = req.code.strip().upper()
    async with session.begin():
        promo = await session.scalar(
            select(PromoCode).where(PromoCode.code == code).with_for_update()
        )
        if promo is None or promo.uses_left <= 0:
            raise HTTPException(
                status_code=404,
                detail="Промокод не найден или активации закончились",
            )

        if promo.expires_at is not None:
            expires_at = promo.expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at <= datetime.now(timezone.utc):
                raise HTTPException(
                    status_code=400,
                    detail="Срок действия промокода истёк",
                )

        user = await _user_by_telegram_id(session, user.telegram_id, lock=True)
        already = await session.scalar(
            select(PromoActivation.id).where(
                PromoActivation.promo_id == promo.id,
                PromoActivation.user_id == user.id,
            )
        )
        if already is not None:
            raise HTTPException(status_code=400, detail="Этот промокод уже активирован")

        promo.uses_left -= 1
        session.add(
            PromoActivation(
                promo_id=promo.id,
                user_id=user.id,
                amount_stars=promo.amount_stars,
            )
        )
        user.balance_stars += promo.amount_stars
        _add_transaction(
            session,
            user,
            amount=promo.amount_stars,
            kind="promo",
            label=f"Промокод {code}",
            reference=code,
        )

    _cache_invalidate(user.telegram_id)
    return {
        "ok": True,
        "amount_stars": promo.amount_stars,
        "uses_left": promo.uses_left,
        "balance_stars": user.balance_stars,
        "balance_ton": stars_to_ton(user.balance_stars),
    }


# ---------------------------------------------------------------- Telegram Stars


@router.post("/wallet/deposit/stars")
@limiter.limit("10/minute")
async def deposit_stars(
    request: Request,
    req: StarsDepositRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_same_user(user, req.telegram_id)
    if not TELEGRAM_BOT_TOKEN:
        raise HTTPException(
            status_code=503,
            detail="Пополнение звёздами не настроено: на сервере нет TELEGRAM_BOT_TOKEN.",
        )

    async with session.begin():
        user = await _user_by_telegram_id(session, user.telegram_id)
        payment = Payment(
            user_id=user.id,
            provider="stars",
            amount_stars=req.stars,
            amount_native=req.stars,
            status="pending",
            payload=f"stars_{user.telegram_id}_{secrets.token_hex(8)}",
        )
        session.add(payment)
        await session.flush()
        payment_data = {
            "id": payment.id,
            "payload": payment.payload,
        }

    try:
        invoice_link = await telegram_bot.create_stars_invoice_link(
            title="Пополнение PresentKlein",
            description=f"{req.stars} ⭐ на единый баланс",
            payload=payment_data["payload"],
            stars=req.stars,
        )
    except telegram_bot.BotApiError as exc:
        async with session.begin():
            failed = await session.get(Payment, payment_data["id"])
            if failed is not None:
                failed.status = "failed"
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    try:
        safe_invoice_link = _validate_invoice_link(invoice_link)
    except HTTPException:
        async with session.begin():
            failed = await session.get(Payment, payment_data["id"])
            if failed is not None:
                failed.status = "failed"
        raise

    return {
        "payment_id": payment_data["id"],
        "invoice_link": safe_invoice_link,
        "stars": req.stars,
        "amount_ton": stars_to_ton(req.stars),
    }


async def _vault_help_text(session: AsyncSession) -> str:
    """Инструкция для владельца аккаунта-банка."""
    import gift_vault

    status = await gift_vault.vault_status(session)
    if not status["owner_configured"]:
        return (
            "Банк подарков не настроен.\n"
            "Добавьте переменную TELEGRAM_VAULT_OWNER_ID со своим Telegram ID "
            "в настройках сервиса на Railway."
        )
    if not status["connected"]:
        return (
            "Telegram ID банка принят, но аккаунт не подключён.\n"
            "Откройте в Telegram этого аккаунта: Настройки → Telegram Business → "
            "Чаты-боты → добавьте бота и включите права «Подарки» "
            "(просмотр и передача)."
        )
    if not status["ready"]:
        missing = []
        if not status["can_view_gifts"]:
            missing.append("просмотр подарков")
        if not status["can_transfer_gifts"]:
            missing.append("передача подарков")
        return (
            "Аккаунт подключён, но не хватает прав: "
            + ", ".join(missing)
            + ". Включите их в настройках Telegram Business."
        )
    queue = status["queue"]
    return (
        "Банк подключён и работает.\n"
        f"Подарков в банке: {status['gifts_in_bank']}\n"
        f"В очереди вывода: {queue['pending']} (доставлено {queue['delivered']}, "
        f"ошибок {queue['failed']})\n"
        f"Проверка очереди каждые {status['poll_seconds']} с."
    )


ADD_PROMO_PREFIX = "/add_promo"
DELETE_PROMO_PREFIX = "/del_promo"
PROMO_LIST_COMMANDS = {"/promos", "/promo_list"}
DIGEST_COMMAND = "/digest"


def _parse_promo_duration(raw: str) -> timedelta | None:
    """Срок вида 24h или 7d.

    Суффикс обязателен: иначе число активаций и число часов не отличить.
    """
    value = raw.strip().lower()
    if len(value) < 2 or value[-1] not in {"h", "d"}:
        return None
    try:
        amount = int(value[:-1])
    except ValueError:
        return None
    if amount < 1:
        return None
    if value[-1] == "d":
        if amount > 365:
            return None
        return timedelta(days=amount)
    if amount > 365 * 24:
        return None
    return timedelta(hours=amount)


def _parse_promo_command(text: str) -> tuple[str, int, float, timedelta] | None:
    """Разбирает /add_promo_КОД_СРОК_АКТИВАЦИИ_ТОН.

    Срок задаётся как 24h (часы) или 7d (дни). Код может содержать
    подчёркивания, поэтому при слитной записи три последних токена —
    срок, активации и TON, а всё перед ними — код.
    """
    parts = text.split()
    # В группах Telegram дописывает @бот к команде: /add_promo_...@Bot.
    head = parts[0].split("@", 1)[0] if parts else ""
    if not head or not head.lower().startswith(ADD_PROMO_PREFIX):
        return None

    if len(parts) >= 5:
        code, duration_raw, uses_raw, ton_raw = parts[1], parts[2], parts[3], parts[4]
    else:
        rest = head[len(ADD_PROMO_PREFIX):].strip("_")
        if len(parts) == 4 and rest:
            # /add_promo_КОД 24h 10000 10 — код слитно с командой.
            code, duration_raw, uses_raw, ton_raw = rest, parts[1], parts[2], parts[3]
        else:
            pieces = [piece for piece in rest.split("_") if piece]
            if len(pieces) < 4:
                return None
            code = "_".join(pieces[:-3])
            duration_raw, uses_raw, ton_raw = pieces[-3], pieces[-2], pieces[-1]

    duration = _parse_promo_duration(duration_raw)
    if duration is None:
        return None

    try:
        uses = int(uses_raw)
        ton = float(ton_raw.replace(",", "."))
    except ValueError:
        return None

    if not code or uses < 1 or uses > 1_000_000 or ton <= 0 or ton > 100_000:
        return None
    return code, uses, ton, duration


async def _create_promo(session: AsyncSession, text: str, admin_id: int) -> str:
    parsed = _parse_promo_command(text)
    if parsed is None:
        return (
            "Формат: /add_promo_КОД_СРОК_АКТИВАЦИИ_ТОН\n"
            "Например: /add_promo_OPEN_24h_10000_10\n"
            "Это код OPEN, срок 24 часа, 10 000 активаций, 10 TON.\n"
            "Срок: 24h (часы) или 7d (дни)\n"
            "Или: /add_promo OPEN 24h 10000 10\n"
            "Список кодов: /promos\n"
            "Удалить код: /del_promo КОД"
        )

    code, uses, ton, duration = parsed
    code = code.upper()[:64]
    amount_stars = max(1, int(round(ton * STARS_PER_TON)))
    now = datetime.now(timezone.utc)
    expires_at = now + duration

    async with session.begin():
        exists = await session.scalar(
            select(PromoCode.id).where(PromoCode.code == code)
        )
        if exists is not None:
            return f"Промокод {code} уже существует."
        session.add(
            PromoCode(
                code=code,
                amount_stars=amount_stars,
                uses_total=uses,
                uses_left=uses,
                expires_at=expires_at,
                created_by=admin_id,
            )
        )

    hours = int(duration.total_seconds() // 3600)
    if hours >= 48 and hours % 24 == 0:
        valid = f"{hours // 24} дн."
    else:
        valid = f"{hours} ч"
    return (
        f"Промокод {code} создан: {uses} активаций по {ton:g} TON "
        f"({amount_stars} ⭐), действует {valid}."
    )


def _parse_del_promo_command(text: str) -> str | None:
    """Достаёт код из /del_promo_КОД или /del_promo КОД."""
    parts = text.split()
    head = parts[0].split("@", 1)[0] if parts else ""
    if not head or not head.lower().startswith(DELETE_PROMO_PREFIX):
        return None
    if len(parts) >= 2:
        code = parts[1]
    else:
        code = head[len(DELETE_PROMO_PREFIX):].strip("_").strip()
    return code.upper()[:64] or None


async def _delete_promo(session: AsyncSession, code: str) -> str:
    async with session.begin():
        promo = await session.scalar(
            select(PromoCode).where(PromoCode.code == code).with_for_update()
        )
        if promo is None:
            return f"Промокод {code} не найден."
        uses_total = promo.uses_total
        used = promo.uses_total - promo.uses_left
        await session.delete(promo)
    return f"Промокод {code} удалён (использовано {used} из {uses_total})."


async def _list_promos(session: AsyncSession) -> str:
    rows = (
        await session.execute(
            select(PromoCode).order_by(PromoCode.created_at.desc()).limit(50)
        )
    ).scalars().all()
    if not rows:
        return "Промокодов нет. Создать: /add_promo_КОД_СРОК_АКТИВАЦИИ_ТОН"

    now = datetime.now(timezone.utc)
    lines = ["Промокоды:"]
    for promo in rows:
        expires_at = promo.expires_at
        if expires_at is not None and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if promo.uses_left <= 0:
            status = f"закончился ({promo.uses_total})"
        elif expires_at is not None and expires_at <= now:
            status = f"истёк, осталось {promo.uses_left} из {promo.uses_total}"
        else:
            until = (
                f"до {expires_at:%d.%m.%Y %H:%M} UTC"
                if expires_at is not None
                else "бессрочный"
            )
            status = f"{promo.uses_left} из {promo.uses_total}, {until}"
        ton = promo.amount_stars / STARS_PER_TON
        lines.append(f"{promo.code} — {ton:g} TON, {status}")
    return "\n".join(lines)


def _welcome_text(first_name: str, referred: bool, battle_invite: bool = False) -> str:
    """Текст приветствия на /start в боте."""
    name = (first_name or "").strip()
    lines = [
        f"👋 Привет{', ' + name if name else ''}! Добро пожаловать в PresentKlein.",
        "",
        "🎁 Кейсы с настоящими NFT-подарками, битвы кейсов, апгрейд, крафт, мины и ракета — всё внутри приложения.",
        "💎 Баланс в Stars и TON: пополняйте прямо в приложении.",
        f"👥 Приглашайте друзей и получайте {REFERRAL_PERCENT}% с каждого их пополнения бонусом.",
        "🎁 Выигрыш можно продать за звёзды или вывести настоящим подарком в Telegram.",
    ]
    if referred:
        lines.append("")
        lines.append("🎉 Вас пригласил друг — спасибо ему за наводку!")
    if battle_invite:
        lines.append("⚔️ Вас пригласили в битву кейсов — откройте приложение, и комната подхватится сама.")
    lines.append("")
    lines.append("Нажмите кнопку ниже, чтобы открыть приложение 👇")
    return "\n".join(lines)


def _welcome_markup() -> dict | None:
    """Кнопка открытия Mini App; None, если URL приложения не настроен."""
    if not WEBAPP_URL:
        return None
    return {
        "inline_keyboard": [
            [{"text": "🎁 Открыть PresentKlein", "web_app": {"url": WEBAPP_URL}}]
        ]
    }


async def _send_welcome(
    session: AsyncSession,
    sender_id: int,
    first_name: str,
    start_param: str = "",
    username: str | None = None,
) -> None:
    """Приветственное письмо на /start (рефералка + приглашение в битву)."""
    referred = False
    try:
        if start_param:
            # /start <ref_code> приходит вебхуком до первого открытия Mini App:
            # запоминаем пригласившего сразу, чтобы реферал не потерялся.
            from telegram_auth import link_referral

            if await link_referral(
                session, sender_id, start_param, username=username
            ):
                await session.commit()
        user = await session.scalar(
            select(User).where(User.telegram_id == sender_id)
        )
        referred = bool(user and user.referred_by)
    except Exception as exc:  # noqa: BLE001 — приветствие не должно падать из-за БД
        log.warning("welcome referral link failed: %s", exc)
        try:
            await session.rollback()
        except Exception:  # noqa: BLE001
            pass
        referred = False
    await telegram_bot.send_message(
        sender_id,
        _welcome_text(
            first_name, referred, battle_invite=start_param.startswith("battle_")
        ),
        reply_markup=_welcome_markup(),
    )


@router.post(WEBHOOK_PATH)
async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
):
    """Вебхук Telegram: подтверждение оплаты и зачисление звёзд.

    Вызывается самим Telegram, без initData, поэтому проверяется секретный
    заголовок, который мы задали при setWebhook.
    """
    if not TELEGRAM_BOT_TOKEN:
        raise HTTPException(status_code=503, detail="TELEGRAM_BOT_TOKEN не настроен")
    if not TELEGRAM_WEBHOOK_SECRET:
        raise HTTPException(status_code=503, detail="Секрет вебхука не настроен")

    if not (
        x_telegram_bot_api_secret_token
        and hmac.compare_digest(
            x_telegram_bot_api_secret_token, TELEGRAM_WEBHOOK_SECRET
        )
    ):
        raise HTTPException(status_code=403, detail="Неверный секрет вебхука")

    try:
        update = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Некорректный JSON") from exc
    if not isinstance(update, dict):
        raise HTTPException(status_code=400, detail="Некорректный JSON")

    business_connection = update.get("business_connection")
    if isinstance(business_connection, dict):
        owner_id = int((business_connection.get("user") or {}).get("id") or 0)
        connection_id = str(business_connection.get("id") or "")
        if not TELEGRAM_VAULT_OWNER_ID:
            log.warning("Business account connection ignored: set TELEGRAM_VAULT_OWNER_ID first")
            return {"ok": True}
        if owner_id != TELEGRAM_VAULT_OWNER_ID or not connection_id:
            log.warning("Ignoring Telegram Business connection from non-vault account %s", owner_id)
            return {"ok": True}

        rights = business_connection.get("rights") or {}
        async with session.begin():
            connection = await session.get(TelegramBusinessConnection, connection_id)
            if connection is None:
                connection = TelegramBusinessConnection(
                    id=connection_id,
                    owner_telegram_id=owner_id,
                    is_enabled=bool(business_connection.get("is_enabled")),
                )
                session.add(connection)
            connection.owner_telegram_id = owner_id
            connection.is_enabled = bool(business_connection.get("is_enabled"))
            connection.can_view_gifts = bool(rights.get("can_view_gifts_and_stars"))
            connection.can_transfer_gifts = bool(rights.get("can_transfer_and_upgrade_gifts"))
        log.info(
            "Telegram gift vault connection %s for %s (enabled=%s, view=%s, transfer=%s)",
            connection_id,
            owner_id,
            business_connection.get("is_enabled"),
            rights.get("can_view_gifts_and_stars"),
            rights.get("can_transfer_and_upgrade_gifts"),
        )
        return {"ok": True}

    pre_checkout = update.get("pre_checkout_query")
    if isinstance(pre_checkout, dict):
        query_id = pre_checkout.get("id")
        invoice_payload = pre_checkout.get("invoice_payload", "")
        payment = await session.scalar(
            select(Payment).where(Payment.payload == invoice_payload)
        )
        currency = pre_checkout.get("currency")
        ok = (
            payment is not None
            and payment.status == "pending"
            and (currency is None or currency == "XTR")
        )
        try:
            await telegram_bot.answer_pre_checkout_query(
                str(query_id),
                ok,
                "Счёт не найден или уже оплачен." if not ok else "",
            )
        except telegram_bot.BotApiError as exc:
            log.warning("answerPreCheckoutQuery: %s", exc)
        return {"ok": True}

    message = update.get("message") or update.get("edited_message")
    if isinstance(message, dict):
        raw_text = str(message.get("text") or "").strip()
        sender_id = int((message.get("from") or {}).get("id") or 0)

        lower_text = raw_text.lower()
        command_token = lower_text.split()[0].split("@", 1)[0] if lower_text else ""
        is_promo_command = (
            command_token.startswith(ADD_PROMO_PREFIX)
            or command_token.startswith(DELETE_PROMO_PREFIX)
            or command_token in PROMO_LIST_COMMANDS
            or command_token == DIGEST_COMMAND
        )
        if is_promo_command:
            if sender_id not in ADMIN_IDS:
                return {"ok": True}
            try:
                if lower_text.startswith(ADD_PROMO_PREFIX):
                    reply = await _create_promo(session, raw_text, sender_id)
                elif lower_text.startswith(DELETE_PROMO_PREFIX):
                    code = _parse_del_promo_command(raw_text)
                    reply = (
                        await _delete_promo(session, code)
                        if code
                        else "Формат: /del_promo КОД"
                    )
                elif command_token == DIGEST_COMMAND:
                    # Локальный импорт: daily_digest тянет analytics -> games,
                    # а games импортирует wallet — на верхнем уровне был бы цикл.
                    from daily_digest import build_digest

                    reply = await build_digest(session)
                else:
                    reply = await _list_promos(session)
                await telegram_bot.send_message(sender_id, reply)
            except Exception as exc:  # noqa: BLE001 — вебхук не должен падать
                log.warning("admin command failed: %s", exc)
            return {"ok": True}

        text = lower_text
        sender = sender_id
        if text in {"/start", "/bank", "банк", "бanc", "вывод"} and int(sender or 0) == int(
            TELEGRAM_VAULT_OWNER_ID or 0
        ):
            try:
                await telegram_bot.send_message(int(sender), await _vault_help_text(session))
            except telegram_bot.BotApiError as exc:
                log.warning("vault help: %s", exc)
            return {"ok": True}

        if command_token == "/start":
            try:
                start_parts = raw_text.split()
                sender = message.get("from") or {}
                await _send_welcome(
                    session,
                    sender_id,
                    str(sender.get("first_name") or ""),
                    start_param=start_parts[1] if len(start_parts) > 1 else "",
                    username=str(sender.get("username") or "") or None,
                )
            except telegram_bot.BotApiError as exc:
                log.warning("welcome: %s", exc)
            return {"ok": True}

    successful_payment = (message or {}).get("successful_payment")
    if isinstance(successful_payment, dict):
        invoice_payload = successful_payment.get("invoice_payload", "")
        charge_id = successful_payment.get("telegram_payment_charge_id")
        currency = successful_payment.get("currency")
        total_amount = int(successful_payment.get("total_amount") or 0)

        if currency != "XTR":
            log.warning("Неожиданная валюта платежа: %s — платёж отклонён", currency)
            return {"ok": True}

        deposit_notify: dict | None = None
        async with session.begin():
            payment = await session.scalar(
                select(Payment)
                .where(Payment.payload == invoice_payload)
                .with_for_update()
            )
            if payment is None:
                log.error("Платёж с payload %s не найден", invoice_payload)
            elif total_amount and total_amount != payment.amount_native:
                log.error(
                    "Платёж %s: сумма %s не совпадает с ожидаемой %s",
                    payment.id,
                    total_amount,
                    payment.amount_native,
                )
            else:
                deposit_notify = await _credit_payment(session, payment, charge_id)
        if deposit_notify:
            await _notify_deposit(deposit_notify)

    return {"ok": True}


# ---------------------------------------------------------------- TON


def _ton_payment_dict(payment: Payment) -> dict:
    created = payment.created_at
    if created is not None and created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    expires = (
        created + timedelta(seconds=TON_DEPOSIT_TTL_SECONDS)
        if created is not None
        else None
    )
    return {
        "payment_id": payment.id,
        "address": TON_DEPOSIT_ADDRESS,
        "comment": payment.payload,
        "amount_ton": round(payment.amount_native / 1_000_000_000, 4),
        "amount_nano": payment.amount_native,
        "amount_stars": payment.amount_stars,
        "expires_at": expires,
    }


@router.post("/wallet/deposit/ton")
@limiter.limit("10/minute")
async def deposit_ton(
    request: Request,
    req: TonDepositRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_same_user(user, req.telegram_id)
    if not TON_DEPOSIT_ADDRESS:
        raise HTTPException(
            status_code=503,
            detail=(
                "Пополнение TON ещё не настроено: добавьте TON_DEPOSIT_ADDRESS "
                "в переменные сервиса."
            ),
        )

    amount_nano = int(round(req.ton * 1_000_000_000))
    amount_stars = max(1, int(round(req.ton * STARS_PER_TON)))

    async with session.begin():
        user = await _user_by_telegram_id(session, user.telegram_id)
        payment = Payment(
            user_id=user.id,
            provider="ton",
            amount_stars=amount_stars,
            amount_native=amount_nano,
            status="pending",
            payload=f"nx{secrets.token_hex(6)}",
        )
        session.add(payment)
        await session.flush()
        result = _ton_payment_dict(payment)

    return result


@router.post("/deposits")
@limiter.limit("10/minute")
async def create_tonconnect_deposit(
    request: Request,
    req: TonConnectDepositRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    """Create a TON transfer request for TON Connect; auth is bound to signed initData."""
    _ensure_same_user(user, req.telegram_id)
    if not TON_DEPOSIT_ADDRESS:
        raise HTTPException(status_code=503, detail="TON_DEPOSIT_ADDRESS не настроен")
    amount_nano = int(round(req.amount * 1_000_000_000))
    amount_stars = max(1, int(round(req.amount * STARS_PER_TON)))
    deposit_id = f"nx{secrets.token_hex(12)}"
    async with session.begin():
        user = await _user_by_telegram_id(session, user.telegram_id)
        payment = Payment(
            user_id=user.id,
            provider="ton",
            amount_stars=amount_stars,
            amount_native=amount_nano,
            status="pending",
            payload=deposit_id,
        )
        session.add(payment)
        await session.flush()
        payment_id = payment.id
    # TON text comment cell: 32-bit zero opcode followed by UTF-8 deposit id.
    from tonsdk.boc import begin_cell
    comment_boc = begin_cell().store_uint(0, 32).store_string(deposit_id).end_cell().to_boc(False).hex()
    return {
        "depositId": str(payment_id),
        "transaction": {
            "network": "-239",
            "validUntil": int((datetime.now(timezone.utc) + timedelta(seconds=TON_DEPOSIT_TTL_SECONDS)).timestamp()),
            "messages": [{"address": TON_DEPOSIT_ADDRESS, "amount": str(amount_nano), "payload": base64.b64encode(bytes.fromhex(comment_boc)).decode("ascii")}],
        },
        "comment": deposit_id,
        "amountNano": str(amount_nano),
        "amountStars": amount_stars,
    }


@router.get("/deposits/{deposit_id}")
@limiter.limit("60/minute")
async def get_tonconnect_deposit(
    request: Request,
    deposit_id: str,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    try:
        payment_id = int(deposit_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Депозит не найден") from exc
    payment = await session.scalar(select(Payment).where(
        Payment.id == payment_id, Payment.provider == "ton",
        Payment.user_id == user.id,
    ))
    if payment is None:
        raise HTTPException(status_code=404, detail="Депозит не найден")
    if payment.status == "paid":
        return {"status": "credited", "balance_stars": user.balance_stars}
    if payment.status == "pending" and _is_expired(payment):
        payment.status = "expired"
        await session.commit()
        return {"status": "expired"}
    created = payment.created_at
    if created and created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    transfer = await _find_ton_transfer(TON_DEPOSIT_ADDRESS, payment.payload, payment.amount_native, int(created.timestamp()) if created else 0)
    if transfer:
        payment = await session.get(Payment, payment_id, with_for_update=True)
        if payment and payment.status == "pending":
            deposit_notify = await _credit_payment(session, payment, transfer["hash"])
            await session.commit()
            if deposit_notify:
                await _notify_deposit(deposit_notify)
        return {"status": "credited", "balance_stars": user.balance_stars}
    return {"status": "pending"}


@router.post("/wallet/deposit/ton/check")
@limiter.limit("30/minute")
async def check_ton_deposit(
    request: Request,
    req: TonCheckRequest,
    user: User = Depends(get_user),
    session: AsyncSession = Depends(get_session),
):
    _ensure_same_user(user, req.telegram_id)
    owner_telegram_id = int(user.telegram_id)
    payment = await session.scalar(
        select(Payment).where(
            Payment.id == req.payment_id,
            Payment.provider == "ton",
            Payment.user_id == user.id,
        )
    )
    if payment is None:
        raise HTTPException(status_code=404, detail="Счёт не найден")
    if payment.status == "paid":
        return {
            "status": "paid",
            "balance_stars": user.balance_stars,
            "balance_ton": stars_to_ton(user.balance_stars),
            "amount_ton": round(payment.amount_native / 1_000_000_000, 4),
            "amount_stars": payment.amount_stars,
        }

    if payment.status == "pending" and _is_expired(payment):
        async with session.begin():
            payment.status = "expired"
        return {"status": "expired", "balance_stars": user.balance_stars}

    if not TON_DEPOSIT_ADDRESS:
        raise HTTPException(status_code=503, detail="Пополнение TON не настроено")

    created = payment.created_at
    if created is not None and created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    created_ts = int(created.timestamp()) if created else 0

    transfer = await _find_ton_transfer(
        TON_DEPOSIT_ADDRESS, payment.payload, payment.amount_native, created_ts
    )
    if transfer is None:
        return {
            "status": "pending",
            "balance_stars": user.balance_stars,
            "balance_ton": stars_to_ton(user.balance_stars),
        }

    payment = await session.get(Payment, req.payment_id, with_for_update=True)
    if payment is not None and payment.status != "paid":
        deposit_notify = await _credit_payment(session, payment, transfer["hash"])
        await session.commit()
        if deposit_notify:
            await _notify_deposit(deposit_notify)
        user = await _user_by_telegram_id(session, owner_telegram_id)

    return {
        "status": "paid",
        "balance_stars": user.balance_stars,
        "balance_ton": stars_to_ton(user.balance_stars),
        "amount_ton": round(payment.amount_native / 1_000_000_000, 4)
        if payment is not None
        else None,
        "amount_stars": payment.amount_stars if payment is not None else None,
    }


# ---------------------------------------------------------------- настройка


async def configure_webhook() -> None:
    """Регистрирует вебхук при старте, чтобы оплата Stars доходила сама."""
    if TELEGRAM_WEBHOOK_DISABLED:
        log.info("Вебхук Telegram отключён через TELEGRAM_WEBHOOK_DISABLED")
        return
    if not TELEGRAM_BOT_TOKEN:
        log.warning("TELEGRAM_BOT_TOKEN не задан: оплата Stars и вебхук недоступны")
        return
    if not PUBLIC_BASE_URL:
        log.warning(
            "Публичный адрес бэкенда неизвестен: задайте PUBLIC_BASE_URL, "
            "иначе вебхук Telegram не настроится автоматически"
        )
        return

    url = f"{PUBLIC_BASE_URL}/api{WEBHOOK_PATH}"
    try:
        await telegram_bot.set_webhook(url, TELEGRAM_WEBHOOK_SECRET)
        log.info("Вебхук Telegram установлен")
    except telegram_bot.BotApiError as exc:
        log.error("Не удалось установить вебхук Telegram: %s", exc)
