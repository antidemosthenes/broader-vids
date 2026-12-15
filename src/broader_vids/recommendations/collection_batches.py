from collections import Counter
import json

from broader_vids.evidence.media import EvidencePending
from broader_vids.http import BudgetExhausted
from broader_vids.preferences import screening_states
from broader_vids.recommendations.collection_policy import (
    LANES,
    batch_allocations,
    collection_lane,
    default_collection_policy,
)
from broader_vids.recommendations.engagement import (
    MetadataUnavailable,
    metadata_fresh,
    rate_scores,
)
from broader_vids.recommendations.metadata import (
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
            collection_lane(item, settings["profile"]) for item in state["buffer"]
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
            values[collection_lane(item, settings["profile"])].append(item)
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
                    visitor_session=http if run["platform"] == "youtube" else None,
                )
            if remaining() <= 0:
                raise BudgetExhausted(
                    "Candidate collection time budget exhausted during refill."
                )
            if not refill(store, run, remaining, save, **options):
                exhausted.add(lane)
            elif len(queues()[lane]) <= before:
                no_progress[lane] += 1
                if no_progress[lane] >= 2 and refill is not refill_candidates:
                    exhausted.add(lane)
            else:
                no_progress[lane] = 0
        available = queues()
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

    def needs_snapshot(item):
        if rejection_reason(
            item,
            states,
            settings["profile"],
            state.get("creator_rules"),
            require_metrics=False,
        ):
            return False
        snapshot = cached.get(item["canonical_id"])
        return not snapshot or not metadata_fresh(snapshot, run["platform"])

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
                item
                for item in eligible
                if collection_lane(item, settings["profile"]) == lane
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
                    Counter(
                        collection_lane(item, settings["profile"]) for item in admitted
                    )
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
            SnapshotPool(store, http, remaining, snapshot_collector) as snapshots,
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
                prefetch = iter(remaining_items)
                while active["index"] < len(active["items"]):
                    if remaining() <= 0:
                        raise BudgetExhausted(
                            "Candidate collection time budget exhausted during a saved batch."
                        )
                    item = dict(active["items"][active["index"]])
                    if shortlist_relevance and "origins" in item:
                        item["origins"] = list(item["origins"])
                    snapshots.prefetch(prefetch, needs_snapshot)
                    reason = rejection_reason(
                        item,
                        states,
                        settings["profile"],
                        state.get("creator_rules"),
                        require_metrics=False,
                    )
                    if reason is None:
                        snapshot = cached.pop(item["canonical_id"], None)
                        if not snapshot or not metadata_fresh(
                            snapshot, run["platform"]
                        ):
                            try:
                                snapshot = snapshots.get(item, save)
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
                                    "stop_reason": "retry_exhausted",
                                }
                            else:
                                with store.db:
                                    store.db.execute(
                                        "INSERT OR REPLACE INTO engagement_snapshots VALUES(?,?)",
                                        (item["canonical_id"], json.dumps(snapshot)),
                                    )
                        if reason is None:
                            apply_snapshot(item, snapshot or {})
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
                    save()
                finish_batch(active)
    except BudgetExhausted as error:
        if (
            not shortlist_relevance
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
