from collections import Counter, deque
from datetime import datetime, timezone

from broader_vids.identity import identify
from broader_vids.recommendations.engagement import rate_scores
from broader_vids.exploration.domains import normalized
from broader_vids.recommendations.originality import provenance
from broader_vids.creators import excluded
from broader_vids.recommendations.series import series_details
from broader_vids.recommendations.collection_series import COLLECTION_SERIES_POLICY
from broader_vids.recommendations.relevance import (
    ADAPTIVE_RANKING_POLICY,
    EXECUTED_QUERY_POLICY,
    RELEVANCE_RANKING_POLICY,
    SCREENING_RELEVANCE_POLICY,
    SHORTLIST_RELEVANCE_POLICY,
    RELEVANCE_RESERVE,
    assessed_subjects,
    destination_codes,
    verified_origins,
)
from broader_vids.recommendations.screening import (
    CURRENT_SCREENING_POLICY,
    DEFAULT_INSPECTION_LIMIT,
)


LINEAR_TOPIC_COST_POLICY = 11
CURRENT_RANKING_POLICY = COLLECTION_SERIES_POLICY
SUPPORTED_RANKING_POLICIES = (
    1,
    2,
    3,
    4,
    5,
    RELEVANCE_RANKING_POLICY,
    SCREENING_RELEVANCE_POLICY,
    EXECUTED_QUERY_POLICY,
    SHORTLIST_RELEVANCE_POLICY,
    ADAPTIVE_RANKING_POLICY,
    LINEAR_TOPIC_COST_POLICY,
    CURRENT_RANKING_POLICY,
)


def domains(item):
    return {
        d for origin in item.get("origins", []) for d in origin.get("domains", [])
    } | set(item.get("domains", []))


def related(item, profile):
    return bool(
        {normalized(d) for d in domains(item)}
        & {normalized(d) for d in profile["interests"]}
    )


def fair_buffer(items, limit):
    buckets = {}
    for item in items:
        key = next(
            (o.get("family_id") for o in item.get("origins", []) if o.get("family_id")),
            "other",
        )
        buckets.setdefault(key, deque()).append(item)
    result, seen = [], set()
    while any(buckets.values()) and len(result) < limit:
        for bucket in buckets.values():
            while bucket:
                item = bucket.popleft()
                if item["canonical_id"] not in seen:
                    seen.add(item["canonical_id"])
                    result.append(item)
                    break
            if len(result) == limit:
                break
    return result


def short_video_penalty(seconds, policy):
    if policy < 2:
        return 0
    if policy >= ADAPTIVE_RANKING_POLICY:
        cap, cutoff = 30, 720
    else:
        cap, cutoff = (10 if policy == 2 else 20), 300
    return round(cap * max(0, min(1, (cutoff - seconds) / (cutoff - 60))), 4)


def recent_creators(store, platform):
    rows = store.db.execute(
        """SELECT COALESCE(NULLIF(json_extract(v.payload, '$.creator_id'), ''), v.canonical_id)
           FROM recommendation_exposures e JOIN video_state v USING(canonical_id)
           WHERE v.platform=? ORDER BY e.created_at DESC, e.rowid DESC LIMIT 100""",
        (platform,),
    )
    return Counter(row[0] for row in rows)


