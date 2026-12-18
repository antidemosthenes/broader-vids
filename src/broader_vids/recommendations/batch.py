from broader_vids.worker_context import (
    resolve_worker_settings,
    host_options,
    host_snapshot,
    validate_host,
)
from broader_vids.time_budget import (
    effective_limit,
    validate_optional_limit,
    report_limit,
)
from broader_vids.recommendations.budgets import DEFAULT_METADATA_REQUESTS
from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import time
import json

from broader_vids.learning.feedback import reconcile_current_reviews
from broader_vids.evidence.service import atomic_json
from broader_vids.recommendations.parallel import Runtime
from broader_vids.recommendations.service import (
    create_recommendation,
    execute_recommendation,
    _validate_current_round,
)
from broader_vids.recommendations.reports import (
    recommendation_report,
    save_recommendation_report,
    write_recommendation_report,
)
from broader_vids import notifications
from broader_vids.storage import Store
from broader_vids.recommendations.timing import recover_elapsed, start_attempt
from broader_vids.recommendations.timing import live_elapsed


def create_batch(
    store,
    *,
    use_browser=False,
    max_seconds=None,
    max_requests=DEFAULT_METADATA_REQUESTS,
    max_assessments=52,
    max_mib=1024,
    asr_model=None,
    workers=4,
    reasoning_effort=None,
    discovery_runs=None,
    assessment_model=None,
    host="codex",
):
    assessment_model, reasoning_effort = resolve_worker_settings(
        assessment_model, reasoning_effort, **host_options(host)
    )
    validate_optional_limit(max_seconds)
    if type(workers) is not int or not 1 <= workers <= 4:
        raise ValueError("Use one to four shared model workers.")
    reconcile_current_reviews(store)
    with store.db:
        store.db.execute("BEGIN IMMEDIATE")
        identifier = store.create(
            "both",
            {
                "kind": "recommendation_batch",
                **host_snapshot(host),
                "max_seconds": max_seconds,
                "time_policy_version": 2,
                "workers": workers,
                "assessment_model": assessment_model,
                "reasoning_effort": reasoning_effort,
            },
            {"children": {}, "results": {}},
            commit=False,
        )
        children = {}
        for platform in ("youtube", "bilibili"):
            children[platform] = create_recommendation(
                store,
                platform,
                (discovery_runs or {}).get(platform),
                use_browser and platform == "bilibili",
                max_seconds,
                max_requests,
                max_assessments,
                max_mib,
                asr_model,
                workers,
                reasoning_effort,
                commit=False,
                batch_id=identifier,
                assessment_model=assessment_model,
                **host_options(host),
            )
        store.db.execute(
            "UPDATE runs SET state=? WHERE id=?",
            (json.dumps({"children": children, "results": {}}), identifier),
        )
    return identifier


def _published_status(statuses):
    statuses = tuple(statuses)
    if len(statuses) == 2 and all(
        value in ("completed", "partial") for value in statuses
    ):
        return "partial" if "partial" in statuses else "completed"
    return None


def batch_published_status(store, run):
    if run["status"] in {"completed", "partial"}:
        return run["status"]
    children = list(run["state"].get("children", {}).values())
    if len(children) != 2:
        return None
    return _published_status(
        row[0]
        for row in store.db.execute(
            "SELECT status FROM runs WHERE id IN (?,?)", children
        )
    )


def _publication_reason(status):
    return (
        "Both ten-video lists completed."
        if status == "completed"
        else "Both platforms finished. At least one platform published a partial result."
    )


