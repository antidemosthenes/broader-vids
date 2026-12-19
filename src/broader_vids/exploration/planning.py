import hashlib
import json
import random
import subprocess
import time

from broader_vids.discovery.languages import QueryLanguageError
from broader_vids.evidence.assessment import run_codex
from broader_vids.evidence.failures import failure_details
from broader_vids.evidence.media import EvidencePending
from broader_vids.exploration.domains import (
    is_related,
    normalized,
    nodes,
    put_node,
    seed_interests,
    select_existing,
)
from broader_vids.exploration.proposals import (
    proposal_prompt,
    proposal_schema,
    validate_response,
)
from broader_vids.http import BudgetExhausted
from broader_vids.preferences import interests_match
from broader_vids.storage import utc_now


POLICY_ID = hashlib.sha256(b"broader-vids-hierarchical-exploration-v1").hexdigest()


def new_plan(store, seed=None, *, policy_version=2, rotation_version=2, platform=None):
    if type(rotation_version) is not int or rotation_version not in (1, 2):
        raise ValueError("Unsupported topic rotation version.")
    if policy_version != 2:
        raise ValueError("Unsupported exploration policy; start a new discovery round.")
    profile = seed_interests(store)
    store.db.execute(
        "CREATE INDEX IF NOT EXISTS domain_recent_platform_lookup "
        "ON domain_observations(json_extract(payload,'$.platform'),created_at)"
    )
    store.db.execute(
        "CREATE INDEX IF NOT EXISTS domain_recent_lookup ON domain_observations(created_at)"
    )
    seed = random.SystemRandom().getrandbits(63) if seed is None else seed
    if type(seed) is not int or not 0 <= seed < 2**63:
        raise ValueError("Exploration seed must be an integer from zero to 2^63-1.")
    selected = select_existing(store, profile, seed) if rotation_version == 1 else []
    recent = [
        {
            "node_id": row["node_id"],
            **{
                key: value
                for key, value in json.loads(row["payload"]).items()
                if key in {"platform", "query", "new_topic", "returned", "matched"}
            },
        }
        for row in store.db.execute(
            "SELECT node_id,payload FROM domain_observations "
            + (
                "WHERE json_extract(payload,'$.platform')=? "
                if platform and rotation_version == 2
                else ""
            )
            + "ORDER BY created_at DESC,rowid DESC LIMIT 24",
            (platform,) if platform and rotation_version == 2 else (),
        )
    ]
    return {
        "policy_version": policy_version,
        "rotation_version": rotation_version,
        "seed": seed,
        "profile": profile,
        "selected": selected,
        "existing_target": 12,
        "new_target": 5,
        "new_nodes": [],
        "queries": {},
        "recent": recent,
        "attempts": [],
        "rejections": [],
        "ready": False,
    }


