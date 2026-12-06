from collections import Counter, deque
from datetime import datetime, timezone

from broader_vids.identity import identify
from broader_vids.recommendations.engagement import rate_scores
from broader_vids.exploration.domains import normalized
from broader_vids.recommendations.originality import provenance
from broader_vids.creators import excluded
from broader_vids.recommendations.series import long_series
from broader_vids.recommendations.relevance import (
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


CURRENT_RANKING_POLICY = SHORTLIST_RELEVANCE_POLICY
SUPPORTED_RANKING_POLICIES = (
    1,
    2,
    3,
    4,
    5,
    RELEVANCE_RANKING_POLICY,
    SCREENING_RELEVANCE_POLICY,
    EXECUTED_QUERY_POLICY,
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
    learning=None,
):
    if policy_version != CURRENT_SCREENING_POLICY:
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
        eligible.append(item)
    ordered = sorted(
        eligible, key=lambda item: (-item["screening_score"], item["canonical_id"])
    )
    from broader_vids.recommendations.diversity import balanced_inspection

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
    if policy_version != 5:
        raise ValueError(
            "Unsupported scoring policy; start a new recommendation round."
        )
    if ranking_policy_version not in SUPPORTED_RANKING_POLICIES:
        raise ValueError(
            "Unsupported ranking policy; start a new recommendation round."
        )
    duration_penalty_cap = (
        20 if ranking_policy_version >= 3 else 10 if ranking_policy_version == 2 else 0
    )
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
            series = long_series(item)
            if not series:
                continue
            classification = item.get("interest_alignment", {}).get(
                "course_recording", {}
            )
            courses[item["canonical_id"]] = {
                **{
                    key: series[key]
                    for key in (
                        "source",
                        "video_id",
                        "part_count",
                        "total_duration_seconds",
                    )
                },
                "status": classification.get("status", "unknown"),
                "confidence": classification.get("confidence", "low"),
                "rationale": classification.get(
                    "rationale", "Recorded-course classification is unavailable."
                ),
            }
    course_penalties = {
        key: 10
        if details["status"] == "recorded_course"
        and details["confidence"] in ("medium", "high")
        else 0
        for key, details in courses.items()
    }
    from broader_vids.recommendations.diversity import signature, overlap_count

    signatures = (
        {
            key: signature(
                item,
                observations[key],
                origins=search_origins.get(key),
                destinations=destinations.get(key, ()),
            )
            for item in pool
            for key in (item["canonical_id"],)
        }
        if policy_version == CURRENT_SCREENING_POLICY
        else {}
    )
    chosen_signatures = []
    destination_repeats = {
        key: bool(codes & previous_destinations) for key, codes in destinations.items()
    }
    slate, creators = [], Counter()
    learned_channels, learned_scores = {}, {}
    while pool and len(slate) < 10:
        eligible = pool
        repeats = 0
        if policy_version == CURRENT_SCREENING_POLICY:
            overlaps = {
                i["canonical_id"]: overlap_count(
                    signatures[i["canonical_id"]], chosen_signatures
                )
                for i in eligible
            }
            priority = min(
                (destination_repeats.get(key, False), count)
                for key, count in overlaps.items()
            )
            repeats = priority[1]
            eligible = [
                item
                for item in eligible
                if (
                    destination_repeats.get(item["canonical_id"], False),
                    overlaps[item["canonical_id"]],
                )
                == priority
            ]
        scored = []
        for item in eligible:
            key = item["canonical_id"]
            creator = item.get("creator_id") or key
            subject = subjects[key] if check_relevance else domains(item)
            familiar = (
                bool(subject & requested) if check_relevance else related(item, profile)
            )
            parts = {
                "quality": observations[item["canonical_id"]]["quality"],
                "interest": 100 if familiar else 25 if subject else 50,
                "engagement": item["engagement_score"]["score"],
                "recency": recency(item, now),
                "diversity": 100 / (1 + creators[creator] + 0.1 * recent[creator]),
            }
            total = round(sum(parts[k] * weights[k] for k in parts), 4)
            details = None
            if learning is not None:
                from broader_vids.learning.features import capture
                from broader_vids.learning.service import final_score, score_components

                if key not in learned_channels:
                    features = capture(item, observations[key])
                    learned_channels[key] = (
                        features,
                        score_components(
                            features,
                            learning["profile"],
                            learning["models"],
                            {},
                            structured=learning.get("structured"),
                        ),
                    )
                cache_key = (key, parts["diversity"])
                if cache_key not in learned_scores:
                    features, channels = learned_channels[key]
                    learned_scores[cache_key] = final_score(
                        features, learning, parts, weights, channel_cache=channels
                    )
                total, parts, details = learned_scores[cache_key]
                total = round(total, 4)
            score_before_duration_penalty = total
            geometry = dimensions.get(item["canonical_id"])
            portrait_penalty = (
                5 if geometry and geometry["height"] > geometry["width"] else 0
            )
            duration_penalty = 0
            if duration_penalty_cap:
                duration = observations[item["canonical_id"]]["duration_seconds"]
                duration_penalty = round(
                    duration_penalty_cap * max(0, min(1, (300 - duration) / 240)), 4
                )
                total = round(
                    max(
                        0,
                        total
                        - duration_penalty
                        - portrait_penalty
                        - course_penalties.get(item["canonical_id"], 0),
                    ),
                    4,
                )
            scored.append(
                (
                    total,
                    item["canonical_id"],
                    item,
                    parts,
                    details,
                    score_before_duration_penalty,
                    duration_penalty,
                    portrait_penalty,
                    familiar,
                )
            )
        (
            total,
            _,
            chosen,
            parts,
            details,
            score_before_duration_penalty,
            duration_penalty,
            portrait_penalty,
            familiar,
        ) = max(scored, key=lambda entry: (entry[0], entry[1]))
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
                    if duration_penalty_cap
                    else {}
                ),
                **(
                    {
                        "selection_diversity": {
                            "version": 1,
                            "overlap_count": repeats,
                            "relaxed": repeats > 0,
                            **(
                                {
                                    "recent_destination": destination_repeats[
                                        chosen["canonical_id"]
                                    ],
                                }
                                if check_relevance
                                else {}
                            ),
                        }
                    }
                    if policy_version == CURRENT_SCREENING_POLICY
                    else {}
                ),
                **(
                    {"learning": details, "base_score": details["base_score"]}
                    if details
                    else {}
                ),
            }
        )
        if policy_version == CURRENT_SCREENING_POLICY:
            chosen_signatures.append(signatures[chosen["canonical_id"]])
        creators[chosen.get("creator_id") or chosen["canonical_id"]] += 1
        pool.remove(chosen)
    return slate
