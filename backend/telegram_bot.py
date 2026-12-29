"""Минимальная обёртка над Telegram Bot API.

Нужна для счетов Telegram Stars и настройки вебхука. Без TELEGRAM_BOT_TOKEN
все функции бросают понятную ошибку — приложение продолжает работать,
просто пополнение звёздами недоступно.
"""

from __future__ import annotations

import logging

import httpx

from config import TELEGRAM_BOT_TOKEN

log = logging.getLogger(__name__)

API_BASE = "https://api.telegram.org"
TIMEOUT = 20.0


class BotApiError(RuntimeError):
    """Ошибка Telegram Bot API с человекочитаемым текстом."""

    def __init__(self, message: str, *, uncertain: bool = False):
        super().__init__(message)
        # A timeout can happen after Telegram already processed a transfer.
        self.uncertain = uncertain


async def _call(method: str, payload: dict) -> dict:
    if not TELEGRAM_BOT_TOKEN:
        raise BotApiError(
            "TELEGRAM_BOT_TOKEN не настроен: пополнение через Telegram Stars недоступно."
        )

    url = f"{API_BASE}/bot{TELEGRAM_BOT_TOKEN}/{method}"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post(url, json=payload)
    except httpx.HTTPError as exc:
        # Не логируем текст исключения: в URL запроса есть токен бота.
        log.error("Telegram Bot API %s: сеть недоступна (%s)", method, type(exc).__name__)
        raise BotApiError(
            "Telegram недоступен. Проверьте статус подарка перед повторной попыткой.",
            uncertain=True,
        ) from exc

    try:
        data = response.json()
    except ValueError as exc:
        raise BotApiError("Telegram вернул некорректный ответ.") from exc

    if not data.get("ok"):
        description = data.get("description") or f"HTTP {response.status_code}"
        log.error("Telegram Bot API %s: %s", method, description)
        raise BotApiError(f"Telegram: {description}")

    return data.get("result")


async def create_stars_invoice_link(
    *, title: str, description: str, payload: str, stars: int
) -> str:
    """Создаёт ссылку на счёт в Telegram Stars (валюта XTR)."""
    result = await _call(
        "createInvoiceLink",
        {
            "title": title,
            "description": description,
            "payload": payload,
            "currency": "XTR",
            "prices": [{"label": "Пополнение баланса", "amount": stars}],
        },
    )
    if not isinstance(result, str) or not result:
        raise BotApiError("Telegram не вернул ссылку на счёт.")
    return result


async def answer_pre_checkout_query(query_id: str, ok: bool, error_message: str = "") -> None:
    payload: dict = {"pre_checkout_query_id": query_id, "ok": ok}
    if not ok and error_message:
        payload["error_message"] = error_message
    await _call("answerPreCheckoutQuery", payload)


async def set_webhook(url: str, secret_token: str) -> None:
    await _call(
        "setWebhook",
        {
            "url": url,
            "secret_token": secret_token,
            "allowed_updates": ["message", "pre_checkout_query", "business_connection"],
            "drop_pending_updates": False,
        },
    )


async def delete_webhook() -> None:
    await _call("deleteWebhook", {"drop_pending_updates": False})


async def get_business_account_gifts(
    business_connection_id: str, *, limit: int = 100, offset: int = 0
) -> dict:
    """Fetch owned gifts from the connected Telegram Business account."""
    result = await _call(
        "getBusinessAccountGifts",
        {
            "business_connection_id": business_connection_id,
            "exclude_unique": False,
            "limit": limit,
            "offset": offset,
        },
    )
    return result if isinstance(result, dict) else {}


async def send_message(
    chat_id: int, text: str, reply_markup: dict | None = None
) -> None:
    """Простое сообщение в чат: подсказки владельцу банка, уведомления."""
    payload: dict = {"chat_id": chat_id, "text": text}
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    await _call("sendMessage", payload)


async def notify_user(chat_id: int, text: str) -> None:
    """DM игроку без падения вызывающего кода при недоступности бота."""
    try:
        await send_message(chat_id, text)
    except Exception as exc:  # noqa: BLE001 — уведомление не критично
        log.warning("notify %s failed: %s", chat_id, exc)


async def is_subscribed(channel_username: str, user_id: int) -> bool:
    """Проверяет подписку пользователя на канал через getChatMember.

    Возвращает False, если бот не смог проверить (нет прав, сеть,.cnf ошибка) —
    бесплатный кейс в таком случае не открывается.
    """
    try:
        member = await _call(
            "getChatMember",
            {"chat_id": f"@{channel_username.lstrip('@')}", "user_id": user_id},
        )
    except BotApiError as exc:
        log.warning("getChatMember @%s: %s", channel_username, exc)
        return False
    status = (member or {}).get("status") if isinstance(member, dict) else None
    # 'left'/'kicked' — не подписан; остальные статусы считаем подпиской.
    return status not in (None, "left", "kicked")


async def transfer_business_gift(
    *, business_connection_id: str, owned_gift_id: str, recipient_id: int,
    star_count: int = 0
) -> None:
    """Transfer an owned unique gift to another user.

    Never spend vault Stars implicitly: star_count > 0 only when explicitly
    allowed by VAULT_TRANSFER_STAR_LIMIT.
    """
    payload: dict = {
        "business_connection_id": business_connection_id,
        "owned_gift_id": owned_gift_id,
        "new_owner_chat_id": recipient_id,
    }
    if star_count:
        payload["star_count"] = star_count
    await _call("transferGift", payload)


async def upgrade_business_gift(
    *,
    business_connection_id: str,
    owned_gift_id: str,
    star_count: int = 0,
    keep_original_details: bool = False,
) -> None:
    """Upgrade a regular gift to a unique one.

    Requires can_transfer_and_upgrade_gifts business right.
    Never spend vault Stars implicitly: star_count > 0 only when explicitly allowed.
    """
    payload: dict = {
        "business_connection_id": business_connection_id,
        "owned_gift_id": owned_gift_id,
        "keep_original_details": keep_original_details,
    }
    if star_count:
        payload["star_count"] = star_count
    await _call("upgradeGift", payload)
