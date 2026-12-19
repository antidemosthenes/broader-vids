from broader_vids.worker_context import (
    resolve_worker_settings,
    host_options,
    host_snapshot,
    validate_host,
    worker_runner,
)
from broader_vids.time_budget import (
    effective_limit,
    validate_optional_limit,
    report_limit,
)
from contextlib import contextmanager, nullcontext
import copy
import json
import time

from broader_vids.evidence.assessment import assess_evidence
from broader_vids.discovery.service import (
    _validate_discovery_policy,
    create_discovery,
    execute_discovery,
)
from broader_vids.recommendations.engagement import (
    collect_snapshot,
)
from broader_vids.recommendations.collection_policy import (
    default_collection_policy,
    limit_creator_expansion,
    merge_candidate_origins,
)
from broader_vids.evidence.service import create_evidence, prepare_evidence
from broader_vids.evidence.media import EvidencePending, public_error
from broader_vids import youtube_api
from broader_vids.http import AccessPaused, BudgetExhausted, PublicHttp
from broader_vids import notifications
from broader_vids.preferences import (
    get_profile,
    interests_match,
    pending_count,
    pending_videos,
    platform_lock,
    screening_states,
)
from broader_vids.storage import utc_now
from broader_vids.policy import Policy
from broader_vids.recommendations.budgets import (
    DEFAULT_METADATA_REQUESTS,
    DISCOVERY_REQUEST_CAP,
    assessment_call_limit,
    collection_budget_message,
    model_call_count,
)
from broader_vids.evidence.inputs import INPUT_VERSION
from broader_vids.recommendations.ranking import (
    CURRENT_RANKING_POLICY,
    SUPPORTED_RANKING_POLICIES,
    fair_buffer,
    screen,
    rank_slate,
    recent_creators,
)
from broader_vids.recommendations.quality import (
    cached_quality,
    unscored_quality,
    evidence_candidates,
)
from broader_vids.learning.feedback import (
    mark_reviewed_watched,
    reconcile_current_reviews,
)
from broader_vids.learning.alignment import ALIGNMENT_VERSION, mapping_policy
from broader_vids.learning.inference import work_scope
from broader_vids.recommendations.learning_snapshot import (
    freeze_learning,
    round_learning,
)
from broader_vids.recommendations.retries import (
    retry_candidate,
    begin_candidate_attempt,
    record_interruption,
)
from broader_vids.recommendations.screening import (
    CURRENT_SCREENING_POLICY,
    DEFAULT_INSPECTION_LIMIT,
    inspection_limit,
)
from broader_vids.recommendations.originality import provenance, assessment_context
from broader_vids.recommendations.relevance import (
    RELEVANCE_RESERVE,
    SHORTLIST_RELEVANCE_POLICY,
    RELEVANCE_RANKING_POLICY,
    previous_travel,
    previous_travel_inputs,
    recent_destinations,
    restore_search_intents,
)
from broader_vids.recommendations.timing import recover_elapsed, start_attempt
from broader_vids.creators import excluded as excluded_creator, initialize_round


