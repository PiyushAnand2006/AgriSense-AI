"""Market intelligence tests — normalized structure, filters, trends."""

API = "/api/v1/market"


def test_board_survives_calendar_rollover(client, monkeypatch):
    from datetime import date, timedelta
    from app.services import market_service

    params = {"cropId": "wheat", "marketId": "delhi-azadpur"}
    before = client.get(f"{API}/prices", params=params).json()
    assert len(before) == 1

    class LaterDate(date):
        @classmethod
        def today(cls):
            return date.today() + timedelta(days=40)

    monkeypatch.setattr(market_service, "date", LaterDate)
    assert client.get(f"{API}/prices", params=params).json() == before
    history = client.get(f"{API}/prices/wheat", params={"marketId": params["marketId"]}).json()
    assert history["history"][-1]["date"] == before[0]["lastUpdated"]


def test_markets_catalog(client):
    markets = client.get(f"{API}/markets").json()
    assert len(markets) >= 25
    assert {"id", "name", "city", "state"} <= set(markets[0])
    # National-ish demo coverage: mandis across many states.
    assert len({m["state"] for m in markets}) >= 20


def test_price_board_normalized_structure(client):
    prices = client.get(f"{API}/prices", params={"limit": 100}).json()
    assert len(prices) >= 8  # 8 crops x 8 markets (paginated)
    first = prices[0]
    # Normalized mandi fields — the standardized contract.
    assert {
        "cropId", "cropName", "marketId", "marketName",
        "minPrice", "maxPrice", "modalPrice", "unit", "source",
        "currentPrice", "previousPrice", "changePct",
        "trend7d", "trend14d", "trend30d",
    } <= set(first)
    assert first["unit"] == "quintal"
    assert first["source"] in ("mandi-api", "mandi-db")
    assert first["minPrice"] <= first["modalPrice"] <= first["maxPrice"]


def test_price_board_filters(client):
    wheat = client.get(f"{API}/prices", params={"cropId": "wheat"}).json()
    assert wheat and all(p["cropId"] == "wheat" for p in wheat)
    assert all(p["currentPrice"] > 0 for p in wheat)

    delhi = client.get(f"{API}/prices", params={"state": "Delhi"}).json()
    assert delhi and all(p["marketId"] == "delhi-azadpur" for p in delhi)


def test_price_board_sort_and_pagination(client):
    asc = client.get(f"{API}/prices", params={"sort": "price_asc", "limit": 5}).json()
    values = [p["currentPrice"] for p in asc]
    assert values == sorted(values)
    assert len(asc) == 5

    page2 = client.get(f"{API}/prices", params={"page": 2, "limit": 5}).json()
    assert [p["id"] if "id" in p else p["cropId"] + p["marketId"] for p in page2]


def test_price_history(client):
    response = client.get(f"{API}/prices/wheat", params={"days": 30}).json()
    assert len(response["history"]) == 30
    assert response["currentPrice"] == response["history"][-1]["modalPrice"]
    point = response["history"][0]
    assert {"date", "minPrice", "maxPrice", "modalPrice", "unit"} <= set(point)
    assert response["trends"]["trend7d"] != 0 or response["trends"]["trend30d"] != 0


def test_history_bulk_matches_single_combo_history(client):
    """get_history_bulk must return exactly what per-combo get_history would,
    so the price board's one-query optimization changes nothing user-visible."""
    from app.db.session import SessionLocal
    from app.services.market_service import get_history, get_history_bulk

    with SessionLocal() as db:
        bulk = get_history_bulk(db, days=31)
        assert bulk, "seeded prices must exist"
        for (crop_id, market_id), bulk_rows in list(bulk.items())[:5]:
            single = get_history(db, crop_id, market_id, days=31)
            assert [p.id for p in bulk_rows] == [p.id for p in single]
            # Ordering contract: oldest -> newest, matching get_history().
            dates = [p.price_date for p in bulk_rows]
            assert dates == sorted(dates)


def test_market_trend_is_rule_computed(client):
    body = client.get(f"{API}/trends/wheat", params={"days": 30}).json()
    assert body["direction"] in ("UP", "DOWN", "FLAT")
    assert body["days"] == 30
    # Trend is computed from actual history, not forecast.
    expected_pct = round(
        (body["currentPrice"] - body["startPrice"]) / body["startPrice"] * 100, 2
    )
    assert body["changePct"] == expected_pct
    assert "not a price forecast" in body["note"]
    # No prediction-style fields anywhere.
    assert "confidence" not in body
    assert "status" not in body


def test_unknown_crop_404(client):
    assert client.get(f"{API}/prices/dragonfruit").status_code == 404
    assert client.get(f"{API}/trends/dragonfruit").status_code == 404


def test_latest_per_combo_is_cached_per_day(client, monkeypatch):
    """The whole-table scan runs once per calendar date; later calls reuse it."""
    from app.db.session import SessionLocal
    from app.services import market_service

    calls = {"n": 0}
    original = market_service._compute_latest_per_combo

    def counting(db):
        calls["n"] += 1
        return original(db)

    monkeypatch.setattr(market_service, "_compute_latest_per_combo", counting)
    market_service.clear_latest_combo_cache()

    with SessionLocal() as db:
        first = market_service.latest_per_combo(db)
    with SessionLocal() as db:
        second = market_service.latest_per_combo(db)

    assert calls["n"] == 1
    assert [p.id for p, _, _ in first] == [p.id for p, _, _ in second]

    # The cached list is handed out as a copy — mutating it must not
    # poison the cache for the next caller.
    first.append("poison")
    with SessionLocal() as db:
        third = market_service.latest_per_combo(db)
    assert calls["n"] == 1
    assert all(row != "poison" for row, _, _ in third)


def test_history_bulk_is_cached_per_day(client, monkeypatch):
    """The bulk history fetch runs once per calendar date; later calls reuse it."""
    from app.db.session import SessionLocal
    from app.services import market_service

    calls = {"n": 0}
    original = market_service._compute_history_bulk

    def counting(db, days):
        calls["n"] += 1
        return original(db, days)

    monkeypatch.setattr(market_service, "_compute_history_bulk", counting)
    market_service.clear_market_caches()

    with SessionLocal() as db:
        first = market_service.get_history_bulk(db, days=31)
    with SessionLocal() as db:
        second = market_service.get_history_bulk(db, days=31)

    assert calls["n"] == 1
    assert first.keys() == second.keys()

    # The cached dict is handed out as a shallow copy — mutating it must not
    # poison the cache for the next caller.
    first["poison-key"] = []
    with SessionLocal() as db:
        third = market_service.get_history_bulk(db, days=31)
    assert calls["n"] == 1
    assert "poison-key" not in third
