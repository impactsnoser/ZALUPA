"""Проверки безопасности: авторизация Telegram, секреты, лимиты, заголовки."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlencode

import pytest
from fastapi import HTTPException
from starlette.responses import JSONResponse, Response

import admin
import config
import main
import telegram_auth
import wallet

TEST_TOKEN = "123456:TEST-TOKEN-NOT-REAL"


def _signed_init_data(
    user_id: int = 777,
    *,
    auth_date: int | None = None,
    token: str = TEST_TOKEN,
    username: str = "tester",
) -> str:
    fields = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "query_id": "AAEAAAE",
        "user": json.dumps(
            {"id": user_id, "first_name": "Test", "username": username},
            separators=(",", ":"),
        ),
    }
    check_string = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret_key = hmac.new(
        b"WebAppData", token.encode("utf-8"), hashlib.sha256
    ).digest()
    fields["hash"] = hmac.new(
        secret_key, check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return urlencode(fields)


# ----------------------------------------------------------- Telegram initData


def test_verify_telegram_id_fails_closed_without_token(monkeypatch):
    monkeypatch.setattr(telegram_auth, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(telegram_auth, "ALLOW_DEV_AUTH", False)
    monkeypatch.setattr(telegram_auth, "IS_PRODUCTION", False)
    with pytest.raises(HTTPException) as exc:
        telegram_auth.verify_telegram_id(777, None)
    assert exc.value.status_code == 503


def test_dev_bypass_is_ignored_in_production(monkeypatch):
    monkeypatch.setattr(telegram_auth, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(telegram_auth, "ALLOW_DEV_AUTH", True)
    monkeypatch.setattr(telegram_auth, "IS_PRODUCTION", True)
    with pytest.raises(HTTPException) as exc:
        telegram_auth.verify_telegram_id(777, None)
    assert exc.value.status_code == 503


def test_verify_requires_init_data_when_token_configured(monkeypatch):
    monkeypatch.setattr(telegram_auth, "TELEGRAM_BOT_TOKEN", TEST_TOKEN)
    monkeypatch.setattr(telegram_auth, "ALLOW_DEV_AUTH", False)
    with pytest.raises(HTTPException) as exc:
        telegram_auth.verify_telegram_id(777, None)
    assert exc.value.status_code == 401


def test_verify_rejects_mismatched_telegram_id(monkeypatch):
    monkeypatch.setattr(telegram_auth, "TELEGRAM_BOT_TOKEN", TEST_TOKEN)
    monkeypatch.setattr(telegram_auth, "ALLOW_DEV_AUTH", False)
    monkeypatch.setattr(telegram_auth, "_mark_online", lambda _id: None)
    signed = _signed_init_data(777)
    with pytest.raises(HTTPException) as exc:
        telegram_auth.verify_telegram_id(778, signed)
    assert exc.value.status_code == 403
    assert telegram_auth.verify_telegram_id(777, signed) == 777


def test_verify_rejects_tampered_signature(monkeypatch):
    monkeypatch.setattr(telegram_auth, "TELEGRAM_BOT_TOKEN", TEST_TOKEN)
    monkeypatch.setattr(telegram_auth, "ALLOW_DEV_AUTH", False)
    signed = _signed_init_data(777).replace("777", "778", 1)
    with pytest.raises(HTTPException) as exc:
        telegram_auth._validate_signature(signed)
    assert exc.value.status_code == 401


def test_validate_signature_checks_auth_date_and_size(monkeypatch):
    monkeypatch.setattr(telegram_auth, "TELEGRAM_BOT_TOKEN", TEST_TOKEN)
    monkeypatch.setattr(telegram_auth, "TELEGRAM_AUTH_MAX_AGE", 60)

    expired = _signed_init_data(777, auth_date=int(time.time()) - 3600)
    with pytest.raises(HTTPException) as exc:
        telegram_auth._validate_signature(expired)
    assert exc.value.status_code == 401

    future = _signed_init_data(777, auth_date=int(time.time()) + 3600)
    with pytest.raises(HTTPException) as exc:
        telegram_auth._validate_signature(future)
    assert exc.value.status_code == 401

    too_long = _signed_init_data(777) + "&padding=" + "a" * 9000
    with pytest.raises(HTTPException) as exc:
        telegram_auth._validate_signature(too_long)
    assert exc.value.status_code == 401


def test_start_param_from_init_data_limited(monkeypatch):
    assert telegram_auth.start_param_from_init_data("start_param=ref123") == "ref123"
    assert telegram_auth.start_param_from_init_data(
        "start_param=ref123&" + "x" * (telegram_auth.MAX_INIT_DATA_LENGTH + 1)
    ) is None


def test_verify_rejects_non_positive_telegram_id(monkeypatch):
    monkeypatch.setattr(telegram_auth, "ALLOW_DEV_AUTH", True)
    monkeypatch.setattr(telegram_auth, "IS_PRODUCTION", False)
    for value in (0, -5):
        with pytest.raises(HTTPException) as exc:
            telegram_auth.verify_telegram_id(value, None)
        assert exc.value.status_code == 422


# --------------------------------------------------------------- ownership


def test_main_ensure_same_user_rejects_foreign_id():
    user = MagicMock(telegram_id=10)
    main._ensure_same_user(user, 10)
    with pytest.raises(HTTPException) as exc:
        main._ensure_same_user(user, 11)
    assert exc.value.status_code == 403


async def test_wallet_ensure_same_user_rejects_foreign_id():
    user = MagicMock(telegram_id=10)
    await wallet._ensure_same_user(user, 10)
    with pytest.raises(HTTPException) as exc:
        await wallet._ensure_same_user(user, 11)
    assert exc.value.status_code == 403


def test_invoice_link_validation():
    assert (
        wallet._validate_invoice_link("https://t.me/$abc123")
        == "https://t.me/$abc123"
    )
    assert (
        wallet._validate_invoice_link("https://telegram.me/invoice")
        == "https://telegram.me/invoice"
    )
    for bad in (
        None,
        "",
        "javascript:alert(1)",
        "https://evil.example/invoice",
        "https://t.me/invoice\nX-Injected: 1",
        "https://t.me/" + "a" * 2048,
    ):
        with pytest.raises(HTTPException) as exc:
            wallet._validate_invoice_link(bad)
        assert exc.value.status_code == 502


# ------------------------------------------------------------- webhook/auth


async def test_telegram_webhook_fails_closed_without_secret(monkeypatch):
    request = MagicMock()
    session = AsyncMock()
    monkeypatch.setattr(wallet, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(wallet, "TELEGRAM_WEBHOOK_SECRET", "")
    with pytest.raises(HTTPException) as exc:
        await wallet.telegram_webhook(
            request=request,
            x_telegram_bot_api_secret_token="anything",
            session=session,
        )
    assert exc.value.status_code == 503

    monkeypatch.setattr(wallet, "TELEGRAM_BOT_TOKEN", TEST_TOKEN)
    monkeypatch.setattr(wallet, "TELEGRAM_WEBHOOK_SECRET", "")
    with pytest.raises(HTTPException) as exc:
        await wallet.telegram_webhook(
            request=request,
            x_telegram_bot_api_secret_token="anything",
            session=session,
        )
    assert exc.value.status_code == 503

    monkeypatch.setattr(wallet, "TELEGRAM_WEBHOOK_SECRET", "s3cret")
    with pytest.raises(HTTPException) as exc:
        await wallet.telegram_webhook(
            request=request,
            x_telegram_bot_api_secret_token="wrong",
            session=session,
        )
    assert exc.value.status_code == 403
    request.json.assert_not_called()


async def test_admin_root_allowed_without_user_row(monkeypatch):
    monkeypatch.setattr(admin, "ADMIN_IDS", {42})
    monkeypatch.setattr(admin, "verify_telegram_id", lambda tg_id, _data: tg_id)
    session = AsyncMock()
    session.scalar = AsyncMock(return_value=None)
    assert await admin._load_admin(session, 42, None) is None
    with pytest.raises(HTTPException) as exc:
        await admin._load_admin(session, 43, None)
    assert exc.value.status_code == 403


# ----------------------------------------------------- headers/body/CORS


async def test_security_middleware_blocks_oversized_body_and_sets_headers():
    fake_request = SimpleNamespace(
        headers={"content-length": str(main.MAX_REQUEST_BODY_BYTES + 1)},
        url=SimpleNamespace(scheme="https"),
    )
    call_next = AsyncMock()
    response = await main.security_middleware(fake_request, call_next)
    assert response.status_code == 413
    call_next.assert_not_called()
    assert response.headers["strict-transport-security"].startswith("max-age=31536000")
    assert response.headers["x-content-type-options"] == "nosniff"

    ok_request = SimpleNamespace(
        headers={}, url=SimpleNamespace(scheme="http")
    )
    call_next = AsyncMock(return_value=JSONResponse({"ok": True}))
    response = await main.security_middleware(ok_request, call_next)
    assert response.status_code == 200
    assert "strict-transport-security" not in response.headers
    assert response.headers["content-security-policy"] == (
        "default-src 'none'; frame-ancestors 'none'"
    )


def test_apply_security_headers_sets_hsts_behind_https_proxy():
    request = SimpleNamespace(
        headers={"x-forwarded-proto": "https"},
        url=SimpleNamespace(scheme="http"),
    )
    response = Response()
    main._apply_security_headers(request, response)
    assert response.headers["strict-transport-security"].startswith("max-age=31536000")


def test_cors_origins_are_closed_in_production(monkeypatch):
    monkeypatch.setattr(config, "IS_PRODUCTION", True)
    monkeypatch.setenv("CORS_ORIGINS", "*")
    assert config._parse_cors_origins() == ()

    monkeypatch.setenv("CORS_ORIGINS", "*, https://example.com/")
    assert config._parse_cors_origins() == ("https://example.com",)

    monkeypatch.setenv("CORS_ORIGINS", "")
    assert config._parse_cors_origins() == ()

    monkeypatch.setattr(config, "IS_PRODUCTION", False)
    origins = config._parse_cors_origins()
    assert "http://localhost:8443" in origins
