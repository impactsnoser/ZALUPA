"""Параметры системы крафта.

Крафт — это «переплавка» от 3 до 10 предметов инвентаря в один новый
предмет. Сумма стоимости выбранных предметов умножается на случайный
коэффициент из CRAFT_TIERS, поэтому результат может быть как лучше, так и
хуже исходной суммы.

Веса подобраны так, чтобы средний возврат (EV) был около 65% — как у
большинства кейсов. Сумма весов = 100.
"""

CRAFT_MIN_ITEMS = 3
CRAFT_MAX_ITEMS = 10

# (множитель, вес, название результата, emoji)
CRAFT_TIERS: list[tuple[float, int, str, str]] = [
    (0.20, 20, "Пепел крафта", "🪨"),
    (0.35, 22, "Осколок крафта", "🔹"),
    (0.50, 20, "Слиток крафта", "⚙️"),
    (0.75, 15, "Реликвия крафта", "🏺"),
    (1.00, 10, "Артефакт крафта", "💎"),
    (1.50, 8, "Шедевр крафта", "🏆"),
    (2.00, 5, "Корона крафта", "👑"),
]

CRAFT_WEIGHT_TOTAL = sum(tier[1] for tier in CRAFT_TIERS)
CRAFT_MIN_MULTIPLIER = min(tier[0] for tier in CRAFT_TIERS)
CRAFT_MAX_MULTIPLIER = max(tier[0] for tier in CRAFT_TIERS)
CRAFT_EXPECTED_MULTIPLIER = sum(tier[0] * tier[1] for tier in CRAFT_TIERS) / CRAFT_WEIGHT_TOTAL