def prepare_plan(
    store, run, save, remaining, model_runner=run_codex, *, usage_owner=None
):
    state = run["state"]["exploration"]
    if state.get("policy_version") != 2:
        raise ValueError("Unsupported exploration policy; start a new discovery round.")
    if not interests_match(store, state["profile"]):
        raise EvidencePending("Interests changed; create a new exploration round.")
    if state["ready"]:
        return
    if remaining() <= 0:
        raise BudgetExhausted("Exploration time budget exhausted.")
    from broader_vids.exploration.rotation import prepare_rotation

    if model_runner is run_codex:
        from broader_vids.worker_context import worker_runner

        model_runner = worker_runner(run["settings"])
    prepare_rotation(store, run, save, remaining, model_runner, usage_owner)
    root = store.root / "discovery" / run["id"] / "planning"
    root.mkdir(parents=True, exist_ok=True)
    current = nodes(store)
    allowance = run["settings"]["max_planning_calls"]
    while len(state["attempts"]) < allowance and (
        len(state["new_nodes"]) < 5
        or {n["id"] for n in state["selected"]} - state["queries"].keys()
    ):
        if remaining() <= 0:
            raise BudgetExhausted("Exploration time budget exhausted.")
        number = len(state["attempts"]) + 1
        recent_empty = sum(
            r.get("new_topic") and r.get("matched", 0) == 0 for r in state["recent"]
        )
        refine = (
            state["attempts"][-1]["allow_refinements"]
            if state["attempts"]
            and (
                state["attempts"][-1].get("language_error")
                or state["attempts"][-1].get("failure", {}).get("category") == "timeout"
            )
            else any(a.get("stage") != "subdivision" for a in state["attempts"])
            or recent_empty >= 5
        )
        context = current
        if state.get("rotation_version", 1) == 2:
            visible = set(state["novelty_baseline"]) | {
                n["id"] for n in [*state["selected"], *state["new_nodes"]]
            }
            context = {key: node for key, node in current.items() if key in visible}
        prompt = proposal_prompt(
            context,
            state["selected"],
            state["recent"],
            state["profile"],
            5 - len(state["new_nodes"]),
            refine,
            policy_version=state["policy_version"],
            previous_travel=state.get("previous_travel"),
            language_errors=[
                a["reason"] for a in state["attempts"] if a.get("language_error")
            ],
        )
        if len(prompt.encode("utf-8")) > 192 * 1024:
            raise EvidencePending(
                "The domain-map planning context exceeds 192 KiB; review the map before continuing."
            )
        schema = root / "schema.json"
        schema.write_text(
            json.dumps(proposal_schema(state["policy_version"])),
            encoding="utf-8",
        )
        prompt_path = root / f"attempt-{number}-prompt.txt"
        prompt_path.write_text(prompt, encoding="utf-8")
        attempt = {
            "started_at": utc_now(),
            "status": "started",
            "allow_refinements": refine,
            "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            "input_characters": len(prompt),
            "token_usage": None,
        }
        state["attempts"].append(attempt)
        save()
        started = time.monotonic()
        try:
            from broader_vids.token_usage import tracked_call

            response, usage = tracked_call(
                store,
                usage_owner or run["id"],
                run["id"],
                "exploration",
                number,
                model_runner,
                prompt,
                schema,
                root / f"attempt-{number}.json",
                [],
                min(120, remaining()),
            )
            attempt["token_usage"] = usage
            if not interests_match(store, state["profile"]):
                raise EvidencePending(
                    "Interests changed during topic generation; create a new round."
                )
            with store.db:
                store.db.execute("BEGIN IMMEDIATE")
                current = nodes(store)
                updates, additions, rejected = validate_response(
                    response,
                    current,
                    state["selected"],
                    refine,
                    5 - len(state["new_nodes"]),
                    novelty_baseline=state.get("novelty_baseline"),
                    excluded_ids={n["id"] for n in state["new_nodes"]},
                )
                previous = {
                    key: state[key] for key in ("queries", "new_nodes", "rejections")
                }
                queries = {
                    **state["queries"],
                    **{
                        key: {"queries": pair, "anchors": anchors}
                        for key, (pair, anchors) in updates.items()
                    },
                }
                from broader_vids.exploration.proposals import fallback_queries

                for query in response.get("existing_queries", []):
                    key = query["node_id"]
                    queries[key] = {
                        **queries[key],
                        "fallback_queries": fallback_queries(query, query["queries"]),
                    }
                for node in additions:
                    if not node.get("shared_existing"):
                        put_node(store, node)
                        current[node["id"]] = node
                state.update(
                    queries=queries,
                    new_nodes=[*state["new_nodes"], *additions],
                    rejections=[*state["rejections"], *rejected],
                )
                try:
                    attempt["status"] = "completed"
                    save()
                except Exception:
                    state.update(previous)
                    raise
        except (
            ValueError,
            OSError,
            EvidencePending,
            subprocess.TimeoutExpired,
        ) as error:
            failure = failure_details(error, "exploration")
            attempt.update(status="failed", reason=failure["reason"], failure=failure)
            if isinstance(error, QueryLanguageError):
                attempt["language_error"] = True
        finally:
            attempt["seconds"] = round(time.monotonic() - started, 3)
            save()
        if attempt["status"] == "failed":
            if (
                (
                    attempt.get("language_error")
                    or attempt.get("failure", {}).get("category") == "timeout"
                )
                and len(state["attempts"]) < allowance
                and remaining() > 0
            ):
                continue
            raise EvidencePending(
                f"AI topic planning failed: {attempt['reason']} "
                f"Planning calls used: {len(state['attempts'])}/{allowance}. "
                + (
                    "Continue the saved round."
                    if len(state["attempts"]) < allowance
                    else "The saved planning allowance is exhausted. Start a new round when the model is available."
                )
            )
    missing = {n["id"] for n in state["selected"]} - state["queries"].keys()
    if missing:
        raise BudgetExhausted(
            "Planning allowance exhausted before queries for all selected concepts were validated."
        )
    tasks = []
    for node in [*state["selected"], *state["new_nodes"]]:
        query = state["queries"].get(node["id"], node)
        assigned = state.get("allocation_domains", {}).get(node["id"])
        familiar = is_related(node, state["profile"]) or assigned in {
            normalized(d) for d in state["profile"]["interests"]
        }
        tasks.append(
            {
                "family_id": node["id"],
                "node_id": node["id"],
                "topic_label": node["label"],
                "new_topic": node["id"] in {n["id"] for n in state["new_nodes"]},
                "intent": "intersection"
                if len(node["parents"]) > 1
                else "deep"
                if familiar
                else "horizon",
                "domains": sorted(
                    set(node["domains"])
                    | (
                        {state["allocation_domains"][node["id"]]}
                        if node["id"] in state.get("allocation_domains", {})
                        else set()
                    )
                ),
                "topic_ancestors": node["ancestors"],
                "topic_depth": node["depth"],
                **(
                    {
                        "allocation_domain": state.get("allocation_domains", {}).get(
                            node["id"], normalized_domain(node)
                        )
                    }
                    if state.get("rotation_version", 1) == 2
                    else {}
                ),
                "purpose": node.get(
                    "novelty_reason",
                    "Explore an existing concept with a concrete query.",
                ),
                "anchors": [[a] for a in query["anchors"]],
                "query": query["queries"][run["platform"]],
                "fallback_query": query.get("fallback_queries", query["queries"])[
                    run["platform"]
                ],
            }
        )
    existing = [t for t in tasks if not t["new_topic"]]
    novel = [t for t in tasks if t["new_topic"]]
    interleaved = []
    while existing or novel:
        for lane in (novel, existing, existing, existing):
            if lane:
                interleaved.append(lane.pop(0))
    run["state"]["plan"] = interleaved
    state.update(
        ready=True,
        existing_shortfall=12 - len(state["selected"]),
        new_shortfall=5 - len(state["new_nodes"]),
        related_queries=sum(
            bool(set(t["domains"]) & set(state["profile"]["interests"])) for t in tasks
        ),
        unrelated_queries=sum(
            not bool(set(t["domains"]) & set(state["profile"]["interests"]))
            for t in tasks
        ),
    )
    run["state"]["phase"] = "bootstrap"
    save()


