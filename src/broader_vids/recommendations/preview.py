import time

from broader_vids.creators import excluded
from broader_vids.evidence.media import public_error
from broader_vids.learning.inference import work_scope
from broader_vids.learning.service import ensure_model
from broader_vids.recommendations.learning_snapshot import round_learning
from broader_vids.preferences import interests_match, screening_states
from broader_vids.recommendations.quality import cached_quality
from broader_vids.recommendations.ranking import rank_slate, recent_creators
from broader_vids.recommendations.relevance import (
    ADAPTIVE_RANKING_POLICY,
    recent_destinations,
)
from broader_vids.storage import utc_now


def update_preview(store, run, seconds=5):
    state, settings = run["state"], run["settings"]
    state["preview"] = []
    state["preview_generated_at"] = utc_now()
    deadline = time.monotonic() + seconds

    def check():
        if time.monotonic() >= deadline:
            raise ValueError("The provisional preview time allowance expired.")

    try:
        with work_scope(check):
            if not interests_match(store, settings["profile"]):
                raise ValueError("Interests changed after this round began.")
            observations = {}
            for key, record in state["evidence"].items():
                check()
                if record.get("quality") is not None:
                    verified = cached_quality(store, record["evidence_run"])
                    if verified and verified.get("canonical_id", key) == key:
                        observations[key] = verified
            if not observations:
                return
            states = screening_states(
                store, run["platform"], (i["canonical_id"] for i in state["shortlist"])
            )
            items = [
                i
                for i in state["shortlist"]
                if not states.get(i["canonical_id"], {}).get("watched")
                and not states.get(i["canonical_id"], {}).get("dismissed")
                and not excluded(i, state.get("creator_rules"))
            ]
            from broader_vids.learning.alignment import aligned_items

            items = aligned_items(run, items)
            learning = round_learning(store, run)
            if learning is None:
                learning = ensure_model(store)
            state["preview"] = rank_slate(
                items,
                observations,
                settings["profile"],
                settings["weights"],
                recent=recent_creators(store, run["platform"])
                if settings.get("ranking_policy_version", 1) >= ADAPTIVE_RANKING_POLICY
                else None,
                learning=learning,
                creator_rules=state.get("creator_rules"),
                policy_version=settings.get("screening_policy_version", 2),
                ranking_policy_version=settings.get("ranking_policy_version", 1),
                previous_destinations=recent_destinations(run),
            )
            state["preview_learning_snapshot"] = learning["id"]
            state.pop("preview_error", None)
    except Exception as error:
        state["preview_error"] = public_error(error)
