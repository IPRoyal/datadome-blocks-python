"""The fix applied for each case, with a scripted transport and injected sleep."""

import pytest

import dd_diagnose as dd
from dd_client import (
    DataDomeAwareClient,
    MobilePool,
    RateLimiter,
    ResidentialPool,
    SimpleResponse,
)
from conftest import load_fixture

OK = (200, {"Set-Cookie": "datadome=fine; Path=/"}, "page content")


class ScriptedTransport:
    """Returns the queued responses in order and records each request."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def send(self, method, url, *, headers, proxy_url, timeout):
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "proxy": proxy_url})
        status, headers_out, body = self.responses.pop(0)
        return SimpleResponse(status, dict(headers_out), body)


class NoJitter:
    def random(self):
        return 0.0


def residential():
    ids = iter(["sess0001", "sess0002", "sess0003", "sess0004", "sess0005", "sess0006", "sess0007"])
    return ResidentialPool("user", "pass", session_factory=lambda: next(ids))


def mobile():
    return MobilePool(["http://m:1@gb.4g.iproyal.com:7001", "http://m:1@gb.4g.iproyal.com:7002"])


def make_client(transport, **kwargs):
    sleeps = []  # backoff waits only; the rate limiter's short gaps go elsewhere
    client = DataDomeAwareClient(
        kwargs.pop("pool", None) or residential(),
        transport=transport,
        limiter=RateLimiter(0.0, sleep=lambda seconds: None),
        sleep=sleeps.append,
        rng=kwargs.pop("rng", NoJitter()),
        **kwargs,
    )
    return client, sleeps


def session_of(call):
    proxy = call["proxy"]
    return proxy.split("session-")[1][:8] if "session-" in proxy else proxy


BLOCK_HTML = load_fixture("dd_block_html_minimal")
BLOCK_JSON = load_fixture("dd_block_json_minimal")


# DataDome blocks -----------------------------------------------------------


def test_block_backs_off_then_retries_on_a_new_ip():
    t = ScriptedTransport(BLOCK_HTML, OK)
    client, sleeps = make_client(t)
    result = client.get("https://example.test/")
    assert result.ok
    assert sleeps == [20]  # block_base, no jitter
    assert [session_of(c) for c in t.calls] == ["sess0001", "sess0002"]
    assert client.limiter.interval == 1.0  # request gap widened after the block
    assert result.attempts[0].action.endswith("new IP")


def test_jitter_is_added_to_the_wait():
    class Half:
        def random(self):
            return 0.5

    t = ScriptedTransport(BLOCK_JSON, OK)
    client, sleeps = make_client(t, rng=Half())
    client.get("https://example.test/")
    assert sleeps == [25.0]  # 20 + 0.5 * 0.5 * 20


def test_switches_to_mobile_after_switch_after_blocks():
    t = ScriptedTransport(BLOCK_HTML, BLOCK_JSON, OK)
    client, sleeps = make_client(t, fallback=mobile(), switch_after=2)
    result = client.get("https://example.test/")
    assert result.ok
    assert [a.pool for a in result.attempts] == ["residential", "residential", "mobile"]
    assert sleeps == [20, 40]
    assert session_of(t.calls[0]) != session_of(t.calls[1])
    assert t.calls[2]["proxy"] == "http://m:1@gb.4g.iproyal.com:7001"
    assert "other IP type (mobile)" in result.attempts[1].action


def test_stops_and_reports_after_max_blocks():
    t = ScriptedTransport(*[BLOCK_HTML] * 4)
    client, sleeps = make_client(t, fallback=mobile(), max_blocks=4, switch_after=2)
    result = client.get("https://example.test/")
    assert not result.ok
    assert result.diagnosis.kind == dd.DATADOME_BLOCK
    assert len(t.calls) == 4
    assert sleeps == [20, 40, 80]  # no wait after the last block
    assert [a.pool for a in result.attempts] == ["residential", "residential", "mobile", "mobile"]
    assert result.attempts[-1].action.startswith("stop: 4 DataDome blocks")
    assert result.blocks == 4
    assert "DataDome blocks: 4" in result.report()


def test_without_fallback_every_retry_is_a_new_residential_ip():
    t = ScriptedTransport(BLOCK_HTML, BLOCK_HTML, BLOCK_HTML)
    client, _ = make_client(t, max_blocks=3)
    client.get("https://example.test/")
    assert len({session_of(c) for c in t.calls}) == 3


def test_max_attempts_caps_mixed_failures():
    t = ScriptedTransport(load_fixture("rate_limit_429_minimal"), BLOCK_HTML, BLOCK_HTML)
    client, _ = make_client(t, max_attempts=3, max_blocks=10)
    result = client.get("https://example.test/")
    assert len(t.calls) == 3
    assert result.attempts[-1].action == "stop: max_attempts reached"


def test_the_response_page_is_never_requested():
    t = ScriptedTransport(BLOCK_JSON, BLOCK_JSON, OK)
    client, _ = make_client(t)
    client.get("https://example.test/")
    assert all("captcha-delivery.com" not in c["url"] for c in t.calls)
    assert {c["url"] for c in t.calls} == {"https://example.test/"}


# Rate limits ---------------------------------------------------------------


def test_429_waits_retry_after_and_keeps_the_same_ip():
    t = ScriptedTransport(load_fixture("rate_limit_429_minimal"), OK)
    client, sleeps = make_client(t)
    result = client.get("https://example.test/")
    assert result.ok
    assert sleeps == [12]  # Retry-After: 12
    assert session_of(t.calls[0]) == session_of(t.calls[1])
    assert client.limiter.interval == 1.0


def test_429_without_retry_after_backs_off_from_base():
    no_header = (429, {"Content-Type": "text/plain"}, "slow down")
    t = ScriptedTransport(no_header, no_header, OK)
    client, sleeps = make_client(t, rate_limit_base=10)
    assert client.get("https://example.test/").ok
    assert sleeps == [10, 20]


# Stop cases -----------------------------------------------------------------


def test_agent_block_stops_without_retry():
    t = ScriptedTransport(load_fixture("dd_agent_blocked_minimal"))
    client, sleeps = make_client(t, fallback=mobile())
    result = client.get("https://example.test/mcp")
    assert result.diagnosis.kind == dd.AGENT_BLOCKED
    assert len(t.calls) == 1 and sleeps == []
    assert "not to retry" in result.attempts[0].action


@pytest.mark.parametrize("name", ["dd_forbidden_no_page_minimal", "origin_403_minimal"])
def test_other_errors_stop_at_once(name):
    t = ScriptedTransport(load_fixture(name))
    client, sleeps = make_client(t, fallback=mobile())
    result = client.get("https://example.test/")
    assert result.diagnosis.kind == dd.OTHER_ERROR
    assert len(t.calls) == 1 and sleeps == []
    assert result.attempts[0].action.startswith("stop")


# Headers, logs and settings -------------------------------------------------


def test_default_headers_fill_gaps_but_yours_win():
    t = ScriptedTransport(OK)
    client, _ = make_client(t)
    client.get("https://example.test/", headers={"accept": "application/json"})
    sent = t.calls[0]["headers"]
    assert sent["accept"] == "application/json"
    assert "Accept" not in sent
    assert sent["User-Agent"].startswith("datadome-blocks-python/")


def test_single_mobile_port_logs_that_ip_does_not_change():
    logs = []
    t = ScriptedTransport(BLOCK_HTML, OK)
    client, _ = make_client(t, pool=MobilePool(["http://m:1@gb.4g.iproyal.com:7001"]), log=logs.append)
    assert client.get("https://example.test/").ok
    assert any("one endpoint only" in line for line in logs)


def test_logs_never_show_the_password_or_the_cookie():
    logs = []
    t = ScriptedTransport(BLOCK_JSON, OK)
    client, _ = make_client(t, log=logs.append)
    result = client.get("https://example.test/")
    assert all("pass" not in a.proxy for a in result.attempts)
    assert all("pass_" not in line for line in logs)
    assert all("placeholder" not in line for line in logs)  # cookie value and page query string


@pytest.mark.parametrize("kwargs", [{"max_blocks": 0}, {"switch_after": 0}, {"max_attempts": 0}])
def test_settings_are_checked(kwargs):
    with pytest.raises(ValueError):
        DataDomeAwareClient(residential(), **kwargs)
