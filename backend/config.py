"""Настройки приложения из переменных окружения.

Все значения читаются один раз при старте процесса. В Railway переменные
задаются в Settings → Variables сервиса ZALUPA.
"""

import hashlib
import os


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)).replace(",", "."))
    except (TypeError, ValueError):
        return default


def _is_production_env() -> bool:
    """Определяет продакшен по явным переменным окружения.

    На Railway считаем любое окружение продом: там нельзя молча уходить
    в SQLite или принимать неподписанные запросы.
    """
    explicit = (
        os.getenv("APP_ENV")
        or os.getenv("ENVIRONMENT")
        or os.getenv("ENV")
        or ""
    ).strip().lower()
    if explicit in {"production", "prod"}:
        return True
    return any(
        os.getenv(name)
        for name in (
            "RAILWAY_ENVIRONMENT",
            "RAILWAY_ENVIRONMENT_NAME",
            "RAILWAY_PROJECT_ID",
        )
    )


IS_PRODUCTION = _is_production_env()


TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()

# Сколько внутренних звёзд даёт 1 TON. Внутренняя валюта — звёзды (целые),
# TON показывается как пересчёт. Меняется без правок кода.
STARS_PER_TON = max(1, _env_int("STARS_PER_TON", 100))

# Приветственный баланс новому игроку (0 = отключено).
WELCOME_STARS = max(0, _env_int("WELCOME_STARS", 0))

# Каналы, подписка на которые обязательна для бесплатного ежедневного кейса.
# Бот должен быть участником/админом этих каналов, иначе getChatMember не работает.
REQUIRED_SUBSCRIPTION_CHANNELS = tuple(
    ch.strip().lstrip("@")
    for ch in os.getenv(
        "REQUIRED_SUBSCRIPTION_CHANNELS", "qvizsorry,PresentKlein,ceonihilist"
    ).split(",")
    if ch.strip()
)

# Пополнение TON: адрес кошелька проекта и API для проверки переводов.
# Адрес публичный (не секрет), поэтому оставлен значением по умолчанию.
# Переопределяется переменной TON_DEPOSIT_ADDRESS в Railway.
DEFAULT_TON_DEPOSIT_ADDRESS = "UQAP1JBLqJOfcGsea2AyTXz9e-rYAO1NKo66_iKqR6P_FbTy"
TON_DEPOSIT_ADDRESS = (
    os.getenv("TON_DEPOSIT_ADDRESS", DEFAULT_TON_DEPOSIT_ADDRESS).strip()
    or DEFAULT_TON_DEPOSIT_ADDRESS
)
TONCENTER_BASE = os.getenv("TONCENTER_BASE", "https://toncenter.com/api/v2").strip()
TONCENTER_API_KEY = os.getenv("TONCENTER_API_KEY", "").strip()
TON_DEPOSIT_TTL_SECONDS = max(300, _env_int("TON_DEPOSIT_TTL_SECONDS", 3600))
MIN_TON_DEPOSIT = _env_float("MIN_TON_DEPOSIT", 0.5)
MAX_TON_DEPOSIT = _env_float("MAX_TON_DEPOSIT", 1000)

# Getgems Public API (https://getgems.io/public-api) — актуальные floor-цены
# коллекций подарков в TON. Ключ покупается на https://getgems.io/public-api
# (вход через TON Connect). Без ключа каталог продолжает работать на
# статических ценах из gifts.py.
GETGEMS_API_KEY = os.getenv("GETGEMS_API_KEY", "").strip()
GETGEMS_BASE_URL = (
    os.getenv("GETGEMS_BASE_URL", "https://api.getgems.io/public-api")
    .strip()
    .rstrip("/")
    or "https://api.getgems.io/public-api"
)
# Лимит Getgems — 400 запросов за 5 минут, поэтому минимум 300 секунд.
GETGEMS_SYNC_INTERVAL_SECONDS = max(
    300, _env_int("GETGEMS_SYNC_INTERVAL_SECONDS", 900)
)
GETGEMS_TIMEOUT_SECONDS = max(5, _env_int("GETGEMS_TIMEOUT_SECONDS", 20))

# Публичный адрес бэкенда. На Railway переменная RAILWAY_PUBLIC_DOMAIN
# появляется автоматически, если у сервиса есть домен.
def _public_base_url() -> str:
    explicit = os.getenv("PUBLIC_BASE_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")
    domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip()
    return f"https://{domain}" if domain else ""


PUBLIC_BASE_URL = _public_base_url()

# Секрет вебхука. Telegram присылает его в заголовке
# X-Telegram-Bot-Api-Secret-Token. Если не задан, выводим стабильный
# хэш из токена бота — тогда он не меняется между редеплоями и сам
# токен не хранится в заголовке/настройках Telegram.
_webhook_secret_env = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
TELEGRAM_WEBHOOK_SECRET = _webhook_secret_env or (
    hashlib.sha256(TELEGRAM_BOT_TOKEN.encode("utf-8")).hexdigest()[:48]
    if TELEGRAM_BOT_TOKEN
    else ""
)

TELEGRAM_WEBHOOK_DISABLED = os.getenv("TELEGRAM_WEBHOOK_DISABLED", "0").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}

MIN_STARS_DEPOSIT = max(1, _env_int("MIN_STARS_DEPOSIT", 1))
MAX_STARS_DEPOSIT = max(MIN_STARS_DEPOSIT, _env_int("MAX_STARS_DEPOSIT", 10000))

# Коэффициент выкупа при продаже предмета из инвентаря (1.0 = полная цена).
SELL_COEF = max(0.01, _env_float("SELL_COEF", "1.0"))

