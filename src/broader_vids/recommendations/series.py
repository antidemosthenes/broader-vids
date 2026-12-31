import math
import re

from broader_vids.recommendations.collection_series import (
    COLLECTION_SERIES_POLICY,
    collection_details,
)


_BILIBILI_CANONICAL_ID = re.compile(r"bilibili:(BV[0-9A-Za-z]+):p([1-9][0-9]*)")
SERIES_DURATION_LIMIT = 18_000


def _positive_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return False
    return type(value) is int or math.isfinite(value)


def _valid_cid(value):
    if type(value) is int:
        return value > 0
    return isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value) is not None


def long_series(item, ranking_policy_version=COLLECTION_SERIES_POLICY):
    details = series_details(item, ranking_policy_version)
    return details if details and "reason" not in details else None


def series_details(item, ranking_policy_version):
    """Prefer verified multipart archives and explain collection decisions separately."""
    if not isinstance(item, dict) or item.get("platform") != "bilibili":
        return None
    metadata = item.get("engagement")
    if not isinstance(metadata, dict):
        return None
    if not (
        metadata.get("identity_verified") is True
        and metadata.get("scope") == "archive"
        and metadata.get("source") == "public_video_metadata"
    ):
        return None

    video_id = item.get("video_id")
    if not isinstance(video_id, str) or not video_id.startswith("BV"):
        return None
    item_canonical_id = item.get("canonical_id")
    canonical_id = metadata.get("canonical_id")
    if canonical_id is not None and canonical_id != item_canonical_id:
        return None
    canonical_part = None
    if item_canonical_id is not None:
        match = _BILIBILI_CANONICAL_ID.fullmatch(item_canonical_id)
        if not match or match.group(1) != video_id:
            return None
        canonical_part = int(match.group(2))
    item_part = item.get("part_index")
    if item_part is not None and (type(item_part) is not int or item_part < 1):
        return None
    if (
        canonical_part is not None
        and item_part is not None
        and canonical_part != item_part
    ):
        return None

    pages = metadata.get("pages")
    if not isinstance(pages, list) or not pages:
        return None
    collection = metadata.get("collection")
    check_collection = (
        ranking_policy_version >= COLLECTION_SERIES_POLICY
        and isinstance(collection, dict)
    )
    if len(pages) == 1 and not check_collection:
        return None
    declared_count = metadata.get("declared_part_count")
    if declared_count is not None and (
        type(declared_count) is not int or declared_count != len(pages)
    ):
        return None
    selected_part = item_part if item_part is not None else canonical_part
    if selected_part is not None and selected_part > len(pages):
        return None

    ordered = [None] * len(pages)
    total_duration = 0
    cids = set()
    for page in pages:
        if not isinstance(page, dict):
            return None
        number = page.get("page")
        duration = page.get("duration")
        if (
            type(number) is not int
            or not 1 <= number <= len(pages)
            or ordered[number - 1] is not None
            or not _positive_number(duration)
        ):
            return None
        ordered[number - 1] = page
        total_duration += duration
        cid = page.get("cid")
        if cid is not None:
            if not _valid_cid(cid) or str(cid) in cids:
                return None
            cids.add(str(cid))

    if not _positive_number(total_duration):
        return None

    multipart = len(pages) >= 2 and total_duration > SERIES_DURATION_LIMIT
    if not multipart and not check_collection:
        return None
    title = metadata.get("title")
    description = metadata.get("description")
    common = {
        "video_id": video_id,
        "title": title[:120] if isinstance(title, str) else "",
        "description": description[:800] if isinstance(description, str) else "",
    }
    if multipart:
        titles = [page["part"] for page in ordered if isinstance(page.get("part"), str)]
        if len(titles) > 12:
            titles = titles[:6] + titles[-6:]
        return {
            **common,
            "source": "bilibili_parts",
            "part_count": len(pages),
            "total_duration_seconds": total_duration,
            "part_titles": [title[:120] for title in titles],
        }
    details = collection_details(collection, video_id)
    if (
        "reason" not in details
        and details["total_duration_seconds"] <= SERIES_DURATION_LIMIT
    ):
        details["reason"] = "The matched series does not exceed five hours."
    return {**common, "source": "bilibili_collection", **details}
