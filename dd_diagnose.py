"""Read an HTTP response and say whether DataDome blocked it.

The markers, and where each one comes from:

- ``X-DD-B`` response header. DataDome's Android SDK docs: "You can identify a
  challenge response with the presence of an X-DD-B header". The Protection API
  docs show it among the headers a module passes to the client (``X-DD-B: 1``).
  Its values aren't documented.
  https://docs.datadome.co/docs/sdk-android
  https://docs.datadome.co/reference/validate-request
- Status code. A DataDome module returns the Protection API's status code for a
  challenge: anything other than 200 (the docs give 401 and 403 as examples).
  The mobile SDK docs use 403.
- ``captcha-delivery.com`` in the body. DataDome's response pages load scripts
  from ``ct.captcha-delivery.com`` and frames from ``*.captcha-delivery.com``
  (JavaScript Tag docs, Content Security Policy section). DataDome's SDK docs
  mention JSON and HTML challenge responses; the JSON form is
  ``{"url": "https://geo.captcha-delivery.com/captcha/?..."}``.
  https://docs.datadome.co/docs/javascript-tag
- ``X-DataDome: protected`` header and the ``datadome`` cookie show the site uses
  DataDome. Neither one means a block by itself: the cookie is set on normal
  pages too (DataDome docs: Cookies and stored data).
  https://docs.datadome.co/docs/cookie-session-storage
- The JSON-RPC error DataDome returns when it blocks an AI agent on an MCP
  endpoint: ``error.code`` -32000 and ``error.data.type`` set to DataDome's
  error URI. DataDome's advice for it: don't retry automatically.
  https://docs.datadome.co/docs/error-agent-blocked

DataDome has three response pages: Device Check, Slider and Block
(https://docs.datadome.co/docs/response-pages). Its docs don't say how to tell
them apart from the response, so this module reports the raw values it finds
(the ``rt`` and ``t`` fields of the page, the URL path) and doesn't guess.

Nothing here sends a request. ``classify()`` takes the status code, headers and
body text, so it works with any HTTP client.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Dict, List, Mapping, Optional
from urllib.parse import parse_qs, urlsplit

OK = "ok"
DATADOME_BLOCK = "datadome_block"  # a DataDome response page instead of the content
AGENT_BLOCKED = "agent_blocked"    # DataDome's JSON-RPC "Access denied" for AI agents
RATE_LIMITED = "rate_limited"      # a 429 with no DataDome response page
OTHER_ERROR = "other_error"        # any other 4xx or 5xx

AGENT_BLOCKED_TYPES = {
    # The docs page uses the first in its example payload and the second in
    # "How to Identify a DataDome Block", so both are accepted.
    "https://docs.datadome.co/docs/error-agent-blocked",
    "https://docs.datadome.co/errors/agent-blocked",
}

DOCS = {
    DATADOME_BLOCK: "https://docs.datadome.co/docs/response-pages",
    AGENT_BLOCKED: "https://docs.datadome.co/docs/error-agent-blocked",
    RATE_LIMITED: "https://www.rfc-editor.org/rfc/rfc6585#section-4",
}

ADVICE = {
    DATADOME_BLOCK: [
        "The site's DataDome setup answered with a response page instead of the content. "
        "This client doesn't solve it.",
        "Slow down: wait, then lower the request rate for this site.",
        "A retry from a new IP starts a new session with an empty cookie jar. "
        "After repeated blocks, try the other IP type once, then stop.",
        "If you need this data regularly, check the site's terms and ask the site owner about an API.",
    ],
    AGENT_BLOCKED: [
        "DataDome blocked this agent on the MCP endpoint. DataDome's docs say not to retry automatically.",
        "Check that the agent is allowed to use this resource, its request rate and its protocol headers.",
    ],
    RATE_LIMITED: [
        "The site asked for fewer requests. Wait for Retry-After, then lower the request rate.",
    ],
    OTHER_ERROR: [
        "No automatic fix for this case. Check the status code and the body.",
    ],
}

_CAPTCHA_HOST_RE = re.compile(r"\b((?:[a-z0-9-]+\.)*captcha-delivery\.com)\b", re.I)
_DD_OBJECT_RE = re.compile(r"var\s+dd\s*=\s*\{(.*?)\}", re.S)
_DD_PAIR_RE = re.compile(r"'(\w+)'\s*:\s*(?:'([^']*)'|(-?\d+))")
_DATADOME_COOKIE_RE = re.compile(r"(?:^|[,;]\s*)datadome=", re.I)


@dataclass
class Diagnosis:
    kind: str
    status: int
    behind_datadome: bool = False
    signals: List[str] = field(default_factory=list)  # which markers matched
    x_dd_b: Optional[str] = None
    client_id: Optional[str] = None       # X-DataDome-CID, if the site sends it
    body_format: Optional[str] = None     # html, json or text
    challenge_url: Optional[str] = None   # the "url" of a JSON answer
    challenge_host: Optional[str] = None  # e.g. geo.captcha-delivery.com
    page_params: Dict[str, str] = field(default_factory=dict)  # raw rt / t values
    retry_after: Optional[float] = None
    advice: List[str] = field(default_factory=list)
    docs_url: Optional[str] = None

    @property
    def challenge_path(self) -> Optional[str]:
        """Host and path of the response page URL, without its query string."""
        if not self.challenge_url:
            return None
        parts = urlsplit(self.challenge_url)
        return f"{parts.netloc}{parts.path}"

    def summary(self) -> str:
        text = f"{self.kind} (HTTP {self.status}"
        if self.x_dd_b is not None:
            text += f", X-DD-B {self.x_dd_b}"
        text += ")"
        parts = [text]
        if self.challenge_path:
            parts.append(f"page {self.challenge_path}")
        elif self.challenge_host:
            parts.append(f"page host {self.challenge_host}")
        if self.retry_after is not None:
            parts.append(f"retry after {self.retry_after:g}s")
        return ", ".join(parts)


def _lower(headers: Mapping[str, str]) -> dict:
    return {str(k).lower(): str(v) for k, v in dict(headers).items()}


def parse_retry_after(value: Optional[str], now: Optional[datetime] = None) -> Optional[float]:
    """Seconds to wait from a Retry-After value (delay seconds or an HTTP date)."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return max(0.0, (when - now).total_seconds())