def create_recommendation(
    store,
    platform,
    discovery_run=None,
    use_browser=False,
    max_seconds=None,
    max_requests=DEFAULT_METADATA_REQUESTS,
    max_assessments=52,
    max_mib=1024,
    asr_model=None,
    workers=4,
    reasoning_effort=None,
    *,
    commit=True,
    batch_id=None,
    assessment_model=None,
    host="codex",
):
    profile = get_profile(store)
    if not profile or not profile.get("interests"):
        raise ValueError(
            "Set an onboarding profile with profile set --interest TOPIC before recommending."
        )
    validate_optional_limit(max_seconds)
    if (
        platform not in {"youtube", "bilibili"}
        or not 1 <= max_requests <= 1000
        or not 0 <= max_assessments <= 52
        or not 1 <= max_mib <= 8192
    ):
        raise ValueError(
            "Recommendation limits are 1–1,000 metadata requests, 0–52 total model calls and 1–8,192 MiB."
        )
    assessment_model, reasoning_effort = resolve_worker_settings(
        assessment_model, reasoning_effort, **host_options(host)
    )
    if type(workers) is not int or not 1 <= workers <= 4:
        raise ValueError("Use one to four workers.")
    if use_browser and platform != "bilibili":
        raise ValueError(
            "The isolated authenticated browser is only configured for Bilibili."
        )
    if asr_model not in {None, "tiny", "base", "small"}:
        raise ValueError("Unsupported local ASR model.")
    providers = youtube_api.provider_settings(platform)
    if discovery_run:
        source = store.discovery_context(discovery_run)
        if (
            source["platform"] != platform
            or source["settings"].get("kind") != "discovery"
        ):
            raise ValueError("Use a discovery run from the same platform.")
        _validate_discovery_policy(source)
        if youtube_api.official(source) != bool(providers):
            raise ValueError("Start new YouTube discovery with the current provider.")
        if source["settings"].get("worker_host", "codex") != host:
            raise ValueError(
                "The discovery round uses another AI host. Start a new discovery round."
            )
    settings = {
        "kind": "recommendation",
        **providers,
        **host_snapshot(host),
        "token_usage_version": 1,
        "creator_policy_version": 1,
        "schema": 1,
        "screening_policy_version": 5,
        "ranking_policy_version": CURRENT_RANKING_POLICY,
        "input_version": INPUT_VERSION,
        "interest_alignment_version": ALIGNMENT_VERSION,
        "previous_travel": previous_travel(store, platform),
        "rotation_version": 2,
        "collection_policy": default_collection_policy(),
        "inspection_limit": DEFAULT_INSPECTION_LIMIT,
        "worker_policy_version": 2,
        "assessment_model": assessment_model,
        "batch_id": batch_id,
        "profile": profile,
        "use_browser": use_browser,
        "max_seconds": max_seconds,
        "time_policy_version": 2,
        "max_requests": max_requests,
        "max_assessments": max_assessments,
        "max_bytes": max_mib * 1024 * 1024,
        "asr_model": asr_model,
        "workers": workers,
        "reasoning_effort": reasoning_effort,
        "discovery_initial_planning_calls": len(
            source["state"].get("exploration", {}).get("attempts", [])
        )
        if discovery_run
        else 0,
        "target": 10,
        "quality_threshold": 60,
        "weights": Policy().weights,
    }
    if providers and discovery_run:
        settings["discovery_request_offset"] = store.db.execute(
            "SELECT coalesce(max(id), 0) FROM requests WHERE run_id=?", (discovery_run,)
        ).fetchone()[0]
    reconcile_current_reviews(store)
    return store.create(
        platform,
        settings,
        {
            "phase": "discovery",
            "discovery_run": discovery_run,
            "buffer": [],
            "enrichment_index": 0,
            "shortlist": [],
            "rejections": {},
            "evidence": {},
            "assessment_index": 0,
            "model_calls": 0,
            "planning_model_calls": 0,
            "download_bytes": 0,
            "selected": [],
            "issues": [],
            "pending_at_start": [],
            "published_at": None,
        },
        commit=commit,
    )


def _publish(
    store, run, remaining=None, *, alignment_runner=None, runtime=None, save=None
):
    from broader_vids.learning.alignment import prepare_alignment

    if remaining is None:
        started, initial_elapsed = time.monotonic(), run["elapsed"]

        def remaining():
            return (
                effective_limit(run["settings"])
                - initial_elapsed
                - (time.monotonic() - started)
            )

        def save():
            run["elapsed"] = initial_elapsed + time.monotonic() - started
            store.save(run)

    if not interests_match(store, run["settings"]["profile"]):
        raise ValueError(
            "The profile changed; start a new run to rescore with the revised profile."
        )
    save = save or (lambda: store.save(run))
    if run["settings"].get("interest_alignment_version", 0) >= 4 and not run[
        "state"
    ].get("learning_snapshot"):
        freeze_learning(store, run)
    prepare_alignment(
        store, run, save, remaining, runner=alignment_runner, runtime=runtime
    )

    def check():
        if remaining is not None and remaining() <= 0:
            raise BudgetExhausted(
                "The scoring deadline was reached; feedback and evidence are preserved."
            )

    with work_scope(check):
        return _publish_scored(store, run, check)


def _publish_scored(store, run, check):
    from broader_vids.learning.service import ensure_model

    learning = round_learning(store, run)
    if learning is None:
        learning = ensure_model(store)
    draft = copy.deepcopy(run)
    state = draft["state"]
    for key, observation in state["evidence"].items():
        check()
        if observation.get("quality") is not None:
            state["evidence"][key] = cached_quality(
                store, observation["evidence_run"]
            ) or {"status": "unavailable"}
            verified = state["evidence"][key]
            if "canonical_id" in verified and verified["canonical_id"] != key:
                raise ValueError(
                    "Quality evidence belongs to a different playable video."
                )
    _publish_locked(store, draft, learning, prepare_only=True)
    check()
    with store.db:
        store.db.execute("BEGIN IMMEDIATE")
        check()
        _publish_locked(store, draft, learning)
    run.clear()
    run.update(draft)


