from broader_vids.evidence.media import MAX_VIDEO_RETRIES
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
    if "not a bot" in failure["reason"].casefold():
        wait = "longer" if count > 1 else "a few minutes"
        message = f"Wait {wait} before continuing. Browser review is optional."
    state["recovery"] = {
        "action": "review_youtube_access",
        "url": "https://www.youtube.com/watch?v=" + key.split(":", 1)[-1],
        "stage": "evidence_" + failure["stage"],
        "challenges": count,
        "message": message + " Browser sign-in does not transfer to the worker.",
    }