def screen(
    items,
    pending,
    states,
    profile,
    creator_rules=None,
    *,
    policy_version=5,
    limit=DEFAULT_INSPECTION_LIMIT,
    reserve=0,
    ranking_policy_version=1,
    learning=None,
):
    if (
        policy_version != CURRENT_SCREENING_POLICY
        or ranking_policy_version not in SUPPORTED_RANKING_POLICIES
    ):
        raise ValueError(
            "Unsupported screening policy; start a new recommendation round."
        )
    if limit != DEFAULT_INSPECTION_LIMIT or reserve not in (0, RELEVANCE_RESERVE):
        raise ValueError(
            "Unsupported inspection limit; start a new recommendation round."
        )
    blocked = {
        i["canonical_id"] for i in [*items, *pending] if excluded(i, creator_rules)
    }
    pending = [i for i in pending if i["canonical_id"] not in blocked]
    all_items = {i["canonical_id"]: dict(i) for i in items}
    for item in pending:
        all_items[item["canonical_id"]] = {
            **all_items.get(item["canonical_id"], {}),
            **item,
        }
    for key, item in all_items.items():
        if identify(item["url"])["canonical_id"] != key:
            raise ValueError(
                "Candidate URL and canonical ID must identify the same playable video."
            )
    from broader_vids.recommendations.screening import rejection_reason, screening_score

    from broader_vids.recommendations.personalization import (
        blended_screening_score,
        compile_screening_learning,
    )

    compiled = compile_screening_learning(learning)

    rates = rate_scores(list(all_items.values()))
    pending_ids = {item["canonical_id"] for item in pending}
    for identifier, item in all_items.items():
        item.update(
            carryover=False,
            related=related(item, profile),
            engagement_score=rates[identifier],
            originality_evidence=provenance(item, profile),
        )
    adaptive = ranking_policy_version >= ADAPTIVE_RANKING_POLICY
    eligible, rejected = [], {}
    for identifier, item in all_items.items():
        reason = rejection_reason(item, states, profile, creator_rules)
        if reason:
            rejected[identifier] = reason
            continue
        item["carryover"] = identifier in pending_ids
        base_score = screening_score(item)
        if compiled is not None:
            item["screening_score"], item["screening_detail"] = blended_screening_score(
                base_score, item, compiled
            )
        else:
            item["screening_score"] = base_score
        if adaptive:
            item["inspection_priority"] = round(
                item["screening_score"]
                - short_video_penalty(item["duration_seconds"], ranking_policy_version),
                6,
            )
        eligible.append(item)
    priority = "inspection_priority" if adaptive else "screening_score"
    ordered = sorted(eligible, key=lambda item: (-item[priority], item["canonical_id"]))
    from broader_vids.recommendations.diversity import balanced_inspection

    if adaptive:
        return balanced_inspection(ordered, len(ordered), adaptive=True), rejected
    selected = balanced_inspection(ordered, limit + reserve)
    chosen = {item["canonical_id"] for item in selected}
    for item in eligible:
        if item["canonical_id"] not in chosen:
            rejected[item["canonical_id"]] = (
                "lower_screening_priority_or_query_diversity"
            )
    return selected, rejected


def recency(item, now):
    value = item.get("engagement", {}).get("published_at")
    try:
        published = (
            datetime.fromtimestamp(value, timezone.utc)
            if isinstance(value, (float, int))
            else datetime.fromisoformat(value.replace("Z", "+00:00"))
        )
        if published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
        age = max(0, (now - published).total_seconds()) / (86400 * 365.25)
        return 100 / (1 + age / 10)
    except (ValueError, TypeError, AttributeError, OSError, OverflowError):
        return 50