def _publish_locked(store, run, learning=None, *, prepare_only=False):
    state = run["state"]
    action_epoch = store.db.execute(
        "SELECT COALESCE(MAX(a.id),0) FROM user_actions a JOIN video_state v USING(canonical_id) WHERE v.platform=?",
        (run["platform"],),
    ).fetchone()[0]
    if prepare_only:
        state["publication_actions_revision"] = action_epoch
    elif state.get("publication_actions_revision") != action_epoch:
        raise EvidencePending(
            "Video actions changed during scoring; continue to rerank before publication.",
            retryable=True,
        )
    if learning is not None:
        state["learning_snapshot"] = {
            "id": learning["id"],
            "version": learning["version"],
        }
    if not interests_match(store, run["settings"]["profile"]):
        raise ValueError(
            "The profile changed; start a new run to rescore with the revised profile."
        )
    short_ids = {i["canonical_id"] for i in state["shortlist"]}
    states = screening_states(store, run["platform"], short_ids)
    candidates = [
        i
        for i in state["shortlist"]
        if not states.get(i["canonical_id"], {}).get("watched")
        and not states.get(i["canonical_id"], {}).get("dismissed")
        and not excluded_creator(i, state.get("creator_rules"))
    ]
    observations = {
        k: v for k, v in state["evidence"].items() if v.get("quality") is not None
    }
    if prepare_only:
        from broader_vids.learning.alignment import aligned_items

        candidates = aligned_items(run, candidates)
        recent = recent_creators(store, run["platform"])
        relevance_rejections = {}
        state["selected"] = rank_slate(
            candidates,
            observations,
            run["settings"]["profile"],
            run["settings"]["weights"],
            recent=recent,
            learning=learning,
            creator_rules=state.get("creator_rules"),
            policy_version=run["settings"].get("screening_policy_version", 2),
            ranking_policy_version=run["settings"].get("ranking_policy_version", 1),
            previous_destinations=recent_destinations(run),
            relevance_rejections=relevance_rejections,
        )
        if relevance_rejections:
            state["relevance_rejections"] = relevance_rejections
        else:
            state.pop("relevance_rejections", None)
        return
    state["pending_at_publication"] = pending_count(store, run["platform"])
    state["published_at"] = utc_now()
    from broader_vids.exploration.coverage import record_recommendations

    record_recommendations(store, run)
    state["assessment_complete"] = all(
        i["canonical_id"] in observations
        or state["evidence"].get(i["canonical_id"], {}).get("status") == "unavailable"
        for i in state["shortlist"]
    )
    state["phase"] = "published"
    complete = (
        len(state["selected"]) == 10
        and state["assessment_complete"]
        and (
            run["settings"].get("ranking_policy_version", 1)
            >= SHORTLIST_RELEVANCE_POLICY
            or len(state["shortlist"]) == inspection_limit(run["settings"])
        )
    )
    run.update(
        status="completed" if complete else "partial",
        reason="Manual recommendations published with verified quality evidence."
        if complete
        else "Published a partial recommendation list from the eligible assessments."
        if state["selected"]
        else "The published result contains no eligible recommendations.",
    )
    if any(i["canonical_id"] not in short_ids for i in state["selected"]):
        raise ValueError("Selected item is outside the inspection list.")
    with store.db:
        for position, item in enumerate(state["selected"], 1):
            store.db.execute(
                "INSERT INTO video_state VALUES(?,?,?,0,0,1,?) ON CONFLICT(canonical_id) DO UPDATE SET payload=excluded.payload,recommended=1,updated_at=excluded.updated_at",
                (
                    item["canonical_id"],
                    run["platform"],
                    json.dumps(item, ensure_ascii=False),
                    utc_now(),
                ),
            )
            mark_reviewed_watched(store, item["canonical_id"])
            store.db.execute(
                "INSERT INTO recommendation_exposures VALUES(?,?,?,?)",
                (run["id"], item["canonical_id"], position, state["published_at"]),
            )
        store.db.execute(
            "UPDATE runs SET status=?,reason=?,state=?,elapsed=?,updated_at=? WHERE id=?",
            (
                run["status"],
                run["reason"],
                json.dumps(state, ensure_ascii=False),
                run["elapsed"],
                utc_now(),
                run["id"],
            ),
        )
        notifications.enqueue(store, run)


