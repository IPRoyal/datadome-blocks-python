"""End to end through the local mock proxy, with Requests and HTTPX.

The mock proxy answers with the hand-built DataDome responses, so these tests
check the whole path: proxy credentials, IPRoyal session options in the
password, headers, cookies per session, the classifier and the retry steps.
No network needed.
"""

import json

import pytest

import dd_diagnose as dd
from dd_client import (
    DataDomeAwareClient,
    HttpxTransport,
    MobilePool,
    RateLimiter,
    RequestsTransport,
    ResidentialPool,
)
from conftest import TARGET_URL, load_fixture

TRANSPORTS = [RequestsTransport, HttpxTransport]


class NoJitter:
    def random(self):
        return 0.0


def residential_via(mock_proxy, **kwargs):
    ids = iter(["sess0001", "sess0002", "sess0003", "sess0004"])
    return ResidentialPool(
        "user123", "pass321", host="127.0.0.1", port=mock_proxy.port,
        session_factory=lambda: next(ids), **kwargs,
    )


def client_for(transport_cls, pool, **kwargs):
    sleeps = []
    client = DataDomeAwareClient(
        pool,
        transport=transport_cls(),
        limiter=RateLimiter(0.0, sleep=lambda seconds: None),
        sleep=sleeps.append,
        rng=NoJitter(),
        **kwargs,
    )
    return client, sleeps


@pytest.mark.parametrize("transport_cls", TRANSPORTS)
def test_plain_request_reaches_proxy_with_iproyal_password(mock_proxy, transport_cls):
    client, _ = client_for(transport_cls, residential_via(mock_proxy, country="fr"))
    result = client.get(TARGET_URL)
    client.close()
    assert result.ok
    echoed = json.loads(result.response.text)
    assert echoed["url"] == TARGET_URL
    assert echoed["username"] == "user123"
    assert echoed["password"] == "pass321_country-fr_session-sess0001_lifetime-10m"
    assert echoed["headers"]["User-Agent"].startswith("datadome-blocks-python/")


@pytest.mark.parametrize("transport_cls", TRANSPORTS)
@pytest.mark.parametrize("fixture", ["dd_block_html_minimal", "dd_block_json_minimal"])
def test_block_through_proxy_waits_and_changes_session(mock_proxy, transport_cls, fixture):
    mock_proxy.respond(*load_fixture(fixture))
    client, sleeps = client_for(transport_cls, residential_via(mock_proxy))
    result = client.get(TARGET_URL)
    client.close()

    assert result.ok
    assert sleeps == [20]
    assert [a.diagnosis.kind for a in result.attempts] == [dd.DATADOME_BLOCK, dd.OK]
    assert result.attempts[0].diagnosis.x_dd_b == "1"
    assert [r["password"] for r in mock_proxy.seen] == [
        "pass321_session-sess0001_lifetime-10m",
        "pass321_session-sess0002_lifetime-10m",
    ]


@pytest.mark.parametrize("transport_cls", TRANSPORTS)
def test_repeated_blocks_switch_from_residential_to_mobile(mock_proxy, transport_cls):
    mock_proxy.respond(*load_fixture("dd_block_html_minimal"))
    mock_proxy.respond(*load_fixture("dd_block_json_minimal"))
    mobile = MobilePool([mock_proxy.url("mobileuser", "mobilepass")])
    client, sleeps = client_for(transport_cls, residential_via(mock_proxy), fallback=mobile)
    result = client.get(TARGET_URL)
    client.close()

    assert result.ok
    assert sleeps == [20, 40]
    assert [(r["username"], r["password"]) for r in mock_proxy.seen] == [
        ("user123", "pass321_session-sess0001_lifetime-10m"),
        ("user123", "pass321_session-sess0002_lifetime-10m"),
        ("mobileuser", "mobilepass"),
    ]


@pytest.mark.parametrize("transport_cls", TRANSPORTS)
def test_stops_after_max_blocks_through_proxy(mock_proxy, transport_cls):
    for _ in range(3):
        mock_proxy.respond(*load_fixture("dd_block_json_minimal"))
    client, _ = client_for(transport_cls, residential_via(mock_proxy), max_blocks=3)
    result = client.get(TARGET_URL)
    client.close()

    assert result.diagnosis.kind == dd.DATADOME_BLOCK
    assert len(mock_proxy.seen) == 3
    assert result.diagnosis.challenge_path == "geo.captcha-delivery.com/captcha/"


@pytest.mark.parametrize("transport_cls", TRANSPORTS)
def test_cookies_stay_with_their_ip(mock_proxy, transport_cls):
    """A Set-Cookie from one session is sent again on that session only."""
    mock_proxy.respond(200, {"Set-Cookie": "datadome=abc123; Path=/"}, "first")
    pool = residential_via(mock_proxy)
    client, _ = client_for(transport_cls, pool)
    client.get(TARGET_URL)
    client.get(TARGET_URL)       # same session: cookie sent
    pool.next()
    client.get(TARGET_URL)       # new session: fresh cookie jar
    client.close()
    cookies = [r["headers"].get("Cookie") for r in mock_proxy.seen]
    assert cookies == [None, "datadome=abc123", None]


@pytest.mark.parametrize("transport_cls", TRANSPORTS)
def test_rate_limit_retries_on_the_same_session(mock_proxy, transport_cls):
    mock_proxy.respond(*load_fixture("rate_limit_429_minimal"))
    client, sleeps = client_for(transport_cls, residential_via(mock_proxy))
    result = client.get(TARGET_URL)
    client.close()

    assert result.ok
    assert sleeps == [12]
    first, second = mock_proxy.seen
    assert first["password"] == second["password"]
