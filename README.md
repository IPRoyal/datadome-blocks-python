# Detect and Handle DataDome Blocks in Python

<a href="https://iproyal.com/residential-proxies/?utm_source=Github&utm_medium=Repo&utm_campaign=repos&utm_content=datadome-blocks-python&utm_term=readme-product"><img width="2180" height="550" alt="IPRoyal residential proxies" src="https://github.com/user-attachments/assets/c857fdbc-882d-4089-af87-cfa93408311d"></a>

[![tests](https://github.com/IPRoyal/datadome-blocks-python/actions/workflows/test.yml/badge.svg)](https://github.com/IPRoyal/datadome-blocks-python/actions/workflows/test.yml)

Whenever a website behind DataDome turns a request down, it returns an error status code (usually 403) and one of DataDome's response pages instead of the intended content.

This repository is a small utility that takes a response and checks whether it was blocked by DataDome and which markers showed it.

Additionally, it provides simple logic for handling such events: back off, slow down requests, retry from a new IP, and give up after a few blocks.

It never opens or attempts to solve the response page.

It works with the Requests and HTTPX libraries over IPRoyal residential and mobile proxies or any other proxy service.

This repo goes with IPRoyal's [DataDome guide](https://iproyal.com/blog/datadome/?utm_source=Github&utm_medium=Repo&utm_campaign=repos&utm_content=datadome-blocks-python&utm_term=readme-blog).

## Check the site's terms first

DataDome runs on the websites of other companies, which means that the rules that apply are those defined by the website you make requests to. Before using our client against any website, read its terms of use and `robots.txt` file and check that your use case is permitted.

If you see a DataDome response page, it means that the website's protection has rejected your request. Our client is designed to slow down and stop making requests after a few attempts instead of sending even more.

## Quick start

```bash
git clone https://github.com/IPRoyal/datadome-blocks-python.git
cd datadome-blocks-python
pip install -r requirements.txt
python examples/offline_demo.py      # no account needed: watch each fix run on saved responses
python examples/fetch_with_fixes.py https://example.com/page   # after you copy .env.example to .env and add your credentials
```

Python 3.10 or newer. `python examples/diagnose_response.py --fixture dd_block_json_minimal` classifies a saved DataDome response without any network access.

## Which proxy this uses and why

The client needs two things from the proxy side: a new IP for each retry after a block, and an optional second IP type, used once before the client stops.

As such, the library uses two IPRoyal products, residential and mobile proxies, based on the features described in their documentation.

**[IPRoyal residential proxies](https://iproyal.com/residential-proxies/?utm_source=Github&utm_medium=Repo&utm_campaign=repos&utm_content=datadome-blocks-python&utm_term=readme-product)** are the first IP type. They are used with a single endpoint, `geo.iproyal.com` (HTTP on port 12321, SOCKS5 on port 32325), where the options are passed through the password as described in the [IPRoyal docs: Rotation](https://docs.iproyal.com/proxies/residential/proxy/rotation) and [Location](https://docs.iproyal.com/proxies/residential/proxy/location):

- **Sticky sessions:** `_session-` with 8 letters or digits keeps one IP for `_lifetime-` (1 second to 7 days). The client keeps one session, and its cookies, until a block, then starts a new session, which means a new IP and an empty cookie jar.
- **Rotation:** with no session, each request gets a new IP. Use `ResidentialPool(..., sticky=False)` for that, though cookies then no longer stay on one IP.
- **Targeting:** country, US state, or city, set in `.env`.

**[IPRoyal mobile proxies](https://iproyal.com/mobile-proxies/?utm_source=Github&utm_medium=Repo&utm_campaign=repos&utm_content=datadome-blocks-python&utm_term=readme-product)** are the other IP type. Each order has its own host, port, and credentials, which can be found in your dashboard as described in [IPRoyal docs: Using Proxy Strings](https://docs.iproyal.com/proxies/mobile/using-proxy-strings).

How the IP address changes depends on the mobile proxy plan you have chosen ([IPRoyal docs: Mobile](https://docs.iproyal.com/proxies/mobile)):

- **Dedicated mobile proxies** keep their IP until you rotate it with the Rotate IP button or the rotation link, or until the automatic rotation you set for the order (every 3 to 6 minutes, depending on location; the 1-day plan rotates by hand only).
- **Rotating mobile proxies** get a new IP on each request.
- A new IP isn't always assigned at once; for US proxies it can take up to 30 minutes. IPRoyal's advice is to use several ports and switch between them ([IPRoyal docs: Troubleshooting](https://docs.iproyal.com/proxies/mobile/troubleshooting)). `MobilePool` takes a list of ports and moves to the next one on each retry.

Whether a site treats the two IP types differently is up to the site and its DataDome settings.

## How it works

### What the classifier reads

The `dd_diagnose.classify()` function accepts a status code, headers, and body from any HTTP client (e.g. Requests, HTTPX) and does not send any requests by itself. Each marker it reads is documented publicly by DataDome:

| Marker | Where it comes from | How the classifier uses it |
|---|---|---|
| `X-DD-B` response header | DataDome's [Android SDK docs](https://docs.datadome.co/docs/sdk-android) say a challenge response can be identified by this header; the [Protection API docs](https://docs.datadome.co/reference/validate-request) show `X-DD-B: 1`. | Status 400 or above with this header is a DataDome block. The value is reported as is, because DataDome doesn't document what the values mean. |
| A `captcha-delivery.com` address in the body | DataDome's response pages load from `ct.captcha-delivery.com` and `*.captcha-delivery.com` ([JavaScript Tag docs](https://docs.datadome.co/docs/javascript-tag), CSP section). | Status 400 or above with this address is a DataDome block. The page's `rt` and `t` fields are reported raw. |
| JSON `{"url": "https://geo.captcha-delivery.com/captcha/?..."}` | DataDome's SDK docs mention both JSON and HTML challenge responses. | A DataDome block, with the page URL kept in `challenge_url`. Logs show only its host and path. |
| Status code | A DataDome module returns the Protection API's status for a challenge: anything but 200, such as 401 or 403. The SDK docs use 403. | Below 400 is ok. The block markers count only on an error status. |
| `X-DataDome: protected` header and the `datadome` cookie | The Protection API example passes `X-DataDome: protected` to the client. The [cookie docs](https://docs.datadome.co/docs/cookie-session-storage) list `datadome` (1 year, web and mobile). | They show the site uses DataDome (`behind_datadome`), but neither one means a block on its own: the cookie comes with normal pages too. |
| JSON-RPC error `-32000` with DataDome's error URI | DataDome's [Agent Blocked docs](https://docs.datadome.co/docs/error-agent-blocked): the error it returns when it blocks an AI agent on an MCP endpoint. | `agent_blocked`. DataDome's docs say not to retry automatically, so the client stops. |

DataDome has three different response pages: Device Check, Slider, and Block (see the [Response pages](https://docs.datadome.co/docs/response-pages) documentation). Its documentation does not specify how to tell the three apart using the returned response.

As such, our classifier names the case `datadome_block` and reports the raw values instead of trying to guess the type of the response page.

A 429 without any of the block markers is `rate_limited`. Any other error status is `other_error`.

```python
import requests
import dd_diagnose as dd

r = requests.get("https://example.com/page", timeout=30)
d = dd.classify(r.status_code, r.headers, r.text)

print(d.kind)            # ok, datadome_block, agent_blocked, rate_limited, other_error
print(d.signals)         # ['x-dd-b header', 'x-datadome header', 'datadome cookie', ...]
print(d.x_dd_b)          # '1'
print(d.challenge_path)  # 'geo.captcha-delivery.com/captcha/' (JSON responses)
print(d.advice)          # what to do next
```

### What the client does

| Case | What the client does |
|---|---|
| `datadome_block` | Waits (20 seconds, doubled on each block in a row, plus up to 50% random jitter), widens the gap between requests, and retries from a new IP. After `switch_after` blocks (default 2) it moves to the other IP type once. After `max_blocks` blocks (default 4) it stops and reports. |
| `rate_limited` | Waits for `Retry-After` (or 30 seconds, doubled each time, with jitter), widens the gap, and retries on the same IP with the same cookies. |
| `agent_blocked` | Stops at once, as DataDome's docs advise. |
| `other_error` | Stops and returns the response. |

`max_attempts` (default 6) limits the number of requests made to a single URL, regardless of the case.

Cookies are stored per proxy session, so the `datadome` cookie is retained for the IP it was set on, while a new IP starts with an empty cookie jar.

```python
from dd_client import DataDomeAwareClient, MobilePool, RateLimiter, ResidentialPool

client = DataDomeAwareClient(
    ResidentialPool("username", "password", country="fr"),             # first IP type
    fallback=MobilePool(["http://user:pass@gb.4g.iproyal.com:7001"]),  # other IP type
    limiter=RateLimiter(2.0),   # at least 2 seconds between requests
    max_blocks=4,
    switch_after=2,
    log=print,
)
result = client.get("https://example.com/page")
print(result.report())          # ok after 1 attempt(s), or why it stopped
for attempt in result.attempts:
    print(attempt.pool, attempt.diagnosis.kind, attempt.action)
client.close()
```

## Examples

| Script | What it shows | Needs |
|---|---|---|
| [`examples/offline_demo.py`](examples/offline_demo.py) | Each case run on the saved responses: one block, repeated blocks with the switch to mobile and the stop, a 429, an agent block | Nothing |
| [`examples/diagnose_response.py`](examples/diagnose_response.py) | The classifier on one response: a saved fixture (`--fixture`), or one request to a URL, direct or through the proxy (`--proxy`, `--json` for `Accept: application/json`) | Nothing for fixtures; `.env` for `--proxy` |
| [`examples/fetch_with_fixes.py`](examples/fetch_with_fixes.py) | The client on one or more URLs, printing each step. `--httpx`, `--gap`, `--max-blocks`, and `--switch-after` change its settings | `.env` |

## Changes from the guide's code

There's no code in the guide, so there was nothing to correct. It does explain what DataDome is and how it works. It doesn't, however, cover how a DataDome block shows up in an HTTP response.

This repository covers that request side: the markers documented by DataDome. We also include ways to handle the response on the client side.

The repository does not include any browser automation or response page solving. The logic works at the HTTP level.

## Using another proxy

Set `PROXY_URL` in `.env` and the client uses it instead of the IPRoyal settings, with no fallback IP type:

```bash
PROXY_URL=http://user:pass@proxy.example.com:8080
```

In code, you can pass any list of proxy URLs to `ProxyListPool`, e.g. `ProxyListPool(["http://user:pass@host:port", ...])`, which will advance to the next one on each retry. Alternatively, you can pass your own function to `on_next=` that performs the IP change instead.

If you want to use SOCKS5, set `IPROYAL_SCHEME=socks5` (the residential SOCKS5 port is 32325) and install `requests[socks]` or `httpx[socks]`. Mobile SOCKS5 ports are listed in your dashboard under each respective order.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

The offline tests need no proxy account and no network. They cover:

- the classifier on every fixture: hand-built responses with only the markers DataDome documents for each case (sources in [`tests/fixtures/README.md`](tests/fixtures/README.md))
- backoff with jitter and the rate limiter, with sleep and the random source injected, so no test waits
- new sessions, mobile port switching, the switch between IP types, and the stop after `max_blocks`
- the whole path through a local mock proxy with Requests and HTTPX: the mock proxy answers with the saved DataDome responses and records the credentials, headers, and cookies it gets

They run on every push ([`test.yml`](.github/workflows/test.yml)).

The live check sends about 6 small requests through IPRoyal. It checks that sticky sessions maintain the same IP while a new session receives a different one. It also checks that the client classifies a plain page as ok when accessed through the proxy.

Finally, it checks that each mobile proxy in `IPROYAL_MOBILE_URLS` responds to requests. Run it with this command:

```bash
python scripts/live_check.py
```

If you set `DATADOME_TEST_URL` to a page on a website that you run, or whose owner has granted permission to test against it, the live check also sends a single request to it and prints whatever it received.

On GitHub, the live check can be run manually through the Actions tab ([`live-check.yml`](.github/workflows/live-check.yml)), provided the `IPROYAL_USERNAME` and `IPROYAL_PASSWORD` secrets are set.

## Project layout

```
dd_diagnose.py           classifier: DataDome block, agent block, 429 or other, with the markers found
dd_client.py             client wrapper: rate limiter, backoff with jitter, IP pools, Requests and HTTPX transports
proxy_config.py          builds proxy URLs from .env (IPRoyal residential and mobile, or PROXY_URL)
examples/                offline demo, diagnose a response, fetch with fixes
scripts/live_check.py    live run through IPRoyal
tests/                   offline tests, fixtures and a local mock proxy
```

## Read the full guide

Our [DataDome guide](https://iproyal.com/blog/datadome/?utm_source=Github&utm_medium=Repo&utm_campaign=repos&utm_content=datadome-blocks-python&utm_term=readme-blog) outlines what you need to know about the company, its threat detection approach, the types of threats it is looking for, and what DataDome has to offer website owners.

## License

[MIT](LICENSE)