def _json_body(body: str, content_type: str):
    text = body.lstrip()
    if "json" not in content_type and not text.startswith("{"):
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def _is_agent_blocked(data) -> bool:
    if not isinstance(data, dict):
        return False
    error = data.get("error")
    if not isinstance(error, dict) or error.get("code") != -32000:
        return False
    detail = error.get("data")
    return isinstance(detail, dict) and detail.get("type") in AGENT_BLOCKED_TYPES


def _page_params(body: str) -> Dict[str, str]:
    """The rt and t fields of the dd object on DataDome's HTML response page."""
    match = _DD_OBJECT_RE.search(body)
    if not match:
        return {}
    pairs = {}
    for key, text, number in _DD_PAIR_RE.findall(match.group(1)):
        pairs[key] = text if text or not number else number
    return pairs


def classify(status: int, headers: Mapping[str, str], body: str = "") -> Diagnosis:
    """Say which case a response is: OK, a DataDome block, an agent block, a 429 or another error."""
    h = _lower(headers)
    body = body or ""
    content_type = h.get("content-type", "").lower()
    d = Diagnosis(kind=OK, status=status)

    if "x-dd-b" in h:
        d.x_dd_b = h["x-dd-b"].strip()
        d.signals.append("x-dd-b header")
    if h.get("x-datadome", "").strip():
        d.signals.append("x-datadome header")
    if _DATADOME_COOKIE_RE.search(h.get("set-cookie", "")):
        d.signals.append("datadome cookie")
    d.client_id = h.get("x-datadome-cid") or None
    d.retry_after = parse_retry_after(h.get("retry-after"))

    data = _json_body(body, content_type)
    if data is not None:
        d.body_format = "json"
    elif "html" in content_type or body.lstrip().startswith("<"):
        d.body_format = "html"
    elif body:
        d.body_format = "text"

    if isinstance(data, dict) and isinstance(data.get("url"), str):
        host = urlsplit(data["url"]).hostname or ""
        if host.endswith("captcha-delivery.com"):
            d.challenge_url = data["url"]
            d.challenge_host = host
            t = parse_qs(urlsplit(data["url"]).query).get("t")
            if t:
                d.page_params["t"] = t[0]
            d.signals.append("captcha-delivery.com url in JSON")
    if not d.challenge_host:
        match = _CAPTCHA_HOST_RE.search(body)
        if match:
            d.challenge_host = match.group(1).lower()
            d.signals.append("captcha-delivery.com in body")
            params = _page_params(body)
            d.page_params.update({k: params[k] for k in ("rt", "t") if k in params})
            if params.get("host", "").endswith("captcha-delivery.com"):
                d.challenge_host = params["host"]

    d.behind_datadome = bool(d.signals) or _is_agent_blocked(data)

    if _is_agent_blocked(data):
        d.kind = AGENT_BLOCKED
    elif status < 400:
        d.kind = OK
    elif d.x_dd_b is not None or d.challenge_host:
        d.kind = DATADOME_BLOCK
    elif status == 429:
        d.kind = RATE_LIMITED
    else:
        d.kind = OTHER_ERROR

    d.advice = list(ADVICE.get(d.kind, []))
    d.docs_url = DOCS.get(d.kind)
    return d
