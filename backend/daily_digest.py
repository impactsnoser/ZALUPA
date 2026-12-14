"""Дневная сводка админу в Telegram.

Раз в сутки собирает экономику за последние 24 часа и отправляет
получателям `DIGEST_CHAT_IDS` (по умолчанию — `ADMIN_IDS`). Запускается
фоновой задачей из lifespan, как и воркер банка подарков.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import telegram_bot
from analytics import build_rtp_report
from config import (
    DAILY_DIGEST_ENABLED,
    DAILY_DIGEST_HOUR_UTC,
    DIGEST_CHAT_IDS,
    STARS_PER_TON,
)
from database import PromoActivation, SessionLocal, User, WalletTransaction

log = logging.getLogger(__name__)

_worker_task: asyncio.Task | None = None


def _tons(stars: int | float) -> str:
    value = float(stars or 0) / max(1, STARS_PER_TON)
    text = f"{value:.2f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.1f}%"


def _plural(count: int, one: str, few: str, many: str) -> str:
    tail10 = count % 10
    tail100 = count % 100
    if tail10 == 1 and tail100 != 11:
        word = one
    elif 2 <= tail10 <= 4 and not 12 <= tail100 <= 14:
        word = few
    else:
        word = many
    return f"{count} {word}"


def _rounds(count: int) -> str:
    return _plural(count, "раунд", "раунда", "раундов")


def format_digest(report: dict, extras: dict) -> str:
    """Собирает текст сводки из отчёта RTP и дополнительных цифр."""
    totals = report["totals"]
    profit_pct = (
        _pct(totals["house_stars"] / totals["bets_stars"])
        if totals["bets_stars"] > 0
        else "—"
    )
    lines = [
        f"📊 PresentKlein · сводка за {extras['hours']} ч",
        "",
        f"Пополнения: {_tons(extras['deposits_stars'] + extras['deposits_ton'])} TON",
        (
            f"  Stars: {_tons(extras['deposits_stars'])} TON"
            f" · TON: {_tons(extras['deposits_ton'])} TON"
        ),
        f"Выплаты по играм: {_tons(totals['payouts_stars'])} TON",
        f"Профит казино: {_tons(totals['house_stars'])} TON ({profit_pct})",
        f"Рефералка: {_tons(extras['referral_stars'])} TON",
        (
            f"Промокоды: {_plural(extras['promo_count'], 'активация', 'активации', 'активаций')}"
            f" · {_tons(extras['promo_stars'])} TON"
        ),
        f"Новые игроки: {extras['new_users']}",
        f"Баланс игроков: {_tons(extras['total_balance_stars'])} TON",
        "",
        "Игры:",
    ]

    for game in report["games"]:
        if game["id"] == "upgrade":
            tail = (
                f"винрейт {_pct(game.get('win_rate'))}"
                f" (план {_pct(game.get('plan_win_rate'))})"
            )
        else:
            tail = f"RTP {_pct(game.get('rtp'))} (план {_pct(game.get('plan_rtp'))})"
        lines.append(
            f"• {game['title']} — {_tons(game['bets_stars'])} TON → "
            f"{_tons(game['payouts_stars'])} TON, {tail}, "
            f"{_rounds(game['rounds'])}"
        )

    return "\n".join(lines)


async def build_digest(session: AsyncSession, hours: int = 24) -> str:
    report = await build_rtp_report(session, days=1)
    since = datetime.now(timezone.utc) - timedelta(hours=hours)

    async def tx_sum(kind: str) -> int:
        value = await session.scalar(
            select(func.coalesce(func.sum(WalletTransaction.amount), 0)).where(
                WalletTransaction.kind == kind,
                WalletTransaction.created_at >= since,
            )
        )
        return int(value or 0)

    promo_amount, promo_count = (
        await session.execute(
            select(
                func.coalesce(func.sum(PromoActivation.amount_stars), 0),
                func.count(PromoActivation.id),
            ).where(PromoActivation.created_at >= since)
        )
    ).one()
    new_users = await session.scalar(
        select(func.count()).select_from(User).where(User.created_at >= since)
    )
    total_balance = await session.scalar(
        select(func.coalesce(func.sum(User.balance_stars), 0))
    )

    return format_digest(
        report,
        {
            "hours": hours,
            "deposits_stars": await tx_sum("deposit_stars"),
            "deposits_ton": await tx_sum("deposit_ton"),
            "referral_stars": await tx_sum("referral"),
            "promo_count": int(promo_count or 0),
            "promo_stars": int(promo_amount or 0),
            "new_users": int(new_users or 0),
            "total_balance_stars": int(total_balance or 0),
        },
    )


async def send_digest() -> None:
    if not DIGEST_CHAT_IDS:
        return
    async with SessionLocal() as session:
        text = await build_digest(session)
    for chat_id in sorted(DIGEST_CHAT_IDS):
        try:
            await telegram_bot.send_message(chat_id, text)
        except Exception as exc:  # noqa: BLE001 — один получатель не блокирует остальных
            log.warning("daily digest to %s failed: %s", chat_id, exc)


def seconds_until_next_run(now: datetime, hour: int) -> float:
    next_run = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if next_run <= now:
        next_run += timedelta(days=1)
    return (next_run - now).total_seconds()


async def worker_loop() -> None:
    log.info("daily digest started (hour=%02d:00 UTC)", DAILY_DIGEST_HOUR_UTC)
    while True:
        delay = seconds_until_next_run(
            datetime.now(timezone.utc), DAILY_DIGEST_HOUR_UTC
        )
        await asyncio.sleep(delay)
        try:
            await send_digest()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — воркер не должен умирать
            log.exception("daily digest failed")
        # Не отправляем второй раз, если проснулись за секунду до часа.
        await asyncio.sleep(60)


async def start_worker() -> asyncio.Task | None:
    global _worker_task
    if not DAILY_DIGEST_ENABLED or not DIGEST_CHAT_IDS:
        log.info("daily digest disabled")
        return None
    if _worker_task is None or _worker_task.done():
        _worker_task = asyncio.create_task(worker_loop())
    return _worker_task


async def stop_worker() -> None:
    global _worker_task
    if _worker_task is not None:
        _worker_task.cancel()
        try:
            await _worker_task
        except asyncio.CancelledError:
            pass
        _worker_task = None
