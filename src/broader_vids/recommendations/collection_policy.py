from collections import Counter

from broader_vids.exploration.domains import normalized
from broader_vids.recommendations.relevance import CREATOR_SOURCES, scoped_origins


LANES = ("familiar", "exploratory")
MAX_CREATOR_ONLY = 12
MAX_PER_CREATOR = 4


def merge_candidate_origins(item, observed):
    origins = list(item.get("origins", []))
    for origin in observed.get("origins", []):
        if origin not in origins:
            origins.append(origin)
    return {**item, "origins": origins}


def limit_creator_expansion(items):
    counts = Counter()
    total = 0
    for item in items:
        origins = scoped_origins(item)
        if item.get("origins"):
            if not origins:
                continue
            if len(origins) != len(item["origins"]):
                item = {**item, "origins": origins}
        if origins and all(
            origin.get("source") in CREATOR_SOURCES for origin in origins
        ):
            creator = item.get("creator_id") or origins[0].get("creator_id")
            if total >= MAX_CREATOR_ONLY or counts[creator] >= MAX_PER_CREATOR:
                continue
            counts[creator] += 1
            total += 1
        yield item


def default_collection_policy():
    return {
        "version": 1,
        "batch_size": 100,
        "targets": {"familiar": 71, "exploratory": 29},
    }


def collection_lane(item, profile):
    return lane_for_interests(
        item, {normalized(value) for value in profile["interests"]}
    )


def lane_for_interests(item, interests):
    origins = item.get("origins", [])
    for origin in origins:
        if origin.get("new_topic") is True:
            continue
        domains = {normalized(value) for value in origin.get("domains", [])}
        if domains & interests:
            return "familiar"
    if (
        not origins
        and {normalized(value) for value in item.get("domains", [])} & interests
    ):
        return "familiar"
    return "exploratory"


def batch_allocations(deficits, size):
    total = sum(deficits.values())
    if not total:
        return dict.fromkeys(LANES, 0)
    familiar = (size * deficits["familiar"] + total // 2) // total
    if all(deficits.values()) and size > 1:
        familiar = min(size - 1, max(1, familiar))
    return {"familiar": familiar, "exploratory": size - familiar}
