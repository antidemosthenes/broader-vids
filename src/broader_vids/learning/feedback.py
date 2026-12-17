import json

from broader_vids.exploration.domains import normalized
from broader_vids.preferences import (
    canonical_identity,
    ProfileConflict,
    current_recommendation_id,
    video_states,
    video_payload,
)
from broader_vids.storage import utc_now
from broader_vids.learning.topic_labels import readable_labels, label_problem


CHOICES = {
    "topic_interest": ("low", "medium", "high"),
    "domain_interest": ("low", "medium", "high"),
    "quality_level": ("low", "medium", "high"),
    "depth": ("deeper", "suitable", "lighter"),
}
LEVELS = ("unknown", "introductory", "intermediate", "advanced")


def superseded_channels(rows):
    result = {}
    for row in rows:
        channels = result.setdefault(row["id"], set())
        channels.update(
            ("quality",)
            if row["dimension"] == "quality_level"
            else ("interest", "overall")
        )
    return result


def details(store, identifiers=None):
    if identifiers == []:
        return {}
    query, args = "SELECT * FROM feedback_details", []
    if identifiers is not None:
        query += " WHERE canonical_id IN (" + ",".join("?" for _ in identifiers) + ")"
        args = identifiers
    result = {}
    for row in store.db.execute(query, args):
        value = json.loads(row["payload"])
        result.setdefault(row["canonical_id"], {})[row["dimension"]] = {
            k: v for k, v in value.items() if k not in {"features", "example_summary"}
        }
    for ratings in result.values():
        if "topic_interest" in ratings and "depth" in ratings:
            ratings["depth"]["target"] = ratings["topic_interest"]["target"]
    return result


def restore_cleared_topics(store, contexts, structured):
    keys = [
        key
        for key, context in contexts.items()
        if context.get("mapped_topic")
        and "topic_interest" not in structured.get(key, {})
    ]
    if keys:
        for (key,) in store.db.execute(
            """SELECT k.value FROM json_each(?) AS k WHERE (
                SELECT json_extract(payload,'$.value') FROM user_actions
                WHERE canonical_id=k.value AND action='feedback'
                AND json_extract(payload,'$.kind')='topic_interest'
                ORDER BY id DESC LIMIT 1)='clear'""",
            (json.dumps(keys),),
        ):
            contexts[key]["mapped_topic"] = None


def context_from_features(features):
    return {
        "mapped_topic": features.get("mapped_topic"),
        "topics": readable_labels(features.get("content_topics", []), 3),
        "domains": readable_labels(features.get("content_domains", []), 4),
        "audience_level": features.get("audience_level") or "unknown",
        "audience_assessment": features.get("audience_assessment"),
        "topic_source": features.get("topic_source", "unlabeled"),
        "topic_labels_are_suggestions": True,
    }


def mark_reviewed_watched(store, identifier, *, displayed=False):
    store.db.execute(
        """UPDATE video_state SET watched=1, updated_at=?
        WHERE canonical_id=? AND (recommended=1 OR ?) AND watched=0
        AND (SELECT COUNT(*) FROM feedback_details WHERE canonical_id=?)=4
        AND COALESCE((SELECT action FROM user_actions WHERE canonical_id=?
            AND action IN ('watched','unwatched') ORDER BY id DESC LIMIT 1),'') != 'unwatched'""",
        (utc_now(), identifier, int(displayed), identifier, identifier),
    )


def reconcile_current_reviews(store):
    name = "reviewed_watched_v1"
    table_exists = store.db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='dashboard_migrations'"
    ).fetchone()
    if (
        table_exists
        and store.db.execute(
            "SELECT 1 FROM dashboard_migrations WHERE name=?", (name,)
        ).fetchone()
    ):
        return
    with store.db:
        store.db.execute("BEGIN IMMEDIATE")
        store.db.execute(
            "CREATE TABLE IF NOT EXISTS dashboard_migrations (name TEXT PRIMARY KEY)"
        )
        if store.db.execute(
            "SELECT 1 FROM dashboard_migrations WHERE name=?", (name,)
        ).fetchone():
            return
        for platform in ("youtube", "bilibili"):
            run_id = current_recommendation_id(store, platform)
            if not run_id:
                continue
            rows = store.db.execute(
                """SELECT json_extract(item.value,'$.canonical_id')
                FROM runs r, json_each(r.state, CASE
                    WHEN COALESCE(json_array_length(r.state,'$.selected'),0)>0
                    THEN '$.selected' ELSE '$.preview' END) item WHERE r.id=?""",
                (run_id,),
            ).fetchall()
            for row in rows:
                if row[0]:
                    mark_reviewed_watched(store, row[0], displayed=True)
        store.db.execute("INSERT INTO dashboard_migrations VALUES(?)", (name,))