def rank_slate(
    items,
    observations,
    profile,
    weights,
    now=None,
    recent=None,
    learning=None,
    creator_rules=None,
    *,
    policy_version=5,
    ranking_policy_version=1,
    previous_destinations=(),
    relevance_rejections=None,
):
    if policy_version != CURRENT_SCREENING_POLICY:
        raise ValueError(
            "Unsupported scoring policy; start a new recommendation round."
        )
    if ranking_policy_version not in SUPPORTED_RANKING_POLICIES:
        raise ValueError(
            "Unsupported ranking policy; start a new recommendation round."
        )
    adaptive = ranking_policy_version >= ADAPTIVE_RANKING_POLICY
    check_relevance = ranking_policy_version >= RELEVANCE_RANKING_POLICY
    early = ranking_policy_version >= SCREENING_RELEVANCE_POLICY
    now, recent = now or datetime.now(timezone.utc), recent or Counter()
    pool = [
        dict(i)
        for i in items
        if i["canonical_id"] in observations
        and observations[i["canonical_id"]]["quality"] >= 60
        and isinstance(
            observations[i["canonical_id"]].get("duration_seconds"), (int, float)
        )
        and 60 < observations[i["canonical_id"]]["duration_seconds"] <= 5400
        and not provenance(i, profile)["excluded"]
        and not excluded(i, creator_rules)
    ]
    search_origins, subjects, destinations = {}, {}, {}
    if check_relevance:
        requested = {normalized(domain) for domain in profile["interests"]}
        relevant = []
        for item in pool:
            key = item["canonical_id"]
            origins = verified_origins(
                item,
                early=early,
                use_assessed_relevance=ranking_policy_version
                >= SHORTLIST_RELEVANCE_POLICY,
            )
            alignment = item.get("interest_alignment", {})
            if item.get("origins") and not origins:
                if relevance_rejections is not None:
                    relevance_rejections[key] = (
                        "search_not_relevant"
                        if "search_matches" in alignment
                        else "search_relevance_unverified"
                    )
                continue
            subjects[key] = assessed_subjects(item, observations[key])
            search_origins[key] = origins
            destinations[key] = set(destination_codes(alignment) or [])
            relevant.append(item)
        pool = relevant
        previous_destinations = set(previous_destinations)
    for item in pool:
        item.pop("ranking_adjustments", None)
    dimensions = {}
    if ranking_policy_version >= 4:
        for item in pool:
            observation = observations[item["canonical_id"]]
            width, height = observation.get("width"), observation.get("height")
            if all(type(value) is int and value > 0 for value in (width, height)):
                dimensions[item["canonical_id"]] = {"width": width, "height": height}
    courses = {}
    if ranking_policy_version >= 5:
        for item in pool:
            series = series_details(item, ranking_policy_version)
            if not series:
                continue
            details = {
                key: value
                for key, value in series.items()
                if key not in ("title", "description", "part_titles")
            }
            if "reason" in details:
                courses[item["canonical_id"]] = details
                continue
            classification = item.get("interest_alignment", {}).get(
                "course_recording", {}
            )
            courses[item["canonical_id"]] = {
                **details,
                "status": classification.get("status", "unknown"),
                "confidence": classification.get("confidence", "low"),
                "rationale": classification.get(
                    "rationale", "Recorded-course classification is unavailable."
                ),
            }
    course_penalties = {
        key: 25
        if details.get("status") == "recorded_course"
        and details["confidence"] in ("medium", "high")
        else 0
        for key, details in courses.items()
    }
    from broader_vids.recommendations.diversity import signature, same_topic

    corrections = (learning or {}).get("structured", {}).get("corrections", {})
    for item in pool:
        correction = corrections.get(item["canonical_id"])
        if correction:
            item["effective_topic"] = correction[1]
    signatures = {
        item["canonical_id"]: signature(
            item,
            observations[item["canonical_id"]],
            origins=search_origins.get(item["canonical_id"]),
            destinations=destinations.get(item["canonical_id"], ()),
            executed=adaptive,
        )
        for item in pool
    }
    overlaps = dict.fromkeys(signatures, 0)
    destination_repeats = {
        key: bool(codes & previous_destinations) for key, codes in destinations.items()
    }
    slate, creators = [], Counter()
    learned_channels, scores = {}, {}
    fixed = {}
    for item in pool:
        key = item["canonical_id"]
        subject = subjects[key] if check_relevance else domains(item)
        familiar = (
            bool(subject & requested) if check_relevance else related(item, profile)
        )
        geometry = dimensions.get(key)
        fixed[key] = (
            familiar,
            {
                "quality": observations[key]["quality"],
                "interest": 100 if familiar else 25 if subject else 50,
                "engagement": item["engagement_score"]["score"],
                "recency": recency(item, now),
            },
            short_video_penalty(
                observations[key]["duration_seconds"], ranking_policy_version
            ),
            5 if geometry and geometry["height"] > geometry["width"] else 0,
        )

    def score(item, key):
        creator = item.get("creator_id") or key
        count = creators[creator]
        if key in scores and scores[key][0] == count:
            return scores[key][1]
        _, components, duration, portrait = fixed[key]
        parts = {**components, "diversity": 100 / (1 + count + 0.1 * recent[creator])}
        details = None
        if learning is not None:
            from broader_vids.learning.features import capture
            from broader_vids.learning.service import final_score, score_components

            if key not in learned_channels:
                features = capture(item, observations[key])
                channels = score_components(
                    features,
                    learning["profile"],
                    learning["models"],
                    {},
                    structured=learning.get("structured"),
                )
                learned_channels[key] = features, channels
            features, channels = learned_channels[key]
            base, parts, details = final_score(
                features, learning, parts, weights, channel_cache=channels
            )
        else:
            base = sum(parts[k] * weights[k] for k in parts)
        base = round(base, 4)
        total = (
            round(max(0, base - duration - portrait - course_penalties.get(key, 0)), 4)
            if ranking_policy_version >= 2
            else base
        )
        scores[key] = count, (total, base, parts, details)
        return scores[key][1]

    def selection_cost(repeats):
        if ranking_policy_version >= LINEAR_TOPIC_COST_POLICY:
            return 20 * repeats
        return min(16, 8 * repeats) if adaptive else 0

    def priority(item):
        key = item["canonical_id"]
        total = score(item, key)[0]
        repeats = overlaps[key]
        cost = selection_cost(repeats)
        return (round(total - cost, 4), total, -repeats, key)

    while pool and len(slate) < 10:
        eligible = [
            item for item in pool if not destination_repeats.get(item["canonical_id"])
        ] or pool
        if not adaptive:
            fewest = min(overlaps[item["canonical_id"]] for item in eligible)
            eligible = [
                item for item in eligible if overlaps[item["canonical_id"]] == fewest
            ]
        chosen = max(eligible, key=priority)
        chosen_key = chosen["canonical_id"]
        repeats = overlaps[chosen_key]
        total, score_before_duration_penalty, parts, details = scores[chosen_key][1]
        familiar, _, duration_penalty, portrait_penalty = fixed[chosen_key]
        selection = {
            "version": 2 if adaptive else 1,
            "overlap_count": repeats,
            "relaxed": repeats > 0,
        }
        if check_relevance:
            selection["recent_destination"] = destination_repeats[chosen_key]
        if adaptive:
            selection["selection_cost"] = selection_cost(repeats)
            selection["selection_priority"] = round(
                total - selection["selection_cost"], 4
            )
        slate.append(
            {
                **chosen,
                "related": familiar,
                "score": total,
                "components": parts,
                "quality_evidence": observations[chosen["canonical_id"]],
                **(
                    {
                        "ranking_adjustments": {
                            "version": 2,
                            "score_before_duration_penalty": round(
                                score_before_duration_penalty, 4
                            ),
                            "short_video_penalty": round(duration_penalty, 4),
                            **(
                                {
                                    "portrait_video_penalty": portrait_penalty,
                                    "video_dimensions": dimensions.get(
                                        chosen["canonical_id"]
                                    ),
                                }
                                if ranking_policy_version >= 4
                                else {}
                            ),
                            **(
                                {
                                    "course_series_penalty": course_penalties.get(
                                        chosen["canonical_id"], 0
                                    ),
                                    "course_series": courses.get(
                                        chosen["canonical_id"]
                                    ),
                                }
                                if ranking_policy_version >= 5
                                else {}
                            ),
                            "final_score": total,
                        }
                    }
                    if ranking_policy_version >= 2
                    else {}
                ),
                "selection_diversity": selection,
                **(
                    {"learning": details, "base_score": details["base_score"]}
                    if details
                    else {}
                ),
            }
        )
        creators[chosen.get("creator_id") or chosen_key] += 1
        pool.remove(chosen)
        del overlaps[chosen_key]
        if len(slate) < 10:
            for key in overlaps:
                overlaps[key] += same_topic(signatures[key], signatures[chosen_key])
    return slate
