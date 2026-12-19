from broader_vids import youtube_api
from broader_vids.http import BudgetExhausted, PublicHttp, youtube_session_options
from broader_vids.recommendations.engagement import collect_snapshot
from broader_vids.recommendations.screening import CURRENT_SCREENING_POLICY
from broader_vids.recommendations.collection_policy import default_collection_policy
from broader_vids.recommendations.relevance import (
    EXECUTED_QUERY_POLICY,
    restore_search_intents,
)
from broader_vids.storage import utc_now
from broader_vids.time_budget import report_limit
import hashlib


def refill_candidates(
    store,
    run,
    remaining,
    save,
    *,
    cancelled=None,
    request_gate=None,
    lane=None,
    visitor_session=None,
):
    from broader_vids.discovery.sources import YouTubeDiscovery, BilibiliDiscovery
    from broader_vids.discovery.service import (
        candidate_origin,
        merge_page,
        page_context,
    )

    state = run["state"]
    source_id = state.get("discovery_run")
    if not source_id:
        return False
    api = youtube_api.official(run)
    tasks = state.get("refill_tasks")
    if tasks is None or not api:
        source = store.discovery_context(source_id)
        if api != youtube_api.official(source):
            raise ValueError("Incompatible discovery provider.")
        plans = {
            (task.get("family_id"), task["query"]): task
            for task in source["state"].get("plan", [])
        }
    if tasks is None:
        tasks, pages = [], {}
        for page in source["state"].get("pages", []):
            query = page.get("query")
            if page.get("source") == "search" and query and (api or query not in pages):
                pages[query] = page
        for page in pages.values():
            plan = plans.get((page.get("family_id"), page["query"]), {})
            if run["platform"] == "youtube" and not page.get("continuation"):
                continue
            tasks.append(
                {
                    **plan,
                    **page,
                    "anchors": page.get("anchors") or plan.get("anchors", []),
                    "page": 2,
                    "cursor": page.get("continuation"),
                    "done": False,
                }
            )
        state["refill_tasks"] = tasks
    from broader_vids.recommendations.collection_policy import collection_lane

    task = next(
        (
            t
            for t in tasks
            if not t["done"]
            and (
                lane is None
                or collection_lane({"origins": [t]}, run["settings"]["profile"]) == lane
            )
        ),
        None,
    )
    if task is None or len(state["candidate_pool"]) >= 4000:
        return False
    if not api and not task.get("anchors"):
        task["anchors"] = plans.get((task.get("family_id"), task["query"]), {}).get(
            "anchors", []
        )
    if remaining() <= 0:
        raise BudgetExhausted("Candidate collection time budget exhausted.")
    session = youtube_session_options(visitor_session, run["platform"])
    session.setdefault("request_gate", request_gate)
    retrieval = PublicHttp(
        store,
        {
            **run,
            "settings": {
                **run["settings"],
                "max_seconds": report_limit(
                    {"max_seconds": run["elapsed"] + remaining()}
                ),
            },
        },
        anonymous_session=not api,
        **session,
    )
    retrieval.cancelled = cancelled
    if api:
        items, cursor = youtube_api.Client(retrieval).search(
            task["query"], cursor=task["cursor"]
        )
        cursor = youtube_api.next_cursor(task, cursor)
        done = not cursor
    else:
        with store.lease(source_id):
            source = store.get(source_id)
            if run["platform"] == "youtube":
                items, cursor = YouTubeDiscovery(retrieval).search(
                    task["query"], source["state"]["client_version"], task["cursor"]
                )
            else:
                items, cursor = BilibiliDiscovery(retrieval).search(
                    task["query"], page=task["page"]
                )
            merge_page(source, items, "search", task, retrieval.last_receipt, cursor)
            store.save(source)
        fingerprint = hashlib.sha256(
            "\n".join(sorted({item["canonical_id"] for item in items})).encode()
        ).hexdigest()
        signatures = task.setdefault("page_signatures", [])
        repeated = fingerprint in signatures or (
            run["platform"] == "youtube" and cursor == task.get("cursor")
        )
        signatures.append(fingerprint)
        done = not items or not cursor or repeated
    task.update(cursor=cursor, page=task["page"] + 1, done=done)
    tasks.append(tasks.pop(tasks.index(task)))
    known = {item["canonical_id"]: item for item in state["candidate_pool"]}
    context = page_context("search", task, retrieval.last_receipt)
    new_records = []
    for rank, item in enumerate(items, 1):
        record = known.get(item["canonical_id"])
        if record is None:
            if len(state["candidate_pool"]) >= 4000:
                continue
            base = (
                item
                if api
                else source["state"]["candidates"].get(item["canonical_id"], item)
            )
            record = {
                **base,
                "first_seen": base.get("first_seen") or utc_now(),
                "origins": list(base.get("origins", [])),
            }
            state["candidate_pool"].append(record)
            known[item["canonical_id"]] = record
            new_records.append(record)
        origin = candidate_origin(item, context, rank)
        if origin not in record.setdefault("origins", []):
            record["origins"].append(origin)
    if run["settings"].get("ranking_policy_version", 1) >= EXECUTED_QUERY_POLICY:
        restore_search_intents(store, new_records, use_executed_query=True)
    save()
    return True


def collect_eligible_buffer(
    store,
    run,
    http,
    remaining,
    save,
    *,
    refill=refill_candidates,
    snapshot_collector=collect_snapshot,
    runtime=None,
):
    if (
        run["settings"].get("screening_policy_version") != CURRENT_SCREENING_POLICY
        or run["settings"].get("collection_policy") != default_collection_policy()
    ):
        raise ValueError(
            "This recommendation uses unsupported collection settings; start a new round."
        )
    from broader_vids.recommendations.collection_batches import collect_batches

    return collect_batches(
        store,
        run,
        http,
        remaining,
        save,
        refill=refill,
        snapshot_collector=snapshot_collector,
        runtime=runtime,
    )
