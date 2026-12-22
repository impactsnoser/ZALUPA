"""Gift Asset API: разбор флоров и обновление цен каталога."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import gift_prices


def test_normalize_name_ignores_case_spaces_and_quotes():
    assert gift_prices._normalize_name(" Durov’s  Cap ") == gift_prices._normalize_name(
        "durov's cap"
    )
    assert gift_prices._normalize_name("Plush Pepe") == "plushpepe"


def test_extract_collection_floors_takes_min_positive_provider():
    payload = {
        "collection_floors": {
            "Artisan Brick": {
                "getgems": 75,
                "mrkt": 61.98,
                "portals": 73.4,
                "tonnel": 79,
                "last_update": "2026-04-12T21:26:33+00:00",
            },
            "Zero Provider": {"getgems": 0, "mrkt": None, "portals": 12.5},
            "String Price": {"getgems": "7.25", "tonnel": "n/a"},
            "Empty": {"getgems": None, "last_update": "bad"},
            "Bad": "not-a-dict",
        }
    }
    floors = gift_prices.extract_collection_floors(payload)
    assert floors["artisanbrick"] == pytest.approx(61.98)
    assert floors["zeroprovider"] == pytest.approx(12.5)
    assert floors["stringprice"] == pytest.approx(7.25)
    assert "empty" not in floors
    assert "bad" not in floors


def test_extract_collection_floors_handles_garbage():
    assert gift_prices.extract_collection_floors(None) == {}
    assert gift_prices.extract_collection_floors({}) == {}
    assert gift_prices.extract_collection_floors({"collection_floors": []}) == {}


async def test_apply_collection_floors_updates_only_matched_gifts(monkeypatch):
    monkeypatch.setattr(gift_prices, "STARS_PER_TON", 100)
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
    stats = await gift_prices.apply_collection_floors(FakeSession(), floors)

    assert gifts[0].price_stars == 123456
    assert gifts[1].price_stars == 20000
    assert gifts[2].price_stars == 500
    assert stats == {"total": 3, "matched": 2, "updated": 2, "unmatched": 1}


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload
        self.raise_called = False

    def raise_for_status(self):
        self.raise_called = True

    def json(self):
        return self._payload


class FakeClient:
    def __init__(self, response):
        self.response = response
        self.calls = []

    async def get(self, url, *, params=None, headers=None):
        self.calls.append((url, params, headers))
        return self.response


async def test_fetch_collection_floors_uses_api_key_and_price_list(monkeypatch):
    monkeypatch.setattr(gift_prices, "GIFT_ASSET_API_KEY", "secret-key")
    monkeypatch.setattr(gift_prices, "GIFT_ASSET_BASE_URL", "https://example.test")
    client = FakeClient(
        FakeResponse(
            {
                "collection_floors": {
                    "Artisan Brick": {"getgems": 75, "mrkt": 61.98},
                }
            }
        )
    )

    floors = await gift_prices.fetch_collection_floors(client)

    assert floors == {"artisanbrick": pytest.approx(61.98)}
    url, params, headers = client.calls[0]
    assert url == "https://example.test/api/v1/gifts/get_gifts_price_list"
    assert params == {"models": "true"}
    assert headers["X-API-Key"] == "secret-key"
    assert client.response.raise_called is True


async def test_fetch_collection_floors_requires_key(monkeypatch):
    monkeypatch.setattr(gift_prices, "GIFT_ASSET_API_KEY", "")
    with pytest.raises(RuntimeError):
        await gift_prices.fetch_collection_floors(FakeClient(FakeResponse({})))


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
    monkeypatch.setattr(gift_prices, "GIFT_ASSET_API_KEY", "secret-key")
    monkeypatch.setattr(gift_prices, "_last_sync_at", None)
    monkeypatch.setattr(gift_prices, "_last_result", None)

    async def fake_fetch():
        return {"plushpepe": 1234.5, "artisanbrick": 61.98}

    async def fake_apply(session, floors):
        assert floors["artisanbrick"] == pytest.approx(61.98)
        return {"total": 124, "matched": 2, "updated": 1, "unmatched": 122}

    monkeypatch.setattr(gift_prices, "fetch_collection_floors", fake_fetch)
    monkeypatch.setattr(gift_prices, "apply_collection_floors", fake_apply)
    monkeypatch.setattr(gift_prices, "SessionLocal", FakeSessionContext)

    stats = await gift_prices.sync_prices()

    assert stats["matched"] == 2
    assert stats["collections"] == 2
    assert "duration_ms" in stats
    status = gift_prices.status()
    assert status["configured"] is True
    assert status["last_success_at"] is not None
    assert status["last_result"]["updated"] == 1


def test_apply_floors_to_cases_replaces_catalog_values_only():
    cases = [
        {
            "id": "demo",
            "price": 1,
            "prizes": [
                {"id": "nothing", "name": "Ничего", "value": 0, "weight": 9000, "kind": "nothing"},
                {"id": "bear", "name": "Мишка", "value": 0.15, "weight": 500},
                {"id": "plush", "name": "Plush Pepe", "value": 100, "weight": 500},
            ],
        }
    ]
    live = gift_prices.apply_floors_to_cases(
        cases, {"plushpepe": 123.45}
    )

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
    live = gift_prices.apply_floors_to_pool(pool, {"plushpepe": 0.5, "cheapgift": 0.25})

    assert [(gift["id"], gift["ton"]) for gift in live] == [
        ("a", 0.25),
        ("b", 0.5),
    ]
    assert pool[1]["ton"] == 100.0


def test_lookup_price_stars_matches_normalized_name_with_fallback():
    price_map = {"plushpepe": 12345}
    assert gift_prices.lookup_price_stars(price_map, "Plush  Pepe", 1) == 12345
    assert gift_prices.lookup_price_stars(price_map, "Мишка", 15) == 15
    assert gift_prices.lookup_price_stars(price_map, None, 0) == 0


async def test_sync_prices_keeps_db_on_api_error(monkeypatch):
    monkeypatch.setattr(gift_prices, "GIFT_ASSET_API_KEY", "secret-key")
    monkeypatch.setattr(gift_prices, "_last_sync_at", None)
    monkeypatch.setattr(gift_prices, "_last_result", None)

    async def fail_fetch():
        raise RuntimeError("401 Unauthorized")

    def fail_session():
        raise AssertionError("БД не должна трогаться при ошибке API")

    monkeypatch.setattr(gift_prices, "fetch_collection_floors", fail_fetch)
    monkeypatch.setattr(gift_prices, "SessionLocal", fail_session)

    result = await gift_prices.sync_prices()

    assert "401 Unauthorized" in result["error"]
    assert gift_prices.status()["last_success_at"] is None
    assert "401 Unauthorized" in gift_prices.status()["last_result"]["error"]
