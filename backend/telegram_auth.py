"""Проверка подписи Telegram WebApp.

Без проверки `initData` клиент может прислать любой telegram_id и играть
от имени чужого аккаунта. Подпись проверяется по алгоритму из документации
Telegram: HMAC-SHA256 с ключом, производным от токена бота.

Переменные окружения:
- TELEGRAM_BOT_TOKEN — токен бота. В продакшене обязателен, иначе запросы
  отклоняются (fail-closed).
- ALLOW_DEV_AUTH — явно разрешить запросы без initData для локальной
  разработки. По умолчанию 0. В продакшене флаг игнорируется.
- TELEGRAM_AUTH_MAX_AGE — максимальный возраст initData в секундах (86400 = сутки).
"""

import hashlib
import hmac
import json
import os
import secrets
import time
from urllib.parse import parse_qs, parse_qsl

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from config import IS_PRODUCTION
from database import User, get_session

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
ALLOW_DEV_AUTH = os.getenv("ALLOW_DEV_AUTH", "0").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
try:
    TELEGRAM_AUTH_MAX_AGE = int(os.getenv("TELEGRAM_AUTH_MAX_AGE", "86400"))
except ValueError:
    TELEGRAM_AUTH_MAX_AGE = 86400

MAX_INIT_DATA_LENGTH = 8192
MAX_AUTH_BODY_BYTES = 1_000_000
AUTH_FUTURE_SKEW_SECONDS = 300

INIT_DATA_HEADER = "X-Telegram-Init-Data"


def _dev_auth_allowed() -> bool:
    """Обход подписи допустим только вне продакшена и при явном флаге."""
    return bool(ALLOW_DEV_AUTH) and not IS_PRODUCTION


def get_init_data(
    x_telegram_init_data: str | None = Header(default=None, alias=INIT_DATA_HEADER),
) -> str | None:
    """Достаёт подписанные данные Telegram из заголовка запроса."""
    return x_telegram_init_data


def start_param_from_init_data(init_data: str | None) -> str | None:
    """Достаёт start_param из initData (реф-код или payload диплинка)."""
    if not init_data or len(init_data) > MAX_INIT_DATA_LENGTH:
        return None
    try:
        value = dict(parse_qsl(init_data, keep_blank_values=True)).get("start_param")
    except Exception:  # noqa: BLE001 — битый initData не должен ломать запрос
        return None
    value = (value or "").strip()
    return value or None


async def generate_ref_code(session: AsyncSession) -> str | None:
    """Уникальный реферальный код для нового пользователя."""
    for _ in range(10):
        candidate = secrets.token_urlsafe(8)[:10]
        exists = await session.scalar(
            select(User.id).where(User.ref_code == candidate)
        )
        if not exists:
            return candidate
    return None


async def resolve_referrer(
    session: AsyncSession, telegram_id: int, start_param: str | None
) -> User | None:
    """Ищет пригласившего по реф-коду; самореферал запрещён."""
    code = (start_param or "").strip()
    if not code:
        return None
    referrer = await session.scalar(select(User).where(User.ref_code == code))
    if referrer is None or int(referrer.telegram_id) == int(telegram_id):
        return None
    return referrer


async def link_referral(
    session: AsyncSession,
    telegram_id: int,
    start_param: str | None,
    *,
    username: str | None = None,
) -> bool:
    """Привязывает игрока к пригласившему по реф-коду.

    Создаёт пользователя, если его ещё нет (например, сразу после /start
    с реф-кодом, до первого открытия Mini App). Уже привязанного игрока
    не переписывает. Коммит — на вызывающем коде.
    """
    referrer = await resolve_referrer(session, telegram_id, start_param)
    if referrer is None:
        return False
    clean_username = (username or "").strip().lstrip("@") or None
    user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
    if user is None:
        user = User(
            telegram_id=telegram_id,
            username=clean_username,
            ref_code=await generate_ref_code(session),
            referred_by=referrer.id,
        )
        session.add(user)
        try:
            await session.flush()
        except IntegrityError:
            await session.rollback()
            user = await session.scalar(
                select(User).where(User.telegram_id == telegram_id)
            )
            if user is None or user.referred_by is not None:
                return False
            user.referred_by = referrer.id
            await session.flush()
        return True
    if user.referred_by is not None or user.id == referrer.id:
        return False
    user.referred_by = referrer.id
    await session.flush()
    return True


