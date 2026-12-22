"""See each fix run without a proxy account or network access.

    python examples/offline_demo.py

A scripted transport replays the saved DataDome responses from tests/fixtures,
and waits are printed instead of slept.
"""

import json
import os
import random
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from dd_client import (  # noqa: E402
    DataDomeAwareClient,
    MobilePool,
    RateLimiter,
    ResidentialPool,
    SimpleResponse,
)

OK = (200, {"Set-Cookie": "datadome=demo; Path=/"}, "page content")


def fixture(name):
    base = os.path.join(ROOT, "tests", "fixtures", name)
    with open(base + ".json", encoding="utf-8") as fh:
        meta = json.load(fh)
    with open(base + ".body", encoding="utf-8") as fh:
        return meta["status"], meta["headers"], fh.read()


class Replay:
    def __init__(self, *responses):
        self.responses = list(responses)

    def send(self, method, url, *, headers, proxy_url, timeout):
        status, headers_out, body = self.responses.pop(0)
        return SimpleResponse(status, dict(headers_out), body)


def run(title, responses, **kwargs):
    print(f"\n== {title}")
    client = DataDomeAwareClient(
        ResidentialPool("demo-user", "demo-pass"),
        fallback=MobilePool(["http://demo:demo@gb.4g.iproyal.com:7001",
                             "http://demo:demo@gb.4g.iproyal.com:7002"]),
        transport=Replay(*responses),
        limiter=RateLimiter(0.0, sleep=lambda s: None),
        sleep=lambda s: print(f"  (would wait {s:.1f}s)"),
        rng=random.Random(1),
        log=lambda line: print("  " + line),
        **kwargs,
    )
    result = client.get("https://example.com/")
    print("  result:", result.report())


def main() -> None:
    html, js = fixture("dd_block_html_minimal"), fixture("dd_block_json_minimal")
    run("DataDome block: back off, new IP", [html, OK])
    run("Repeated blocks: new IP, then mobile, then stop", [html, js, html, js])
    run("429: wait for Retry-After, same IP", [fixture("rate_limit_429_minimal"), OK])
    run("Agent block on an MCP endpoint: stop", [fixture("dd_agent_blocked_minimal")])


if __name__ == "__main__":
    main()
