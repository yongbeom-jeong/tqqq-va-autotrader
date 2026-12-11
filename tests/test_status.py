from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from config import Settings
from main import build_dry_run, build_status, choose_account, run_live
from toss.client import TossAPIError, TossClient
from toss.market import current_us_session


class FakeResponse:
    def __init__(self, status, payload, headers=None):
        self.status_code, self._payload = status, payload
        self.headers, self.reason = headers or {}, "error"
        self.ok = 200 <= status < 300

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses, self.calls = iter(responses), []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return next(self.responses)


def settings(**overrides):
    values = dict(client_id="client", client_secret="secret", account_seq=None, max_retries=0)
    values.update(overrides)
    return Settings(**values)


def test_choose_account_prefers_brokerage_and_validates_configured_value():
    accounts = [{"accountSeq": 2, "accountType": "OTHER"}, {"accountSeq": 7, "accountType": "BROKERAGE"}]
    assert choose_account(accounts, None) == "7"
    assert choose_account(accounts, "2") == "2"
    with pytest.raises(RuntimeError, match="was not found"):
        choose_account(accounts, "99")


def test_current_us_session_uses_api_times():
    calendar = {"today": {"regularMarket": {"startTime": "2026-08-07T13:00:00+00:00",
                                                "endTime": "2026-08-07T20:00:00+00:00"}}}
    assert current_us_session(calendar, datetime(2026, 8, 7, 15, tzinfo=timezone.utc)) == "REGULAR"
    assert current_us_session(calendar, datetime(2026, 8, 7, 21, tzinfo=timezone.utc)) == "CLOSED"


@pytest.mark.parametrize("timestamp, expected", [
    ("2026-09-14T08:59:59+09:00", "CLOSED"),
    ("2026-09-14T09:00:00+09:00", "DAY"),
    ("2026-09-14T11:00:00+09:00", "DAY"),
    ("2026-09-14T02:00:00+00:00", "DAY"),
    ("2026-09-14T16:50:00+09:00", "CLOSED"),
    ("2026-09-13T11:00:00+09:00", "CLOSED"),
])
def test_next_business_day_day_market(timestamp, expected):
    calendar = {
        "today": {"date": "2026-09-13", "dayMarket": None},
        "previousBusinessDay": None,
        "nextBusinessDay": {"date": "2026-09-14", "dayMarket": {
            "startTime": "2026-09-14T09:00:00+09:00",
            "endTime": "2026-09-14T16:50:00+09:00",
        }},
    }
    assert current_us_session(calendar, datetime.fromisoformat(timestamp)) == expected


@pytest.mark.parametrize("day_key", ["today", "previousBusinessDay"])
@pytest.mark.parametrize("timestamp, expected", [
    ("2026-09-15T01:00:00+09:00", "REGULAR"),
    ("2026-09-15T05:00:00+09:00", "AFTER"),
    ("2026-09-15T07:00:00+09:00", "CLOSED"),
])
def test_overnight_sessions(day_key, timestamp, expected):
    calendar = {day_key: {
        "regularMarket": {"startTime": "2026-09-14T22:30:00+09:00",
                          "endTime": "2026-09-15T05:00:00+09:00"},
        "afterMarket": {"startTime": "2026-09-15T05:00:00+09:00",
                        "endTime": "2026-09-15T07:00:00+09:00"},
    }}
    assert current_us_session(calendar, datetime.fromisoformat(timestamp)) == expected


def test_us_calendar_uses_us_local_date():
    session = FakeSession([
        FakeResponse(200, {"access_token": "token", "expires_in": 86400}),
        FakeResponse(200, {"result": {"today": {}}}),
    ])
    client = TossClient(settings(), session=session)
    from toss.market import MarketAPI

    MarketAPI(client).us_calendar(datetime(2026, 8, 7).date())
    assert session.calls[-1][2]["params"] == {"date": "2026-08-07"}


def test_http_error_exposes_safe_api_message_without_credentials():
    session = FakeSession([FakeResponse(200, {"access_token": "private-token", "expires_in": 86400}),
                           FakeResponse(403, {"error": {"code": "forbidden", "message": "IP not allowed",
                                                        "requestId": "r1"}})])
    client = TossClient(settings(), session=session)
    with pytest.raises(TossAPIError, match=r"403 \[forbidden\].*requestId: r1") as caught:
        client.get("/api/v1/accounts")
    assert "private-token" not in str(caught.value)
    assert "secret" not in str(caught.value)


