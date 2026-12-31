from collections import Counter
from contextlib import nullcontext
import json

from broader_vids import youtube_api
from broader_vids.exploration.domains import normalized
from broader_vids.evidence.media import EvidencePending
from broader_vids.http import BudgetExhausted
from broader_vids.preferences import screening_states
from broader_vids.recommendations.collection_policy import (
    LANES,
    batch_allocations,
    lane_for_interests,
    default_collection_policy,
)
from broader_vids.recommendations.engagement import (
    MetadataUnavailable,
    metadata_fresh,
    rate_scores,
)
from broader_vids.recommendations.metadata import (
    fetch_youtube_batch,
    metadata_session,
    SnapshotPool,
    apply_snapshot,
)
from broader_vids.recommendations.ranking import fair_buffer
from broader_vids.recommendations.screening import rejection_reason, screening_score
from broader_vids.recommendations.screening import CURRENT_SCREENING_POLICY
from broader_vids.recommendations.relevance import (
    EXECUTED_QUERY_POLICY,
    SCREENING_RELEVANCE_POLICY,
    SHORTLIST_RELEVANCE_POLICY,
    origin_intent,
    restore_search_intents,
)
from broader_vids.recommendations.personalization import (
    blended_screening_score,
    compile_screening_learning,
)


def collect_batches(
    store, run, http, remaining, save, *, refill, snapshot_collector, runtime=None
):
    state, settings = run["state"], run["settings"]
    if settings.get("screening_policy_version") != CURRENT_SCREENING_POLICY:
        raise ValueError(
            "This recommendation uses an unsupported screening policy; start a new round."
        )
    api = youtube_api.official(run)
    policy = settings["collection_policy"]
    if policy != default_collection_policy():
        raise ValueError(
            "The saved collection policy is unsupported; keep its original compatible runtime."
        )
    ranking_policy = settings.get("ranking_policy_version", 1)
    shortlist_relevance = ranking_policy >= SHORTLIST_RELEVANCE_POLICY
    early_relevance = (
        SCREENING_RELEVANCE_POLICY <= ranking_policy < SHORTLIST_RELEVANCE_POLICY
    )
    use_executed_query = ranking_policy >= EXECUTED_QUERY_POLICY
    interests = {normalized(value) for value in settings["profile"]["interests"]}
    targets = policy["targets"]
    pool = state.setdefault("candidate_pool", list(state["buffer"]))
    if early_relevance and use_executed_query:
        restore_search_intents(store, pool, use_executed_query=True)
    state.setdefault("pool_index", 0)
    state.setdefault("screening_rejections", {})
    collection = state.setdefault(
        "collection", {"seen": [], "batches_completed": 0, "history": []}
    )
    search_rejected = (
        collection.setdefault("search_rejected_intents", {}) if early_relevance else {}
    )
    seen = set(collection["seen"])
    seen.update(item["canonical_id"] for item in state["buffer"])
    from broader_vids.recommendations.learning_snapshot import round_learning

    learning = round_learning(store, run)
    compiled_learning = compile_screening_learning(learning)

    def deficits():
        counts = Counter(
            lane_for_interests(item, interests) for item in state["buffer"]
        )
        collection["counts"] = {lane: counts[lane] for lane in LANES}
        return {lane: max(0, targets[lane] - counts[lane]) for lane in LANES}

    def queues():
        values = {lane: [] for lane in LANES}
        for item in state["candidate_pool"]:
            key = item["canonical_id"]
            if key in seen:
                checked = search_rejected.get(key)
                if checked is None:
                    continue
                origins = [
                    origin
                    for origin in item.get("origins", [])
                    if (
                        intent := origin_intent(
                            origin, use_executed_query=use_executed_query
                        )
                    )
                    is None
                    or list(intent) not in checked
                ]
                if not origins:
                    continue
                item = {**item, "origins": origins}
            values[lane_for_interests(item, interests)].append(item)
        return values

    def use_smaller_pool(reason):
        if shortlist_relevance and len(state["buffer"]) >= settings["inspection_limit"]:
            collection["stopped_at"] = reason
            save()
            return True
        return False

    def reserve_batch():
        missing = deficits()
        allocation = batch_allocations(missing, policy["batch_size"])
        desired = missing if shortlist_relevance else allocation
        refill_order = LANES
        if shortlist_relevance:
            allocation = {
                lane: min(allocation[lane], 2 * missing[lane]) for lane in LANES
            }
            refill_order = sorted(
                LANES, key=lambda lane: -missing[lane] / targets[lane]
            )
        exhausted = set()
        no_progress = Counter()
        while True:
            available = queues()
            if shortlist_relevance and any(
                available[lane] for lane in LANES if missing[lane]
            ):
                break
            lane = next(
                (
                    lane
                    for lane in refill_order
                    if len(available[lane]) < desired[lane] and lane not in exhausted
                ),
                None,
            )
            if lane is None:
                break
            before = len(available[lane])
            options = {"lane": lane}
            from broader_vids.recommendations.collection import refill_candidates

            if refill is refill_candidates:
                options.update(
                    cancelled=getattr(http, "cancelled", None),
                    request_gate=getattr(http, "request_gate", None),
                    visitor_session=http
                    if run["platform"] == "youtube" and not api
                    else None,
                )
            if remaining() <= 0:
                raise BudgetExhausted(
                    "Candidate collection time budget exhausted during refill."
                )
            if not refill(store, run, remaining, save, **options):
                exhausted.add(lane)
            elif refill is not refill_candidates and len(queues()[lane]) <= before:
                no_progress[lane] += 1
                if no_progress[lane] >= 2:
                    exhausted.add(lane)
            else:
                no_progress[lane] = 0
        selected = []
        for lane in LANES:
            selected.extend(fair_buffer(available[lane], allocation[lane]))
        if not selected:
            if use_smaller_pool("sources_exhausted"):
                return None
            raise EvidencePending(
                f"Collection cannot fill the eligible pool: {missing['familiar']} familiar and {missing['exploratory']} exploratory slots remain. "
                "Saved source continuations have no further eligible candidates within the current limits."
            )
        selected = fair_buffer(selected, policy["batch_size"])
        active = {
            "items": selected,
            "index": 0,
            "eligible": [],
            "allocation": allocation,
        }
        reconsidered = {
            key: search_rejected.pop(key)
            for item in selected
            if (key := item["canonical_id"]) in search_rejected
        }
        if reconsidered:
            active["previous_search_intents"] = reconsidered
        seen.update(item["canonical_id"] for item in selected)
        collection.update(seen=sorted(seen), active=active)
        save()
        return active

    def local_rejection(item):
        return rejection_reason(
            item,
            states,
            settings["profile"],
            state.get("creator_rules"),
            require_metrics=False,
        )

    def needs_snapshot(item):
        if local_rejection(item) is not None:
            return False
        snapshot = cached.get(item["canonical_id"])
        return not snapshot or not metadata_fresh(
            snapshot, run["platform"], ranking_policy
        )

    def snapshot_for(item):
        key = item["canonical_id"]
        if api:
            if key not in cached:
                raise MetadataUnavailable("Video unavailable from YouTube Data API.")
            return cached[key]
        snapshot = cached.pop(key, None)
        if snapshot and metadata_fresh(snapshot, run["platform"], ranking_policy):
            return snapshot
        snapshot = snapshots.get(item, save)
        with store.db:
            store.db.execute(
                "INSERT OR REPLACE INTO engagement_snapshots VALUES(?,?)",
                (key, json.dumps(snapshot)),
            )
        return snapshot

    def release_batch(active):
        if active["index"] < len(active["items"]):
            seen.difference_update(
                item["canonical_id"] for item in active["items"][active["index"] :]
            )
            collection["seen"] = sorted(seen)
        collection.pop("active", None)

    def finish_batch(active):
        if early_relevance:
            from broader_vids.recommendations.relevance_screening import (
                screen_search_batch,
            )

            eligible = screen_search_batch(
                store, run, active, remaining, save, runtime=runtime
            )
        else:
            eligible = active["eligible"]
        rates = rate_scores([*state["buffer"], *eligible])
        missing = deficits()
        admitted = []
        for lane in LANES:
            values = [
                item for item in eligible if lane_for_interests(item, interests) == lane
            ]
            for item in values:
                item["engagement_score"] = rates[item["canonical_id"]]
                base_score = screening_score(item)
                if compiled_learning is not None:
                    item["screening_score"], item["screening_detail"] = (
                        blended_screening_score(base_score, item, compiled_learning)
                    )
                else:
                    item["screening_score"] = base_score
            values.sort(
                key=lambda item: (-item["screening_score"], item["canonical_id"])
            )
            admitted.extend(values[: missing[lane]])
        state["buffer"].extend(admitted)
        state["enrichment_index"] = len(state["buffer"])
        collection["batches_completed"] += 1
        collection["history"].append(
            {
                "batch": collection["batches_completed"],
                "scanned": active["index"],
                "eligible": len(eligible),
                "admitted": len(admitted),
                "admitted_by_lane": dict(
                    Counter(lane_for_interests(item, interests) for item in admitted)
                ),
            }
        )
        collection["history"] = collection["history"][-40:]
        release_batch(active)
        if not any(deficits().values()):
            collection.pop("search_rejected_intents", None)
        save()

    if collection.get("stopped_at") or not any(deficits().values()):
        return
    authenticated = settings["use_browser"] and run["platform"] == "bilibili"
    snapshots = None
    try:
        with (
            metadata_session(store, http, authenticated),
            (
                nullcontext()
                if api
                else SnapshotPool(store, http, remaining, snapshot_collector)
            ) as snapshots,
        ):
            while any(deficits().values()):
                if remaining() <= 0:
                    raise BudgetExhausted(
                        "Candidate collection time budget exhausted before 100 balanced eligible videos."
                    )
                active = collection.get("active") or reserve_batch()
                if active is None:
                    return
                remaining_items = active["items"][active["index"] :]
                ids = [item["canonical_id"] for item in remaining_items]
                states = screening_states(store, run["platform"], ids)
                cached = {
                    key: json.loads(payload)
                    for key, payload in store.db.execute(
                        """SELECT canonical_id, payload FROM engagement_snapshots
                           WHERE canonical_id IN (SELECT value FROM json_each(?))""",
                        (json.dumps(ids),),
                    )
                }
                if api:
                    rejections = {
                        item["canonical_id"]: local_rejection(item)
                        for item in remaining_items
                    }
                    cached = fetch_youtube_batch(
                        store,
                        http,
                        active,
                        remaining_items,
                        cached,
                        lambda item: rejections[item["canonical_id"]] is None,
                        save,
                    )
                elif run["platform"] == "youtube":
                    cached = {
                        key: entry
                        for key, entry in cached.items()
                        if entry.get("source") != youtube_api.API
                    }
                prefetch = iter(remaining_items)
                while active["index"] < len(active["items"]):
                    if remaining() <= 0:
                        raise BudgetExhausted(
                            "Candidate collection time budget exhausted during a saved batch."
                        )
                    item = dict(active["items"][active["index"]])
                    if shortlist_relevance and "origins" in item:
                        item["origins"] = list(item["origins"])
                    if not api:
                        snapshots.prefetch(prefetch, needs_snapshot)
                    reason = (
                        rejections[item["canonical_id"]]
                        if api
                        else local_rejection(item)
                    )
                    if reason is None:
                        try:
                            snapshot = snapshot_for(item)
                        except MetadataUnavailable as error:
                            reason = str(error)
                            collection.setdefault("metadata_failures", {})[
                                item["canonical_id"]
                            ] = {
                                "canonical_id": item["canonical_id"],
                                "platform": run["platform"],
                                "title": item["title"],
                                "url": item["url"],
                                "status": "skipped",
                                "stage": "metadata",
                                "reason": reason,
                                "download_attempts": 0,
                                "download_retries": 0,
                                "failed_download_attempts": 0,
                                "completed_download_attempts": 0,
                                "download_outcome": "not_attempted",
                                "metadata_attempts": error.attempts,
                                "metadata_retries": error.attempts - 1,
                                "candidate_retries": 0,
                                "stop_reason": "unavailable"
                                if api
                                else "retry_exhausted",
                            }
                        else:
                            apply_snapshot(item, snapshot)
                            reason = rejection_reason(
                                item,
                                states,
                                settings["profile"],
                                state.get("creator_rules"),
                            )
                    if reason:
                        state["screening_rejections"][item["canonical_id"]] = reason
                    else:
                        active["eligible"].append(item)
                    active["index"] += 1
                    state["pool_index"] += 1
                    if not api:
                        save()
                finish_batch(active)
    except BudgetExhausted as error:
        if (
            api
            or not shortlist_relevance
            or error.resource != "http_requests"
            or remaining() <= 0
        ):
            raise
        if snapshots is not None and snapshots.first_error is not None:
            raise snapshots.first_error from None
        active = collection.get("active")
        if active and active["index"]:
            finish_batch(active)
        elif active and len(state["buffer"]) >= settings["inspection_limit"]:
            release_batch(active)
        if any(deficits().values()) and not use_smaller_pool("request_cap"):
            raise
