"""Sentry опционален: без SENTRY_DSN инициализация — no-op."""

from __future__ import annotations

import pytest

import main


def test_init_sentry_without_dsn_is_noop(monkeypatch):
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    assert main._init_sentry() is False


def test_init_sentry_with_dsn(monkeypatch):
    pytest.importorskip("sentry_sdk")
    monkeypatch.setenv("SENTRY_DSN", "https://public@example.com/1")
    assert main._init_sentry() is True
