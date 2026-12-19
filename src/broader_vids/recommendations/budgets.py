from contextlib import ExitStack
import json

from broader_vids.preferences import platform_lock
from broader_vids.recommendations.relevance import RELEVANCE_RANKING_POLICY
from broader_vids.storage import utc_now


DEFAULT_METADATA_REQUESTS = 320
MAX_METADATA_REQUESTS = 1000
DISCOVERY_REQUEST_CAP = 60


def assessment_call_limit(settings):
    reserved = settings.get("ranking_policy_version", 1) >= RELEVANCE_RANKING_POLICY
    return max(0, settings["max_assessments"] - reserved)


def model_call_count(state):
    return sum(
        state.get(key, 0)
        for key in (
            "model_calls",
            "planning_model_calls",
            "screening_model_calls",
            "alignment_model_calls",
        )
    )


def screening_call_limit(settings, *, extension=False):
    available = assessment_call_limit(settings)
    target = settings["inspection_limit"]
    if extension:
        return max(0, available - target)
    return max(available - target, available // 4, min(3, available))


def request_budget(store, run):
    used = store.request_count(run["id"])
    limit = run["settings"]["max_requests"]
    return {"used": used, "limit": limit, "remaining": max(0, limit - used)}


def collection_budget_message(store, run):
    budget = request_budget(store, run)
    state = run["state"]
    active = state.get("collection", {}).get("active", {})
    pending = len(active.get("eligible", []))
    detail = (
        f" In the unfinished batch, {pending} passed metadata checks."
        " Admission to the pool is pending."
        if pending
        else ""
    )
    continuation = (
        "Increase --max-requests to continue. "
        "The request count and any saved time limit still apply."
        if budget["limit"] < MAX_METADATA_REQUESTS
        else "The round reached the maximum metadata request limit."
    )
    return (
        f"The round used {budget['used']} of {budget['limit']} metadata requests. "
        f"The pool contains {len(state['buffer'])} of 100 candidates. "
        f"Screening rejected {len(state.get('screening_rejections', {}))} candidates.{detail} "
        f"Saved candidates remain available. {continuation}"
    )


def recommendation_targets(store, run):
    kind = run["settings"].get("kind")
    if kind == "recommendation":
        if run["settings"].get("batch_id"):
            raise ValueError(
                f"Continue batch {run['settings']['batch_id']} to preserve its shared budget."
            )
        return [run]
    if kind != "recommendation_batch":
        raise ValueError(
            "A request-limit increase requires a recommendation run or batch."
        )
    children = run["state"].get("children", {})
    if set(children) != {"youtube", "bilibili"} or len(set(children.values())) != 2:
        raise ValueError("The batch has incomplete or duplicated child membership.")
    targets = [store.get(identifier) for identifier in children.values()]
    if any(
        child["settings"].get("kind") != "recommendation"
        or child["settings"].get("batch_id") != run["id"]
        or children.get(child["platform"]) != child["id"]
        for child in targets
    ):
        raise ValueError("The batch does not own both platform checkpoints.")
    return targets


def validate_request_limit(limit):
    if type(limit) is not int or not 1 <= limit <= MAX_METADATA_REQUESTS:
        raise ValueError("Use a metadata request cap from 1 to 1,000.")


def increase_request_limit(store, identifier, limit):
    validate_request_limit(limit)
    run = store.get(identifier)
    targets = recommendation_targets(store, run)
    locks = {identifier}
    locks.update(target["id"] for target in targets)
    locks.update(platform_lock(target["platform"]) for target in targets)
    with ExitStack() as leases:
        for key in sorted(locks):
            leases.enter_context(store.lease(key))
        with store.db:
            store.db.execute("BEGIN IMMEDIATE")
            current = recommendation_targets(store, store.get(identifier))
            if {target["id"] for target in targets} != {
                target["id"] for target in current
            }:
                raise ValueError(
                    "The batch membership changed before the request-limit update."
                )
            unfinished = [
                target
                for target in current
                if target["status"] != "completed"
                and target["state"].get("phase") != "published"
            ]
            if not unfinished:
                raise ValueError(
                    "All recommendation checkpoints are complete; start a new round."
                )
            if any(limit < target["settings"]["max_requests"] for target in unfinished):
                raise ValueError(
                    "Continuation can increase a request cap, but cannot reduce it."
                )
            changes = []
            for target in unfinished:
                previous = target["settings"]["max_requests"]
                if previous == limit:
                    continue
                used = store.request_count(target["id"])
                if limit < used:
                    raise ValueError(
                        "The new request cap cannot be below requests already used."
                    )
                change = {
                    "run_id": target["id"],
                    "platform": target["platform"],
                    "previous_limit": previous,
                    "new_limit": limit,
                    "requests_used": used,
                }
                settings = {**target["settings"], "max_requests": limit}
                source = target["state"].get("discovery_run")
                if (
                    source
                    and target["state"]["phase"] == "discovery"
                    and previous < DISCOVERY_REQUEST_CAP
                ):
                    leases.enter_context(store.lease(source))
                    store.db.execute(
                        """UPDATE runs SET settings=json_set(settings,'$.max_requests',?), updated_at=?
                           WHERE id=? AND json_extract(settings,'$.kind')='discovery'
                           AND json_extract(settings,'$.owner')=?
                           AND json_extract(settings,'$.max_requests')=?
                           AND json_extract(state,'$.phase')!='finished'""",
                        (
                            min(DISCOVERY_REQUEST_CAP, limit),
                            utc_now(),
                            source,
                            target["id"],
                            previous,
                        ),
                    )
                store.db.execute(
                    "UPDATE runs SET settings=?,updated_at=? WHERE id=?",
                    (json.dumps(settings), utc_now(), target["id"]),
                )
                store.db.execute(
                    "INSERT INTO events(run_id,created_at,kind,payload) VALUES(?,?,'request_limit_increased',?)",
                    (target["id"], utc_now(), json.dumps(change)),
                )
                changes.append(change)
            return changes