def _validate_signature(init_data: str) -> dict:
    if not TELEGRAM_BOT_TOKEN:
        raise HTTPException(
            status_code=503, detail="Авторизация Telegram не настроена"
        )
    if len(init_data) > MAX_INIT_DATA_LENGTH:
        raise HTTPException(status_code=401, detail="Слишком большие данные Telegram")

    pairs = parse_qsl(init_data, keep_blank_values=True)
    data = dict(pairs)
    received_hash = data.pop("hash", "")
    if not received_hash:
        raise HTTPException(status_code=401, detail="В initData нет подписи")

    check_string = "\n".join(f"{key}={value}" for key, value in sorted(data.items()))
    secret_key = hmac.new(
        b"WebAppData", TELEGRAM_BOT_TOKEN.encode("utf-8"), hashlib.sha256
    ).digest()
    calculated_hash = hmac.new(
        secret_key, check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(calculated_hash, received_hash):
        raise HTTPException(status_code=401, detail="Неверная подпись Telegram")

    try:
        auth_date = int(data.get("auth_date", ""))
    except (TypeError, ValueError):
        auth_date = 0
    now = time.time()
    if auth_date <= 0:
        raise HTTPException(status_code=401, detail="В initData нет времени авторизации")
    if auth_date > now + AUTH_FUTURE_SKEW_SECONDS:
        raise HTTPException(status_code=401, detail="Некорректное время авторизации Telegram")
    if TELEGRAM_AUTH_MAX_AGE > 0 and now - auth_date > TELEGRAM_AUTH_MAX_AGE:
        raise HTTPException(status_code=401, detail="Данные Telegram устарели, откройте приложение заново")

    try:
        user = json.loads(data.get("user", "{}"))
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=401, detail="Некорректный user в initData") from exc

    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(status_code=401, detail="В initData нет пользователя")
    try:
        if int(user["id"]) <= 0:
            raise ValueError
    except (TypeError, ValueError):
        raise HTTPException(status_code=401, detail="Некорректный user в initData") from None
    return user


def _mark_online(telegram_id: int) -> None:
    """Отмечает только уже проверенного игрока для счётчика онлайна."""
    try:
        import live_feed

        live_feed.heartbeat(int(telegram_id))
    except Exception:  # noqa: BLE001 — счётчик никогда не ломает запрос
        pass


