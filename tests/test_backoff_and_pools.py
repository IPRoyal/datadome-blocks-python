"""Backoff, the rate limiter and the IP pools, with no network and no waiting."""

import pytest

from dd_client import (
    MobilePool,
    ProxyListPool,
    RateLimiter,
    ResidentialPool,
    backoff_delay,
    pools_from_env,
    redact,
)
from proxy_config import ProxyConfigError, build_mobile_proxy_url, mobile_proxy_urls_from_env


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def sessions(*ids):
    it = iter(ids)
    return lambda: next(it)


# Backoff ------------------------------------------------------------------


class FixedRandom:
    """random.Random stand-in that always returns the same value."""

    def __init__(self, value):
        self.value = value

    def random(self):
        return self.value


def test_backoff_starts_at_retry_after_and_doubles():
    assert [backoff_delay(n, 30, base=5, jitter=0) for n in range(4)] == [30, 60, 120, 240]


def test_backoff_uses_base_without_retry_after():
    assert [backoff_delay(n, None, base=5, jitter=0) for n in range(3)] == [5, 10, 20]


def test_backoff_is_capped_but_retry_after_wins():
    assert backoff_delay(10, 30, base=5, cap=600, jitter=0) == 600
    assert backoff_delay(0, 900, base=5, cap=600, jitter=0) == 900


def test_backoff_jitter_adds_up_to_half_the_delay():
    assert backoff_delay(1, None, base=20, rng=FixedRandom(0.0)) == 40
    assert backoff_delay(1, None, base=20, rng=FixedRandom(0.5)) == 50
    assert backoff_delay(1, None, base=20, rng=FixedRandom(0.999)) < 60


def test_backoff_jitter_spreads_real_random_values():
    import random

    rng = random.Random(7)
    values = {round(backoff_delay(0, None, base=20, rng=rng), 3) for _ in range(20)}
    assert len(values) > 10
    assert all(20 <= v < 30 for v in values)


# Rate limiter -------------------------------------------------------------


def test_rate_limiter_keeps_the_gap():
    t = FakeClock()
    limiter = RateLimiter(2.0, clock=t.clock, sleep=t.sleep)
    limiter.wait()          # first request: no wait
    t.now += 0.5
    limiter.wait()          # 0.5s later: waits the other 1.5s
    assert t.sleeps == [1.5]


def test_rate_limiter_slows_down_after_rate_limit():
    limiter = RateLimiter(0.0, max_interval=8.0)
    assert [limiter.slow_down() for _ in range(5)] == [1.0, 2.0, 4.0, 8.0, 8.0]


# Pools --------------------------------------------------------------------


def test_residential_sticky_next_gives_new_session():
    pool = ResidentialPool("user", "pass", session_factory=sessions("aaaa1111", "bbbb2222"))
    assert pool.current() == "http://user:pass_session-aaaa1111_lifetime-10m@geo.iproyal.com:12321"
    assert pool.next() == "http://user:pass_session-bbbb2222_lifetime-10m@geo.iproyal.com:12321"
    assert pool.changes_ip_on_next


def test_residential_rotating_has_no_session():
    pool = ResidentialPool("user", "pass", sticky=False, country="us")
    assert pool.current() == "http://user:pass_country-us@geo.iproyal.com:12321"
    assert pool.next() == pool.current()  # IPRoyal gives each request a new IP


def test_residential_from_env():
    env = {"IPROYAL_USERNAME": "u", "IPROYAL_PASSWORD": "p", "IPROYAL_COUNTRY": "de",
           "IPROYAL_LIFETIME": "30m"}
    pool = ResidentialPool.from_env(env, session_factory=sessions("Ab12Cd34"))
    assert pool.current() == "http://u:p_country-de_session-Ab12Cd34_lifetime-30m@geo.iproyal.com:12321"


def test_mobile_pool_cycles_ports():
    urls = ["http://a:1@gb.4g.iproyal.com:7001", "http://b:2@gb.4g.iproyal.com:7002"]
    pool = MobilePool(urls)
    assert pool.current() == urls[0]
    assert pool.next() == urls[1]
    assert pool.next() == urls[0]
    assert pool.changes_ip_on_next


def test_single_mobile_port_reports_no_ip_change_unless_hooked():
    calls = []
    assert not MobilePool(["http://a:1@gb.4g.iproyal.com:7001"]).changes_ip_on_next
    hooked = MobilePool(["http://a:1@gb.4g.iproyal.com:7001"], on_next=lambda: calls.append(1))
    hooked.next()
    assert hooked.changes_ip_on_next and calls == [1]


