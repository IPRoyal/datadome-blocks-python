"""An HTTP client wrapper that reacts to DataDome blocks with plain fixes.

- DataDome response page (403 with X-DD-B, or a captcha-delivery.com page):
  wait with exponential backoff and jitter, widen the gap between requests and
  retry from a new IP, which starts a new session with an empty cookie jar.
  After ``switch_after`` blocks, move to the other IP type (residential to
  mobile) once. After ``max_blocks`` blocks, stop and report.
- 429 with no response page: wait for Retry-After (or back off), widen the
  gap, retry on the same IP with the same cookies.
- DataDome's JSON-RPC agent block: stop. DataDome's docs say not to retry
  automatically.
- Anything else: stop and report.

The client never opens or solves a response page. It reports the page and stops
or backs off.

Requests and HTTPX are supported through small transport classes. Sleep, the
clock and the random jitter are injectable, so the retry logic can be tested
without waiting.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Mapping, Optional, Sequence
from urllib.parse import urlsplit, urlunsplit

import dd_diagnose as dd
from proxy_config import (
    DEFAULT_HOST,
    ProxyConfigError,
    build_proxy_url,
    mobile_proxy_urls_from_env,
    new_session_id,
)

DEFAULT_HEADERS = {
    # Name your own tool and a contact here. Don't claim to be a browser.
    "User-Agent": "datadome-blocks-python/1.0 (+https://github.com/IPRoyal/datadome-blocks-python)",
    "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


# --------------------------------------------------------------------------
# Responses and transports
# --------------------------------------------------------------------------


@dataclass
class SimpleResponse:
    status: int
    headers: Dict[str, str]
    text: str


class RequestsTransport:
    """Sends requests with Requests. One Session (cookie jar) per proxy URL.

    A new sticky session means a new proxy URL, so cookies, the datadome
    cookie included, never follow you to a different IP.
    """

    def __init__(self) -> None:
        import requests

        self._requests = requests
        self._sessions: Dict[str, "requests.Session"] = {}

    def send(self, method, url, *, headers, proxy_url, timeout) -> SimpleResponse:
        session = self._sessions.get(proxy_url)
        if session is None:
            session = self._sessions[proxy_url] = self._requests.Session()
        proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
        r = session.request(method, url, headers=headers, proxies=proxies, timeout=timeout)
        return SimpleResponse(r.status_code, dict(r.headers), r.text)

    def close(self) -> None:
        for session in self._sessions.values():
            session.close()
        self._sessions.clear()


class HttpxTransport:
    """Sends requests with HTTPX. One Client (cookie jar) per proxy URL."""

    def __init__(self) -> None:
        import httpx

        self._httpx = httpx
        self._clients: Dict[str, "httpx.Client"] = {}

    def send(self, method, url, *, headers, proxy_url, timeout) -> SimpleResponse:
        client = self._clients.get(proxy_url)
        if client is None:
            # HTTPX takes a single proxy= URL (proxies= was removed in 0.28).
            client = self._clients[proxy_url] = self._httpx.Client(
                proxy=proxy_url or None, timeout=timeout, follow_redirects=True
            )
        r = client.request(method, url, headers=headers)
        return SimpleResponse(r.status_code, dict(r.headers), r.text)

    def close(self) -> None:
        for client in self._clients.values():
            client.close()
        self._clients.clear()


# --------------------------------------------------------------------------
# IP pools
# --------------------------------------------------------------------------


class ResidentialPool:
    """IPRoyal residential proxies through geo.iproyal.com.

    sticky=True (default): one IP per 8-character session ID, so cookies stay
    on one IP. next() starts a new session, which gives a new IP.
    sticky=False: no session, so IPRoyal assigns a new IP to each request.
    """

    label = "residential"
    changes_ip_on_next = True

    def __init__(
        self,
        username: str,
        password: str,
        *,
        sticky: bool = True,
        lifetime: str = "10m",
        session_factory: Callable[[], str] = new_session_id,
        **options,
    ) -> None:
        self._username = username
        self._password = password
        self._sticky = sticky
        self._lifetime = lifetime
        self._session_factory = session_factory
        self._options = options  # host, port, scheme, country, state, city
        self._session = session_factory() if sticky else None
        self.current()  # validate the settings now

    @classmethod
    def from_env(cls, env: Mapping[str, str], **kwargs) -> "ResidentialPool":
        def get(key):
            value = env.get(key, "").strip()
            return value or None

        username, password = get("IPROYAL_USERNAME"), get("IPROYAL_PASSWORD")
        if not username or not password:
            raise ProxyConfigError("set IPROYAL_USERNAME and IPROYAL_PASSWORD for residential proxies")
        port = get("IPROYAL_PORT")
        options = {
            "host": get("IPROYAL_HOST") or DEFAULT_HOST,
            "port": int(port) if port else None,
            "scheme": get("IPROYAL_SCHEME") or "http",
            "country": get("IPROYAL_COUNTRY"),
            "state": get("IPROYAL_STATE"),
            "city": get("IPROYAL_CITY"),
        }
        if get("IPROYAL_LIFETIME"):
            options["lifetime"] = get("IPROYAL_LIFETIME")
        options.update(kwargs)
        return cls(username, password, **options)

    @property
    def session(self) -> Optional[str]:
        return self._session

    def current(self) -> str:
        return build_proxy_url(
            self._username,
            self._password,
            session=self._session,
            lifetime=self._lifetime if self._session else None,
            **self._options,
        )

    def next(self) -> str:
        if self._sticky:
            self._session = self._session_factory()
        return self.current()


class ProxyListPool:
    """A fixed list of proxy URLs. next() moves to the next one in the list.

    With one URL, next() can't change the IP by itself. Pass on_next to hook
    in your own IP change.
    """

    label = "list"

    def __init__(self, urls: Sequence[str], *, label: Optional[str] = None,
                 on_next: Optional[Callable[[], None]] = None) -> None:
        if not urls:
            raise ProxyConfigError("the proxy list is empty")
        self._urls = list(urls)
        self._index = 0
        self._on_next = on_next
        if label:
            self.label = label

    @property
    def changes_ip_on_next(self) -> bool:
        return len(self._urls) > 1 or self._on_next is not None

    def current(self) -> str:
        return self._urls[self._index]

    def next(self) -> str:
        self._index = (self._index + 1) % len(self._urls)
        if self._on_next is not None:
            self._on_next()
        return self.current()


class MobilePool(ProxyListPool):
    """IPRoyal mobile proxies: one host and port per order, from the dashboard.

    With several ports, next() moves to the next port. A single dedicated mobile
    proxy keeps its IP until its rotation: the Rotate IP button, the rotation
    link, or the automatic interval set for the order. Rotating mobile proxies
    get a new IP on each request.
    """

    label = "mobile"

    @classmethod
    def from_env(cls, env: Mapping[str, str], **kwargs) -> "MobilePool":
        urls = mobile_proxy_urls_from_env(env)
        if not urls:
            raise ProxyConfigError("set IPROYAL_MOBILE_URLS for mobile proxies")
        return cls(urls, **kwargs)


def pools_from_env(env: Mapping[str, str]):
    """Return (primary, fallback) pools from the environment.

    PROXY_URL set: that proxy, no fallback. Otherwise residential first and
    mobile as the fallback, whichever of them is configured.
    """
    proxy_url = env.get("PROXY_URL", "").strip()
    if proxy_url:
        return ProxyListPool([proxy_url], label="PROXY_URL"), None
    residential = mobile = None
    if env.get("IPROYAL_USERNAME", "").strip():
        residential = ResidentialPool.from_env(env)
    if env.get("IPROYAL_MOBILE_URLS", "").strip():
        mobile = MobilePool.from_env(env)
    if residential is None and mobile is None:
        raise ProxyConfigError(
            "No proxy configured. Copy .env.example to .env and set the IPRoyal residential "
            "or mobile settings, or set PROXY_URL to use another proxy."
        )
    if residential is None:
        return mobile, None
    return residential, mobile


def redact(proxy_url: str) -> str:
    """Replace the password in a proxy URL with *** for logs."""
    parts = urlsplit(proxy_url)
    if parts.password is None:
        return proxy_url
    netloc = f"{parts.username}:***@{parts.hostname}"
    if parts.port:
        netloc += f":{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


# --------------------------------------------------------------------------
# Rate limiting and backoff
# --------------------------------------------------------------------------


class RateLimiter:
    """Keeps a minimum gap between requests. slow_down() widens the gap."""

    def __init__(self, min_interval: float = 1.0, *, max_interval: float = 60.0,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.interval = min_interval
        self.max_interval = max_interval
        self._clock = clock
        self._sleep = sleep
        self._last: Optional[float] = None

    def wait(self) -> float:
        waited = 0.0
        if self._last is not None:
            waited = self.interval - (self._clock() - self._last)
            if waited > 0:
                self._sleep(waited)
            else:
                waited = 0.0
        self._last = self._clock()
        return waited

    def slow_down(self, factor: float = 2.0) -> float:
        self.interval = min(self.max_interval, max(self.interval * factor, 1.0))
        return self.interval


def backoff_delay(hits: int, retry_after: Optional[float], *, base: float, cap: float = 600.0,
                  jitter: float = 0.5, rng: Optional[random.Random] = None) -> float:
    """Seconds to wait after the (hits + 1)-th block or 429 in a row.

    Starts at Retry-After (or base when there is none), doubles each time up to
    cap, then adds a random extra of up to ``jitter`` times that delay, so
    several clients don't retry in step. A Retry-After above cap still wins.
    """
    first = retry_after if retry_after is not None else base
    delay = min(cap, first * (2 ** hits))
    if jitter:
        delay += (rng or random).random() * jitter * delay
    return max(delay, retry_after or 0.0)


# --------------------------------------------------------------------------
# The client
# --------------------------------------------------------------------------


@dataclass
class Attempt:
    pool: str
    proxy: str  # password redacted
    diagnosis: dd.Diagnosis
    action: str = ""


@dataclass
class Result:
    response: SimpleResponse
    diagnosis: dd.Diagnosis
    attempts: List[Attempt] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.diagnosis.kind == dd.OK

    @property
    def blocks(self) -> int:
        return sum(1 for a in self.attempts if a.diagnosis.kind == dd.DATADOME_BLOCK)

    def report(self) -> str:
        """One line on how the request ended, for logs."""
        last = self.diagnosis
        if self.ok:
            return f"ok after {len(self.attempts)} attempt(s)"
        text = f"stopped after {len(self.attempts)} attempt(s): {last.summary()}"
        if self.blocks:
            text += f"; DataDome blocks: {self.blocks}"
        return text


class DataDomeAwareClient:
    def __init__(
        self,
        pool,
        *,
        fallback=None,
        transport=None,
        limiter: Optional[RateLimiter] = None,
        max_attempts: int = 6,
        max_blocks: int = 4,
        switch_after: int = 2,
        block_base: float = 20.0,
        rate_limit_base: float = 30.0,
        max_backoff: float = 600.0,
        jitter: float = 0.5,
        default_headers: Optional[Mapping[str, str]] = None,
        timeout: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
        rng: Optional[random.Random] = None,
        log: Optional[Callable[[str], None]] = None,
    ) -> None:
        if max_blocks < 1 or switch_after < 1 or max_attempts < 1:
            raise ValueError("max_attempts, max_blocks and switch_after must be 1 or more")
        self.pool = pool
        self.fallback = fallback
        self.transport = transport or RequestsTransport()
        self.limiter = limiter or RateLimiter(1.0, sleep=sleep)
        self.max_attempts = max_attempts
        self.max_blocks = max_blocks
        self.switch_after = switch_after
        self.block_base = block_base
        self.rate_limit_base = rate_limit_base
        self.max_backoff = max_backoff
        self.jitter = jitter
        self.default_headers = dict(DEFAULT_HEADERS if default_headers is None else default_headers)
        self.timeout = timeout
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._log = log or (lambda message: None)

    def get(self, url: str, headers: Optional[Mapping[str, str]] = None) -> Result:
        return self.request("GET", url, headers=headers)

    def _headers(self, headers: Optional[Mapping[str, str]]) -> Dict[str, str]:
        sent = dict(headers or {})
        present = {k.lower() for k in sent}
        for name, value in self.default_headers.items():
            if name.lower() not in present:
                sent[name] = value
        return sent

    def _new_ip(self) -> None:
        self._active.next()
        if not self._active.changes_ip_on_next:
            self._log(
                f"{self._active.label}: one endpoint only, so the IP changes on that "
                "proxy's own rotation, not now"
            )

    def _wait(self, hits: int, retry_after: Optional[float], base: float) -> float:
        delay = backoff_delay(hits, retry_after, base=base, cap=self.max_backoff,
                              jitter=self.jitter, rng=self._rng)
        self._sleep(delay)
        return delay

    def request(self, method: str, url: str, headers: Optional[Mapping[str, str]] = None) -> Result:
        self._active = self.pool
        used_fallback = False
        sent_headers = self._headers(headers)
        blocks = blocks_on_type = rate_hits = 0
        attempts: List[Attempt] = []

        for number in range(1, self.max_attempts + 1):
            self.limiter.wait()
            proxy_url = self._active.current()
            response = self.transport.send(
                method, url, headers=sent_headers, proxy_url=proxy_url, timeout=self.timeout
            )
            d = dd.classify(response.status, response.headers, response.text)
            attempt = Attempt(self._active.label, redact(proxy_url), d)
            attempts.append(attempt)
            self._log(f"attempt {number} via {attempt.pool}: {d.summary()}")

            if d.kind == dd.OK:
                break

            if d.kind == dd.AGENT_BLOCKED:
                attempt.action = "stop: DataDome's docs say not to retry this automatically"
                self._log(attempt.action)
                break

            if number == self.max_attempts:
                attempt.action = "stop: max_attempts reached"
                self._log(attempt.action)
                break

            if d.kind == dd.DATADOME_BLOCK:
                blocks += 1
                blocks_on_type += 1
                if blocks >= self.max_blocks:
                    attempt.action = f"stop: {blocks} DataDome blocks (max_blocks); the page was not opened"
                    self._log(attempt.action)
                    break
                delay = self._wait(blocks - 1, d.retry_after, self.block_base)
                interval = self.limiter.slow_down()
                if self.fallback and not used_fallback and blocks_on_type >= self.switch_after:
                    self._active = self.fallback
                    used_fallback = True
                    blocks_on_type = 0
                    step = f"other IP type ({self.fallback.label})"
                else:
                    self._new_ip()
                    step = "new IP"
                attempt.action = f"waited {delay:.1f}s, request gap now {interval:g}s, {step}"
                self._log(attempt.action)
                continue

            if d.kind == dd.RATE_LIMITED:
                delay = self._wait(rate_hits, d.retry_after, self.rate_limit_base)
                rate_hits += 1
                interval = self.limiter.slow_down()
                attempt.action = f"waited {delay:.1f}s, request gap now {interval:g}s, same IP and cookies"
                self._log(attempt.action)
                continue

            attempt.action = "stop: " + (d.advice[0] if d.advice else "no automatic fix for this case")
            self._log(attempt.action)
            break

        return Result(response, d, attempts)

    def close(self) -> None:
        close = getattr(self.transport, "close", None)
        if close:
            close()
