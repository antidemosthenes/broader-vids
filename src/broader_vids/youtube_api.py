import email.utils
import html
import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from broader_vids.creators import creator_id
from broader_vids.discovery.languages import search_query
from broader_vids.http import AccessPaused, BudgetExhausted, NoRedirect
from broader_vids.identity import YOUTUBE_ID, identify
from broader_vids.storage import utc_now
from broader_vids.time_budget import effective_limit
from broader_vids.youtube_key import Credentials, GUIDANCE

API = "youtube_data_v3"
BASE = "https://www.googleapis.com/youtube/v3/"
INVALID = "YouTube Data API returned invalid data or mismatched identities."
LIMIT = 4 * 1024 * 1024


def provider_settings(platform):
    return (
        {"discovery_provider": API, "metadata_provider": API}
        if platform == "youtube"
        else {}
    )


def official(run):
    if run["platform"] != "youtube":
        return False
    settings = run["settings"]
    providers = (settings.get("discovery_provider"), settings.get("metadata_provider"))
    if "discovery_provider" not in settings and "metadata_provider" not in settings:
        return False
    if providers != (API, API):
        raise ValueError("Unsupported YouTube providers. Start a new round.")
    return True


def usage(store, run_id, discovery_id=None, *, after=0):
    counts = {"search_requests": 0, "other_requests": 0}
    for endpoint, count in store.db.execute(
        """SELECT endpoint, COUNT(*) FROM requests
           WHERE run_id IN (?, ?) AND id > ? GROUP BY endpoint""",
        (run_id, discovery_id, after),
    ):
        if endpoint.startswith(BASE):
            counts[
                "search_requests" if endpoint == BASE + "search" else "other_requests"
            ] += count
    return counts


def next_cursor(task, token):
    consumed = task.setdefault("consumed_tokens", [])
    if task.get("cursor"):
        consumed.append(task["cursor"])
    return token if token not in consumed else None


def retry_delay(header):
    if not header:
        return 0
    try:
        return (
            int(header)
            if header.isdigit()
            else email.utils.parsedate_to_datetime(header).timestamp() - time.time()
        )
    except (ValueError, TypeError, OverflowError):
        return 0


def failure(error, endpoint):
    with error:
        try:
            detail = json.loads(error.read(65536))["error"]
            reasons = {
                entry.get("reason")
                for field in ("errors", "details")
                for entry in detail.get(field, [])
            }
        except (
            KeyError,
            ValueError,
            AttributeError,
            TypeError,
            RecursionError,
            OSError,
            http.client.HTTPException,
            EOFError,
        ):
            reasons = set()
    if reasons & {
        "quotaExceeded",
        "dailyLimitExceeded",
        "dailyLimitExceededUnreg",
        "QUOTA_EXCEEDED",
    }:
        raise AccessPaused(
            "YouTube API quota exhausted. Check the Google Cloud project quota before continuing."
        )
    if reasons & {"accessNotConfigured", "SERVICE_DISABLED"}:
        raise AccessPaused(
            "Enable YouTube Data API v3 in the Google Cloud project, then retry."
        )
    if reasons & {"API_KEY_INVALID", "API_KEY_SERVICE_BLOCKED", "API_KEY_EXPIRED"}:
        raise AccessPaused(GUIDANCE)
    if endpoint == "playlistItems" and (
        (error.code == 404 and "playlistNotFound" in reasons)
        or (error.code == 403 and "playlistItemsNotAccessible" in reasons)
    ):
        return None
    if error.code in {408, 429, 500, 502, 503, 504} or reasons & {
        "rateLimitExceeded",
        "userRateLimitExceeded",
        "RATE_LIMIT_EXCEEDED",
    }:
        return retry_delay(error.headers.get("Retry-After") if error.headers else None)
    if error.code in {400, 401, 403}:
        raise AccessPaused(
            "Google rejected the request. Check the key and its restrictions. "
            + GUIDANCE
        )
    raise AccessPaused(f"YouTube API request failed (HTTP {error.code}).")


