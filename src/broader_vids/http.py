import json
import gzip
import hashlib
import http.cookiejar
import http.client
import io
import time
import urllib.error
import urllib.parse
import urllib.request
import threading

from broader_vids.time_budget import effective_limit


class RequestGate:
    def __init__(self):
        self.lock = threading.Lock()
        self.last_request = None


def youtube_session_options(visitor_session, platform):
    if visitor_session is None or platform != "youtube":
        return {}
    if (
        visitor_session.run["platform"] != "youtube"
        or visitor_session.transport != "anonymous_http"
    ):
        raise ValueError("YouTube discovery requires an anonymous YouTube session.")
    return {
        "request_gate": visitor_session.request_gate,
        "cookie_jar": visitor_session.cookies,
        "clock": visitor_session.clock,
        "sleeper": visitor_session.sleeper,
    }


class AccessPaused(Exception):
    pass


class TransientRequestError(AccessPaused):
    pass


class BudgetExhausted(Exception):
    def __init__(self, message, *, resource=None):
        super().__init__(message)
        self.resource = resource


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        if fp is not None:
            fp.close()
        raise AccessPaused(
            "Platform redirected the request; access configuration needs review."
        )


class PublicHttp:
    def __init__(
        self,
        store,
        run,
        clock=time.monotonic,
        sleeper=time.sleep,
        anonymous_session=False,
        cookie_jar=None,
        request_gate=None,
        opener=None,
    ):
        self.store = store
        self.run = run
        self.clock = clock
        self.sleeper = sleeper
        self.started = clock()
        self.initial_elapsed = run["elapsed"]
        self.request_gate = request_gate if request_gate is not None else RequestGate()
        self.anonymous_session = anonymous_session
        self.cookies = (
            (cookie_jar if cookie_jar is not None else http.cookiejar.CookieJar())
            if anonymous_session
            else None
        )
        if opener is None:
            handlers = [NoRedirect()]
            if anonymous_session:
                handlers.append(urllib.request.HTTPCookieProcessor(self.cookies))
            opener = urllib.request.build_opener(*handlers)
        self.opener = opener
        self.last_receipt = None
        self.transport = "anonymous_http" if anonymous_session else "public_http"

    def elapsed(self):
        return self.initial_elapsed + self.clock() - self.started

    def check(self):
        if getattr(self, "cancelled", None) is not None and self.cancelled.is_set():
            raise BudgetExhausted("The parent cancelled platform retrieval.")
        if self.elapsed() >= effective_limit(self.run["settings"]):
            raise BudgetExhausted("Session time budget exhausted.")
        if (
            self.store.request_count(self.run["id"])
            >= self.run["settings"]["max_requests"]
        ):
            raise BudgetExhausted(
                "Session HTTP request budget exhausted.", resource="http_requests"
            )

    def get(self, url):
        return self.request(url)

    def post(self, url, payload):
        return self.request(url, json.dumps(payload).encode("utf-8"))

    def request(self, url, data=None):
        self.last_receipt = None
        parsed = urllib.parse.urlsplit(url)
        hosts = {"www.youtube.com", "api.bilibili.com"}
        if self.anonymous_session:
            hosts |= {"www.bilibili.com", "search.bilibili.com", "space.bilibili.com"}
        if (
            parsed.scheme != "https"
            or parsed.hostname not in hosts
            or parsed.username
            or parsed.password
            or parsed.port not in (None, 443)
        ):
            raise ValueError(
                "Only the declared public platform HTTPS endpoints are supported."
            )
        gate = self.request_gate
        with gate.lock:
            self.check()
            if gate.last_request is not None:
                delay = 1.0 - (self.clock() - gate.last_request)
                if delay > 0:
                    available = effective_limit(self.run["settings"]) - self.elapsed()
                    self.sleeper(min(delay, max(0, available)))
                    self.check()
            request_id = self.store.begin_request(self.run["id"], url)
            gate.last_request = self.clock()
        headers = {
            "User-Agent": "Broader Vids/0.1",
            "Accept-Encoding": "identity",
        }
        if self.anonymous_session:
            headers.update(
                {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36",
                    "Referer": "https://www.bilibili.com/"
                    if "bilibili.com" in parsed.hostname
                    else "https://www.youtube.com/",
                }
            )
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers)
        try:
            timeout = min(20.0, effective_limit(self.run["settings"]) - self.elapsed())
            if timeout <= 0:
                raise BudgetExhausted("Session time budget exhausted.")
            with self.opener.open(request, timeout=timeout) as response:
                final = urllib.parse.urlsplit(response.geturl())
                if final.hostname != parsed.hostname:
                    raise AccessPaused(
                        "Platform redirected to another host; access configuration needs review."
                    )
                body = response.read(4 * 1024 * 1024 + 1)
                if len(body) > 4 * 1024 * 1024:
                    raise AccessPaused("Response exceeded the 4 MiB metadata limit.")
            if body.startswith(b"\x1f\x8b"):
                with gzip.GzipFile(fileobj=io.BytesIO(body)) as compressed:
                    body = compressed.read(4 * 1024 * 1024 + 1)
                if len(body) > 4 * 1024 * 1024:
                    raise AccessPaused(
                        "Decompressed response exceeded the 4 MiB metadata limit."
                    )
            text = body.decode("utf-8")
            self.last_receipt = {
                "request_id": request_id,
                "url": url,
                "sha256": hashlib.sha256(body).hexdigest(),
                "bytes": len(body),
                "transport": self.transport,
            }
            self.store.end_request(
                request_id,
                "ok",
                json.dumps(self.last_receipt)
                if self.anonymous_session
                else f"bytes:{len(body)}",
            )
            return text
        except (
            urllib.error.URLError,
            TimeoutError,
            OSError,
            UnicodeError,
            EOFError,
            http.client.IncompleteRead,
        ) as error:
            detail = (
                f"HTTP {error.code}"
                if isinstance(error, urllib.error.HTTPError)
                else type(error).__name__
            )
            if isinstance(error, urllib.error.HTTPError):
                error.close()
            self.store.end_request(request_id, "unresolved", detail)
            cause = getattr(error, "reason", error)
            transient = (
                error.code in {408, 500, 502, 503, 504}
                if isinstance(error, urllib.error.HTTPError)
                else isinstance(
                    cause,
                    (
                        TimeoutError,
                        ConnectionError,
                        EOFError,
                        http.client.IncompleteRead,
                    ),
                )
            )
            if transient:
                self.last_receipt = {
                    "request_id": request_id,
                    "url": url,
                    "transport": self.transport,
                    "request_error": detail,
                }
                raise TransientRequestError(
                    f"Temporary platform request failed ({detail})."
                ) from None
            if (
                isinstance(error, urllib.error.HTTPError)
                and error.code == 412
                and parsed.hostname == "api.bilibili.com"
            ):
                raise AccessPaused(
                    "Bilibili rejected the metadata request (HTTP 412). "
                    + (
                        "The signed-in session needs access review; no anonymous fallback was made."
                        if self.transport == "isolated_browser_http"
                        else "Use --use-browser with the existing isolated Bilibili login, or run login bilibili first."
                    )
                ) from None
            raise AccessPaused(
                f"Public request failed ({detail}); no conclusion about video existence was made."
            ) from None
        except (AccessPaused, BudgetExhausted) as error:
            self.store.end_request(request_id, "unresolved", str(error))
            raise

    def metadata_failure_count(self, canonical_id, api_code=None):
        condition = (
            "AND CASE WHEN json_valid(detail) THEN "
            "(json_extract(detail,'$.metadata_validation.retryable')=1 OR "
            "json_extract(detail,'$.metadata_validation.api_code')=-404) END"
            if api_code is None
            else "AND CASE WHEN json_valid(detail) THEN json_extract(detail,'$.metadata_validation.api_code') END=?"
        )
        parameters = (self.run["id"], canonical_id)
        if api_code is not None:
            parameters += (api_code,)
        return self.store.db.execute(
            "SELECT COUNT(*) FROM requests WHERE run_id=? "
            "AND CASE WHEN json_valid(detail) THEN json_extract(detail,'$.metadata_validation.canonical_id') END=? "
            + condition,
            parameters,
        ).fetchone()[0]

    def metadata_failed(self, diagnostic):
        if self.last_receipt:
            self.store.end_request(
                self.last_receipt["request_id"],
                "unresolved",
                json.dumps({**self.last_receipt, "metadata_validation": diagnostic}),
            )

    def get_json(self, url):
        return self.decode_json(self.get(url))

    def post_json(self, url, payload):
        return self.decode_json(self.post(url, payload))

    @staticmethod
    def decode_json(body):
        try:
            result = json.loads(body)
        except (ValueError, RecursionError):
            raise AccessPaused(
                "Expected JSON metadata; received an unrecognized response."
            ) from None
        if not isinstance(result, dict):
            raise AccessPaused(
                "Expected a JSON object; received an unrecognized response."
            )
        # Python 3.14 can decode deeper JSON than downstream encoders can serialize.
        array, obj = ("[", "{") if isinstance(body, str) else (b"[", b"{")
        if len(body) >= 1024 and body.count(array) + body.count(obj) >= 512:
            stack = [iter(result.values())]
            while stack:
                try:
                    value = next(stack[-1])
                except StopIteration:
                    stack.pop()
                    continue
                if isinstance(value, (dict, list)):
                    if len(stack) >= 512:
                        raise AccessPaused(
                            "Platform metadata exceeds the nesting limit."
                        )
                    stack.append(
                        iter(value.values() if isinstance(value, dict) else value)
                    )
        return result
