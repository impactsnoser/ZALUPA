"""Синхронизация цен каталога подарков с Gift Asset API.

Gift Asset (https://github.com/GIFT-ASSET/gift_asset_api) одним запросом
`get_gifts_price_list` отдаёт floor-цены коллекций сразу с четырёх площадок:
getgems, mrkt, portals и tonnel. Для каждого подарка берём минимальный
положительный floor среди площадок — это реальная минимальная цена покупки
на рынке — и переводим TON в звёзды по курсу STARS_PER_TON.

Запрос идёт с `models=true`, чтобы получить полный прайс одним запросом;
для каталога приложения (коллекции) используется именно `collection_floors`.
Цены сохраняются в таблицу `gifts` (Gift.price_stars), поэтому их сразу
получают `/api/gifts`, апгрейд и связанные с каталогом предметы инвентаря.
Если ключ не задан или API временно недоступен, остаются последние цены из
базы (а при первом запуске — статический каталог из gifts.py).
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
import unicodedata
from datetime import datetime, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import (
    GIFT_ASSET_API_KEY,
    GIFT_ASSET_BASE_URL,
    GIFT_ASSET_SYNC_INTERVAL_SECONDS,
    GIFT_ASSET_TIMEOUT_SECONDS,
    STARS_PER_TON,
)
from database import Gift, SessionLocal

log = logging.getLogger(__name__)

_worker_task: asyncio.Task | None = None
_sync_lock = asyncio.Lock()
_last_sync_at: float | None = None
_last_result: dict | None = None


def configured() -> bool:
    """Задан ли ключ Gift Asset API."""
    return bool(GIFT_ASSET_API_KEY)


def normalize_name(name: str) -> str:
    """Ключ для сопоставления названий коллекций без регистра и пунктуации.

    Например, ``Durov's Cap`` и ``Durov’s Cap`` из разных источников
    приводятся к одному виду.
    """
    text = unicodedata.normalize("NFKC", name or "")
    for quote in ("’", "‘", "ʼ", "`"):
        text = text.replace(quote, "'")
    return re.sub(r"[^0-9a-zа-яё]+", "", text.casefold())


# Совместимость с внутренними вызовами/тестами.
_normalize_name = normalize_name


def extract_collection_floors(payload: object) -> dict[str, float]:
    """Достаёт из ответа API минимальный floor коллекции по всем площадкам.

    Возвращает словарь {нормализованное_название: цена в TON}. Некорректные,
    нулевые и отрицательные значения площадок пропускаются.
    """
    if not isinstance(payload, dict):
        return {}
    collections = payload.get("collection_floors")
    if not isinstance(collections, dict):
        return {}

    result: dict[str, float] = {}
    for name, providers in collections.items():
        if not isinstance(name, str) or not isinstance(providers, dict):
            continue
        prices: list[float] = []
        for provider, raw_price in providers.items():
            if provider == "last_update" or isinstance(raw_price, bool):
                continue
            if not isinstance(raw_price, (int, float, str)):
                continue
            try:
                price = float(raw_price)
            except (TypeError, ValueError):
                continue
            if math.isfinite(price) and price > 0:
                prices.append(price)
        key = normalize_name(name)
        if key and prices:
            result[key] = min(prices)
    return result


async def load_price_map(session: AsyncSession) -> dict[str, int]:
    """Текущие цены каталога из БД: нормализованное название -> звёзды."""
    price_map: dict[str, int] = {}
    for gift in (await session.scalars(select(Gift))).all():
        key = normalize_name(gift.name)
        stars = int(gift.price_stars or 0)
        if key and stars > 0:
            price_map[key] = stars
    return price_map


async def load_ton_floors(session: AsyncSession) -> dict[str, float]:
    """Текущие цены каталога из БД в TON: нормализованное название -> TON."""
    return {
        key: stars / STARS_PER_TON
        for key, stars in (await load_price_map(session)).items()
    }


def lookup_price_stars(
    price_map: dict[str, int], name: str | None, fallback: int = 0
) -> int:
    """???? ??????? ?? ???????? ?? ????? ????????, ????? fallback."""
    if not name:
        return fallback
    return price_map.get(normalize_name(name), fallback)


def apply_floors_to_pool(
    pool: list[dict], floors: dict[str, float]
) -> list[dict]:
    """????? ???? ?????? ? ?????? floor-?????? ???????? ?? ????????."""
    result: list[dict] = []
    for gift in pool:
        item = dict(gift)
        ton = floors.get(normalize_name(gift.get("name", "")))
        if ton is not None and ton > 0:
            item["ton"] = float(ton)
        result.append(item)
    return sorted(result, key=lambda gift: (gift["ton"], gift["id"]))


def apply_floors_to_cases(
    cases: list[dict], floors: dict[str, float]
) -> list[dict]:
    """Копии кейсов, где цены подарков из каталога заменены живыми floor.

    Классические призы (0.01 TON, «Ничего» и т.п.), которых нет в каталоге
    Gift Asset, остаются со своей фиксированной ценой. Веса и состав кейсов
    не меняются.
    """
    result: list[dict] = []
    for case in cases:
        copy = dict(case)
        prizes: list[dict] = []
        for prize in case["prizes"]:
            item = dict(prize)
            if item.get("kind") != "nothing":
                ton = floors.get(normalize_name(item.get("name", "")))
                if ton is not None and ton > 0:
                    item["value"] = float(ton)
            prizes.append(item)
        copy["prizes"] = prizes
        result.append(copy)
    return result


async def fetch_collection_floors(
    client: httpx.AsyncClient | None = None,
) -> dict[str, float]:
    """Запрашивает Gift Asset API и возвращает floor-цены коллекций в TON."""
    if not configured():
        raise RuntimeError("GIFT_ASSET_API_KEY не задан")

    url = f"{GIFT_ASSET_BASE_URL}/api/v1/gifts/get_gifts_price_list"
    headers = {
        "Accept": "application/json",
        "X-API-Key": GIFT_ASSET_API_KEY,
        "User-Agent": "PresentKlein/1.0",
    }
    timeout = httpx.Timeout(
        GIFT_ASSET_TIMEOUT_SECONDS,
        connect=min(8.0, float(GIFT_ASSET_TIMEOUT_SECONDS)),
    )
    own_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=timeout)
    try:
        response = await client.get(
            url,
            params={"models": "true"},
            headers=headers,
        )
        response.raise_for_status()
        payload = response.json()
    finally:
        if own_client:
            await client.aclose()
    return extract_collection_floors(payload)


async def apply_collection_floors(
    session: AsyncSession, floors: dict[str, float]
) -> dict:
    """Обновляет Gift.price_stars по floor-ценам; коммит делает вызывающий."""
    gifts = list((await session.scalars(select(Gift))).all())
    matched = 0
    updated = 0
    unmatched = 0
    for gift in gifts:
        ton_price = floors.get(normalize_name(gift.name))
        if ton_price is None:
            unmatched += 1
            continue
        matched += 1
        new_price = max(1, int(round(ton_price * STARS_PER_TON)))
        if int(gift.price_stars or 0) != new_price:
            gift.price_stars = new_price
            updated += 1
    return {
        "total": len(gifts),
        "matched": matched,
        "updated": updated,
        "unmatched": unmatched,
    }


async def sync_prices() -> dict:
    """Один проход синхронизации цен. Ошибки не пробрасывает — пишет в лог."""
    global _last_sync_at, _last_result

    if not configured():
        return {"configured": False}

    async with _sync_lock:
        started = time.monotonic()
        try:
            floors = await fetch_collection_floors()
            if not floors:
                raise ValueError("Gift Asset API вернул пустой список флоров")
            async with SessionLocal() as session:
                async with session.begin():
                    stats = await apply_collection_floors(session, floors)
            stats["collections"] = len(floors)
            stats["duration_ms"] = round((time.monotonic() - started) * 1000)
            _last_sync_at = time.time()
            _last_result = stats
            log.info(
                "Gift Asset: обновлены цены (%s/%s подарков, изменено %s, "
                "коллекций в ответе %s)",
                stats["matched"],
                stats["total"],
                stats["updated"],
                len(floors),
            )
            if stats["matched"] == 0 and stats["total"] > 0:
                log.warning(
                    "Gift Asset: ни одна коллекция каталога не сопоставлена "
                    "с ответом API — проверьте формат названий"
                )
            return stats
        except Exception as exc:  # noqa: BLE001 — синк не должен ронять приложение
            _last_result = {
                "error": str(exc),
                "duration_ms": round((time.monotonic() - started) * 1000),
            }
            log.warning("Gift Asset: не удалось обновить цены: %s", exc)
            return _last_result


def status() -> dict:
    """Краткое состояние синхронизации для /api/health и диагностики."""
    return {
        "configured": configured(),
        "interval_seconds": GIFT_ASSET_SYNC_INTERVAL_SECONDS,
        "last_success_at": (
            datetime.fromtimestamp(_last_sync_at, tz=timezone.utc).isoformat()
            if _last_sync_at
            else None
        ),
        "last_result": _last_result,
    }


async def worker_loop() -> None:
    log.info(
        "Gift Asset price sync started (interval=%ss)",
        GIFT_ASSET_SYNC_INTERVAL_SECONDS,
    )
    while True:
        await sync_prices()
        await asyncio.sleep(GIFT_ASSET_SYNC_INTERVAL_SECONDS)


async def start_worker() -> asyncio.Task | None:
    global _worker_task
    if not configured():
        log.info("Gift Asset price sync disabled: GIFT_ASSET_API_KEY не задан")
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
