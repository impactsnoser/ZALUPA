"""Передача NFT-подарков через обычный Telegram-аккаунт (MTProto).

Telegram Business для этого не нужен. Отдельный пользовательский аккаунт
подключается через Telethon и передаёт коллекционные подарки методом
``payments.transferStarGift``. Обычные (не коллекционные) подарки Telegram
передавать не умеет — их можно только купить заново и отправить.

Переменные окружения:
    TELEGRAM_API_ID       — api_id с my.telegram.org
    TELEGRAM_API_HASH     — api_hash с my.telegram.org
    TELEGRAM_USER_SESSION — StringSession аккаунта-банка

Сессию создаёт ``backend/userbot_login.py`` один раз локально; строка
хранится только в Railway → Variables.
"""

from __future__ import annotations

import asyncio
import logging
import time

from config import TELEGRAM_API_HASH, TELEGRAM_API_ID, TELEGRAM_USER_SESSION

log = logging.getLogger(__name__)

try:  # Без telethon приложение продолжает работать на старом Business-пути.
    from telethon import TelegramClient, functions, types
    from telethon.errors import FloodWaitError, RPCError
    from telethon.sessions import StringSession

    _AVAILABLE = True
except Exception:  # noqa: BLE001
    _AVAILABLE = False


class UserbotError(RuntimeError):
    """Ошибка userbot с флагом «результат неизвестен» для таймаутов."""

    def __init__(
        self, message: str, *, uncertain: bool = False, permanent: bool = False
    ):
        super().__init__(message)
        self.uncertain = uncertain
        # permanent — повторять бессмысленно (например, у игрока нет username).
        self.permanent = permanent


# Воркер ходит каждые 6 секунд: кэш экономит запросы к Telegram.
STOCK_TTL_SECONDS = 8
STOCK_PAGES = 4
STOCK_PAGE_SIZE = 100
CALL_TIMEOUT = 40.0

_client = None
_client_lock = asyncio.Lock()
_stock_cache: tuple[float, list[dict]] = (0.0, [])


def configured() -> bool:
    """Заданы ли api_id, api_hash и сессия аккаунта-банка."""
    return bool(
        _AVAILABLE
        and TELEGRAM_API_ID
        and TELEGRAM_API_HASH
        and TELEGRAM_USER_SESSION
    )


def status() -> dict:
    """Дешёвое состояние без обращения к Telegram."""
    connected = False
    if _client is not None:
        try:
            connected = bool(_client.is_connected())
        except Exception:  # noqa: BLE001
            connected = False
    return {
        "available": _AVAILABLE,
        "configured": configured(),
        "api_id_set": bool(TELEGRAM_API_ID),
        "api_hash_set": bool(TELEGRAM_API_HASH),
        "session_set": bool(TELEGRAM_USER_SESSION),
        "connected": connected,
    }


