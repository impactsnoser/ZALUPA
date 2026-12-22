"""Пул подарков, которые могут выпасть из крафта.

Помимо каталога (`gifts.py`) сюда входят все призы кейсов из
`cases_data.py`: это те же подарки с картинками в `/prizes`, в том числе
недоступные для прямого получения (классика за 0,15 TON).
Идентификаторы призов кейсов совпадают с id каталога, поэтому дубли
схлопываются, а порядок — по цене, потом по id.
"""

from bisect import bisect_left
import secrets

from config import STARS_PER_TON
from craft_data import CRAFT_MULTIPLIERS, CRAFT_WEIGHT_TOTAL
from cases_data import CASES
from gifts import GIFTS


def _build_pool() -> list[dict]:
    pool: dict[str, dict] = {}
    for case in CASES:
        for prize in case["prizes"]:
            pool.setdefault(
                prize["id"],
                {
                    "id": prize["id"],
                    "name": prize["name"],
                    "ton": float(prize["value"]),
                    "image_url": f"/prizes/{prize['image']}",
                },
            )
    for gift in GIFTS:
        pool.setdefault(
            gift["id"],
            {
                "id": gift["id"],
                "name": gift["name"],
                "ton": float(gift["value"]),
                "image_url": f"/prizes/{gift['image']}",
            },
        )
    return sorted(pool.values(), key=lambda gift: (gift["ton"], gift["id"]))


CRAFT_POOL: list[dict] = _build_pool()
CRAFT_VALUES: list[float] = [gift["ton"] for gift in CRAFT_POOL]


def _closest_gift(
    target_ton: float,
    pool: list[dict] | None = None,
    values: list[float] | None = None,
) -> dict:
    """Подарок с минимальной разницей в цене; при равенстве — дешевле."""
    pool = CRAFT_POOL if pool is None else pool
    values = [gift["ton"] for gift in pool] if values is None else values
    index = bisect_left(values, target_ton)
    best: dict | None = None
    for candidate in (index - 1, index):
        if 0 <= candidate < len(pool):
            gift = pool[candidate]
            if best is None:
                best = gift
                continue
            difference = abs(gift["ton"] - target_ton) - abs(best["ton"] - target_ton)
            if difference < 0 or (difference == 0 and gift["ton"] < best["ton"]):
                best = gift
    if best is None:  # пул непустой по построению, но подстрахуемся
        raise RuntimeError("Пул подарков для крафта пуст")
    return best


def craft_outcomes(
    total_stars: int,
    pool: list[dict] | None = None,
    values: list[float] | None = None,
) -> list[list]:
    """Возможные исходы для суммы: [(подарок, вес), ...].

    Один подарок может закрывать несколько множителей — тогда веса
    складываются. Список отсортирован по цене подарка. pool/values можно
    передать с живыми ценами каталога; по умолчанию используется статика.
    """
    pool = CRAFT_POOL if pool is None else pool
    values = [gift["ton"] for gift in pool] if values is None else values
    total_ton = total_stars / STARS_PER_TON
    merged: dict[str, list] = {}
    for multiplier, weight in CRAFT_MULTIPLIERS:
        gift = _closest_gift(total_ton * multiplier, pool=pool, values=values)
        entry = merged.get(gift["id"])
        if entry is None:
            merged[gift["id"]] = [gift, weight]
        else:
            entry[1] += weight
    return sorted(merged.values(), key=lambda entry: entry[0]["ton"])


def pick_craft_outcome(outcomes: list[list]) -> tuple[dict, float]:
    """Взвешенный выбор подарка. Возвращает подарок и его шанс (0..1)."""
    roll = secrets.randbelow(CRAFT_WEIGHT_TOTAL)
    accumulated = 0
    for gift, weight in outcomes:
        accumulated += weight
        if roll < accumulated:
            return gift, weight / CRAFT_WEIGHT_TOTAL
    gift, weight = outcomes[-1]
    return gift, weight / CRAFT_WEIGHT_TOTAL