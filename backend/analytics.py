"""Экономика игр: факт против плана за период.

Один расчёт на двоих: админ-панель (`GET /api/admin/rtp`) и дневная
сводка в боте. Ставки и выигрыши берутся из кошелька, призы кейсов и
апгрейда — из ленты выигрышей (они не проходят через баланс).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import case as sql_case
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database import LiveWin, Upgrade, WalletTransaction
from games import CASES
from game_settings import get_global_return_factor


def _rtp_ratio(bets: int, payouts: int) -> float | None:
    return round(payouts / bets, 4) if bets > 0 else None


async def build_rtp_report(session: AsyncSession, days: int) -> dict:
    """Возвращает оборот, выплаты и RTP по каждой игре за `days` дней.

    Бесплатные кейсы попадают в выплаты без ставки, поэтому RTP кейсов
    может быть завышен — это видно по маленькому обороту.
    """
    since = datetime.now(timezone.utc) - timedelta(days=days)
    factor = await get_global_return_factor(session)

    async def wallet_sum(kind: str) -> int:
        value = await session.scalar(
            select(func.coalesce(func.sum(WalletTransaction.amount), 0)).where(
                WalletTransaction.kind == kind,
                WalletTransaction.created_at >= since,
            )
        )
        return int(value or 0)

    async def wallet_count(kind: str) -> int:
        value = await session.scalar(
            select(func.count())
            .select_from(WalletTransaction)
            .where(
                WalletTransaction.kind == kind,
                WalletTransaction.created_at >= since,
            )
        )
        return int(value or 0)

    async def live_sum(kind: str) -> int:
        value = await session.scalar(
            select(func.coalesce(func.sum(LiveWin.value_stars), 0)).where(
                LiveWin.kind == kind,
                LiveWin.created_at >= since,
            )
        )
        return int(value or 0)

    case_bets = -(await wallet_sum("case_bet"))
    case_payouts = await live_sum("case")
    case_rounds = await wallet_count("case_bet")

    # План по кейсам — базовая RTP каждого кейса, взвешенная по его обороту.
    case_rows = (
        await session.execute(
            select(WalletTransaction.reference, func.sum(-WalletTransaction.amount))
            .where(
                WalletTransaction.kind == "case_bet",
                WalletTransaction.created_at >= since,
            )
            .group_by(WalletTransaction.reference)
        )
    ).all()
    plan_payout = 0.0
    for reference, bets in case_rows:
        case = next((item for item in CASES if item["id"] == reference), None)
        if case is None or not case["price"] or not bets:
            continue
        weight_total = sum(prize["weight"] for prize in case["prizes"]) or 1
        base_rtp = (
            sum(prize["value"] * prize["weight"] for prize in case["prizes"])
            / weight_total
            / case["price"]
        )
        plan_payout += float(bets) * base_rtp
    plan_case_rtp = round(plan_payout / case_bets, 4) if case_bets > 0 else None

    mines_bets = -(await wallet_sum("mines_bet"))
    mines_payouts = await wallet_sum("mines_win")
    rocket_bets = -(await wallet_sum("rocket_bet"))
    rocket_payouts = await wallet_sum("rocket_win")
    upgrade_bets = -(await wallet_sum("upgrade_bet"))
    upgrade_payouts = await live_sum("upgrade")

    rounds, win_rate, avg_chance = (
        await session.execute(
            select(
                func.count(Upgrade.id),
                func.avg(sql_case((Upgrade.is_win.is_(True), 1.0), else_=0.0)),
                func.avg(Upgrade.chance),
            ).where(Upgrade.created_at >= since)
        )
    ).one()

    games = [
        {
            "id": "cases",
            "title": "Кейсы",
            "bets_stars": case_bets,
            "payouts_stars": case_payouts,
            "rtp": _rtp_ratio(case_bets, case_payouts),
            "plan_rtp": plan_case_rtp,
            "rounds": case_rounds,
        },
        {
            "id": "mines",
            "title": "Мины",
            "bets_stars": mines_bets,
            "payouts_stars": mines_payouts,
            "rtp": _rtp_ratio(mines_bets, mines_payouts),
            "plan_rtp": round(0.95 * factor, 4),
            "rounds": await wallet_count("mines_bet"),
        },
        {
            "id": "rocket",
            "title": "Ракета",
            "bets_stars": rocket_bets,
            "payouts_stars": rocket_payouts,
            "rtp": _rtp_ratio(rocket_bets, rocket_payouts),
            "plan_rtp": round(0.65 * factor, 4),
            "rounds": await wallet_count("rocket_bet"),
        },
        {
            "id": "upgrade",
            "title": "Апгрейд",
            "bets_stars": upgrade_bets,
            "payouts_stars": upgrade_payouts,
            "rtp": _rtp_ratio(upgrade_bets, upgrade_payouts),
            # Плановый RTP апгрейда зависит от целей, поэтому показываем
            # фактический винрейт против среднего серверного шанса.
            "plan_rtp": None,
            "rounds": int(rounds or 0),
            "win_rate": round(float(win_rate), 4) if win_rate is not None else None,
            "plan_win_rate": (
                round(float(avg_chance), 4) if avg_chance is not None else None
            ),
        },
    ]

    total_bets = sum(game["bets_stars"] for game in games)
    total_payouts = sum(game["payouts_stars"] for game in games)
    return {
        "days": days,
        "since": since.isoformat(),
        "return_factor": round(float(factor), 3),
        "totals": {
            "bets_stars": total_bets,
            "payouts_stars": total_payouts,
            "rtp": _rtp_ratio(total_bets, total_payouts),
            "house_stars": total_bets - total_payouts,
        },
        "games": games,
    }
