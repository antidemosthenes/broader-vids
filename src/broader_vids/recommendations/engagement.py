from datetime import datetime, timezone
import math
import re

from broader_vids.http import AccessPaused, TransientRequestError
from broader_vids.parsing import embedded_json, walk
from broader_vids.recommendations.collection_series import (
    COLLECTION_SERIES_POLICY,
    collection_snapshot,
)
from broader_vids.recommendations.series import SERIES_DURATION_LIMIT
from broader_vids.storage import utc_now


METRICS = {"youtube": ("likes",), "bilibili": ("likes", "coins", "favorites")}
BASELINES = {"likes": 0.03, "coins": 0.01, "favorites": 0.02}
BILIBILI_METADATA_VERSION = 7


def integer(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"\d+", value):
        return int(value)
    return None


def fresh(snapshot, max_hours=24):
    try:
        return (
            0
            <= (
                datetime.now(timezone.utc)
                - datetime.fromisoformat(snapshot["observed_at"])
            ).total_seconds()
            < max_hours * 3600
        )
    except (ValueError, KeyError, TypeError):
        return False


def metadata_fresh(snapshot, platform, ranking_policy_version=1):
    if not fresh(snapshot):
        return False
    if platform != "bilibili":
        return True
    if snapshot.get("provenance_status") != "complete":
        return False
    version = snapshot.get("metadata_version")
    if ranking_policy_version >= COLLECTION_SERIES_POLICY:
        return version == BILIBILI_METADATA_VERSION and "collection" in snapshot
    return type(version) is int and 2 <= version <= BILIBILI_METADATA_VERSION


class YouTubeMetadataError(AccessPaused):
    def __init__(self, identifier, player, parse_error=None):
        from broader_vids.evidence.media import public_error

        details = player.get("videoDetails")
        actual = details.get("videoId") if isinstance(details, dict) else None
        playback = player.get("playabilityStatus")
        playback = playback if isinstance(playback, dict) else {}
        status = playback.get("status")
        status = status[:80] if isinstance(status, str) else None
        reason = playback.get("reason")
        reason = public_error(reason)[:500] if isinstance(reason, str) else None
        actual = (
            actual
            if isinstance(actual, str) and re.fullmatch(r"[A-Za-z0-9_-]{11}", actual)
            else "<invalid-video-id>"
            if actual is not None
            else None
        )
        temporary_error = status == "ERROR" and bool(
            re.search(
                r"(?i)try again|temporary|temporarily|something went wrong",
                reason or "",
            )
        )
        self.retryable = not actual and (status in (None, "OK") or temporary_error)
        mismatch = actual is not None and actual != identifier
        if status == "LOGIN_REQUIRED" and not mismatch:
            bot_check = "not a bot" in (reason or "").casefold()
            self.recovery = {
                "action": "review_youtube_access",
                "url": "https://www.youtube.com/watch?v=" + identifier,
                "message": (
                    "YouTube challenged the anonymous metadata request. "
                    "Wait about a minute, then ask to continue the saved round. "
                    "You do not need to open the video first. "
                    "If the challenge persists, check the video in your browser for a prompt."
                    if bot_check
                    else "Check the video in your browser for any required sign-in. "
                    "Continue the saved round only after access is restored."
                )
                + " Broader Vids does not use your browser sign-in.",
            }
        self.metadata_diagnostic = {
            "requested_video_id": identifier,
            "returned_video_id": actual,
            "playability_status": status,
            "playability_reason": reason,
            "player_parse_error": public_error(parse_error) if parse_error else None,
        }
        if mismatch:
            message = f"YouTube metadata identity mismatch for {identifier} (returned {actual})."
        elif status and status != "OK":
            message = f"YouTube metadata for {identifier} is unavailable ({status}"
            message += f": {reason})." if reason else ")."
        else:
            message = f"YouTube metadata for {identifier} lacks a verified video ID."
        super().__init__(message)


