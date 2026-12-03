"""Живая лента выигрышей и счётчик онлайна.

Лента показывает реальные ники Telegram: ник берётся из профиля игрока в
момент выигрыша. Онлайн считается по «живым» запросам игроков за последние
ONLINE_WINDOW_SECONDS секунд плюс ONLINE_BONUS для наглядности.
"""

from __future__ import annotations

import json
import time
from threading import Lock
from urllib.parse import parse_qsl

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import STARS_PER_TON
from database import LiveWin

# Наглядность: к реальному числу игроков добавляем бонус.
ONLINE_BONUS = 60
ONLINE_WINDOW_SECONDS = 300
FEED_LIMIT = 40

_seen: dict[int, float] = {}
_lock = Lock()


def heartbeat(telegram_id: int) -> None:
    """Отмечает запрос игрока. Потокобезопасно и очень дёшево."""
    now = time.time()
    with _lock:
        _seen[telegram_id] = now
        if len(_seen) > 4096:  # случайный разбор, чтобы словарь не рос вечно
            for user_id, seen in list(_seen.items()):
                if now - seen > ONLINE_WINDOW_SECONDS:
                    del _seen[user_id]


def online_counts() -> tuple[int, int]:
    """Возвращает (онлайн с бонусом, реальный онлайн)."""
    now = time.time()
    with _lock:
        real = sum(1 for seen in _seen.values() if now - seen <= ONLINE_WINDOW_SECONDS)
    return real + ONLINE_BONUS, real


def touch_from_headers(
    init_data: str | None, telegram_id_param: str | None
) -> None:
    """Достаёт Telegram ID из подписи или query — для счётчика онлайна."""
    if init_data:
        try:
            pairs = dict(parse_qsl(init_data, keep_blank_values=True))
            user = json.loads(pairs.get("user") or "{}")
            user_id = int(user.get("id") or 0)
        except (ValueError, TypeError):
            user_id = 0
        if user_id:
            heartbeat(user_id)
            return
    if telegram_id_param and telegram_id_param.isdigit():
        heartbeat(int(telegram_id_param))


def record_win(
    session: AsyncSession,
    *,
    user_id: int,
    username: str | None,
    kind: str,
    item_name: str,
    value_stars: int = 0,
    image_url: str | None = None,
    emoji: str | None = None,
) -> None:
    """Кладёт выигрыш в общую ленту. Вызывается внутри транзакции награды."""
    session.add(
        LiveWin(
            telegram_id=user_id,
            username=username,
            kind=kind,
            item_name=item_name,
            value_stars=int(value_stars or 0),
            image_url=image_url,
            emoji=emoji,
        )
    )


def _win_dict(row: LiveWin) -> dict:
    return {
        "id": row.id,
        "user": row.username or "игрок",
        "kind": row.kind,
        "item": row.item_name,
        "value_stars": row.value_stars,
        "value_ton": round(row.value_stars / STARS_PER_TON, 2),
        "image_url": row.image_url,
        "emoji": row.emoji,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def recent_wins(session: AsyncSession, limit: int = 24) -> list[dict]:
    """Последние выигрыши всех игроков, свежие сверху."""
    rows = list(
        await session.scalars(
            select(LiveWin).order_by(LiveWin.id.desc()).limit(max(1, min(limit, FEED_LIMIT)))
        )
    )
    return [_win_dict(row) for row in rows]