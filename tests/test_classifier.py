"""The classifier on every fixture, plus edge cases."""

from datetime import datetime, timezone

import pytest

import dd_diagnose as dd
from conftest import load_fixture


def classify(name):
    return dd.classify(*load_fixture(name))


# DataDome block pages (hand-built) -----------------------------------------


def test_html_block_page():
    d = classify("dd_block_html_minimal")
    assert d.kind == dd.DATADOME_BLOCK
    assert d.status == 403
    assert d.x_dd_b == "1"
    assert d.body_format == "html"
    assert d.challenge_host == "ct.captcha-delivery.com"
    assert d.challenge_url is None
    assert d.behind_datadome
    assert {"x-dd-b header", "x-datadome header", "datadome cookie",
            "captcha-delivery.com in body"} <= set(d.signals)


def test_json_block_response():
    d = classify("dd_block_json_minimal")
    assert d.kind == dd.DATADOME_BLOCK
    assert d.body_format == "json"
    assert d.challenge_url.startswith("https://geo.captcha-delivery.com/captcha/?")
    assert d.challenge_host == "geo.captcha-delivery.com"
    assert d.challenge_path == "geo.captcha-delivery.com/captcha/"
    assert "captcha-delivery.com url in JSON" in d.signals


def test_summary_leaves_out_the_query_string():
    # Logs show the page URL's host and path only, never its query string.
    summary = classify("dd_block_json_minimal").summary()
    assert summary == "datadome_block (HTTP 403, X-DD-B 1), page geo.captcha-delivery.com/captcha/"
    assert "?" not in summary and "placeholder" not in summary


# Hand-built fixtures -------------------------------------------------------


def test_x_dd_b_header_alone_marks_a_block():
    d = classify("dd_challenge_headers_minimal")
    assert d.kind == dd.DATADOME_BLOCK
    assert d.x_dd_b == "1"
    assert d.challenge_host is None


def test_agent_blocked_json_rpc_error():
    d = classify("dd_agent_blocked_minimal")
    assert d.kind == dd.AGENT_BLOCKED
    assert d.behind_datadome
    assert d.docs_url == "https://docs.datadome.co/docs/error-agent-blocked"
    assert "not to retry" in d.advice[0]


def test_agent_blocked_accepts_both_documented_type_uris():
    body = ('{"jsonrpc":"2.0","id":1,"error":{"code":-32000,"message":"Access denied",'
            '"data":{"type":"https://docs.datadome.co/errors/agent-blocked"}}}')
    assert dd.classify(403, {"Content-Type": "application/json"}, body).kind == dd.AGENT_BLOCKED


def test_json_rpc_32000_from_another_server_is_not_an_agent_block():
    body = '{"jsonrpc":"2.0","id":1,"error":{"code":-32000,"message":"Server error"}}'
    assert dd.classify(500, {"Content-Type": "application/json"}, body).kind == dd.OTHER_ERROR


def test_plain_429_is_rate_limited_with_retry_after():
    d = classify("rate_limit_429_minimal")
    assert d.kind == dd.RATE_LIMITED
    assert d.retry_after == 12.0
    assert not d.behind_datadome


def test_ok_page_with_datadome_cookie_is_ok():
    d = classify("ok_200_minimal")
    assert d.kind == dd.OK
    assert d.behind_datadome
    assert d.signals == ["datadome cookie"]


def test_403_behind_datadome_without_a_response_page_is_other_error():
    d = classify("dd_forbidden_no_page_minimal")
    assert d.kind == dd.OTHER_ERROR
    assert d.behind_datadome
    assert d.x_dd_b is None


def test_origin_403_is_other_error():
    d = classify("origin_403_minimal")
    assert d.kind == dd.OTHER_ERROR
    assert not d.behind_datadome


# Edge cases ---------------------------------------------------------------


def test_429_with_x_dd_b_counts_as_a_datadome_block():
    d = dd.classify(429, {"X-DD-B": "1"}, "")
    assert d.kind == dd.DATADOME_BLOCK


def test_json_url_to_another_host_is_not_a_challenge():
    d = dd.classify(403, {"Content-Type": "application/json"}, '{"url": "https://example.com/login"}')
    assert d.kind == dd.OTHER_ERROR
    assert d.challenge_url is None


def test_headers_are_case_insensitive():
    d = dd.classify(403, {"X-Dd-B": "1", "SET-COOKIE": "datadome=abc; Path=/"}, "")
    assert d.kind == dd.DATADOME_BLOCK
    assert "datadome cookie" in d.signals


def test_merged_set_cookie_header_is_read():
    # Requests joins several Set-Cookie headers with ", ".
    d = dd.classify(200, {"Set-Cookie": "session=1; Path=/, datadome=abc; Path=/"}, "ok")
    assert "datadome cookie" in d.signals


def test_cookie_named_like_datadome_is_not_matched():
    d = dd.classify(200, {"Set-Cookie": "notdatadome=1; Path=/"}, "ok")
    assert d.signals == []


def test_success_is_ok_even_if_the_page_mentions_captcha_delivery():
    # A normal page can load DataDome's JS Tag and list captcha-delivery.com in its CSP.
    d = dd.classify(200, {"Content-Type": "text/html"}, "<meta content=\"frame-src *.captcha-delivery.com\">")
    assert d.kind == dd.OK


@pytest.mark.parametrize("value, expected", [("30", 30.0), ("0", 0.0), ("", None), ("soon", None)])
def test_parse_retry_after_seconds(value, expected):
    assert dd.parse_retry_after(value) == expected


def test_parse_retry_after_http_date():
    now = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
    assert dd.parse_retry_after("Fri, 18 Dec 2026 12:00:45 GMT", now=now) == 45.0
    assert dd.parse_retry_after("Fri, 18 Dec 2026 11:00:00 GMT", now=now) == 0.0