def parse_youtube(body, identifier):
    try:
        player = embedded_json(body, r"(?:var\s+)?ytInitialPlayerResponse\s*=\s*")
    except AccessPaused as error:
        raise YouTubeMetadataError(identifier, {}, parse_error=error) from None
    details = player.get("videoDetails", {})
    playback = player.get("playabilityStatus")
    if (
        not isinstance(details, dict)
        or details.get("videoId") != identifier
        or (isinstance(playback, dict) and playback.get("status") == "LOGIN_REQUIRED")
    ):
        raise YouTubeMetadataError(identifier, player)
    try:
        initial = embedded_json(body, r"(?:var\s+)?ytInitialData\s*=\s*")
    except AccessPaused:
        initial = {}
    likes = None
    for node in walk(initial.get("contents", {})):
        for key in ("toggleButtonRenderer", "likeButtonViewModel"):
            button = node.get(key)
            if not isinstance(button, dict):
                continue
            if (
                key == "toggleButtonRenderer"
                and button.get("defaultIcon", {}).get("iconType") != "LIKE"
            ):
                continue
            for child in walk(button):
                labels = [
                    child.get("accessibility", {}).get("label"),
                    child.get("accessibilityData", {}).get("label"),
                    child.get("accessibilityText"),
                ]
                for label in labels:
                    match = re.search(
                        r"(?i)([\d,]+)\s+likes?\b|like this video along with\s+([\d,]+)\s+other",
                        label or "",
                    )
                    if match:
                        likes = integer((match[1] or match[2]).replace(",", ""))
    microformat = player.get("microformat")
    micro = (
        microformat.get("playerMicroformatRenderer")
        if isinstance(microformat, dict)
        else None
    )
    micro = micro if isinstance(micro, dict) else {}
    return {
        "creator_id": details.get("channelId"),
        "creator_name": details.get("author", ""),
        "views": integer(details.get("viewCount")),
        "likes": likes,
        "coins": None,
        "favorites": None,
        "duration_seconds": integer(details.get("lengthSeconds")),
        "published_at": micro.get("publishDate"),
        "description": details.get("shortDescription", "")[:1500]
        if isinstance(details.get("shortDescription"), str)
        else "",
        "tags": details.get("keywords", [])
        if isinstance(details.get("keywords"), list)
        and all(isinstance(tag, str) for tag in details["keywords"])
        else [],
        "tags_status": "observed"
        if isinstance(details.get("keywords"), list)
        else "unknown",
        "scope": "video",
        "identity_verified": True,
    }


class MetadataUnavailable(AccessPaused):
    def __init__(self, reason, attempts=1):
        self.attempts = attempts
        super().__init__(reason)


class BilibiliVideoUnavailable(MetadataUnavailable):
    def __init__(self, identifier):
        super().__init__(
            f"Bilibili video {identifier} returned metadata code -404; availability could not be verified."
        )


def metadata_snapshot(http, item):
    from broader_vids.evidence.media import MAX_VIDEO_RETRIES

    limit = 1 + MAX_VIDEO_RETRIES
    reader = getattr(http, "metadata_failure_count", None)
    previous = reader(item["canonical_id"]) if reader else 0
    if previous >= limit:
        raise MetadataUnavailable(
            f"Video {item['video_id']} has exhausted its recorded metadata retries.",
            previous,
        )
    identity_failures = 0
    for attempt in range(previous + 1, limit + 1):
        try:
            if item["platform"] == "youtube":
                return parse_youtube(http.get(item["url"] + "&hl=en"), item["video_id"])
            return parse_bilibili(
                http.get_json(
                    f"https://api.bilibili.com/x/web-interface/view/detail?bvid={item['video_id']}"
                ),
                item["video_id"],
            )
        except YouTubeMetadataError as error:
            identity_failures += 1
            recorder = getattr(http, "metadata_failed", None)
            if recorder:
                recorder(
                    {
                        **error.metadata_diagnostic,
                        "canonical_id": item["canonical_id"],
                        "retryable": error.retryable,
                        "attempt": attempt,
                    }
                )
            if not error.retryable or identity_failures >= 2 or attempt == limit:
                raise
        except (BilibiliVideoUnavailable, TransientRequestError) as error:
            unavailable = (
                error
                if isinstance(error, MetadataUnavailable)
                else MetadataUnavailable(str(error))
            )
            unavailable.attempts = attempt
            recorder = getattr(http, "metadata_failed", None)
            if recorder:
                recorder(
                    {
                        "requested_video_id": item["video_id"],
                        "canonical_id": item["canonical_id"],
                        "api_code": -404
                        if isinstance(error, BilibiliVideoUnavailable)
                        else None,
                        "retryable": True,
                        "reason": str(error),
                        "attempt": attempt,
                    }
                )
            if attempt == limit:
                raise unavailable from None