def save_detail(
    store,
    identifier,
    dimension,
    value,
    *,
    target="",
    level=None,
    fit_model=True,
    correction=False,
    expected_topic=None,
):
    infer_level = level is None
    if infer_level:
        level = "unknown"
    identity = canonical_identity(identifier)
    if (
        not isinstance(dimension, str)
        or dimension not in CHOICES
        or not isinstance(value, str)
        or value not in (*CHOICES[dimension], "clear")
        or not isinstance(target, str)
        or len(target) > 120
        or not isinstance(level, str)
        or level not in LEVELS
    ):
        raise ValueError(
            "Supply a supported feedback dimension, choice, level and bounded text."
        )
    if type(correction) is not bool or (correction and dimension != "topic_interest"):
        raise ValueError("Only a specific topic can be a classification correction.")
    if correction and value != "clear" and label_problem(target):
        raise ValueError("Use a short topic name without links or instructions.")
    target = normalized(target)
    if value != "clear" and dimension != "quality_level" and not target:
        raise ValueError(
            "Choose or enter the specific topic or broad subject this feedback concerns."
        )
    if dimension == "quality_level":
        target = ""
    from broader_vids.learning.service import capture_rating, refresh_after_feedback

    key = identity["canonical_id"]
    item = video_payload(store, key)
    features = None
    if value != "clear":
        features = capture_rating(store, key, item=item)
    elif dimension == "topic_interest":
        topics = (item.get("quality_evidence") or {}).get("topics")
        features = capture_rating(
            store, key, item={**item, "quality_evidence": {"topics": topics}}
        )
    original = (features or {}).get("content_topics") or []
    if dimension == "topic_interest" and value == "clear":
        target = normalized(original[0]) if original else ""
    if (
        correction
        and value != "clear"
        and (not original or target in {normalized(x) for x in original})
    ):
        raise ValueError(
            "Confirm only a new topic that differs from the AI suggestions."
        )
    if dimension == "depth" and infer_level and features:
        inferred = features.get("audience_level")
        level = inferred if inferred in LEVELS else "unknown"
    if features and value != "clear" and dimension in {"topic_interest", "depth"}:
        features = {
            **features,
            "topics": sorted(set(features.get("topics", [])) | {target}),
        }
    if features and dimension == "domain_interest":
        features = {
            **features,
            "domains": sorted(set(features.get("domains", [])) | {target}),
        }
    if features and dimension == "depth":
        features = {**features, "audience_level": level}
    payload = {"value": value, "target": target, "level": level}
    if dimension == "topic_interest" and correction and value != "clear":
        payload["correction"] = True
        payload["example_summary"] = str(
            (item.get("quality_evidence") or {}).get("summary") or ""
        )[:180]
    if dimension == "depth":
        payload["level_source"] = (
            "user" if not infer_level else "ai" if level != "unknown" else "pending"
        )
    if features and value != "clear":
        payload["features"] = features
    item_payload = json.dumps(item)
    with store.db:
        store.db.execute("BEGIN IMMEDIATE")
        if dimension in ("topic_interest", "depth"):
            active = details(store, [key]).get(key, {})
            shared = active.get("topic_interest") or active.get("depth") or {}
            if expected_topic is not None and expected_topic != shared.get(
                "target", ""
            ):
                raise ProfileConflict(
                    "The topic changed. Check the current topic and retry."
                )
            if (
                correction
                and value != "clear"
                and target == features.get("mapped_topic")
                and not (shared.get("correction") and shared["target"] == target)
            ):
                raise ValueError("Choose a label different from the suggested topic.")
            other = "depth" if dimension == "topic_interest" else "topic_interest"
            if other in active and (dimension == "topic_interest" or value != "clear"):
                if not target:
                    raise ValueError(
                        "No AI topic is available. Clear Depth first or save a replacement topic."
                    )
                store.db.execute(
                    """UPDATE feedback_details SET payload=json_remove(
                    json_set(payload,'$.target',?), '$.correction','$.example_summary')
                    WHERE canonical_id=? AND dimension=? AND json_extract(payload,'$.target')<>?""",
                    (target, key, other, target),
                )
        store.db.execute(
            "INSERT OR IGNORE INTO video_state VALUES(?,?,?,0,0,0,?)",
            (
                key,
                identity["platform"],
                item_payload,
                utc_now(),
            ),
        )
        cursor = store.db.execute(
            "INSERT INTO user_actions(canonical_id,created_at,action,payload) VALUES(?,?,?,?)",
            (key, utc_now(), "feedback", json.dumps({"kind": dimension, **payload})),
        )
        if (
            dimension in {"topic_interest", "depth"}
            and target
            and (
                value != "clear"
                or (dimension == "topic_interest" and "depth" in active)
            )
        ):
            store.db.execute(
                "INSERT OR IGNORE INTO feedback_scopes VALUES(?,?)",
                (
                    target,
                    json.dumps(
                        {
                            "domains": features.get("domains", []),
                            "source_action": cursor.lastrowid,
                        }
                    ),
                ),
            )
        if value == "clear":
            store.db.execute(
                "DELETE FROM feedback_details WHERE canonical_id=? AND dimension=?",
                (key, dimension),
            )
        else:
            store.db.execute(
                "INSERT INTO feedback_details VALUES(?,?,?,?) ON CONFLICT(canonical_id,dimension) DO UPDATE SET action_id=excluded.action_id,payload=excluded.payload",
                (key, dimension, cursor.lastrowid, json.dumps(payload)),
            )
        if value != "clear" and store.db.execute(
            "SELECT COUNT(*) FROM feedback_details WHERE canonical_id=?", (key,)
        ).fetchone()[0] == len(CHOICES):
            mark_reviewed_watched(store, key)
            state = store.db.execute(
                "SELECT watched, recommended FROM video_state WHERE canonical_id=?",
                (key,),
            ).fetchone()
            if not state["watched"] and not state["recommended"]:
                current_id = current_recommendation_id(store, identity["platform"])
                displayed = bool(
                    current_id
                    and store.db.execute(
                        """SELECT 1 FROM runs r, json_each(r.state, CASE
                            WHEN COALESCE(json_array_length(r.state,'$.selected'),0)>0
                            THEN '$.selected' ELSE '$.preview' END) item
                        WHERE r.id=? AND json_extract(item.value,'$.canonical_id')=? LIMIT 1""",
                        (current_id, key),
                    ).fetchone()
                )
                if displayed:
                    mark_reviewed_watched(store, key, displayed=True)
    refresh_after_feedback(store, fit_model=fit_model)
    saved = details(store, [key])
    return {
        "ratings": video_states(store, identifiers=[key])[key]["ratings"],
        "details": saved.get(key, {}),
    }
