"""Live check through IPRoyal residential (and mobile, if configured).

Run it before publishing and after any change:

    python scripts/live_check.py

It needs IPROYAL_USERNAME and IPROYAL_PASSWORD (a sub-user with a small
traffic cap is enough). IPROYAL_MOBILE_URLS and DATADOME_TEST_URL are
optional. About 6 small requests, plus 1 to 4 for DATADOME_TEST_URL. Exits
with 1 if any check fails.

What it checks:
1. A sticky residential session keeps one IP; a new session gets another IP.
2. The client wrapper fetches a plain page through the proxy and classifies
   it as ok.
3. If IPROYAL_MOBILE_URLS is set, each mobile proxy answers.
4. If DATADOME_TEST_URL is set, the client fetches it once through the proxy
   and prints what it saw (ok, a DataDome block, a 429...). Use a page on a
   site you run, or one whose owner allows the test. This step only reports:
   whether a site blocks the request is up to the site.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import requests  # noqa: E402

import dd_diagnose as dd  # noqa: E402
from dd_client import (  # noqa: E402
    DEFAULT_HEADERS,
    DataDomeAwareClient,
    MobilePool,
    RateLimiter,
    ResidentialPool,
    redact,
)
from proxy_config import load_dotenv_if_present, mobile_proxy_urls_from_env  # noqa: E402

IP_URL = "https://ipv4.icanhazip.com"
PLAIN_URL = "https://example.com/"


def get_ip(proxy_url):
    r = requests.get(IP_URL, headers=DEFAULT_HEADERS,
                     proxies={"http": proxy_url, "https": proxy_url}, timeout=30)
    r.raise_for_status()
    return r.text.strip()


def main() -> int:
    load_dotenv_if_present()
    env = dict(os.environ)
    env.pop("PROXY_URL", None)
    failures = []

    pool = ResidentialPool.from_env(env)
    sticky = [get_ip(pool.current()) for _ in range(2)]
    print("sticky session, 2 requests:", ", ".join(sticky))
    if len(set(sticky)) != 1:
        failures.append("sticky session returned more than one IP")
    fresh = get_ip(pool.next())
    print("new session:", fresh)
    if fresh == sticky[0]:
        print("  note: the new session got the same IP (possible, but rare)")

    mobile_urls = mobile_proxy_urls_from_env(env)
    fallback = MobilePool(mobile_urls) if mobile_urls else None
    client = DataDomeAwareClient(pool, fallback=fallback, limiter=RateLimiter(2.0), max_blocks=2,
                                 log=lambda line: print("  " + line))
    try:
        result = client.get(PLAIN_URL)
        print("client on a plain page:", result.report())
        if result.diagnosis.kind != dd.OK:
            failures.append(f"plain page classified as {result.diagnosis.summary()}")

        test_url = env.get("DATADOME_TEST_URL", "").strip()
        if test_url:
            result = client.get(test_url)
            print("DATADOME_TEST_URL:", result.report())
            print("  signals:", ", ".join(result.diagnosis.signals) or "none")
    finally:
        client.close()

    for url in mobile_urls:
        try:
            print("mobile", redact(url), "->", get_ip(url))
        except requests.RequestException as exc:
            failures.append(f"mobile {redact(url)}: {exc}")

    if failures:
        print("\nFAILED:\n- " + "\n- ".join(failures))
        return 1
    print("\nAll live checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