def execute_batch(store, identifier, runner=execute_recommendation, *, progress=None):
    _validate_current_batch(store, store.get(identifier))
    reconcile_current_reviews(store)
    with ExitStack() as recovered, store.lease(identifier):
        run = store.get(identifier)
        _validate_current_batch(store, run)
        if run["settings"].get("kind") != "recommendation_batch":
            raise ValueError("Not a two-platform recommendation batch.")
        recover_elapsed(run)
        children = run["state"].get("children", {})
        if set(children) != {"youtube", "bilibili"} or len(set(children.values())) != 2:
            raise ValueError(
                "The batch has incomplete or duplicated child membership; start a new batch."
            )
        saved_children = {p: store.get(child) for p, child in children.items()}
        for platform, saved in saved_children.items():
            if (
                saved["platform"] != platform
                or saved["settings"].get("kind") != "recommendation"
                or saved["settings"].get("batch_id") != identifier
            ):
                raise ValueError(
                    "The batch does not own both platform checkpoints; start a new batch."
                )
        published = _published_status(
            child["status"] for child in saved_children.values()
        )
        if published:
            if run["status"] != published:
                run["state"].pop("stop_cause", None)
                run["state"]["results"] = {
                    p: {
                        "run_id": child["id"],
                        "status": child["status"],
                        "reason": child["reason"],
                    }
                    for p, child in saved_children.items()
                }
                run.update(
                    status=published,
                    reason=_publication_reason(published),
                )
            for child in children.values():
                recovered.callback(
                    notifications.deliver_after_publication, store, child
                )
            store.save(run)
            return run
        started, prior = time.monotonic(), run["elapsed"]
        runtime = None

        def remaining():
            return (
                effective_limit(run["settings"]) - prior - (time.monotonic() - started)
            )

        def save():
            if (
                runtime is not None
                and runtime.stop_cause is not None
                and run["status"] not in {"completed", "partial"}
            ):
                cause = runtime.stop_cause
                run["state"]["stop_cause"] = cause
                name = {"youtube": "YouTube", "bilibili": "Bilibili"}[cause["platform"]]
                run.update(
                    status="paused",
                    reason=f"Round stopped: {name} paused during {cause['phase']}. {cause['reason']}",
                )
            run["elapsed"] = prior + time.monotonic() - started
            store.save(run)

        if remaining() <= 20:
            run.update(
                status="paused",
                reason="The requested batch time allowance is exhausted; progress is preserved.",
            )
            save()
            return run
        runtime = Runtime(models=run["settings"]["workers"])

        youtube = saved_children["youtube"]
        if (
            youtube["state"].get("youtube_blocked")
            and youtube["state"].get("phase") == "assess"
        ):
            runtime.youtube_ready.clear()

        def platform_work(platform, child):
            if platform == "bilibili":
                while not runtime.youtube_ready.wait(0.1):
                    if runtime.cancelled.is_set():
                        return platform, {
                            "run_id": child,
                            "status": "paused",
                            "reason": "Waiting for YouTube access.",
                        }
            local = Store(store.root)
            try:
                result = runner(
                    local,
                    child,
                    max_seconds=report_limit(
                        {"max_seconds": max(0.01, remaining() - 20)}
                    ),
                    runtime=runtime,
                    batch_id=identifier,
                )
                if result["status"] == "paused":
                    runtime.stop(
                        platform, result["state"].get("phase"), result["reason"]
                    )
                write_recommendation_report(local, child)
                return platform, {
                    "run_id": child,
                    "status": result["status"],
                    "reason": result["reason"],
                }
            except Exception as error:
                from broader_vids.evidence.media import public_error

                runtime.stop(
                    platform,
                    local.get(child)["state"].get("phase"),
                    public_error(error),
                )
                raise
            finally:
                if platform == "youtube" and not runtime.cancelled.is_set():
                    runtime.youtube_ready.set()
                local.close()

        run["state"].pop("stop_cause", None)
        run.update(
            status="running",
            reason="Both platforms share bounded local/model workers.",
        )
        start_attempt(run)
        save()
        interruption = None
        with ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="broader-vids-platform"
        ) as executor:
            futures = {}
            try:
                for p, child in children.items():
                    futures[executor.submit(platform_work, p, child)] = p
                last_progress = 0
                while futures:
                    done, _ = wait(futures, timeout=1, return_when=FIRST_COMPLETED)
                    for future in done:
                        platform = futures.pop(future)
                        try:
                            _, result = future.result()
                        except Exception as error:
                            from broader_vids.evidence.media import public_error

                            runtime.stop(
                                platform,
                                store.get(children[platform])["state"].get("phase"),
                                public_error(error),
                            )
                            result = {
                                "run_id": children[platform],
                                "status": "paused",
                                "reason": public_error(error),
                            }
                        run["state"]["results"][platform] = result
                    save()
                    if progress is not None and time.monotonic() - last_progress >= 5:
                        progress(
                            {
                                "elapsed_seconds": round(run["elapsed"], 1),
                                "platforms": {
                                    p: {
                                        "phase": child["state"].get("phase"),
                                        "status": child["status"],
                                        "assessed": sum(
                                            v.get("quality") is not None
                                            for v in child["state"]
                                            .get("evidence", {})
                                            .values()
                                        ),
                                    }
                                    for p, rid in children.items()
                                    for child in [store.get(rid)]
                                },
                            }
                        )
                        last_progress = time.monotonic()
            except BaseException as error:
                runtime.hard_stop.set()
                runtime.cancelled.set()
                run.update(
                    status="paused",
                    reason="Interrupted; owned workers are being stopped and checkpoints are preserved.",
                )
                save()
                interruption = error
        if interruption is not None:
            run["state"].pop("active_attempt", None)
            save()
            raise interruption
        published = _published_status(
            r["status"] for r in run["state"]["results"].values()
        )
        if published:
            run["state"].pop("stop_cause", None)
        run.update(
            status=published or "paused",
            reason=_publication_reason(published)
            if published
            else "At least one platform has unfinished work.",
        )
        run["state"].pop("active_attempt", None)
        save()
        return run


def batch_report(store, identifier):
    run = store.get(identifier)
    root = store.root / "recommendations" / identifier
    root.mkdir(parents=True, exist_ok=True)
    platforms = {
        p: recommendation_report(store, child)
        for p, child in run["state"]["children"].items()
    }
    published = _published_status(result["status"] for result in platforms.values())
    elapsed = live_elapsed(run)
    shared_time = report_limit(run["settings"])
    remaining = None if shared_time is None else max(0, shared_time - elapsed)
    report = {
        "run_id": identifier,
        "status": published or run["status"],
        "reason": _publication_reason(published) if published else run["reason"],
        "stop_cause": None if published else run["state"].get("stop_cause"),
        "elapsed_seconds": elapsed,
        "shared_max_seconds": shared_time,
        "shared_remaining_seconds": remaining,
        "platforms": platforms,
    }
    atomic_json(root / "report.json", report)
    for result in platforms.values():
        save_recommendation_report(store, result)
    sections = [report["reason"]]
    if report["status"] == "paused":
        sections.append(
            "The batch has no shared time limit."
            if remaining is None
            else f"{remaining:.1f} seconds remain in the shared time allowance."
        )
    sections.extend(
        (store.root / "recommendations" / child / "digest.md").read_text(
            encoding="utf-8"
        )
        for child in run["state"]["children"].values()
    )
    (root / "digest.md").write_text("\n\n".join(sections), encoding="utf-8")
    return report, root / "report.json"


def _validate_current_batch(store, run):
    host = validate_host(run["settings"].get("worker_host", "codex"))
    if run["settings"].get("time_policy_version") != 2:
        raise ValueError(
            "This batch uses an unsupported time policy; start a new round."
        )
    for child in run["state"].get("children", {}).values():
        saved = store.get(child)
        _validate_current_round(saved)
        if saved["settings"].get("worker_host", "codex") != host:
            raise ValueError("The batch has inconsistent saved AI hosts.")