def test_oauth_error_parses_flat_standard_response():
    session = FakeSession([FakeResponse(401, {
        "error": "invalid_client", "error_description": "Client authentication failed."
    })])
    with pytest.raises(TossAPIError, match=r"401 \[invalid_client\]: Client authentication failed"):
        TossClient(settings(), session=session).get("/api/v1/accounts")


def test_rate_limit_retries_once(monkeypatch):
    session = FakeSession([
        FakeResponse(200, {"access_token": "token", "expires_in": 86400}),
        FakeResponse(429, {"error": {"code": "rate-limit-exceeded", "message": "Slow down"}},
                     {"Retry-After": "0"}),
        FakeResponse(200, {"result": []}),
    ])
    monkeypatch.setattr("toss.client.time.sleep", lambda _: None)
    client = TossClient(settings(max_retries=1), session=session)
    assert client.get("/api/v1/accounts") == []
    assert len(session.calls) == 3


def test_status_cycle_is_read_only_and_formats_empty_holding():
    responses = [
        FakeResponse(200, {"access_token": "token", "expires_in": 86400}),
        FakeResponse(200, {"result": [{"accountSeq": 1, "accountType": "BROKERAGE"}]}),
        FakeResponse(200, {"result": {"today": {"regularMarket": None}}}),
        FakeResponse(200, {"result": [{"symbol": "TQQQ", "lastPrice": "52.31", "currency": "USD"}]}),
        FakeResponse(200, {"result": {"asks": [{"price": "52.32"}], "bids": [{"price": "52.30"}]}}),
        FakeResponse(200, {"result": {"items": []}}),
        FakeResponse(200, {"result": {"currency": "USD", "cashBuyingPower": "1000.5"}}),
        FakeResponse(200, {"result": {"orders": [], "nextCursor": None, "hasNext": False}}),
    ]
    session = FakeSession(responses)
    output = build_status(settings(), TossClient(settings(), session=session))
    assert "Price: $52.31" in output
    assert "Quantity: 0" in output
    assert "Open TQQQ Orders\nNone" in output
    assert [method for method, _, _ in session.calls].count("POST") == 1
    assert session.calls[-1][2]["params"] == {"status": "OPEN", "symbol": "TQQQ"}


def test_live_run_closed_market_exits_successfully_without_order_calls():
    responses = [
        FakeResponse(200, {"access_token": "token", "expires_in": 86400}),
        FakeResponse(200, {"result": [{"accountSeq": 1, "accountType": "BROKERAGE"}]}),
        FakeResponse(200, {"result": {"today": {
            "dayMarket": None, "preMarket": None, "regularMarket": None, "afterMarket": None
        }}}),
    ]
    session = FakeSession(responses)
    live_settings = settings(dry_run=False)
    output = run_live(live_settings, TossClient(live_settings, session=session))
    assert output == "LIVE RUN\nUS market session: CLOSED\nNo orders submitted."
    assert [call[1].rsplit("/", 1)[-1] for call in session.calls] == ["token", "accounts", "US"]


@pytest.fixture
def krw_path(tmp_path):
    path = tmp_path / "va.csv"
    today = datetime.now(ZoneInfo("Asia/Seoul")).date()
    path.write_text(
        "date,target_value_krw,lower_band_krw,upper_band_krw\n"
        f"{today},10000000,9000000,11000000\n",
        encoding="utf-8",
    )
    return path


def fx_result():
    now = datetime.now(timezone.utc)
    return {
        "baseCurrency": "USD", "quoteCurrency": "KRW", "midRate": "1500", "rate": "1550",
        "validFrom": (now - timedelta(seconds=30)).isoformat(),
        "validUntil": (now + timedelta(minutes=5)).isoformat(),
    }


def rebalance_responses(fx_response, *, dry_run=False, usd_cash="1000", sgov_sellable="0"):
    responses = [
        FakeResponse(200, {"access_token": "token"}),
        FakeResponse(200, {"result": [{"accountSeq": 1, "accountType": "BROKERAGE"}]}),
        FakeResponse(200, {"result": {"today": {}}}),
        FakeResponse(200, {"result": {"orders": []}}),
        FakeResponse(200, {"result": {"items": [{"symbol": "TQQQ", "quantity": "100"}]}}),
        FakeResponse(200, {"result": [{"symbol": "TQQQ", "lastPrice": "59", "currency": "USD"}]}),
    ]
    if dry_run:
        responses.append(FakeResponse(200, {"result": [{"symbol": "SGOV", "lastPrice": "100", "currency": "USD"}]}))
    return responses + [
        FakeResponse(200, {"result": {"bids": [{"price": "58.95"}], "asks": [{"price": "59.25"}]}}),
        FakeResponse(200, {"result": {"bids": [{"price": "100"}], "asks": [{"price": "100.01"}]}}),
        FakeResponse(200, {"result": {"currency": "USD", "cashBuyingPower": usd_cash}}),
        FakeResponse(200, {"result": {"sellableQuantity": "100"}}),
        FakeResponse(200, {"result": {"sellableQuantity": sgov_sellable}}),
        fx_response,
    ]