def normalized_domain(node):
    return normalized(sorted(node["domains"])[0])


def observe_query(store, run, task, items, receipt):
    from broader_vids import youtube_api

    if not task.get("node_id"):
        return
    from broader_vids.discovery.queries import anchor_hits

    request = store.db.execute(
        "SELECT outcome,detail FROM requests WHERE id=? AND run_id=?",
        ((receipt or {}).get("request_id"), run["id"]),
    ).fetchone()
    if (
        not request
        or request["outcome"] != "ok"
        or json.loads(request["detail"]) != receipt
        or receipt.get("transport")
        != (youtube_api.API if youtube_api.official(run) else "anonymous_http")
    ):
        raise ValueError("Topic activation requires a successful source receipt.")
    if youtube_api.official(run) and receipt.get("url") != youtube_api.BASE + "search":
        raise ValueError("YouTube topic activation requires a search receipt.")
    matches = [i["canonical_id"] for i in items[:40] if anchor_hits(i, task)]
    observation = {
        "platform": run["platform"],
        "query": task["query"],
        "new_topic": task["new_topic"],
        "returned": len(items),
        "matched": len(matches),
        "matched_candidates": matches,
        "receipt": receipt,
        "semantic_relevance_verified": False,
    }
    from broader_vids.exploration.coverage import transaction, record_search

    with transaction(store):
        node = nodes(store)[task["node_id"]]
        if matches:
            node.update(
                status="active", activated_at=node.get("activated_at", utc_now())
            )
        elif node["status"] != "active":
            node["status"] = "unconfirmed"
        node.setdefault("queries", {})[run["platform"]] = task["query"]
        record_search(
            store,
            run["state"]["exploration"]["coverage_owner"],
            node["id"],
            run["state"]["exploration"].get("coverage_round"),
            **(
                {
                    "platform": run["platform"],
                    "domain": task["allocation_domain"],
                    "task_id": node["id"],
                    "source_run": run["id"],
                }
                if run["state"]["exploration"].get("rotation_version", 1) == 2
                else {}
            ),
        )
        put_node(store, node)
        store.db.execute(
            "INSERT OR REPLACE INTO domain_observations VALUES(?,?,?,?)",
            (
                run["id"],
                node["id"],
                utc_now(),
                json.dumps(observation, ensure_ascii=False),
            ),
        )
