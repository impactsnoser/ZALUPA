"""Параметры системы крафта.

Крафт — «переплавка» от 3 до 10 предметов инвентаря. Сумма стоимости
выбранных предметов умножается на случайный множитель из CRAFT_MULTIPLIERS,
а результат выдаётся реальным подарком из каталога (см. craft_pool.py):
ближайшим по стоимости к цели «сумма × множитель».

Множители и веса подобраны так, что фактический возврат (EV) ≈ 64% —
как у большинства кейсов, при этом для любой суммы существует исход
дороже ставки (последний множитель ×4 гарантирует «лучше»).
Сумма весов = 100, то есть вес = процент.
"""

CRAFT_MIN_ITEMS = 3
CRAFT_MAX_ITEMS = 10

# (множитель к сумме, вес в процентах)
CRAFT_MULTIPLIERS: list[tuple[float, int]] = [
    (0.20, 20),
    (0.35, 22),
    (0.55, 22),
    (0.80, 17),
    (1.10, 10),
    (1.50, 5),
    (2.20, 2),
    (4.00, 2),
]

CRAFT_WEIGHT_TOTAL = sum(weight for _multiplier, weight in CRAFT_MULTIPLIERS)
CRAFT_MIN_MULTIPLIER = min(multiplier for multiplier, _weight in CRAFT_MULTIPLIERS)
CRAFT_MAX_MULTIPLIER = max(multiplier for multiplier, _weight in CRAFT_MULTIPLIERS)
CRAFT_EXPECTED_MULTIPLIER = sum(
    multiplier * weight for multiplier, weight in CRAFT_MULTIPLIERS
) / CRAFT_WEIGHT_TOTAL