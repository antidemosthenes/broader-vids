from broader_vids.evidence.media import MAX_VIDEO_RETRIES, content_status
from broader_vids.identity import YOUTUBE_ID
from broader_vids.evidence.failures import terminal_media_failure


def begin_candidate_attempt(state, key):
    counts = state.setdefault("candidate_attempt_counts", {})
    used = counts.get(key, state.get("candidate_retry_counts", {}).get(key, -1) + 1)
    if used >= 1 + MAX_VIDEO_RETRIES:
        observation = state["evidence"].setdefault(key, {})
        observation.setdefault("reason", "The candidate retry allowance is exhausted.")
        observation.setdefault(
            "failure",
            {
                "stage": "worker",
                "scope": "candidate",
                "category": "attempt_limit",
                "reason": observation["reason"],
            },
        )
        observation["status"] = "unavailable"
        observation["failure"]["retryable"] = False
        return False
    counts[key] = used + 1
    state.setdefault("candidate_retry_counts", {})[key] = used
    return True


def retry_candidate(state, key, observation):
    failure = observation["failure"]
    if failure["scope"] != "candidate" or failure["category"] in {
        "cancelled",
        "budget",
        "access",
        "storage",
    }:
        return False
    used = state.get("candidate_attempt_counts", {}).get(
        key, state.get("candidate_retry_counts", {}).get(key, 0) + 1
    )
    if (
        terminal_media_failure(failure)
        or not failure.get("retryable", True)
        or used >= 1 + MAX_VIDEO_RETRIES
    ):
        observation["status"] = "unavailable"
        failure["retryable"] = False
        return False
    return True


def record_interruption(run, key, failure):
    state = run["state"]
    challenged = (
        run["platform"] == "youtube"
        and failure["category"] == "access"
        and failure["stage"] in {"metadata", "captions", "download"}
    )
    if failure["category"] != "cancelled" and not challenged:
        return False
    if challenged and not state.get("recovery"):
        _record_challenge(state, key, failure)

    counts = state.get("candidate_attempt_counts", {})
    if key in counts:
        counts[key] = max(0, counts[key] - 1)
        state.setdefault("candidate_retry_counts", {})[key] = max(0, counts[key] - 1)
    return challenged


def _record_challenge(state, key, failure):
    count = state.get("youtube_challenges", 0) + 1
    state["youtube_challenges"] = count
    state["youtube_blocked"] = {"video": key, "stage": failure["stage"]}
    message = "Check the video for access restrictions before continuing."
    status = content_status(failure["reason"])
    if "not a bot" in failure["reason"].casefold():
        wait = "longer" if count > 1 else "a few minutes"
        message = f"Wait {wait} before continuing. Browser review is optional."
    elif status == 403:
        message = "YouTube denied access (HTTP 403). Check whether the video plays in your browser."
    state["recovery"] = {
        "action": "review_youtube_access",
        "url": "https://www.youtube.com/watch?v=" + key.split(":", 1)[-1],
        "stage": "evidence_" + failure["stage"],
        "challenges": count,
        "message": message + " Browser sign-in does not transfer to the worker.",
    }


def browser_review(run):
    state = run["state"]
    recovery = state.get("recovery") or {}
    blocked = state.get("youtube_blocked") or {}
    stages = {
        "metadata": "stream resolution",
        "captions": "caption retrieval",
        "download": "video download",
    }
    stage = blocked.get("stage")
    key = blocked.get("video", "")
    if (
        run["platform"] != "youtube"
        or run["settings"].get("kind") != "recommendation"
        or run["status"] != "paused"
        or state.get("phase") != "assess"
        or recovery.get("action") != "review_youtube_access"
        or stage not in stages
        or recovery.get("stage") != "evidence_" + stage
        or not isinstance(key, str)
        or not key.startswith("youtube:")
        or not YOUTUBE_ID.fullmatch(key[8:])
    ):
        return None
    url = "https://www.youtube.com/watch?v=" + key[8:]
    if recovery.get("url") != url:
        return None
    return {
        "run_id": run["settings"].get("batch_id") or run["id"],
        "video_id": key[8:],
        "url": url,
        "stage": stages[stage],
        "question": "Can you play the video in your browser? Choose Resume to retry the saved round.",
        "choices": [
            "I can play the video — resume",
            "Still checking",
            "Having trouble",
        ],
    }


def open_browser_review(store, identifier, video_id):
    import webbrowser

    run = store.get(identifier)
    if run["settings"].get("kind") == "recommendation_batch":
        if (
            run["status"] != "paused"
            or (run["state"].get("stop_cause") or {}).get("platform") != "youtube"
        ):
            raise ValueError("The combined round is not paused for YouTube access.")
        run = store.get(run["state"]["children"]["youtube"])
    review = browser_review(run)
    if not review or review["run_id"] != identifier or review["video_id"] != video_id:
        raise ValueError(
            "No matching YouTube access pause. Check the current round report."
        )
    try:
        opened = webbrowser.open(review["url"], new=2)
    except (OSError, webbrowser.Error):
        opened = False
    return {**review, "browser_opened": opened}
