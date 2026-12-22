# Test fixtures

Each fixture is two files: `<name>.json` (status code, response headers, source) and `<name>.body` (the response body).

## Hand-built fixtures

Every fixture is hand-built. Each one holds only the markers DataDome documents for each case, with placeholder values, so the classifier can be tested on every case without sending a request.

| Fixture | Built from |
|---|---|
| `dd_block_html_minimal` | 403 with the headers from DataDome's [Protection API](https://docs.datadome.co/reference/validate-request) example (`X-DD-B: 1`, `X-DataDome: protected`, the `datadome` cookie with a placeholder value) and a placeholder HTML body that loads a script from `ct.captcha-delivery.com`, the host the [JavaScript Tag docs](https://docs.datadome.co/docs/javascript-tag) list for response pages in their CSP section. The body is not DataDome's page. |
| `dd_block_json_minimal` | The same headers, with a JSON body in the form `{"url": "https://geo.captcha-delivery.com/captcha/?..."}` (DataDome's [Android SDK docs](https://docs.datadome.co/docs/sdk-android) mention JSON challenge responses) and a placeholder query string |
| `dd_challenge_headers_minimal` | 403 with the headers from DataDome's [Protection API](https://docs.datadome.co/reference/validate-request) example: `X-DD-B: 1`, `X-DataDome: protected`, `Set-Cookie: datadome=ah78`. The body is a placeholder, not DataDome's page. |
| `dd_agent_blocked_minimal` | The JSON-RPC payload from DataDome's [Error: Agent Blocked](https://docs.datadome.co/docs/error-agent-blocked) page. The docs don't give the HTTP status; 403 is an assumption. |
| `rate_limit_429_minimal` | A plain 429 with `Retry-After: 12` ([RFC 6585](https://www.rfc-editor.org/rfc/rfc6585#section-4), [RFC 9110](https://www.rfc-editor.org/rfc/rfc9110#field.retry-after)) and no DataDome markers |
| `ok_200_minimal` | A normal 200 page that sets the `datadome` cookie ([Cookies and stored data](https://docs.datadome.co/docs/cookie-session-storage)) |
| `dd_forbidden_no_page_minimal` | A 403 with `X-DataDome: protected` but no `X-DD-B` and no response page, for example the site's own server refusing the request |
| `origin_403_minimal` | A 403 with no sign of DataDome |
