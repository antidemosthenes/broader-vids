import json

from broader_vids.exploration.domains import normalized
from broader_vids.learning.topic_labels import readable_topics


RELEVANCE_RANKING_POLICY = 6
SCREENING_RELEVANCE_POLICY = 7
DESTINATION_CODES = frozenset(
    """
    AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ
    BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ
    CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ
    DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR
    GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY
    HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP
    KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY
    MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ
    NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA
    RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ
    TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ
    VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW
    """.split()
)


def origin_intent(origin):
    source = origin.get("source")
    if source == "search":
        query = origin.get("initial_query") or origin.get("query")
    elif source in ("creator_archive", "creator_search"):
        query = origin.get("seed_query")
    else:
        return None
    topic = (
        origin.get("topic_label")
        or origin.get("allocation_domain")
        or ", ".join(origin.get("domains", []))
    )
    if source != "search" and not (topic or query):
        return None
    return (topic[:200], (query or "")[:200])


def search_intents(item):
    return list(
        dict.fromkeys(
            intent
            for origin in item.get("origins", [])
            if (intent := origin_intent(origin)) is not None
        )
    )


def matched_origins(item, intents, matches):
    if not intents:
        return list(item.get("origins", []))
    verified = {
        intents[index]
        for index in matches
        if type(index) is int and 0 <= index < len(intents)
    }
    verified.add(None)
    return [
        origin
        for origin in item.get("origins", [])
        if origin_intent(origin) in verified
    ]


def verified_origins(item, *, early=False):
    if early and item.get("search_screened") is True:
        return item.get("origins", [])
    matches = (
        [] if early else item.get("interest_alignment", {}).get("search_matches") or []
    )
    return matched_origins(item, search_intents(item), matches)


def restore_search_intents(store, items, discovery_id):
    stale = [
        (item, origin)
        for item in items
        for origin in item.get("origins", [])
        if (origin.get("source") == "search" and "initial_query" not in origin)
        or (
            origin.get("source") in ("creator_archive", "creator_search")
            and "seed_query" not in origin
            and origin.get("family_id")
        )
    ]
    if not stale:
        return

    def request_id(origin):
        return (origin.get("receipt") or {}).get("request_id")

    requests = sorted(
        {key for _, origin in stale if type(key := request_id(origin)) is int}
    )
    sources = {}
    for start in range(0, len(requests), 500):
        chunk = requests[start : start + 500]
        sources.update(
            store.db.execute(
                "SELECT q.id,CASE json_extract(r.settings,'$.kind') "
                "WHEN 'discovery' THEN r.id "
                "WHEN 'recommendation' THEN json_extract(r.state,'$.discovery_run') END "
                "FROM requests q JOIN runs r ON r.id=q.run_id "
                f"WHERE q.id IN ({','.join('?' for _ in chunk)})",
                chunk,
            )
        )

    contexts = {}
    for item, origin in stale:
        source_id = sources.get(request_id(origin))
        if not source_id and not item.get("carryover"):
            source_id = discovery_id
        if not source_id:
            continue
        if source_id not in contexts:
            row = store.db.execute(
                "SELECT json_extract(state,'$.plan'),json_extract(state,'$.creators') "
                "FROM runs WHERE id=?",
                (source_id,),
            ).fetchone()
            tasks = json.loads(row[0] or "[]") if row else []
            creators = json.loads(row[1] or "{}") if row else {}
            contexts[source_id] = (
                {(task.get("family_id"), task.get("query")): task for task in tasks},
                creators,
            )
        plans, creators = contexts[source_id]
        family = origin.get("family_id")
        if origin["source"] == "search":
            task = plans.get((family, origin.get("query")), {})
            if task.get("initial_query"):
                origin["initial_query"] = task["initial_query"]
        else:
            creator = creators.get(str(origin.get("creator_id")), {})
            seed = creator.get("seed_query")
            if seed and creator.get("family_id") == family:
                task = plans.get((family, seed), {})
                origin["seed_query"] = task.get("initial_query") or seed


def assessed_subjects(item, observation):
    alignment = item.get("interest_alignment", {})
    topics = readable_topics(observation.get("topics") or {})
    return {
        normalized(subject)
        for subject in [
            *topics.get("broad", []),
            *(
                alignment.get("matches", [])
                if alignment.get("confidence") in ("medium", "high")
                else []
            ),
        ]
        if subject
    }


def travel_context(item, observation):
    topics = readable_topics(observation.get("topics") or {})
    return {
        "canonical_id": item["canonical_id"],
        "title": item.get("title", "")[:200],
        "topics": [*topics.get("broad", []), *topics.get("specific", [])],
        "summary": observation.get("summary", "")[:300],
    }


def destination_codes(record):
    codes = record.get("travel_destinations")
    if (
        not isinstance(codes, list)
        or len(codes) > 5
        or not all(
            isinstance(code, str) and code in DESTINATION_CODES for code in codes
        )
        or len(set(codes)) != len(codes)
    ):
        return None
    return sorted(codes)


def previous_travel(store, platform):
    row = store.db.execute(
        "SELECT json_extract(r.state,'$.selected') "
        "FROM recommendation_exposures e JOIN runs r ON r.id=e.run_id "
        "WHERE r.platform=? AND json_array_length(r.state,'$.selected')>0 "
        "ORDER BY e.created_at DESC,e.rowid DESC LIMIT 1",
        (platform,),
    ).fetchone()
    result = []
    for item in json.loads(row[0]) if row else []:
        code = destination_codes(item.get("interest_alignment", {}))
        if code:
            result.append(
                {"canonical_id": item["canonical_id"], "travel_destinations": code}
            )
        elif code is None and item.get("quality_evidence"):
            result.append(travel_context(item, item["quality_evidence"]))
    return result


def previous_travel_inputs(run):
    return run["state"].get(
        "previous_travel", run["settings"].get("previous_travel", [])
    )


def recent_destinations(run):
    saved = run["state"].get("interest_alignment", {}).get("previous_destinations", {})
    return {
        code
        for item in previous_travel_inputs(run)
        for code in item.get("travel_destinations", saved.get(item["canonical_id"], []))
    }