# Реферальный бонус: процент от каждого пополнения приглашённого друга.
REFERRAL_PERCENT = min(50, max(0, _env_int("REFERRAL_PERCENT", 10)))


def _parse_admin_ids(raw: str) -> set[int]:
    """Разбирает "123, 456 789" в набор Telegram ID."""
    ids: set[int] = set()
    for part in raw.replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if part.isdigit():
            ids.add(int(part))
    return ids


# Владельцы проекта. Можно вписать ID прямо здесь или задать ADMIN_IDS
# в Railway → Variables (несколько ID через запятую).
# Эти аккаунты всегда видят админ-панель, даже без записи в базе.
DEFAULT_ADMIN_IDS = ""

ADMIN_IDS = _parse_admin_ids(DEFAULT_ADMIN_IDS) | _parse_admin_ids(
    os.getenv("ADMIN_IDS", "")
)

# Дневная сводка админу в бота. Час — UTC; получатели по умолчанию ADMIN_IDS.
DAILY_DIGEST_ENABLED = os.getenv("DAILY_DIGEST_ENABLED", "1").strip().lower() not in {
    "0",
    "false",
    "no",
    "off",
}
DAILY_DIGEST_HOUR_UTC = min(23, max(0, _env_int("DAILY_DIGEST_HOUR_UTC", 9)))
DIGEST_CHAT_IDS = _parse_admin_ids(os.getenv("DIGEST_CHAT_IDS", "")) or ADMIN_IDS

# Numeric Telegram ID of the personal account connected as the gift vault
# through Telegram Business. Never accept another business account as stock.
try:
    TELEGRAM_VAULT_OWNER_ID = int(os.getenv("TELEGRAM_VAULT_OWNER_ID", "0").strip() or 0)
except ValueError:
    TELEGRAM_VAULT_OWNER_ID = 0

# Userbot (MTProto) для передачи NFT-подарков без Telegram Business.
# api_id/api_hash берутся на my.telegram.org, сессия создаётся
# backend/userbot_login.py и хранится только в Railway → Variables.
TELEGRAM_API_ID = _env_int("TELEGRAM_API_ID", 0)
TELEGRAM_API_HASH = os.getenv("TELEGRAM_API_HASH", "").strip()
TELEGRAM_USER_SESSION = os.getenv("TELEGRAM_USER_SESSION", "").strip()

# Максимальный множитель удачи: выше — уже совсем не рыночные шансы.
MAX_LUCK = min(10.0, max(1.0, _env_float("MAX_LUCK", "5")))

# Лимит на потрату Stars банка за один transferGift/upgradeGift.
# 0 = никогда не тратить звёзды банка неявно. Положительное число — явно
# разрешённая сумма, с логированием каждой траты.
VAULT_TRANSFER_STAR_LIMIT = max(0, _env_int("VAULT_TRANSFER_STAR_LIMIT", 0))

# Как часто синхронизировать сток банка с локальной таблицей VaultGift (сек).
VAULT_SYNC_INTERVAL_SECONDS = max(60, _env_int("VAULT_SYNC_INTERVAL_SECONDS", 300))

# Задержка первого запуска воркера банка после старта процесса (сек).
# При передеплое новый контейнер стартует раньше, чем старый умирает:
# если оба сразу ходят в Telegram одной сессией с разных IP, Telegram
# отзывает auth-ключ. Пауза даёт старому контейнеру гарантированно умереть.
VAULT_WORKER_START_DELAY_SECONDS = max(
    0, _env_int("VAULT_WORKER_START_DELAY_SECONDS", 60)
)

# Алерты админам в бота о проблемах банка (мёртвая сессия, зависшая очередь,
# всплеск failed, низкий баланс Stars, пустой сток при живой очереди).
# Получатели — DIGEST_CHAT_IDS. VAULT_LOW_STARS_THRESHOLD — порог баланса
# Stars аккаунта-банка, ниже которого приходит предупреждение.
VAULT_ALERTS_ENABLED = _env_int("VAULT_ALERTS_ENABLED", 1) == 1
VAULT_LOW_STARS_THRESHOLD = max(0, _env_int("VAULT_LOW_STARS_THRESHOLD", 100))

# Требовать ли наличие подарка в банке в момент выигрыша NFT.
# 1 = не выдавать NFT, если нет в банке (вернуть звёзды / другой приз).
# 0 = выдавать из каталога, резервировать при выводе (старое поведение).
VAULT_RESERVE_REQUIRED = _env_int("VAULT_RESERVE_REQUIRED", 1) == 1

# CORS origins. Разделять запятыми.
# Пример: https://t.me/YourBot,https://yourdomain.com
# В продакшене по умолчанию список пуст (только same-origin через прокси
# фронтенда). В локальной разработке разрешены localhost-адреса.
# Wildcard "*" в продакшене игнорируется.
def _parse_cors_origins() -> tuple[str, ...]:
    configured = tuple(
        o.strip().rstrip("/")
        for o in os.getenv("CORS_ORIGINS", "").split(",")
        if o.strip()
    )
    if configured:
        if IS_PRODUCTION:
            return tuple(o for o in configured if o != "*")
        return configured
    if IS_PRODUCTION:
        return ()
    return (
        "http://localhost:5173",
        "http://localhost:8443",
        "http://127.0.0.1:8443",
        "http://localhost:8000",
    )


CORS_ORIGINS = _parse_cors_origins()

# URL Mini App для кнопки в приветственном сообщении бота (/start).
# По умолчанию — первый http-origin из CORS_ORIGINS.
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip().rstrip("/") or next(
    (o.rstrip("/") for o in CORS_ORIGINS if o.startswith("http")), ""
)
