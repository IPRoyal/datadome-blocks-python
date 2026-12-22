"""Diagnose one response: did DataDome block it, and what to do next.

    python examples/diagnose_response.py --fixture dd_block_json_minimal  # offline
    python examples/diagnose_response.py https://example.com/page         # one request
    python examples/diagnose_response.py --proxy https://example.com/page

Without --proxy the request goes out directly. With --proxy it uses the proxy
settings from .env (IPRoyal residential, or PROXY_URL). Only point it at sites
whose terms allow it.
"""

import argparse
import json
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

import dd_diagnose as dd  # noqa: E402
from dd_client import DEFAULT_HEADERS  # noqa: E402
from proxy_config import load_dotenv_if_present, proxy_url_from_env  # noqa: E402


def from_fixture(name: str):
    base = os.path.join(ROOT, "tests", "fixtures", name)
    with open(base + ".json", encoding="utf-8") as fh:
        meta = json.load(fh)
    with open(base + ".body", encoding="utf-8") as fh:
        return meta["status"], meta["headers"], fh.read()


def from_url(url: str, use_proxy: bool, accept_json: bool):
    import requests

    proxies = None
    if use_proxy:
        load_dotenv_if_present()
        proxy_url = proxy_url_from_env()
        proxies = {"http": proxy_url, "https": proxy_url}
    headers = dict(DEFAULT_HEADERS)
    if accept_json:
        headers["Accept"] = "application/json"
    r = requests.get(url, headers=headers, proxies=proxies, timeout=30)
    return r.status_code, dict(r.headers), r.text


def print_diagnosis(d: dd.Diagnosis) -> None:
    print("Case:          ", d.kind)
    print("HTTP status:   ", d.status)
    print("DataDome:      ", "yes" if d.behind_datadome else "no sign of it")
    print("Signals:       ", ", ".join(d.signals) or "-")
    print("X-DD-B:        ", d.x_dd_b if d.x_dd_b is not None else "-")
    if d.challenge_path or d.challenge_host:
        print("Response page: ", d.challenge_path or d.challenge_host, "(not opened)")
    if d.page_params:
        print("Page fields:   ", ", ".join(f"{k}={v}" for k, v in d.page_params.items()),
              "(raw values; DataDome doesn't document them)")
    if d.retry_after is not None:
        print("Retry after:   ", f"{d.retry_after:g}s")
    if d.advice:
        print("What to do:")
        for line in d.advice:
            print("  -", line)
    if d.docs_url:
        print("Docs:          ", d.docs_url)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("url", nargs="?", help="URL to request once")
    parser.add_argument("--fixture", help="classify a saved fixture from tests/fixtures instead")
    parser.add_argument("--proxy", action="store_true", help="send the request through the proxy in .env")
    parser.add_argument("--json", action="store_true", help="send Accept: application/json")
    args = parser.parse_args()
    if args.fixture:
        status, headers, body = from_fixture(args.fixture)
    elif args.url:
        status, headers, body = from_url(args.url, args.proxy, args.json)
    else:
        parser.error("give a URL or --fixture NAME")
    print_diagnosis(dd.classify(status, headers, body))


if __name__ == "__main__":
    main()