@contextmanager
def _publication_scope(store, identifier, platform):
    with store.lease(platform_lock(platform)), store.lease(identifier):
        run = store.get(identifier)
        if (
            run["state"]["phase"] != "published"
            and run["settings"].get("ranking_policy_version", 1)
            >= RELEVANCE_RANKING_POLICY
        ):
            run["state"]["previous_travel"] = previous_travel(store, platform)
        yield run
    if run["state"]["phase"] == "published":
        notifications.deliver_after_publication(store, identifier)


def publish_recommendation(
    store, identifier, allow_incomplete=False, *, alignment_runner=None
):
    run = store.get(identifier)
    if run["settings"].get("kind") != "recommendation":
        raise ValueError("Not a recommendation run.")
    _validate_current_round(run)
    reconcile_current_reviews(store)
    with _publication_scope(store, identifier, run["platform"]) as run:
        if run["state"]["phase"] == "published":
            return run
        if run["state"]["phase"] not in {"assess", "alignment"}:
            raise ValueError("Finish screening before publishing recommendations.")
        if not allow_incomplete and run["state"]["assessment_index"] != len(
            run["state"]["shortlist"]
        ):
            raise ValueError(
                "Assessment remains incomplete; use --allow-incomplete for a clearly labeled provisional digest."
            )
        _publish(store, run, alignment_runner=alignment_runner)
    return store.get(identifier)


def _candidate_pool(store, run, discovered, pending):
    states = screening_states(store, run["platform"], discovered)
    available = []
    for key, item in discovered.items():
        status = states.get(key, {})
        if status.get("watched") or status.get("dismissed") or status.get("pending"):
            continue
        if not excluded_creator(item, run["state"].get("creator_rules")):
            available.append(item)
    if run["settings"].get("ranking_policy_version", 1) < SHORTLIST_RELEVANCE_POLICY:
        return fair_buffer([*available, *pending], 1000)
    available.extend(
        merge_candidate_origins(item, discovered.get(item["canonical_id"], {}))
        for item in pending
    )
    restore_search_intents(store, available, use_executed_query=True)
    return fair_buffer(limit_creator_expansion(available), 1000)


def enrich_buffer(store, run, http, remaining, save, runtime=None):
    _validate_current_round(run)
    from broader_vids.recommendations.collection import collect_eligible_buffer

    if "shortlist_relevance" not in run["state"]:
        collect_eligible_buffer(
            store,
            run,
            http,
            remaining,
            save,
            snapshot_collector=collect_snapshot,
            runtime=runtime,
        )
    state, settings = run["state"], run["settings"]
    ranking_policy = settings.get("ranking_policy_version", 1)
    check_shortlist = ranking_policy >= SHORTLIST_RELEVANCE_POLICY
    limit = inspection_limit(settings)
    active = state.get("shortlist_relevance")
    if active is None:
        buffer = state["buffer"]
        states = screening_states(
            store, run["platform"], (item["canonical_id"] for item in buffer)
        )
        if check_shortlist:
            admitted = {item["canonical_id"] for item in buffer}
            observed = {
                item["canonical_id"]: item
                for item in state["candidate_pool"]
                if item["canonical_id"] in admitted
            }
            buffer = [
                merge_candidate_origins(item, observed.get(item["canonical_id"], {}))
                for item in buffer
            ]
        ranked, rejected = screen(
            buffer,
            [
                item
                for item in buffer
                if states.get(item["canonical_id"], {}).get("pending")
            ],
            states,
            settings["profile"],
            state.get("creator_rules"),
            policy_version=CURRENT_SCREENING_POLICY,
            limit=limit,
            ranking_policy_version=ranking_policy,
            reserve=RELEVANCE_RESERVE
            if ranking_policy == SHORTLIST_RELEVANCE_POLICY
            else 0,
            learning=round_learning(store, run),
        )
        state["rejections"] = {**state.get("screening_rejections", {}), **rejected}
        if check_shortlist:
            active = state["shortlist_relevance"] = {"eligible": ranked}
            if youtube_api.official(run):
                state.pop("candidate_pool", None)
                state.pop("refill_tasks", None)
            save()
        else:
            state["shortlist"] = ranked
            if len(ranked) != limit:
                raise EvidencePending(
                    f"Fewer than {limit} eligible screening entries remain; quality assessment has not started."
                )
    if check_shortlist:
        from broader_vids.recommendations.relevance_screening import select_shortlist

        state["shortlist"] = select_shortlist(
            store, run, active, limit, remaining, save, runtime=runtime
        )
        state["rejections"].update(state["screening_rejections"])
        state["relevance_checked"] = len(active["search_decisions"])
        state.pop("shortlist_relevance")
    if ranking_policy == RELEVANCE_RANKING_POLICY:
        restore_search_intents(store, state["shortlist"], state.get("discovery_run"))
    state["phase"] = "assess"
    save()