def parse_bilibili(value, identifier):
    if not isinstance(value, dict):
        raise AccessPaused("Bilibili count metadata has an unrecognized schema.")
    if value.get("code") == -404:
        raise BilibiliVideoUnavailable(identifier)
    data = value.get("data")
    tags = data.get("Tags") if isinstance(data, dict) else None
    if isinstance(data, dict) and "View" in data:
        data = data["View"]
    if (
        value.get("code") != 0
        or not isinstance(data, dict)
        or data.get("bvid") != identifier
    ):
        raise AccessPaused(
            f"Bilibili count metadata unavailable (code {value.get('code')}); access was not treated as an empty result."
        )
    stat = data.get("stat") or {}
    owner = data.get("owner") if isinstance(data.get("owner"), dict) else {}
    pages = data.get("pages")
    if (
        not isinstance(stat, dict)
        or not isinstance(pages, list)
        or not all(isinstance(p, dict) for p in pages)
    ):
        raise AccessPaused("Bilibili count metadata has an unrecognized schema.")
    archive_duration = sum(integer(page.get("duration")) or 0 for page in pages)
    long_archive = len(pages) >= 2 and archive_duration > SERIES_DURATION_LIMIT
    return {
        "creator_id": str(owner.get("mid") or "") or None,
        "creator_name": owner.get("name", ""),
        "views": integer(stat.get("view")),
        "likes": integer(stat.get("like")),
        "coins": integer(stat.get("coin")),
        "favorites": integer(stat.get("favorite")),
        "scope": "archive",
        "identity_verified": True,
        "duration_seconds": None,
        "published_at": data.get("pubdate"),
        "metadata_version": BILIBILI_METADATA_VERSION,
        "collection": None
        if long_archive
        else collection_snapshot(data, archive_duration),
        "title": data.get("title", ""),
        "description": data.get("desc", ""),
        "declared_part_count": data.get("videos"),
        "declared_copyright": data.get("copyright"),
        "declared_copyright_status": "recognized"
        if type(data.get("copyright")) is int and data["copyright"] in (1, 2)
        else "unrecognized"
        if type(data.get("copyright")) is int
        else "missing",
        "tags": [
            t["tag_name"]
            for t in tags
            if isinstance(t, dict) and isinstance(t.get("tag_name"), str)
        ]
        if isinstance(tags, list)
        else [],
        "tags_status": "observed" if isinstance(tags, list) else "unknown",
        "provenance_status": "complete"
        if (
            isinstance(data.get("title"), str)
            and data["title"].strip()
            and isinstance(data.get("desc"), str)
            and type(data.get("copyright")) is int
            and isinstance(tags, list)
            and all(
                isinstance(t, dict) and isinstance(t.get("tag_name"), str) for t in tags
            )
        )
        else "incomplete",
        "pages": [
            {
                "page": p.get("page"),
                "cid": p.get("cid"),
                "duration": p.get("duration"),
                "part": p.get("part"),
            }
            for p in pages
        ],
    }


def collect_snapshot(http, item):
    value = metadata_snapshot(http, item)
    if item["platform"] == "bilibili" and value["provenance_status"] != "complete":
        raise AccessPaused(
            "Bilibili metadata is missing its title, description, authorship declaration or tags; screening remains paused."
        )
    return {
        **value,
        "observed_at": utc_now(),
        "source": "public_video_metadata",
        "receipt": http.last_receipt,
        "canonical_id": item["canonical_id"],
    }


def rate_scores(items):
    result = {}
    for platform in METRICS:
        group = [i for i in items if i["platform"] == platform]
        baselines = {}
        for metric in METRICS[platform]:
            rates = []
            for item in group:
                snapshot = item.get("engagement", {})
                views, count = (
                    integer(snapshot.get("views")),
                    integer(snapshot.get(metric)),
                )
                if views and count is not None:
                    rates.append(count / views)
            rates.sort()
            baselines[metric] = (
                rates[len(rates) // 2] if len(rates) >= 10 else BASELINES[metric]
            )
        for item in group:
            snapshot, scores, features = item.get("engagement", {}), [], {}
            views = integer(snapshot.get("views"))
            for metric in METRICS[platform]:
                count, baseline = (
                    integer(snapshot.get(metric)),
                    max(1e-6, baselines[metric]),
                )
                if not views or count is None:
                    features[metric] = {
                        "raw_rate": None,
                        "adjusted_rate": None,
                        "score": 50,
                        "status": "missing",
                    }
                    scores.append(50)
                    continue
                adjusted = (count + 1000 * baseline) / (views + 1000)
                score = 100 / (
                    1
                    + math.exp(
                        -max(-8, min(8, math.log(max(adjusted, 1e-12) / baseline)))
                    )
                )
                features[metric] = {
                    "raw_rate": count / views,
                    "adjusted_rate": adjusted,
                    "score": round(score, 3),
                    "baseline": baseline,
                    "prior_views": 1000,
                    "status": "observed",
                }
                scores.append(score)
            result[item["canonical_id"]] = {
                "score": round(sum(scores) / len(scores), 3),
                "features": features,
                "baseline_scope": "retrieved_platform_buffer",
            }
    return result