def test_mobile_urls_from_env():
    env = {"IPROYAL_MOBILE_URLS": " http://a:1@gb.4g.iproyal.com:7001 , http://b:2@gb.4g.iproyal.com:7002"}
    assert mobile_proxy_urls_from_env(env) == [
        "http://a:1@gb.4g.iproyal.com:7001",
        "http://b:2@gb.4g.iproyal.com:7002",
    ]
    assert mobile_proxy_urls_from_env({}) == []
    with pytest.raises(ProxyConfigError):
        mobile_proxy_urls_from_env({"IPROYAL_MOBILE_URLS": "gb.4g.iproyal.com:7001"})


def test_build_mobile_proxy_url():
    assert build_mobile_proxy_url("gb.4g.iproyal.com", 7001, "user", "pass") == (
        "http://user:pass@gb.4g.iproyal.com:7001"
    )
    assert build_mobile_proxy_url("gb.4g.iproyal.com", 3008, "user", "pass", scheme="socks5") == (
        "socks5://user:pass@gb.4g.iproyal.com:3008"
    )


def test_pools_from_env_order():
    both = {"IPROYAL_USERNAME": "u", "IPROYAL_PASSWORD": "p",
            "IPROYAL_MOBILE_URLS": "http://a:1@gb.4g.iproyal.com:7001"}
    primary, fallback = pools_from_env(both)
    assert (primary.label, fallback.label) == ("residential", "mobile")

    primary, fallback = pools_from_env({"IPROYAL_MOBILE_URLS": "http://a:1@gb.4g.iproyal.com:7001"})
    assert (primary.label, fallback) == ("mobile", None)

    primary, fallback = pools_from_env(dict(both, PROXY_URL="http://x:y@proxy.example.com:8080"))
    assert (primary.label, fallback) == ("PROXY_URL", None)

    with pytest.raises(ProxyConfigError):
        pools_from_env({})


def test_list_pool_rejects_empty():
    with pytest.raises(ProxyConfigError):
        ProxyListPool([])


def test_redact_hides_password():
    assert redact("http://user:pass_session-ab12cd34@geo.iproyal.com:12321") == (
        "http://user:***@geo.iproyal.com:12321"
    )
    assert redact("http://proxy.example.com:8080") == "http://proxy.example.com:8080"


# proxy_config -------------------------------------------------------------


def test_build_proxy_url_with_targeting_and_session():
    from proxy_config import build_proxy_url

    url = build_proxy_url("user", "pass", country="us", state="newyork", session="Ab12Cd34", lifetime="30m")
    assert url == "http://user:pass_country-us_state-newyork_session-Ab12Cd34_lifetime-30m@geo.iproyal.com:12321"
    assert build_proxy_url("user", "pass", scheme="socks5").endswith("@geo.iproyal.com:32325")


@pytest.mark.parametrize("kwargs", [
    {"session": "short"},
    {"session": "Ab12Cd34", "lifetime": "8d"},
    {"session": "Ab12Cd34", "lifetime": "10 minutes"},
    {"lifetime": "10m"},
    {"state": "texas"},
    {"city": "berlin"},
    {"scheme": "ftp"},
])
def test_build_proxy_url_rejects_bad_options(kwargs):
    from proxy_config import build_proxy_url

    with pytest.raises(ProxyConfigError):
        build_proxy_url("user", "pass", **kwargs)


def test_proxy_url_from_env_prefers_proxy_url():
    from proxy_config import proxy_url_from_env

    env = {"PROXY_URL": "http://x:y@proxy.example.com:8080", "IPROYAL_USERNAME": "u", "IPROYAL_PASSWORD": "p"}
    assert proxy_url_from_env(env) == "http://x:y@proxy.example.com:8080"
    assert proxy_url_from_env({"IPROYAL_USERNAME": "u", "IPROYAL_PASSWORD": "p"}) == (
        "http://u:p@geo.iproyal.com:12321"
    )
    with pytest.raises(ProxyConfigError):
        proxy_url_from_env({})


def test_new_session_id_is_8_alphanumerics():
    from proxy_config import new_session_id

    ids = {new_session_id() for _ in range(50)}
    assert len(ids) == 50
    assert all(len(i) == 8 and i.isalnum() for i in ids)