def execute_recommendation(
    store,
    identifier,
    http_factory=PublicHttp,
    prepare=prepare_evidence,
    assess=assess_evidence,
    *,
    max_seconds=None,
    runtime=None,
    batch_id=None,
    progress=None,
    alignment_runner=None,
):
    initial = store.get(identifier)
    if initial["settings"].get("kind") != "recommendation":
        raise ValueError("Not a recommendation run.")
    _validate_current_round(initial)
    if initial["settings"].get("batch_id") not in {None, batch_id}:
        raise ValueError(
            f"Continue batch {initial['settings']['batch_id']} to preserve its shared budget."
        )
    reconcile_current_reviews(store)
    with _publication_scope(store, identifier, initial["platform"]) as run:
        del initial
        state, settings = run["state"], run["settings"]
        _validate_current_round(run)
        recover_elapsed(run)
        if state["phase"] == "published":
            store.save(run)
            return run
        started, initial_elapsed = time.monotonic(), run["elapsed"]
        validate_optional_limit(max_seconds)
        limit = min(
            effective_limit(settings),
            initial_elapsed + max_seconds if max_seconds is not None else float("inf"),
        )
        limit -= min(20, limit * 0.05)

        def remaining(*, ignore_cancellation=False):
            if (
                not ignore_cancellation
                and runtime is not None
                and runtime.cancelled.is_set()
            ):
                return 0
            elapsed = time.monotonic() - started
            return min(
                limit - initial_elapsed - elapsed,
                (max_seconds - elapsed) if max_seconds is not None else float("inf"),
            )

        def cancellation_error():
            if runtime is not None and runtime.cancelled.is_set():
                return EvidencePending(
                    "Recommendation stopped after cancellation of the combined round.",
                    retryable=True,
                    scope="run",
                    category="cancelled",
                )
            return None

        def require_time(message):
            seconds = remaining()
            if error := cancellation_error():
                raise error
            if seconds <= 0:
                raise BudgetExhausted(message)
            return seconds

        last_progress = [0]
        phase_clock = [state["phase"], started]

        def save():
            if run["status"] == "paused" and runtime is not None:
                runtime.stop(run["platform"], run["state"]["phase"], run["reason"])
            now = time.monotonic()
            current_state = run["state"]
            durations = current_state.setdefault("phase_seconds", {})
            durations[phase_clock[0]] = (
                durations.get(phase_clock[0], 0) + now - phase_clock[1]
            )
            phase_clock[:] = current_state["phase"], now
            run["elapsed"] = initial_elapsed + time.monotonic() - started
            store.save(run)
            if progress is not None and time.monotonic() - last_progress[0] >= 5:
                progress(
                    {
                        "platform": run["platform"],
                        "phase": current_state["phase"],
                        "elapsed_seconds": round(run["elapsed"], 1),
                        "eligible": len(current_state["buffer"]),
                        "inspection": len(current_state["shortlist"]),
                        "assessed": sum(
                            v.get("quality") is not None
                            for v in current_state["evidence"].values()
                        ),
                    }
                )
                last_progress[0] = time.monotonic()

        start_attempt(run)
        state.pop("recovery", None)
        run.update(status="running", reason="")
        save()
        try:
            if not interests_match(store, settings["profile"]):
                raise ValueError(
                    "The profile changed; start a new run to use the current interests."
                )
            model_slot = (
                runtime.slot(runtime.learning, remaining, runtime.cancelled)
                if runtime is not None and not state.get("learning_snapshot")
                else nullcontext()
            )
            with (
                work_scope(
                    lambda: require_time(
                        "Recommendation time budget exhausted while preparing the preference model."
                    )
                ),
                model_slot,
            ):
                freeze_learning(store, run)
            http = None
            if state["phase"] in {"discovery", "enrich"}:
                http = http_factory(
                    store,
                    {
                        **run,
                        "settings": {
                            **settings,
                            "max_seconds": report_limit({"max_seconds": limit}),
                        },
                    },
                    anonymous_session=not youtube_api.official(run),
                )
                http.cancelled = runtime.cancelled if runtime else None
            if state["phase"] == "discovery":
                initialize_round(
                    store,
                    run,
                    lambda: require_time(
                        "Recommendation time budget exhausted before syncing the Bilibili blacklist."
                    ),
                )
                pending = pending_videos(store, run["platform"])

                state["pending_at_start"] = [i["canonical_id"] for i in pending]
                if not state["discovery_run"]:
                    seconds = require_time(
                        "Recommendation time budget exhausted before starting discovery."
                    )
                    state["discovery_run"] = create_discovery(
                        store,
                        run["platform"],
                        legacy_youtube=run["platform"] == "youtube"
                        and not youtube_api.official(run),
                        owner=run["id"],
                        max_requests=min(
                            DISCOVERY_REQUEST_CAP, settings["max_requests"]
                        ),
                        max_seconds=min(600, seconds),
                        max_planning_calls=min(
                            2,
                            max(
                                0,
                                assessment_call_limit(settings)
                                - model_call_count(state),
                            ),
                        ),
                        creator_rules=state.get("creator_rules"),
                        assessment_model=settings["assessment_model"],
                        reasoning_effort=settings["reasoning_effort"],
                        planning_policy=2,
                        rotation_version=settings.get("rotation_version", 1),
                        previous_travel=previous_travel_inputs(run)
                        if "previous_travel" in settings
                        else None,
                        **host_options(settings.get("worker_host", "codex")),
                    )
                    save()
                source = store.get(state["discovery_run"])
                if youtube_api.official(source) != youtube_api.official(run):
                    raise ValueError("Incompatible discovery provider.")
                state["planning_model_calls"] = max(
                    0,
                    len(source["state"].get("exploration", {}).get("attempts", []))
                    - settings.get("discovery_initial_planning_calls", 0),
                )
                if source["state"]["phase"] != "finished":
                    seconds = require_time(
                        "Recommendation time budget exhausted during discovery."
                    )
                    discovery_options = {}
                    if run["platform"] == "youtube" and not youtube_api.official(run):
                        discovery_options["visitor_session"] = http
                    if runtime is not None:
                        runner = worker_runner(settings, cancelled=runtime.cancelled)

                        def planning_runner(prompt, schema, output, images, timeout):
                            with runtime.slot(
                                runtime.models, remaining, runtime.cancelled
                            ):
                                return runner(
                                    prompt,
                                    schema,
                                    output,
                                    images,
                                    min(timeout, remaining()),
                                )

                        discovery_options["model_runner"] = planning_runner
                    source = execute_discovery(
                        store,
                        source["id"],
                        max_seconds=seconds,
                        max_new_planning_calls=max(
                            0,
                            assessment_call_limit(settings) - model_call_count(state),
                        ),
                        **discovery_options,
                        usage_owner=run["id"],
                        cancel_event=runtime.cancelled if runtime else None,
                    )
                    state["planning_model_calls"] = max(
                        0,
                        len(source["state"].get("exploration", {}).get("attempts", []))
                        - settings.get("discovery_initial_planning_calls", 0),
                    )
                if source["state"]["phase"] != "finished":
                    raise EvidencePending(
                        "Discovery is incomplete. "
                        + (
                            source.get("reason")
                            or "Continue the saved discovery round."
                        )
                    )
                state["candidate_pool"] = _candidate_pool(
                    store, run, source["state"]["candidates"], pending
                )
                del source, pending
                state["pool_index"] = 0
                state["buffer"] = []
                state["screening_rejections"] = {}
                state["phase"] = "enrich"
                save()
            if state["phase"] == "enrich":
                enrich_buffer(store, run, http, remaining, save, runtime)
            if state["phase"] == "assess":
                assessment_limit = assessment_call_limit(settings)
                if prepare is prepare_evidence and assess is assess_evidence:
                    from broader_vids.recommendations.parallel import assess_parallel

                    assess_parallel(
                        store,
                        run,
                        save,
                        remaining,
                        runtime,
                        quality_lookup=cached_quality,
                        visitor_session=http
                        if isinstance(http, PublicHttp)
                        and not youtube_api.official(run)
                        else None,
                    )
                cache = evidence_candidates(
                    store, run, state["shortlist"][state["assessment_index"] :]
                )
                while state["assessment_index"] < len(state["shortlist"]):
                    if remaining() < 5:
                        raise BudgetExhausted(
                            "Recommendation time budget exhausted; assessment cursor is saved."
                        )
                    item = state["shortlist"][state["assessment_index"]]
                    key, observation = item["canonical_id"], None
                    if excluded_creator(item, state.get("creator_rules")):
                        state["evidence"][key] = {
                            "status": "unavailable",
                            "reason": "excluded_creator",
                        }
                        state["assessment_index"] += 1
                        save()
                        continue
                    original = provenance(item, settings["profile"])
                    if original["excluded"]:
                        state["evidence"][key] = {
                            "status": "unavailable",
                            "reason": original["reason"],
                        }
                        state["assessment_index"] += 1
                        save()
                        continue
                    context = assessment_context(item)
                    for previous, saved_context in cache.get(key, ()):
                        if context != saved_context:
                            continue
                        observation = cached_quality(store, previous)
                        if observation:
                            break
                    if not observation and model_call_count(state) >= assessment_limit:
                        raise BudgetExhausted(
                            "Recommendation model-call budget exhausted; no automatic retry or score substitution."
                        )
                    if not observation:
                        bytes_left = settings["max_bytes"] - state["download_bytes"]
                        if bytes_left < 1024 * 1024:
                            raise BudgetExhausted(
                                "Recommendation media-byte budget exhausted."
                            )
                        evidence_id = create_evidence(
                            store,
                            item["url"],
                            use_browser=settings["use_browser"],
                            max_mib=min(128, bytes_left // (1024 * 1024)),
                            max_seconds=min(600, remaining()),
                            originality_context=context,
                            reasoning_effort=settings.get("reasoning_effort"),
                            assessment_model=settings.get("assessment_model"),
                            input_version=settings.get("input_version", 1),
                            **host_options(settings.get("worker_host", "codex")),
                        )
                        if not begin_candidate_attempt(state, key):
                            state["assessment_index"] += 1
                            save()
                            continue
                        state["assessment_jobs"] = {
                            **state.get("assessment_jobs", {}),
                            key: evidence_id,
                        }
                        save()
                        before = store.get(evidence_id)["state"]["resources"][
                            "media_download_bytes"
                        ]
                        try:
                            if remaining() <= 0:
                                raise BudgetExhausted(
                                    "Recommendation time budget exhausted before evidence preparation."
                                )
                            prepared = prepare(
                                store,
                                evidence_id,
                                settings["asr_model"],
                                max_seconds=min(300, remaining()),
                                max_new_bytes=bytes_left,
                            )
                            if (
                                prepared["status"]
                                in {"prepared", "completed", "assessed"}
                                and "augmented" not in prepared["state"]["assessments"]
                            ):
                                if remaining() <= 0:
                                    raise BudgetExhausted(
                                        "Recommendation time budget exhausted before assessment."
                                    )
                                state["model_calls"] += 1
                                save()
                                assess(
                                    store,
                                    evidence_id,
                                    "augmented",
                                    **(
                                        {"usage_owner": run["id"]}
                                        if assess is assess_evidence
                                        else {}
                                    ),
                                    max_seconds=min(180, remaining()),
                                )
                            observation = cached_quality(store, evidence_id)
                        except (EvidencePending, ValueError, OSError) as error:
                            state["issues"].append(
                                {
                                    "canonical_id": key,
                                    "stage": "evidence",
                                    "reason": public_error(error),
                                }
                            )
                        finally:
                            state["download_bytes"] += max(
                                0,
                                store.get(evidence_id)["state"]["resources"][
                                    "media_download_bytes"
                                ]
                                - before,
                            )
                        if not observation:
                            failed = store.get(evidence_id)
                            unscored = unscored_quality(failed)
                            if unscored:
                                state["evidence"][key] = unscored
                                state["assessment_index"] += 1
                                save()
                                continue
                            from broader_vids.evidence.failures import failure_details

                            failure = failed["state"].get("failure") or failure_details(
                                EvidencePending(
                                    failed["reason"],
                                    retryable=failed["state"].get(
                                        "retryable_failure", False
                                    ),
                                ),
                                "evidence",
                            )
                            pending = {
                                "status": "pending",
                                "evidence_run": evidence_id,
                                "reason": failed["reason"],
                                "failure": failure,
                            }
                            state["evidence"][key] = pending
                            record_interruption(run, key, failure)
                            if failure["scope"] != "candidate" or failure[
                                "category"
                            ] in {"cancelled", "budget", "access", "storage"}:
                                raise EvidencePending(
                                    failure["reason"],
                                    scope=failure["scope"],
                                    category=failure["category"],
                                )
                            if retry_candidate(state, key, pending):
                                save()
                                continue
                            null_cards = [
                                a["card"]
                                for a in failed["state"]["assessments"].values()
                                if a["overall_quality"] is None
                            ]
                            reason = (
                                "Quality remains unknown: " + null_cards[-1]["summary"]
                                if null_cards
                                else failed["reason"]
                            )
                            state["evidence"][key] = {
                                "status": "unavailable",
                                "evidence_run": evidence_id,
                                "reason": reason,
                                "failure": failure,
                            }
                            reason = store.get(evidence_id)["reason"].casefold()
                            if any(
                                s in reason
                                for s in (
                                    "http error 412",
                                    "http error 403",
                                    "http error 429",
                                    "captcha",
                                    "sign in to confirm",
                                    "security check",
                                )
                            ):
                                raise EvidencePending(
                                    "Content access requires review; the affected evidence route has stopped."
                                )
                    if observation:
                        state["evidence"][key] = observation
                    if state.get("youtube_blocked", {}).get("video") == key:
                        state.pop("youtube_blocked")
                        if runtime is not None:
                            runtime.youtube_ready.set()
                    state["assessment_index"] += 1
                    save()
            if remaining() <= 0:
                raise BudgetExhausted(
                    "The parent stopped before publication; progress is checkpointed."
                )
            run["elapsed"] = initial_elapsed + time.monotonic() - started
            _publish(
                store,
                run,
                remaining,
                alignment_runner=alignment_runner,
                runtime=runtime,
                save=save,
            )
        except (BudgetExhausted, EvidencePending, AccessPaused) as error:
            from broader_vids.evidence.failures import failure_details

            if (
                (isinstance(error, BudgetExhausted))
                and (error.resource == "http_requests")
                and (state["phase"] == "enrich")
            ):
                error = BudgetExhausted(
                    collection_budget_message(store, run), resource="http_requests"
                )
            elif (
                state["phase"] == "enrich"
                and isinstance(error, BudgetExhausted)
                and error.resource is None
                and remaining(ignore_cancellation=True) > 0
            ):
                error = cancellation_error() or error
            failure = failure_details(error, state["phase"])
            if failure["stage"] == "discovery" and failure["category"] == "cancelled":
                failure["scope"] = "run"
            state.setdefault("first_failure", failure)
            if "recovery" in failure:
                state["recovery"] = failure["recovery"]
            run.update(status="paused", reason=str(error))
            save()
        except KeyboardInterrupt:
            run.update(
                status="paused",
                reason="Interrupted; durable work and pending queue are preserved.",
            )
            save()
        except Exception as error:
            run.update(status="paused", reason=public_error(error))
            save()
            raise
        finally:
            if run["status"] == "paused" and state["phase"] in {"assess", "alignment"}:
                from broader_vids.recommendations.preview import update_preview

                update_preview(store, run)
            run["state"]["active_workers"] = {}
            run["state"].pop("active_attempt", None)
            save()
        return store.get(identifier)


def _validate_current_round(run):
    settings = run["settings"]
    validate_host(settings.get("worker_host", "codex"))
    mapping_policy(settings)
    if (
        settings.get("time_policy_version") != 2
        or settings.get("creator_policy_version") != 1
    ):
        raise ValueError(
            "This recommendation uses unsupported round policies; start a new round."
        )
    if (
        settings.get("rotation_version", 1) not in (1, 2)
        or settings.get("ranking_policy_version", 1) not in SUPPORTED_RANKING_POLICIES
    ):
        raise ValueError(
            "This recommendation uses unsupported exploration or ranking settings; start a new round."
        )
    if settings.get("screening_policy_version") != CURRENT_SCREENING_POLICY:
        raise ValueError(
            "This recommendation uses an unsupported screening policy; start a new round."
        )
    if (
        settings.get("inspection_limit") != DEFAULT_INSPECTION_LIMIT
        or settings.get("collection_policy") != default_collection_policy()
    ):
        raise ValueError(
            "This recommendation uses unsupported screening settings; start a new round."
        )