class Client:
    def __init__(self, session=None, *, key=None, opener=None):
        self.session = session
        self.key = key if key is not None else Credentials(session.store.root).read()
        if opener is None and session and session.cookies is None:
            opener = session.opener
        self.opener = opener or urllib.request.build_opener(NoRedirect())

    def request(self, endpoint, *, creator=None, **params):
        if endpoint not in ("search", "channels", "playlistItems", "videos"):
            raise ValueError("Unsupported YouTube endpoint.")
        url = BASE + endpoint
        query = urllib.parse.urlencode(
            {k: v for k, v in params.items() if v is not None}
        )
        request = urllib.request.Request(
            url + "?" + query,
            headers={"Accept-Encoding": "identity"},
        )
        request.add_unredirected_header("X-Goog-Api-Key", self.key)
        session = self.session
        if session:
            session.last_receipt = None
        for attempt in range(4):
            timeout = 10
            if session:
                session.check()
                timeout = min(
                    timeout,
                    effective_limit(session.run["settings"]) - session.elapsed(),
                )
                if timeout <= 0:
                    raise BudgetExhausted("Session time budget exhausted.")
                request_id = session.store.begin_request(session.run["id"], url)
            start = time.monotonic()
            delay = 0
            try:
                with self.opener.open(request, timeout=timeout) as response:
                    if response.geturl() != request.full_url:
                        raise AccessPaused("Unexpected YouTube API redirect.")
                    body = response.read(LIMIT + 1)
                if len(body) > LIMIT:
                    raise AccessPaused("YouTube API response exceeded 4 MiB.")
                data = json.loads(body)
                if (
                    not isinstance(data, dict)
                    or not isinstance(data.get("items"), list)
                    or len(data["items"]) > params.get("maxResults", 50)
                    or not all(isinstance(item, dict) for item in data["items"])
                ):
                    raise AccessPaused(INVALID)
                token = data.get("nextPageToken")
                if token is not None and (
                    not isinstance(token, str) or len(token) > 2048
                ):
                    raise AccessPaused(INVALID)
                if endpoint in {"videos", "channels"}:
                    expected = set(params["id"].split(","))
                    for item in data["items"]:
                        if (
                            not isinstance(item.get("id"), str)
                            or item["id"] not in expected
                        ):
                            raise AccessPaused(INVALID)
                        expected.remove(item["id"])
                receipt = None
                if session:
                    receipt = {
                        "transport": API,
                        "url": url,
                        "request_id": request_id,
                        "bytes": len(body),
                        "milliseconds": round(1000 * (time.monotonic() - start)),
                    }
                result = parse_page(
                    endpoint, params["part"], data["items"], token, creator, receipt
                )
                if session:
                    session.store.end_request(request_id, "ok", json.dumps(receipt))
                    session.last_receipt = receipt
                return result
            except urllib.error.HTTPError as error:
                if session:
                    session.store.end_request(
                        request_id, "unresolved", f"HTTP {error.code}"
                    )
                delay = failure(error, endpoint)
                if delay is None:
                    return [], None
            except (OSError, http.client.HTTPException, EOFError):
                pass
            except (ValueError, RecursionError):
                raise AccessPaused(INVALID) from None
            if attempt == 3 or delay > 10:
                raise AccessPaused(
                    "Temporary YouTube API failure or rate limit. Continue later."
                )
            wait = max(delay, 2**attempt)
            if session:
                session.check()
                wait = min(
                    wait, effective_limit(session.run["settings"]) - session.elapsed()
                )
            cancelled = getattr(session, "cancelled", None)
            if cancelled is not None:
                cancelled.wait(wait)
            else:
                (session.sleeper if session else time.sleep)(max(0, wait))

    def search(self, query, *, cursor=None):
        return self.request(
            "search",
            fields="nextPageToken,items(id/videoId,snippet(title,description,channelId,channelTitle,publishedAt))",
            part="snippet",
            q=search_query("youtube", query),
            type="video",
            order="relevance",
            relevanceLanguage="en",
            maxResults=40,
            pageToken=cursor,
        )

    def playlists(self, tasks):
        ids = list(dict.fromkeys(task["creator_id"] for task in tasks))
        if not ids:
            return {}
        return self.request(
            "channels",
            part="contentDetails",
            id=",".join(ids),
            maxResults=50,
            fields="items(id,contentDetails/relatedPlaylists/uploads)",
        )

    def uploads(self, creator, playlist, cursor):
        return self.request(
            "playlistItems",
            creator=creator,
            fields="nextPageToken,items(snippet(resourceId/videoId,title,description,videoOwnerChannelId,videoOwnerChannelTitle,publishedAt))",
            part="snippet",
            playlistId=playlist,
            maxResults=40,
            pageToken=cursor,
        )

    def videos(self, ids):
        if not 1 <= len(ids) <= 50 or not all(
            YOUTUBE_ID.fullmatch(value) for value in ids
        ):
            raise ValueError("Supply 1–50 valid YouTube video IDs.")
        return self.request(
            "videos",
            part="snippet,statistics,contentDetails",
            id=",".join(ids),
            fields="items(id,snippet(title,description,channelId,channelTitle,publishedAt,tags),statistics(viewCount,likeCount),contentDetails/duration)",
        )


