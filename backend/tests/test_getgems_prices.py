"""Getgems Public API: разбор floor-цен и обновление каталога."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import getgems_prices


def test_normalize_name_ignores_case_spaces_and_quotes():
    assert getgems_prices._normalize_name(
        " Durov’s  Cap "
    ) == getgems_prices._normalize_name("durov's cap")
    assert getgems_prices._normalize_name("Plush Pepe") == "plushpepe"


def test_extract_top_floors_and_addresses_handle_garbage():
    payload = {
        "success": True,
        "response": {
            "items": [
                {
                    "place": 1,
                    "floorPrice": 61.98,
                    "collection": {
                        "address": "EQArtisan",
                        "name": "Artisan Brick",
                    },
                },
                {
                    "place": 2,
                    "floorPrice": "7.25",
                    "collection": {"address": "EQString", "name": "String Gift"},
                },
                {
                    "place": 3,
                    "floorPrice": 0,
                    "collection": {"address": "EQZero", "name": "Zero Gift"},
                },
                {
                    "place": 4,
                    "floorPrice": True,
                    "collection": {"address": "EQBool", "name": "Bool Gift"},
                },
                {"place": 5, "floorPrice": 1.0, "collection": "bad"},
                "not-a-dict",
            ]
        },
    }
    floors = getgems_prices.extract_top_floors(payload)
    assert floors == {
        "artisanbrick": pytest.approx(61.98),
        "stringgift": pytest.approx(7.25),
    }
    addresses = getgems_prices.extract_collection_addresses(payload)
    assert addresses["artisanbrick"] == "EQArtisan"
    assert addresses["zerogift"] == "EQZero"
    assert "bad" not in addresses

    assert getgems_prices.extract_top_floors(None) == {}
    assert getgems_prices.extract_top_floors({}) == {}
    assert getgems_prices.extract_top_floors({"response": {"items": []}}) == {}
    assert getgems_prices.extract_collection_addresses({"response": []}) == {}


def test_extract_collection_addresses_from_list_response():
    payload = {
        "success": True,
        "response": {
            "cursor": None,
            "items": [
                {"address": "EQPlush", "name": "Plush Pepe", "type": "TgGift"},
                {"address": "EQCap", "name": "Durov’s Cap", "type": "TgGift"},
                {"address": None, "name": "Bad"},
            ],
        },
    }
    addresses = getgems_prices.extract_collection_addresses(payload)
    assert addresses == {
        "plushpepe": "EQPlush",
        "durovscap": "EQCap",
    }


def test_extract_basic_info_floor():
    assert getgems_prices.extract_basic_info_floor(
        {"success": True, "response": {"floor": 123.45}}
    ) == pytest.approx(123.45)
    assert (
        getgems_prices.extract_basic_info_floor(
            {"success": True, "response": {"floor": None}}
        )
        is None
    )
    assert getgems_prices.extract_basic_info_floor({"response": {}}) is None
    assert getgems_prices.extract_basic_info_floor(None) is None


class FakeResponse:
    def __init__(self, payload, *, status_code=200, headers=None):
        self._payload = payload
        self.status_code = status_code
        self.headers = headers or {}
        self.raise_called = False

    def raise_for_status(self):
        self.raise_called = True
        if self.status_code >= 400:
            reason = self.headers.get("reason", "")
            suffix = f" {reason}" if reason else ""
            raise RuntimeError(f"{self.status_code}{suffix}")

    def json(self):
        return self._payload


class FakeClient:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    async def get(self, url, *, params=None, headers=None):
        self.calls.append((url, params, headers))
        if callable(self.handler):
            return self.handler(url, params, headers)
        return self.handler


async def test_fetch_collection_floors_uses_getgems_top_and_fallback(monkeypatch):
    monkeypatch.setattr(getgems_prices, "GETGEMS_API_KEY", "secret-key")
    monkeypatch.setattr(
        getgems_prices, "GETGEMS_BASE_URL", "https://example.test/public-api"
    )

    top_payload = {
        "success": True,
        "response": {
            "cursor": None,
            "items": [
                {
                    "place": 1,
                    "floorPrice": 61.98,
                    "collection": {
                        "address": "EQArtisan",
                        "name": "Artisan Brick",
                    },
                }
            ],
        },
    }
    collections_payload = {
        "success": True,
        "response": {
            "cursor": None,
            "items": [
                {"address": "EQPlush", "name": "Plush Pepe"},
                {"address": "EQArtisan", "name": "Artisan Brick"},
            ],
        },
    }
    basic_info_payload = {
        "success": True,
        "response": {"contract_address": "EQPlush", "name": "Plush Pepe", "floor": 123.5},
    }

    def route(url, params, headers):
        if url.endswith("/v1/gifts/collections/top"):
            return FakeResponse(top_payload)
        if url.endswith("/v1/gifts/collections"):
            return FakeResponse(collections_payload)
        if url.endswith("/v1/collection/basic-info/EQPlush"):
            return FakeResponse(basic_info_payload)
        raise AssertionError(f"unexpected url: {url}")

    client = FakeClient(route)
    floors = await getgems_prices.fetch_collection_floors(
        client, names=["Artisan Brick", "Plush Pepe", "Unknown"]
    )

    assert floors["artisanbrick"] == pytest.approx(61.98)
    assert floors["plushpepe"] == pytest.approx(123.5)
    assert "unknown" not in floors

    top_call = client.calls[0]
    assert top_call[0] == "https://example.test/public-api/v1/gifts/collections/top"
    assert top_call[1] == {"kind": "all", "limit": 100}
    assert top_call[2]["Authorization"] == "secret-key"
    assert top_call[2]["Accept"] == "application/json"

    list_call = client.calls[1]
    assert list_call[0] == "https://example.test/public-api/v1/gifts/collections"
    assert list_call[2]["Authorization"] == "secret-key"

    basic_call = client.calls[2]
    assert basic_call[0].endswith("/v1/collection/basic-info/EQPlush")
    assert "Authorization" not in basic_call[2]


async def test_fetch_collection_floors_returns_only_target_names_from_top(monkeypatch):
    monkeypatch.setattr(getgems_prices, "GETGEMS_API_KEY", "secret-key")
    monkeypatch.setattr(
        getgems_prices, "GETGEMS_BASE_URL", "https://example.test/public-api"
    )
    payload = {
        "success": True,
        "response": {
            "cursor": None,
            "items": [
                {
                    "place": 1,
                    "floorPrice": 10.0,
                    "collection": {"address": "EQ1", "name": "Plush Pepe"},
                },
                {
                    "place": 2,
                    "floorPrice": 20.0,
                    "collection": {"address": "EQ2", "name": "Other Gift"},
                },
            ],
        },
    }
    client = FakeClient(FakeResponse(payload))

    floors = await getgems_prices.fetch_collection_floors(
        client, names=["Plush Pepe"]
    )

    assert floors == {"plushpepe": pytest.approx(10.0)}
    # Всё нашлось в топе — список коллекций не запрашиваем.
    assert len(client.calls) == 1


async def test_fetch_collection_floors_requires_key(monkeypatch):
    monkeypatch.setattr(getgems_prices, "GETGEMS_API_KEY", "")
    with pytest.raises(RuntimeError):
        await getgems_prices.fetch_collection_floors(FakeClient(FakeResponse({})))


async def test_fetch_collection_floors_reports_429(monkeypatch):
    monkeypatch.setattr(getgems_prices, "GETGEMS_API_KEY", "secret-key")
    response = FakeResponse(
        {}, status_code=429, headers={"Retry-After": "30"}
    )

    async def fake_fetch_top(client):
        await getgems_prices._request_json(
            client, "/v1/gifts/collections/top"
        )

    with pytest.raises(RuntimeError, match="Retry|30"):
        await fake_fetch_top(FakeClient(response))


async def test_apply_collection_floors_updates_only_matched_gifts(monkeypatch):
    monkeypatch.setattr(getgems_prices, "STARS_PER_TON", 100)
    gifts = [
        SimpleNamespace(name="Plush Pepe", price_stars=699900),
        SimpleNamespace(name="Durov’s Cap", price_stars=1),
        SimpleNamespace(name="Unknown Gift", price_stars=500),
    ]

    class FakeResult:
        def all(self):
            return gifts

    class FakeSession:
        async def scalars(self, statement):
            return FakeResult()

    floors = {
        "plushpepe": 1234.56,
        "durovscap": 200,
    }
    stats = await getgems_prices.apply_collection_floors(FakeSession(), floors)

    assert gifts[0].price_stars == 123456
    assert gifts[1].price_stars == 20000
    assert gifts[2].price_stars == 500
    assert stats == {"total": 3, "matched": 2, "updated": 2, "unmatched": 1}


class FakeTransaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class FakeSessionContext:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def begin(self):
        return FakeTransaction()


async def test_sync_prices_updates_gifts_and_status(monkeypatch):
    monkeypatch.setattr(getgems_prices, "GETGEMS_API_KEY", "secret-key")
    monkeypatch.setattr(getgems_prices, "_last_sync_at", None)
    monkeypatch.setattr(getgems_prices, "_last_result", None)

    async def fake_fetch(*, client=None, names=None):
        assert "Plush Pepe" in names
        return {"plushpepe": 1234.5, "artisanbrick": 61.98}

    async def fake_apply(session, floors):
        assert floors["artisanbrick"] == pytest.approx(61.98)
        return {"total": 124, "matched": 2, "updated": 1, "unmatched": 122}

    monkeypatch.setattr(getgems_prices, "fetch_collection_floors", fake_fetch)
    monkeypatch.setattr(getgems_prices, "apply_collection_floors", fake_apply)
    monkeypatch.setattr(getgems_prices, "SessionLocal", FakeSessionContext)

    stats = await getgems_prices.sync_prices()

    assert stats["matched"] == 2
    assert stats["collections"] == 2
    assert "duration_ms" in stats
    status = getgems_prices.status()
    assert status["configured"] is True
    assert status["last_success_at"] is not None
    assert status["last_result"]["updated"] == 1


async def test_sync_prices_keeps_db_on_api_error(monkeypatch):
    monkeypatch.setattr(getgems_prices, "GETGEMS_API_KEY", "secret-key")
    monkeypatch.setattr(getgems_prices, "_last_sync_at", None)
    monkeypatch.setattr(getgems_prices, "_last_result", None)

    async def fail_fetch(*, client=None, names=None):
        raise RuntimeError("401 Unauthorized")

    def fail_session():
        raise AssertionError("БД не должна трогаться при ошибке API")

    monkeypatch.setattr(getgems_prices, "fetch_collection_floors", fail_fetch)
    monkeypatch.setattr(getgems_prices, "SessionLocal", fail_session)

    result = await getgems_prices.sync_prices()

    assert "401 Unauthorized" in result["error"]
    assert getgems_prices.status()["last_success_at"] is None
    assert "401 Unauthorized" in getgems_prices.status()["last_result"]["error"]


def test_apply_floors_to_cases_replaces_catalog_values_only():
    cases = [
        {
            "id": "demo",
            "price": 1,
            "prizes": [
                {
                    "id": "nothing",
                    "name": "Ничего",
                    "value": 0,
                    "weight": 9000,
                    "kind": "nothing",
                },
                {"id": "bear", "name": "Мишка", "value": 0.15, "weight": 500},
                {"id": "plush", "name": "Plush Pepe", "value": 100, "weight": 500},
            ],
        }
    ]
    live = getgems_prices.apply_floors_to_cases(cases, {"plushpepe": 123.45})

    # Исходный список не мутирован, веса и состав сохранены.
    assert cases[0]["prizes"][2]["value"] == 100
    assert [p["weight"] for p in live[0]["prizes"]] == [9000, 500, 500]
    assert live[0]["prizes"][0]["value"] == 0
    assert live[0]["prizes"][1]["value"] == 0.15
    assert live[0]["prizes"][2]["value"] == pytest.approx(123.45)


def test_apply_floors_to_pool_updates_by_name_and_sorts():
    pool = [
        {"id": "a", "name": "Cheap Gift", "ton": 1.0},
        {"id": "b", "name": "Plush Pepe", "ton": 100.0},
    ]
    live = getgems_prices.apply_floors_to_pool(
        pool, {"plushpepe": 0.5, "cheapgift": 0.25}
    )

    assert [(gift["id"], gift["ton"]) for gift in live] == [
        ("a", 0.25),
        ("b", 0.5),
    ]
    assert pool[1]["ton"] == 100.0


def test_lookup_price_stars_matches_normalized_name_with_fallback():
    price_map = {"plushpepe": 12345}
    assert getgems_prices.lookup_price_stars(price_map, "Plush  Pepe", 1) == 12345
    assert getgems_prices.lookup_price_stars(price_map, "Мишка", 15) == 15
    assert getgems_prices.lookup_price_stars(price_map, None, 0) == 0