def test_dry_run_shows_converted_krw_band_and_usd_order(krw_path):
    config = settings(va_path_file=krw_path)
    session = FakeSession(rebalance_responses(FakeResponse(200, {"result": fx_result()}), dry_run=True))
    output = build_dry_run(config, TossClient(config, session=session))
    assert "Lower band: KRW 9,000,000.00 / $6,000.00" in output
    assert "BUY 2 TQQQ @ $59.25 LIMIT" in output
    assert [url.rsplit("/", 1)[-1] for method, url, _ in session.calls if method == "POST"] == ["token"]


def test_live_run_converts_band_with_mid_rate_and_submits_usd_price(krw_path, tmp_path, monkeypatch):
    monkeypatch.setattr("main.current_us_session", lambda _: "REGULAR")
    config = settings(dry_run=False, va_path_file=krw_path, execution_state_file=tmp_path / "state.json")
    session = FakeSession(rebalance_responses(FakeResponse(200, {"result": fx_result()})) + [
        FakeResponse(200, {"result": {"orderId": "test-order"}}),
        FakeResponse(200, {"result": {"status": "FILLED", "execution": {"filledQuantity": "2"}}}),
    ])
    output = run_live(config, TossClient(config, session=session))
    assert "Initial decision: BUY" in output
    assert session.calls[-3][2]["params"] == {"baseCurrency": "USD", "quoteCurrency": "KRW"}
    order = session.calls[-2]
    assert order[0] == "POST" and order[1].endswith("/api/v1/orders")
    assert order[2]["json"]["price"] == "59.25"
    assert order[2]["json"]["quantity"] == "2"


def test_live_run_refreshes_fx_before_buying_tqqq_after_sgov_sale(krw_path, tmp_path, monkeypatch):
    monkeypatch.setattr("main.current_us_session", lambda _: "REGULAR")
    config = settings(dry_run=False, va_path_file=krw_path, execution_state_file=tmp_path / "state.json")
    initial = rebalance_responses(
        FakeResponse(200, {"result": fx_result()}), usd_cash="0", sgov_sellable="2",
    )
    after_sale = rebalance_responses(FakeResponse(200, {"result": {**fx_result(), "midRate": "1600"}}))
    session = FakeSession(initial + [
        FakeResponse(200, {"result": {"orderId": "sgov-sale"}}),
        FakeResponse(200, {"result": {"status": "FILLED", "execution": {"filledQuantity": "2"}}}),
    ] + after_sale[4:])
    run_live(config, TossClient(config, session=session))
    orders = [args["json"] for method, url, args in session.calls if method == "POST" and url.endswith("/orders")]
    assert [(order["side"], order["symbol"]) for order in orders] == [("SELL", "SGOV")]
    assert sum(url.endswith("/exchange-rate") for _, url, _ in session.calls) == 2


@pytest.mark.parametrize("problem", ["unavailable", "wrong_pair", "expired", "invalid_rate"])
def test_live_run_blocks_orders_without_valid_fx(problem, krw_path, tmp_path, monkeypatch):
    monkeypatch.setattr("main.current_us_session", lambda _: "REGULAR")
    config = settings(dry_run=False, va_path_file=krw_path, execution_state_file=tmp_path / "state.json")
    result = fx_result()
    if problem == "unavailable":
        response = FakeResponse(404, {"error": {"code": "exchange-rate-not-found"}})
    else:
        if problem == "wrong_pair":
            result.update(baseCurrency="KRW", quoteCurrency="USD")
        elif problem == "expired":
            result["validUntil"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        else:
            result["midRate"] = "NaN"
        response = FakeResponse(200, {"result": result})
    session = FakeSession(rebalance_responses(response))
    with pytest.raises((TossAPIError, ValueError), match="exchange.rate|midRate"):
        run_live(config, TossClient(config, session=session))
    assert [url.rsplit("/", 1)[-1] for method, url, _ in session.calls if method == "POST"] == ["token"]
    assert not config.execution_state_file.exists()