async def _get_client():
    global _client
    if not configured():
        raise UserbotError(
            "Userbot не настроен: нужны TELEGRAM_API_ID, TELEGRAM_API_HASH "
            "и TELEGRAM_USER_SESSION."
        )
    async with _client_lock:
        if _client is not None and _client.is_connected():
            return _client
        if _client is None:
            _client = TelegramClient(
                StringSession(TELEGRAM_USER_SESSION),
                TELEGRAM_API_ID,
                TELEGRAM_API_HASH,
                device_model="PresentKlein Vault",
                system_version="1.0",
                app_version="1.0",
            )
        try:
            await asyncio.wait_for(_client.connect(), timeout=CALL_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            raise UserbotError(
                f"Не удалось подключиться к Telegram: {exc}", uncertain=True
            ) from exc
        if not await _client.is_user_authorized():
            try:
                await _client.disconnect()
            except Exception:  # noqa: BLE001
                pass
            _client = None
            raise UserbotError(
                "Сессия userbot не авторизована. Пересоздайте TELEGRAM_USER_SESSION."
            )
        return _client


async def stop() -> None:
    """Аккуратно закрывает соединение при остановке приложения."""
    global _client
    async with _client_lock:
        if _client is not None:
            try:
                await _client.disconnect()
            except Exception:  # noqa: BLE001
                pass
            _client = None


async def _call(request):
    client = await _get_client()
    try:
        return await asyncio.wait_for(client(request), timeout=CALL_TIMEOUT)
    except FloodWaitError as exc:
        raise UserbotError(f"Telegram просит подождать {exc.seconds} с") from exc
    except RPCError as exc:
        raise UserbotError(str(exc)) from exc
    except (asyncio.TimeoutError, OSError) as exc:
        raise UserbotError(f"Таймаут Telegram: {exc}", uncertain=True) from exc


def _titles(gift) -> tuple[str, str]:
    """Возвращает (полное название, базовое имя без #номера)."""
    if isinstance(gift, types.StarGiftUnique):
        title = (gift.title or gift.slug or "").strip()
        base = title.split("#")[0].strip() if "#" in title else title
        return title, base
    if isinstance(gift, types.StarGift):
        title = (gift.title or "").strip()
        return title, title
    return "", ""


def _normalize(saved) -> dict | None:
    """Приводит SavedStarGift к общему виду, понятному gift_vault."""
    gift = getattr(saved, "gift", None)
    if not isinstance(gift, (types.StarGift, types.StarGiftUnique)):
        return None
    title, base = _titles(gift)
    if not title:
        return None

    unique = isinstance(gift, types.StarGiftUnique)
    msg_id = getattr(saved, "msg_id", None)
    slug = getattr(gift, "slug", None) if unique else None
    owned_id = str(msg_id) if msg_id else (f"slug:{slug}" if slug else "")
    if not owned_id:
        return None

    return {
        "owned_gift_id": owned_id,
        "gift": {"title": title, "base_name": base},
        "next_transfer_date": int(getattr(saved, "can_transfer_at", 0) or 0),
        "transfer_star_count": int(getattr(saved, "transfer_stars", 0) or 0),
        "kind": "unique" if unique else "regular",
        "msg_id": msg_id,
        "slug": slug,
        "saved": saved,
    }


async def stock(force: bool = False) -> list[dict]:
    """Все подарки аккаунта-банка: коллекционные и обычные."""
    global _stock_cache
    now = time.monotonic()
    cached_at, cached = _stock_cache
    if not force and cached and now - cached_at < STOCK_TTL_SECONDS:
        return cached

    offset = ""
    out: list[dict] = []
    for _ in range(STOCK_PAGES):
        result = await _call(
            functions.payments.GetSavedStarGiftsRequest(
                peer=types.InputPeerSelf(),
                offset=offset,
                limit=STOCK_PAGE_SIZE,
                # Hosted-подарки нам не принадлежат и не передаются.
                exclude_hosted=True,
            )
        )
        gifts = list(getattr(result, "gifts", []) or [])
        for saved in gifts:
            item = _normalize(saved)
            if item is not None:
                out.append(item)
        offset = getattr(result, "next_offset", None) or ""
        if not offset or len(gifts) < STOCK_PAGE_SIZE:
            break

    _stock_cache = (now, out)
    return out


async def stars_balance() -> int | None:
    """Баланс Telegram Stars аккаунта-банка; None — не удалось узнать."""
    try:
        result = await _call(
            functions.payments.GetStarsStatusRequest(peer=types.InputPeerSelf())
        )
    except UserbotError:
        return None
    return int(getattr(result, "balance", 0) or 0)


async def _resolve_peer(recipient: str | int):
    client = await _get_client()
    try:
        if isinstance(recipient, str) and recipient and not recipient.isdigit():
            peer = await client.get_input_entity(recipient.lstrip("@"))
        else:
            peer = await client.get_input_entity(types.PeerUser(int(recipient)))
    except Exception as exc:  # noqa: BLE001
        raise UserbotError(
            "Не удалось найти получателя. Игроку нужен @username, иначе "
            "аккаунт-банк не сможет передать подарок.",
            permanent=True,
        ) from exc
    if not isinstance(peer, types.InputPeerUser):
        raise UserbotError(
            "Получатель не является обычным пользователем Telegram.",
            permanent=True,
        )
    return peer


async def transfer(item: dict, recipient: str | int) -> None:
    """Передаёт конкретный коллекционный подарок игроку."""
    if item.get("kind") != "unique":
        raise UserbotError(
            "Передать можно только коллекционный (NFT) подарок.", permanent=True
        )

    msg_id = item.get("msg_id")
    slug = item.get("slug")
    if msg_id:
        stargift = types.InputSavedStarGiftUser(msg_id=int(msg_id))
    elif slug:
        stargift = types.InputSavedStarGiftSlug(slug=str(slug))
    else:
        raise UserbotError("У подарка нет msg_id/slug — Telegram не даст его передать.")

    to_peer = await _resolve_peer(recipient)
    await _call(
        functions.payments.TransferStarGiftRequest(stargift=stargift, to_id=to_peer)
    )
    # После передачи сток изменился: следующий проход должен его перечитать.
    _stock_cache = (0.0, [])