def test_key(key):
    Client(key=key).request(
        "channels", part="id", id="UCBR8-60-B28hp2BmDPdntcQ", fields="items(id)"
    )


def parse_page(endpoint, part, items, token, creator, receipt):
    if endpoint == "videos":
        return {"youtube:" + entry["id"]: snapshot(entry, receipt) for entry in items}
    if endpoint == "channels":
        if part == "id":
            if not items:
                raise AccessPaused(INVALID)
            return
        playlists = {}
        for entry in items:
            try:
                uploads = entry["contentDetails"]["relatedPlaylists"]["uploads"]
            except (KeyError, TypeError):
                raise AccessPaused(INVALID) from None
            if not isinstance(uploads, str) or not 1 <= len(uploads) <= 256:
                raise AccessPaused(INVALID)
            playlists[entry["id"]] = uploads
        return playlists
    return listings(items, creator), token


def validate_snippet(snippet, name="channelTitle"):
    for field, limit in (
        ("title", 1024),
        (name, 512),
        ("publishedAt", 64),
        ("description", 16384),
    ):
        value = snippet.get(field, "")
        if not isinstance(value, str) or len(value) > limit:
            raise AccessPaused(INVALID)
    if not snippet.get("title", "").strip():
        raise AccessPaused(INVALID)


def listings(items, creator=None):
    records = {}
    try:
        for item in items:
            snippet = item["snippet"]
            if creator and not snippet.get("videoOwnerChannelId"):
                continue
            name = "videoOwnerChannelTitle" if creator else "channelTitle"
            validate_snippet(snippet, name)
            identifier = (snippet["resourceId"] if creator else item["id"])["videoId"]
            owner = creator_id(
                "youtube", snippet["videoOwnerChannelId" if creator else "channelId"]
            )
            if creator and owner != creator:
                raise AccessPaused(INVALID)
            if not YOUTUBE_ID.fullmatch(identifier):
                raise AccessPaused(INVALID)
            records[identifier] = {
                **identify("https://www.youtube.com/watch?v=" + identifier),
                "title": html.unescape(snippet["title"]),
                "description": snippet.get("description", "")[:500],
                "creator_id": owner,
                "creator_name": snippet.get(name, ""),
                "duration_seconds": None,
                "published_label": snippet.get("publishedAt"),
                "access_evidence": "public_listing",
            }
    except (TypeError, KeyError, ValueError, AttributeError):
        raise AccessPaused(INVALID) from None
    return list(records.values())


def duration(value):
    if not isinstance(value, str) or len(value) > 64:
        return None
    match = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", value)
    if not match or not any(match.groups()) or value.endswith("T"):
        return None
    return sum(
        int(part or 0) * scale
        for part, scale in zip(match.groups(), (86400, 3600, 60, 1))
    )


def snapshot(item, receipt):
    from broader_vids.recommendations.engagement import integer

    def count(value):
        number = integer(value)
        if number is not None and number >= 2**64:
            raise AccessPaused(INVALID)
        return number

    try:
        snippet = item["snippet"]
        stats = item.get("statistics", {})
        tags = snippet.get("tags")
        validate_snippet(snippet)
        if tags is not None and (
            not isinstance(tags, list)
            or len(tags) > 500
            or not all(isinstance(tag, str) for tag in tags)
            or sum(map(len, tags)) > 4096
        ):
            raise AccessPaused(INVALID)
        return {
            "canonical_id": "youtube:" + item["id"],
            "title": snippet["title"],
            "creator_id": creator_id("youtube", snippet["channelId"]),
            "creator_name": snippet.get("channelTitle", ""),
            "published_at": snippet.get("publishedAt"),
            "description": snippet.get("description", "")[:1500],
            "tags": tags or [],
            "tags_status": "unknown" if tags is None else "observed",
            "duration_seconds": duration(item["contentDetails"].get("duration")),
            "views": count(stats.get("viewCount")),
            "likes": count(stats.get("likeCount")),
            "coins": None,
            "favorites": None,
            "scope": "video",
            "identity_verified": True,
            "observed_at": utc_now(),
            "source": API,
            "receipt": receipt,
        }
    except (TypeError, KeyError, AttributeError, ValueError):
        raise AccessPaused(INVALID) from None
