"""Fetch URLs through IPRoyal and apply the fix for each DataDome case.

    python examples/fetch_with_fixes.py https://example.com/page
    python examples/fetch_with_fixes.py --httpx --max-blocks 3 https://example.com/a https://example.com/b

Needs .env (copy .env.example). Residential proxies are the first IP type and
IPROYAL_MOBILE_URLS, if set, the other one. PROXY_URL replaces both. Check the
site's terms before you run it against a site.
"""

import argparse
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from dd_client import (  # noqa: E402
    DataDomeAwareClient,
    HttpxTransport,
    RateLimiter,
    RequestsTransport,
    pools_from_env,
)
from proxy_config import load_dotenv_if_present  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("urls", nargs="+")
    parser.add_argument("--httpx", action="store_true", help="use HTTPX instead of Requests")
    parser.add_argument("--gap", type=float, default=2.0, help="seconds between requests (default 2)")
    parser.add_argument("--max-blocks", type=int, default=4, help="stop after this many DataDome blocks per URL")
    parser.add_argument("--switch-after", type=int, default=2, help="blocks before trying the other IP type")
    args = parser.parse_args()

    load_dotenv_if_present()
    primary, fallback = pools_from_env(dict(os.environ))
    client = DataDomeAwareClient(
        primary,
        fallback=fallback,
        transport=HttpxTransport() if args.httpx else RequestsTransport(),
        limiter=RateLimiter(args.gap),
        max_blocks=args.max_blocks,
        switch_after=args.switch_after,
        log=lambda line: print("  " + line),
    )
    try:
        for url in args.urls:
            print(url)
            result = client.get(url)
            print("  result:", result.report())
    finally:
        client.close()


if __name__ == "__main__":
    main()
