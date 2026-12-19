import hashlib
import time

from broader_vids.time_budget import (
    effective_limit,
    validate_optional_limit,
    report_limit,
)

from broader_vids.onboarding import status as onboarding_status
from broader_vids.worker_context import host_options, validate_host
from broader_vids.preferences import platform_lock
from broader_vids.preflight import preflight, charge_elapsed


PLATFORM_ORDER = ("youtube", "bilibili")


def startup_lock(platform):
    return hashlib.sha256(f"recommendation-startup:{platform}".encode()).hexdigest()[
        :32
    ]


def busy_report(platform):
    return {
        "status": "blocked",
        "platform": platform,
        "checks": {
            "active_run": {
                "status": "busy",
                "remedy": "Wait for the active recommendation operation. Do not remove its lock.",
            }
        },
        "elapsed_seconds": 0,
    }


def startup_platforms(store, args):
    if args.command == "recommend":
        platform = args.platform or onboarding_status(store.root)["default_platform"]
        if platform == "both":
            return PLATFORM_ORDER
        return (platform,) if platform in PLATFORM_ORDER else ()
    if args.command != "continue":
        return ()
    run = store.get(args.run_id)
    kind = run["settings"].get("kind")
    if kind == "recommendation_batch":
        return PLATFORM_ORDER
    if kind == "recommendation" and run["platform"] in PLATFORM_ORDER:
        return (run["platform"],)
    return ()


def reserve_startup(store, args, stack):
    platforms = startup_platforms(store, args)
    selected = set(platforms)
    try:
        for platform in PLATFORM_ORDER:
            if platform in selected:
                stack.enter_context(store.lease(startup_lock(platform)))
    except ValueError:
        report_platform = (
            "both" if selected == set(PLATFORM_ORDER) else next(iter(selected))
        )
        return busy_report(report_platform)
    return None


def prepare_recommendation(store, args):
    resume = args.command == "continue"
    run = store.get(args.run_id) if resume else None
    request_limit = getattr(args, "max_requests", None) if resume else None
    if resume and run["settings"].get("kind") not in {
        "recommendation",
        "recommendation_batch",
    }:
        if request_limit is not None:
            raise ValueError(
                "A request-limit increase requires a recommendation run or batch."
            )
        return None
    if request_limit is not None:
        from broader_vids.recommendations.budgets import validate_request_limit

        validate_request_limit(request_limit)
    if resume and run["settings"].get("batch_id"):
        raise ValueError(
            f"Continue batch {run['settings']['batch_id']} to preserve its shared budget."
        )
    terminal = resume and run["status"] in {"completed", "partial"}
    if (
        resume
        and run["settings"].get("kind") == "recommendation_batch"
        and not terminal
    ):
        from broader_vids.recommendations.batch import batch_published_status

        terminal = batch_published_status(store, run) is not None
    if terminal:
        if request_limit is not None:
            raise ValueError("The recommendation run is complete; start a new round.")
        return None
    if resume:
        if run["settings"]["kind"] == "recommendation_batch":
            from broader_vids.recommendations.batch import _validate_current_batch

            _validate_current_batch(store, run)
        else:
            from broader_vids.recommendations.service import _validate_current_round

            _validate_current_round(run)
    platform = (
        run["platform"]
        if resume
        else args.platform or onboarding_status(store.root)["default_platform"]
    )
    settings = run["settings"] if resume else {}
    host = validate_host(
        settings.get("worker_host", "codex")
        if resume
        else getattr(args, "host", "codex")
    )
    if resume and settings["kind"] == "recommendation_batch":
        children = run["state"].get("children", {})
        if set(children) != {"youtube", "bilibili"}:
            raise ValueError("The batch has incomplete child membership.")
        saved_children = {
            platform: store.get(child) for platform, child in children.items()
        }
        if len(set(children.values())) != 2 or any(
            child["platform"] != platform
            or child["settings"].get("batch_id") != run["id"]
            or child["settings"].get("kind") != "recommendation"
            for platform, child in saved_children.items()
        ):
            raise ValueError("The batch does not own both platform checkpoints.")
        pairs = {
            (
                child["settings"].get("assessment_model"),
                child["settings"].get("reasoning_effort"),
                child["settings"].get("worker_host", "codex"),
            )
            for child in saved_children.values()
        }
        if len(pairs) != 1:
            raise ValueError("The batch has inconsistent saved model settings.")
        model, effort, child_host = pairs.pop()
        if child_host != host:
            raise ValueError("The batch has inconsistent saved AI hosts.")
        asr = any(
            child["settings"].get("asr_model") for child in saved_children.values()
        )
    else:
        model = settings.get("assessment_model") if resume else args.model
        effort = settings.get("reasoning_effort") if resume else args.effort
        asr = settings.get("asr_model") if resume else args.asr_model
    if not resume:
        validate_optional_limit(args.max_seconds)
    limit = (
        effective_limit(settings) - run["elapsed"]
        if resume
        else effective_limit({"max_seconds": args.max_seconds})
    )
    locks = [
        platform_lock(p)
        for p in (("youtube", "bilibili") if platform == "both" else (platform,))
        if p
    ]
    if resume:
        locks += [run["id"], *run["state"].get("children", {}).values()]
    if any((store.root / f"{identifier}.lock").exists() for identifier in locks):
        return busy_report(platform)
    if resume:
        from broader_vids.recommendations.timing import recover_elapsed

        recover_elapsed(run)
        limit = effective_limit(settings) - run["elapsed"]
        if model is None or effort is None:
            return {
                "status": "blocked",
                "platform": platform,
                "checks": {
                    "model_settings": {
                        "status": "unverified",
                        "remedy": "This checkpoint has incomplete saved model settings. Use a compatible release or start a new round. Current chat settings cannot replace the saved pair.",
                    }
                },
                "elapsed_seconds": 0,
            }
    from broader_vids.youtube_api import official

    need_key = True
    if resume and platform in ("youtube", "both"):
        child = saved_children["youtube"] if platform == "both" else run
        state = child["state"]
        need_key = official(child) and (
            state.get("phase") == "discovery"
            or (state.get("phase") == "enrich" and "shortlist_relevance" not in state)
        )
    report = preflight(
        store,
        platform,
        model=model,
        effort=effort,
        asr=bool(asr),
        require_setup=not resume,
        require_youtube_key=need_key,
        check_feedback=not resume,
        allow_missing_feedback=getattr(args, "allow_missing_feedback", False),
        max_seconds=report_limit({"max_seconds": limit}),
        **host_options(host),
    )
    if report["status"] == "ready":
        from broader_vids.evidence.updates import check_downloader

        started = time.monotonic()
        update = check_downloader(store.root, limit - report["elapsed_seconds"])
        if update is not None:
            report["downloader"] = update
            report["elapsed_seconds"] += time.monotonic() - started
    if resume:
        charge_elapsed(store, run["id"], report["elapsed_seconds"])
        if report["status"] == "ready" and request_limit is not None:
            from broader_vids.recommendations.budgets import increase_request_limit

            report["request_limit_changes"] = increase_request_limit(
                store, run["id"], request_limit
            )
    if report["status"] == "ready" and not resume:
        if report["elapsed_seconds"] >= limit:
            report.update(
                status="blocked",
                next_action="Preflight consumed the selected time allowance. Request a larger allowance.",
            )
            return report
        args.platform = report["platform"]
        args.model, args.effort = report["model"], report["effort"]
        if args.platform in {"bilibili", "both"}:
            args.use_browser = True
        args.preflight_seconds = report["elapsed_seconds"]
    return report
