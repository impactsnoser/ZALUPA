"""Синхронизация цен каталога подарков с Getgems Public API.

Getgems Public API (https://getgems.io/public-api) отдаёт floor-цены
коллекций Telegram-подарков в TON. Запросы идут на
https://api.getgems.io/public-api с заголовком `Authorization: <API KEY>`.

Основной источник — `GET /v1/gifts/collections/top?kind=all`: в ответе сразу
есть `floorPrice` коллекций. Если какой-то коллекции из каталога нет в топе,
её адрес берётся из `GET /v1/gifts/collections`, а floor — из
`GET /v1/collection/basic-info/{collectionAddress}` (поле `floor` в TON).

Цены сохраняются в таблицу `gifts` (Gift.price_stars), поэтому их сразу
получают `/api/gifts`, кейсы, апгрейд, крафт и связанные с каталогом предметы
инвентаря. Если ключ не задан или API временно недоступен, остаются последние
цены из базы (а при первом запуске — статический каталог из gifts.py).
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
import unicodedata
from collections.abc import Iterable
from datetime import datetime, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import (
    GETGEMS_API_KEY,
    GETGEMS_BASE_URL,
    GETGEMS_SYNC_INTERVAL_SECONDS,
    GETGEMS_TIMEOUT_SECONDS,
    STARS_PER_TON,
)
from database import Gift, SessionLocal
from gifts import GIFTS

log = logging.getLogger(__name__)

_worker_task: asyncio.Task | None = None
_sync_lock = asyncio.Lock()
_last_sync_at: float | None = None
_last_result: dict | None = None

_MAX_PAGES = 50
_CONCURRENCY = 4


def configured() -> bool:
    """Задан ли ключ Getgems Public API."""
    return bool(GETGEMS_API_KEY)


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


def _positive_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    if math.isfinite(price) and price > 0:
        return price
    return None


def extract_top_floors(payload: object) -> dict[str, float]:
    """Достаёт floor-цены коллекций из ответа `/v1/gifts/collections/top`."""
    if not isinstance(payload, dict):
        return {}
    response = payload.get("response")
    if not isinstance(response, dict):
        return {}
    items = response.get("items")
    if not isinstance(items, list):
        return {}

    result: dict[str, float] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        collection = item.get("collection")
        if not isinstance(collection, dict):
            continue
        name = collection.get("name")
        key = normalize_name(name) if isinstance(name, str) else ""
        floor = _positive_float(item.get("floorPrice"))
        if key and floor is not None:
            result[key] = floor
    return result


def extract_collection_addresses(payload: object) -> dict[str, str]:
    """Словарь {нормализованное_название: адрес коллекции}.

    Поддерживает ответы `/v1/gifts/collections` (поля на элементе) и
    `/v1/gifts/collections/top` (вложенный объект ``collection``).
    """
    if not isinstance(payload, dict):
        return {}
    response = payload.get("response")
    if not isinstance(response, dict):
        return {}
    items = response.get("items")
    if not isinstance(items, list):
        return {}

    result: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        collection = item.get("collection")
        source = collection if isinstance(collection, dict) else item
        name = source.get("name")
        address = source.get("address") or source.get("contract_address")
        if not isinstance(name, str) or not isinstance(address, str):
            continue
        key = normalize_name(name)
        if key and address:
            result.setdefault(key, address)
    return result


def extract_basic_info_floor(payload: object) -> float | None:
    """Достаёт floor в TON из ответа `/v1/collection/basic-info/{address}`."""
    if not isinstance(payload, dict):
        return None
    response = payload.get("response")
    if not isinstance(response, dict):
        return None
    return _positive_float(response.get("floor"))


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
    """Цена подарка по названию из каталога, иначе fallback."""
    if not name:
        return fallback
    return price_map.get(normalize_name(name), fallback)


def apply_floors_to_pool(
    pool: list[dict], floors: dict[str, float]
) -> list[dict]:
    """Копия пула крафта с актуальными floor-ценами подарков каталога."""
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
    подарков, остаются со своей фиксированной ценой. Веса и состав кейсов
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


async def _request_json(
    client: httpx.AsyncClient,
    path: str,
    *,
    params: dict | None = None,
    auth: bool = True,
) -> dict:
    url = f"{GETGEMS_BASE_URL}{path}"
    headers = {
        "Accept": "application/json",
        "User-Agent": "PresentKlein/1.0",
    }
    if auth:
        headers["Authorization"] = GETGEMS_API_KEY
    response = await client.get(url, params=params, headers=headers)
    if getattr(response, "status_code", None) == 429:
        retry_after = ""
        headers_obj = getattr(response, "headers", None)
        if headers_obj is not None:
            try:
                retry_after = headers_obj.get("Retry-After", "") or ""
            except Exception:  # noqa: BLE001 — заголовок не обязателен
                retry_after = ""
        suffix = f", повторить через {retry_after} с" if retry_after else ""
        raise RuntimeError(f"Getgems API: превышен лимит запросов (429){suffix}")
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("Getgems API вернул неожиданный ответ")
    if payload.get("success") is False:
        raise RuntimeError("Getgems API вернул success=false")
    return payload


async def _fetch_top_floors(
    client: httpx.AsyncClient,
) -> tuple[dict[str, float], dict[str, str]]:
    """Листает `/v1/gifts/collections/top?kind=all` и собирает floor + адреса."""
    floors: dict[str, float] = {}
    addresses: dict[str, str] = {}
    after: str | None = None
    seen: set[str] = set()
    for _ in range(_MAX_PAGES):
        params: dict[str, object] = {"kind": "all", "limit": 100}
        if after:
            params["after"] = after
        payload = await _request_json(
            client, "/v1/gifts/collections/top", params=params
        )
        floors.update(extract_top_floors(payload))
        addresses.update(extract_collection_addresses(payload))
        response = payload.get("response")
        cursor = response.get("cursor") if isinstance(response, dict) else None
        if (
            not isinstance(cursor, str)
            or not cursor
            or cursor == after
            or cursor in seen
        ):
            break
        seen.add(cursor)
        after = cursor
    return floors, addresses


async def _fetch_gift_collections(client: httpx.AsyncClient) -> dict[str, str]:
    """Листает `/v1/gifts/collections` и возвращает {название: адрес}."""
    addresses: dict[str, str] = {}
    after: str | None = None
    seen: set[str] = set()
    for _ in range(_MAX_PAGES):
        params: dict[str, object] = {"limit": 100}
        if after:
            params["after"] = after
        payload = await _request_json(
            client, "/v1/gifts/collections", params=params
        )
        addresses.update(extract_collection_addresses(payload))
        response = payload.get("response")
        cursor = response.get("cursor") if isinstance(response, dict) else None
        if (
            not isinstance(cursor, str)
            or not cursor
            or cursor == after
            or cursor in seen
        ):
            break
        seen.add(cursor)
        after = cursor
    return addresses


async def _fetch_floors_by_addresses(
    client: httpx.AsyncClient,
    addresses: dict[str, str],
) -> dict[str, float]:
    """Запрашивает floor каждой коллекции через публичный basic-info."""
    result: dict[str, float] = {}
    if not addresses:
        return result
    semaphore = asyncio.Semaphore(_CONCURRENCY)

    async def fetch_one(name_key: str, address: str) -> tuple[str, float] | None:
        async with semaphore:
            try:
                payload = await _request_json(
                    client,
                    f"/v1/collection/basic-info/{address}",
                    auth=False,
                )
            except Exception as exc:  # noqa: BLE001 — одна коллекция не валит синк
                log.warning(
                    "Getgems: не удалось получить floor %s: %s", name_key, exc
                )
                return None
        floor = extract_basic_info_floor(payload)
        if floor is None:
            return None
        return name_key, floor

    pairs = await asyncio.gather(
        *(fetch_one(key, address) for key, address in addresses.items())
    )
    for pair in pairs:
        if pair is not None:
            result[pair[0]] = pair[1]
    return result


async def fetch_collection_floors(
    client: httpx.AsyncClient | None = None,
    names: Iterable[str] | None = None,
) -> dict[str, float]:
    """Запрашивает Getgems API и возвращает floor-цены коллекций в TON.

    ``names`` ограничивает набор коллекций каталогом приложения: из топа
    берутся только они, а для отсутствующих в топе floor добирается через
    список коллекций и basic-info. Без ``names`` возвращаются все floor из
    топа.
    """
    if not configured():
        raise RuntimeError("GETGEMS_API_KEY не задан")

    targets: set[str] | None = None
    if names is not None:
        targets = {
            key
            for name in names
            if (key := normalize_name(name))
        }

    timeout = httpx.Timeout(
        GETGEMS_TIMEOUT_SECONDS,
        connect=min(8.0, float(GETGEMS_TIMEOUT_SECONDS)),
    )
    own_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=timeout)
    try:
        top_error: Exception | None = None
        try:
            top_floors, addresses = await _fetch_top_floors(client)
        except Exception as exc:  # noqa: BLE001 — попробуем полный список
            top_error = exc
            log.warning("Getgems: не удалось получить топ коллекций: %s", exc)
            top_floors, addresses = {}, {}

        if targets is None:
            if top_error is not None and not top_floors:
                raise top_error
            return dict(top_floors)

        floors = {key: value for key, value in top_floors.items() if key in targets}
        missing = targets - set(floors)
        if not missing:
            return floors

        list_error: Exception | None = None
        try:
            list_addresses = await _fetch_gift_collections(client)
        except Exception as exc:  # noqa: BLE001 — если топ уже что-то дал, не роняем
            list_error = exc
            log.warning("Getgems: не удалось получить список коллекций: %s", exc)
            list_addresses = {}

        addresses = {**list_addresses, **addresses}
        missing_addresses = {
            key: addresses[key] for key in missing if key in addresses
        }
        if missing_addresses:
            floors.update(
                await _fetch_floors_by_addresses(client, missing_addresses)
            )

        if not floors and top_error is not None:
            raise list_error or top_error
        return floors
    finally:
        if own_client:
            await client.aclose()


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
            floors = await fetch_collection_floors(
                names=[gift["name"] for gift in GIFTS]
            )
            if not floors:
                raise ValueError("Getgems API вернул пустой список флоров")
            async with SessionLocal() as session:
                async with session.begin():
                    stats = await apply_collection_floors(session, floors)
            stats["collections"] = len(floors)
            stats["duration_ms"] = round((time.monotonic() - started) * 1000)
            _last_sync_at = time.time()
            _last_result = stats
            log.info(
                "Getgems: обновлены цены (%s/%s подарков, изменено %s, "
                "коллекций в ответе %s)",
                stats["matched"],
                stats["total"],
                stats["updated"],
                len(floors),
            )
            if stats["matched"] == 0 and stats["total"] > 0:
                log.warning(
                    "Getgems: ни одна коллекция каталога не сопоставлена "
                    "с ответом API — проверьте формат названий"
                )
            return stats
        except Exception as exc:  # noqa: BLE001 — синк не должен ронять приложение
            _last_result = {
                "error": str(exc),
                "duration_ms": round((time.monotonic() - started) * 1000),
            }
            log.warning("Getgems: не удалось обновить цены: %s", exc)
            return _last_result


def status() -> dict:
    """Краткое состояние синхронизации для /api/health и диагностики."""
    return {
        "configured": configured(),
        "interval_seconds": GETGEMS_SYNC_INTERVAL_SECONDS,
        "last_success_at": (
            datetime.fromtimestamp(_last_sync_at, tz=timezone.utc).isoformat()
            if _last_sync_at
            else None
        ),
        "last_result": _last_result,
    }


async def worker_loop() -> None:
    log.info(
        "Getgems price sync started (interval=%ss)",
        GETGEMS_SYNC_INTERVAL_SECONDS,
    )
    while True:
        await sync_prices()
        await asyncio.sleep(GETGEMS_SYNC_INTERVAL_SECONDS)


async def start_worker() -> asyncio.Task | None:
    global _worker_task
    if not configured():
        log.info("Getgems price sync disabled: GETGEMS_API_KEY не задан")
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