def verify_telegram_id(requested_id: int, init_data: str | None) -> int:
    """Сверяет присланный telegram_id с подписью Telegram.

    В продакшене без TELEGRAM_BOT_TOKEN запросы отклоняются (fail-closed).
    В локальной разработке без подписи можно работать только при явном
    ALLOW_DEV_AUTH=1 и только вне продакшена.
    """
    try:
        requested_id = int(requested_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Некорректный telegram_id") from None
    if requested_id <= 0:
        raise HTTPException(status_code=422, detail="Некорректный telegram_id")

    if not TELEGRAM_BOT_TOKEN:
        if _dev_auth_allowed():
            _mark_online(requested_id)
            return requested_id
        raise HTTPException(
            status_code=503,
            detail="Авторизация Telegram не настроена: задайте TELEGRAM_BOT_TOKEN",
        )

    if not init_data:
        if _dev_auth_allowed():
            _mark_online(requested_id)
            return requested_id
        raise HTTPException(
            status_code=401,
            detail="Откройте приложение через Telegram: нет initData",
        )

    user = _validate_signature(init_data)
    authenticated_id = int(user["id"])
    if authenticated_id != requested_id:
        raise HTTPException(
            status_code=403,
            detail="telegram_id не совпадает с подписью Telegram",
        )
    _mark_online(authenticated_id)
    return authenticated_id


async def _body_value(request: Request, field: str):
    """Достаёт поле из тела запроса (JSON или form).

    Нужно для POST-вызовов фронтенда, которые шлют telegram_id/init_data
    в теле, а не в query (upgrade шлёт form без заголовка initData, чтобы
    не триггерить CORS-preflight). Тело читается один раз: Starlette
    кеширует его, и последующий парсинг модели в эндпоинте увидит те же
    данные. Значение не считается доверенным — подпись проверяется ниже.
    """
    try:
        raw_length = request.headers.get("content-length", "")
        if raw_length and int(raw_length) > MAX_AUTH_BODY_BYTES:
            raise HTTPException(status_code=413, detail="Слишком большое тело запроса")
    except ValueError:
        pass
    try:
        body = await request.body()
    except Exception:  # noqa: BLE001 — тело может отсутствовать (GET)
        return None
    if len(body) > MAX_AUTH_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Слишком большое тело запроса")
    if not body:
        return None
    content_type = request.headers.get("content-type", "")
    try:
        if "application/x-www-form-urlencoded" in content_type:
            values = parse_qs(body.decode("utf-8"), keep_blank_values=True)
            raw_values = values.get(field) or []
            return raw_values[-1] if raw_values else None
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if isinstance(payload, dict):
        return payload.get(field)
    return None


async def get_user_with_access(
    request: Request,
    telegram_id: int | None = None,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
) -> User:
    """Проверяет подпись Telegram И доступ пользователя (белый список).

    Админы (is_admin / ADMIN_IDS) проходят всегда.

    telegram_id берётся из query или path-параметра; если его там нет —
    из тела запроса (см. _body_value). Без этого POST-эндпоинты,
    которые шлют telegram_id только в теле, падали с 422.
    init_data берётся из заголовка; если нет — из тела (upgrade шлёт
    init_data полем формы без заголовка, иначе апгрейд всегда падал с 401).
    """
    if telegram_id is None:
        telegram_id = request.path_params.get("telegram_id")
    if telegram_id is None:
        telegram_id = await _body_value(request, "telegram_id")
    if not init_data:
        body_init_data = await _body_value(request, "init_data")
        if body_init_data:
            init_data = str(body_init_data)
    if telegram_id is None:
        raise HTTPException(status_code=422, detail="Не передан telegram_id")
    try:
        telegram_id = int(telegram_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Некорректный telegram_id") from None

    verified_id = verify_telegram_id(telegram_id, init_data)
    
    user = await session.scalar(select(User).where(User.telegram_id == verified_id))
    if user is None:
        raise HTTPException(status_code=404, detail="Пользователь не найден. Нажмите /start в боте.")
    
    # Админы имеют доступ всегда
    from config import ADMIN_IDS
    if verified_id in ADMIN_IDS or (user.is_admin if user else False):
        # Завершаем read-транзакцию зависимости: сессия уже в транзакции после
        # SELECT выше, и хендлеры с собственным session.begin() иначе падают
        # с InvalidRequestError ("A transaction is already begun") -> 500.
        await session.commit()
        return user

    # Проверка белого списка
    if not user.has_access:
        raise HTTPException(
            status_code=403,
            detail="Доступ к боту ограничен. Обратитесь к администратору для получения доступа."
        )

    await session.commit()
    return user


async def get_user(
    request: Request,
    telegram_id: int | None = None,
    session: AsyncSession = Depends(get_session),
    init_data: str | None = Depends(get_init_data),
) -> User:
    """Проверяет подпись Telegram и возвращает/создаёт пользователя.

    НЕ проверяет has_access — бот полностью открыт. Автоматически создаёт
    пользователя при первом заходе (как /api/register).
    """
    if telegram_id is None:
        telegram_id = request.path_params.get("telegram_id")
    if telegram_id is None:
        telegram_id = await _body_value(request, "telegram_id")
    if not init_data:
        body_init_data = await _body_value(request, "init_data")
        if body_init_data:
            init_data = str(body_init_data)
    if telegram_id is None:
        raise HTTPException(status_code=422, detail="Не передан telegram_id")
    try:
        telegram_id = int(telegram_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Некорректный telegram_id") from None

    verified_id = verify_telegram_id(telegram_id, init_data)
    clean_username = None
    if init_data:
        try:
            pairs = parse_qsl(init_data, keep_blank_values=True)
            user_data = json.loads(dict(pairs).get("user", "{}"))
            clean_username = (user_data.get("username") or "").strip().lstrip("@") or None
        except Exception:
            pass
    referrer = await resolve_referrer(
        session, verified_id, start_param_from_init_data(init_data)
    )

    user = await session.scalar(select(User).where(User.telegram_id == verified_id))
    if user is None:
        # Авто-регистрация: создаём пользователя с реф-кодом
        user = User(
            telegram_id=verified_id,
            username=clean_username,
            ref_code=await generate_ref_code(session),
            referred_by=referrer.id if referrer is not None else None,
        )
        session.add(user)
        try:
            await session.flush()
        except IntegrityError:
            await session.rollback()
            user = await session.scalar(select(User).where(User.telegram_id == verified_id))
            if user is None:
                raise HTTPException(status_code=500, detail="Не удалось создать пользователя")

    # Обновляем username и привязываем реферала, если их ещё не было
    if clean_username and clean_username != user.username:
        user.username = clean_username
    if (
        user.referred_by is None
        and referrer is not None
        and referrer.id != user.id
    ):
        user.referred_by = referrer.id

    await session.commit()
    return user
