from collections import Counter
from heapq import heappop, heappush
import re
import unicodedata

from broader_vids.exploration.domains import normalized
from broader_vids.learning.topic_labels import readable_topics
from broader_vids.recommendations.relevance import CREATOR_SOURCES


SECONDARY_SCHOOL = re.compile(r"高考|高中|\b(?:gaokao|high[- ]school)\b", re.IGNORECASE)


def query_keys(item, *, origins=None, executed=False, inspection=False):
    keys = set()
    for origin in item.get("origins", []) if origins is None else origins:
        raw = origin.get("query")
        if executed and origin.get("source") in CREATOR_SOURCES:
            raw = origin.get("seed_search_query") or origin.get("seed_query") or raw
        if executed and origin.get("source") == "home":
            if inspection:
                keys.add("source:home")
            continue
        query = normalized(raw) if isinstance(raw, str) else ""
        if query:
            keys.add("query:" + query)
        elif origin.get("family_id"):
            keys.add("family:" + str(origin["family_id"]))
    return frozenset(keys)


def balanced_inspection(
    ordered, limit, *, adaptive=False, counts=None, lanes=None, slots=None
):
    counts = Counter() if counts is None else counts
    keys = [
        query_keys(item, executed=adaptive, inspection=adaptive) for item in ordered
    ]
    queue = [(0, index) for index in range(len(keys))]
    selected = []
    while queue and len(selected) < limit:
        lower_bound, index = heappop(queue)
        item = ordered[index]
        lane = lanes[item["canonical_id"]] if slots is not None else None
        if slots is not None and not slots[lane]:
            continue
        # Counts only increase, so only the leading candidate needs a fresh count.
        current = max((counts[key] for key in keys[index]), default=0)
        if current > lower_bound:
            heappush(queue, (current, index))
            continue
        selected.append(item)
        if slots is not None:
            slots[lane] -= 1
        counts.update(keys[index])
    return selected


def signature(item, observation, *, origins=None, destinations=(), executed=False):
    topics = readable_topics(observation.get("topics") or {})
    labels = topics.get("specific", []) if topics.get("confidence") != "low" else []
    primary = labels[0] if labels and isinstance(labels[0], str) else ""
    primary = item.get("effective_topic") or primary
    primary = unicodedata.normalize("NFKC", primary).casefold()
    primary = normalized(re.sub(r"(?<=\w)[’']s\b", "", primary))
    tags = item.get("engagement", {}).get("tags") or []
    if not isinstance(tags, list):
        tags = []
    curriculum = any(
        SECONDARY_SCHOOL.search(value)
        for value in [item.get("title", ""), *tags]
        if isinstance(value, str)
    )
    return {
        "queries": query_keys(item, origins=origins, executed=executed),
        "destinations": frozenset(destinations),
        "primary": primary,
        "formats": frozenset({"secondary_school"}) if curriculum else frozenset(),
    }


def same_topic(first, second):
    if (
        first["queries"] & second["queries"]
        or first["formats"] & second["formats"]
        or first["destinations"] & second["destinations"]
    ):
        return True
    a, b = first["primary"], second["primary"]
    if not a or not b:
        return False
    if a == b:
        return True
    for shorter, longer in ((a, b), (b, a)):
        if len(shorter.split()) >= 2 and " " + shorter + " " in " " + longer + " ":
            return True
    return False
