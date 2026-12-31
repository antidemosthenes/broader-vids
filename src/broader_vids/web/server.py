from broader_vids.recommendations.screening import inspection_limit
from importlib.resources import files
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import secrets
import sqlite3
import threading
import socket
import logging
from urllib.parse import urlsplit, parse_qs

from broader_vids import __version__

from broader_vids.evidence.assessment import current_card
from broader_vids.evidence.media import EvidencePending
from broader_vids.preferences import (
    get_profile,
    set_profile,
    ProfileConflict,
    user_action,
    video_states,
    current_recommendation_id,
)
from broader_vids.storage import Store
from broader_vids.tag_rules import tag_rules
from broader_vids.recommendations.originality import provenance
from broader_vids.creators import (
    status as exclusion_status,
    video_creator,
    video_creators,
    checkbox_state,
    checkbox_index,
    set_exclusion,
)


PAGE = (
    files("broader_vids").joinpath("web/static/index.html").read_text(encoding="utf-8")
)


def _dashboard_item(item):
    """Keep the score explanation and omit raw metadata and collection member lists."""
    result = {key: value for key, value in item.items() if key != "engagement"}
    adjustments = item.get("ranking_adjustments") or {}
    series = adjustments.get("course_series")
    if series and "member_ids" in series:
        result["ranking_adjustments"] = {
            **adjustments,
            "course_series": {
                key: value for key, value in series.items() if key != "member_ids"
            },
        }
    return result


def score_details(store, item):
    result = _dashboard_item(item)
    evidence = item.get("quality_evidence", {})
    result["quality_breakdown"] = None
    if not evidence.get("evidence_run"):
        return result
    try:
        store.validate_id(evidence["evidence_run"])
    except ValueError:
        return result
    row = store.db.execute(
        "SELECT json_extract(state, '$.assessments') FROM runs WHERE id=?",
        (evidence["evidence_run"],),
    ).fetchone()
    if not row or not row[0]:
        return result
    assessment = json.loads(row[0]).get(evidence.get("mode"), {})
    card = assessment.get("card", {})
    if not card or assessment.get("overall_quality") != evidence.get("quality"):
        return result
    card = current_card(card)
    result["quality_evidence"] = {
        **evidence,
        "summary": card["summary"],
        "unknowns": card["unknowns"],
        "topics": card.get("topics"),
    }
    result["quality_breakdown"] = {
        "content_quality": card["content_quality"],
        "duration_prior": assessment["duration_prior"],
        "criteria": card["criteria"],
        "rationale": card["overall_rationale"],
    }
    return result


def _dashboard_run(store, identifier):
    """Read the visible slate and progress without loading the collection and candidate buffers."""
    row = store.db.execute(
        """SELECT status, settings,
                  json_extract(state, '$.published_at') AS published_at,
                  json_extract(state, CASE WHEN json_array_length(state, '$.selected') > 0
                                           THEN '$.selected' ELSE '$.preview' END) AS slate,
                  json_extract(state, '$.evidence') AS evidence,
                  json_array_length(state, '$.shortlist') AS inspection,
                  json_array_length(state, '$.issues') AS issues
           FROM runs WHERE id=?""",
        (identifier,),
    ).fetchone()
    settings = json.loads(row["settings"])
    evidence = json.loads(row["evidence"] or "{}").values()
    return {
        "id": identifier,
        "status": row["status"],
        "provisional": not bool(row["published_at"]),
        "selected": json.loads(row["slate"] or "[]"),
        "weights": settings.get("weights", {}),
        "assessed": sum(v.get("quality") is not None for v in evidence),
        "processed": sum(
            v.get("quality") is not None or v.get("status") == "unavailable"
            for v in evidence
        ),
        "inspection": row["inspection"] or inspection_limit(settings),
        "unavailable": sum(v.get("status") == "unavailable" for v in evidence),
        "issues": row["issues"],
    }


def dashboard_state(store):
    from broader_vids.notifications import active_topic
    from broader_vids.learning.feedback import (
        details,
        context_from_features,
        restore_cleared_topics,
    )
    from broader_vids.learning.features import capture
    from broader_vids.learning.annotations import latest_annotations, apply_annotation

    exclusions = exclusion_status(store)

    runs = {}
    profile = get_profile(store)
    current = {}
    visible = {
        r[0]
        for r in store.db.execute(
            "SELECT canonical_id FROM video_state WHERE recommended=1 AND watched=0 AND dismissed=0"
        )
    }
    for platform in ("youtube", "bilibili"):
        identifier = current_recommendation_id(store, platform)
        if identifier:
            run = runs[platform] = _dashboard_run(store, identifier)
            current.update({item["canonical_id"]: item for item in run["selected"]})
    visible.update(current)
    identifiers = list(visible)
    annotations = latest_annotations(store, identifiers)
    snapshots = {
        r["canonical_id"]: json.loads(r["payload"])
        for r in store.db.execute(
            "SELECT canonical_id,payload FROM engagement_snapshots WHERE canonical_id IN ("
            + ",".join("?" for _ in identifiers)
            + ")",
            identifiers,
        )
    }
    for run in runs.values():
        for index, item in enumerate(run["selected"]):
            entry = score_details(store, item)
            entry["originality_evidence"] = provenance(
                {
                    **item,
                    "engagement": snapshots.get(
                        item["canonical_id"], item.get("engagement", {})
                    ),
                },
                profile,
            )
            run["selected"][index] = entry
    states = video_states(store, identifiers=identifiers)
    structured = details(store, identifiers)
    creator_values = video_creators(
        store,
        identifiers,
        state_items={key: value["payload"] for key, value in states.items()},
        snapshots=snapshots,
    )
    creator_rules_index = checkbox_index(exclusions)
    items = {key: value["payload"] for key, value in states.items()}
    items.update(current)
    contexts = {
        item["canonical_id"]: context_from_features(
            apply_annotation(capture(item), annotations.get(item["canonical_id"]))
        )
        for item in items.values()
    }
    restore_cleared_topics(store, contexts, structured)
    pending = {
        p: [
            _dashboard_item(v["payload"])
            for v in states.values()
            if v["pending"] and v["platform"] == p
        ]
        for p in ("youtube", "bilibili")
    }
    return {
        "profile": profile,
        "runs": runs,
        "pending_items": pending,
        "notifications_active": bool(active_topic(store)),
        "videos": {
            k: {
                "details": structured.get(k, {}),
                "feedback_context": contexts.get(k, {}),
                "creator": checkbox_state(
                    creator_values[k], exclusions, creator_rules_index
                ),
                **{
                    field: v[field]
                    for field in (
                        "watched",
                        "dismissed",
                        "pending",
                    )
                },
            }
            for k in visible
            for v in [
                states.get(k, {"watched": False, "dismissed": False, "pending": False})
            ]
        },
        "pending": {p: len(items) for p, items in pending.items()},
    }


class LocalServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = False
    request_queue_size = 32

    def __init__(self, *args, **kwargs):
        self._connections = set()
        self._connections_lock = threading.Lock()
        super().__init__(*args, **kwargs)

    def get_request(self):
        request, address = super().get_request()
        with self._connections_lock:
            self._connections.add(request)
        return request, address

    def shutdown_request(self, request):
        try:
            super().shutdown_request(request)
        finally:
            with self._connections_lock:
                self._connections.discard(request)

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def server_close(self):
        try:
            with self._connections_lock:
                connections = tuple(self._connections)
            for request in connections:
                try:
                    request.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            super().server_close()
        finally:
            if hasattr(self, "account_switch"):
                self.account_switch.close()

    def handle_error(self, request, client_address):
        import sys

        if isinstance(
            sys.exc_info()[1],
            (BrokenPipeError, ConnectionResetError, ConnectionAbortedError),
        ):
            return
        logging.getLogger("broader_vids.web").exception("Dashboard request failed.")


def make_server(root, port=8765, *, control=None):
    from broader_vids.learning.feedback import reconcile_current_reviews

    store = Store(root)
    try:
        reconcile_current_reviews(store)
    finally:
        store.close()

    from broader_vids.evidence.account_switch import AccountSwitch

    token = secrets.token_urlsafe(32)
    destination_key = secrets.token_bytes(32)

    def destination_id(topic):
        return hmac.digest(destination_key, topic.encode("ascii"), "sha256").hex()

    account_switch = AccountSwitch(root)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 1
        disable_nagle_algorithm = True

        def handle_one_request(self):
            self.connection.settimeout(self.timeout)
            super().handle_one_request()

        def parse_request(self):
            parsed = super().parse_request()
            if parsed:
                self.connection.settimeout(30)
            return parsed

        def log_message(self, *args):
            pass

        def valid_host(self):
            return self.headers.get("Host") in {
                f"127.0.0.1:{self.server.server_port}",
                f"localhost:{self.server.server_port}",
            }

        def send(self, status, body, mime="application/json"):
            raw = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            if status >= 400:
                self.close_connection = True
            if self.close_connection:
                self.send_header("Connection", "close")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
            )
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.headers.get("Content-Length") or self.headers.get(
                "Transfer-Encoding"
            ):
                self.close_connection = True
            if not self.valid_host():
                return self.send(403, '{"error":"Invalid local host"}')
            if self.path == "/api/health" and control:
                return self.send(
                    200,
                    json.dumps(
                        {
                            "instance_id": control["instance_id"],
                            "data_key": control["data_key"],
                            "version": __version__,
                        }
                    ),
                )
            if self.path == "/":
                return self.send(200, PAGE.replace("__TOKEN__", token), "text/html")
            if self.path == "/api/bilibili/account":
                return self.send(
                    200, json.dumps(account_switch.status(), ensure_ascii=False)
                )
            if urlsplit(self.path).path == "/api/token-usage":
                store = None
                try:
                    from broader_vids.token_usage import report

                    query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                    if set(query) - {"run_id"} or (
                        "run_id" in query and len(query["run_id"]) != 1
                    ):
                        raise ValueError("Select one recommendation round.")
                    store = Store(root)
                    return self.send(
                        200, json.dumps(report(store, query.get("run_id", [None])[0]))
                    )
                except (ValueError, OSError, sqlite3.Error) as error:
                    return self.send(400, json.dumps({"error": str(error)}))
                finally:
                    if store is not None:
                        store.close()
            if self.path == "/api/interests":
                store = Store(root)
                try:
                    return self.send(
                        200,
                        json.dumps(
                            get_profile(store) or {"revision": 0, "interests": []},
                            ensure_ascii=False,
                        ),
                    )
                finally:
                    store.close()
            if self.path == "/api/exclusions":
                store = Store(root)
                try:
                    return self.send(200, json.dumps(exclusion_status(store)))
                finally:
                    store.close()
            if self.path in {"/api/learning", "/api/calibration"}:
                from broader_vids.learning.service import learning_status
                from broader_vids.learning.calibration import calibration_list

                store = Store(root)
                try:
                    value = (
                        learning_status(store)
                        if self.path == "/api/learning"
                        else [
                            {
                                "item": r["item"],
                                "watched": r["watched"],
                                "details": r["details"],
                                "feedback_context": r["feedback_context"],
                                "creator": r["creator"],
                            }
                            for r in calibration_list(store, latest=True)
                        ]
                    )
                    return self.send(200, json.dumps(value, ensure_ascii=False))
                finally:
                    store.close()
            assets = {
                "/static/dashboard.js": ("dashboard.js", "text/javascript"),
                "/static/appearance.js": ("appearance.js", "text/javascript"),
                "/static/dashboard.css": ("dashboard.css", "text/css"),
                "/static/api.js": ("api.js", "text/javascript"),
                "/static/state.js": ("state.js", "text/javascript"),
                "/static/ui.js": ("ui.js", "text/javascript"),
                "/static/review.js": ("review.js", "text/javascript"),
                "/static/views.js": ("views.js", "text/javascript"),
                "/static/score.js": ("score.js", "text/javascript"),
                "/static/preferences.js": ("preferences.js", "text/javascript"),
                "/static/notifications.js": ("notifications.js", "text/javascript"),
                "/static/token-usage.js": ("token-usage.js", "text/javascript"),
                "/static/bilibili-account.js": (
                    "bilibili-account.js",
                    "text/javascript",
                ),
            }
            if self.path in assets:
                name, mime = assets[self.path]
                return self.send(
                    200,
                    files("broader_vids")
                    .joinpath("web/static", name)
                    .read_text(encoding="utf-8"),
                    mime,
                )
            if self.path == "/api/state":
                store = Store(root)
                try:
                    return self.send(
                        200, json.dumps(dashboard_state(store), ensure_ascii=False)
                    )
                finally:
                    store.close()
            return self.send(404, '{"error":"Not found"}')

        def stop(self, body, mime="application/json"):
            self.close_connection = True
            try:
                self.send(200, body, mime)
            finally:
                self.server.shutdown()

        def send_notifications(self, result):
            response = {
                "enabled": result["enabled"],
                "has_topic": bool(result["topic"]),
                "deliveries": result["deliveries"],
            }
            if result["enabled"] and result["topic"]:
                from broader_vids.notifications import topic_url

                response["topic_url"] = topic_url(result["topic"])
                response["destination_id"] = destination_id(result["topic"])
            return self.send(200, json.dumps(response, ensure_ascii=False))

        def do_POST(self):
            origins = {
                f"http://127.0.0.1:{self.server.server_port}",
                f"http://localhost:{self.server.server_port}",
            }
            if self.path == "/dashboard/stop":
                expected = f"token={token}".encode("ascii")
                if (
                    not self.valid_host()
                    or self.headers.get("Origin") not in origins
                    or self.headers.get("Transfer-Encoding")
                    or self.headers.get_all("Content-Length") != [str(len(expected))]
                    or not secrets.compare_digest(
                        self.rfile.read(len(expected)), expected
                    )
                ):
                    return self.send(403, '{"error":"Invalid dashboard stop request"}')
                return self.stop(
                    '<!doctype html><html lang="en"><meta charset="utf-8">'
                    '<meta name="viewport" content="width=device-width,initial-scale=1">'
                    '<meta name="color-scheme" content="light dark">'
                    "<title>Broader Vids dashboard</title><main>"
                    "<h1>Dashboard server is shutting down</h1>"
                    "<p>You can close this tab. To restart the server, ask Broader Vids "
                    "to open your dashboard.</p></main></html>",
                    "text/html",
                )
            if self.path == "/api/shutdown" and control:
                if (
                    not self.valid_host()
                    or self.headers.get("Origin") not in origins | {None}
                    or not secrets.compare_digest(
                        self.headers.get("X-Broader-Vids-Control", "").encode("utf-8"),
                        control["stop_token"].encode("ascii"),
                    )
                ):
                    return self.send(
                        403, '{"error":"Invalid dashboard control token or origin"}'
                    )
                return self.stop('{"stopping":true}')
            if (
                not self.valid_host()
                or self.headers.get("X-Broader-Vids-Token") != token
                or self.headers.get("Origin") not in origins | {None}
            ):
                return self.send(
                    403, '{"error":"Invalid local action token or origin"}'
                )
            if self.path not in {
                "/api/action",
                "/api/interests",
                "/api/youtube-key",
                "/api/notifications",
                "/api/notifications/retry",
                "/api/notifications/test",
                "/api/notifications/send",
                "/api/preferences/export",
                "/api/preferences/preview",
                "/api/preferences/import",
                "/api/bilibili/account",
            }:
                return self.send(404, '{"error":"Not found"}')
            store = None
            try:
                if (
                    self.headers.get("Transfer-Encoding")
                    or len(self.headers.get_all("Content-Length", [])) != 1
                ):
                    raise ValueError(
                        "Supply one Content-Length without Transfer-Encoding."
                    )
                length = int(self.headers.get("Content-Length", "0"))
                transfer = self.path.startswith("/api/preferences/")
                if (
                    not 0
                    < length
                    <= (
                        16 * 1024 * 1024
                        if transfer
                        else 32768
                        if self.path == "/api/interests"
                        else 8192
                    )
                ):
                    raise ValueError(
                        "Preference request must be 1–16 MiB."
                        if transfer
                        else "Interest request must be 1–32,768 bytes."
                        if self.path == "/api/interests"
                        else "Action body must be 1–8,192 bytes."
                    )
                value = json.loads(self.rfile.read(length))
                if self.path == "/api/youtube-key":
                    from broader_vids.youtube_key import manage

                    if not isinstance(value, dict) or set(value) != (
                        {"action", "key"}
                        if value.get("action") == "set"
                        else {"action"}
                    ):
                        raise ValueError("Invalid YouTube key operation.")
                    return self.send(
                        200, json.dumps(manage(root, value["action"], value.get("key")))
                    )
                if self.path == "/api/notifications":
                    from broader_vids.notifications import configure, settings

                    if not isinstance(value, dict) or (
                        value and set(value) != {"enabled", "topic"}
                    ):
                        raise ValueError("Supply notification settings.")
                    store = Store(root)
                    result = (
                        configure(store, value["enabled"], value["topic"])
                        if value
                        else settings(store)
                    )
                    return self.send_notifications(result)
                if self.path == "/api/notifications/test":
                    from broader_vids.notifications import send_test

                    if (
                        not isinstance(value, dict)
                        or set(value) != {"destination_id"}
                        or not isinstance(value["destination_id"], str)
                        or len(value["destination_id"]) != 64
                        or not value["destination_id"].isascii()
                    ):
                        raise ValueError(
                            "Load the active notification topic before testing."
                        )
                    expected = value["destination_id"]
                    store = Store(root)
                    result = send_test(
                        store,
                        topic_matches=lambda topic: secrets.compare_digest(
                            expected, destination_id(topic)
                        ),
                    )
                    return self.send(200, json.dumps(result))
                if self.path == "/api/notifications/send":
                    from broader_vids.notifications import send_current

                    if (
                        not isinstance(value, dict)
                        or set(value) != {"platform", "run_id"}
                        or not all(isinstance(field, str) for field in value.values())
                    ):
                        raise ValueError("Choose a platform and recommendation round.")
                    store = Store(root)
                    result = send_current(store, value["platform"], value["run_id"])
                    return self.send(200, json.dumps(result))
                if self.path == "/api/notifications/retry":
                    from broader_vids.notifications import deliver, settings

                    if (
                        not isinstance(value, dict)
                        or set(value) != {"run_id"}
                        or not isinstance(value["run_id"], str)
                        or not value["run_id"]
                    ):
                        raise ValueError("Choose a recommendation round to retry.")
                    store = Store(root)
                    deliver(store, value["run_id"], retry=True)
                    return self.send_notifications(settings(store))
                if self.path == "/api/interests":
                    if (
                        not isinstance(value, dict)
                        or set(value) != {"interests", "revision"}
                        or type(value["revision"]) is not int
                        or value["revision"] < 0
                    ):
                        raise ValueError(
                            "Load the saved interests before saving changes."
                        )
                    store = Store(root)
                    result = set_profile(
                        store, value["interests"], expected_revision=value["revision"]
                    )
                    return self.send(200, json.dumps(result, ensure_ascii=False))
                if self.path == "/api/bilibili/account":
                    if (
                        not isinstance(value, dict)
                        or not isinstance(value.get("operation"), str)
                        or value["operation"]
                        not in {
                            "start",
                            "confirm",
                            "cancel",
                        }
                    ):
                        raise ValueError(
                            "Use start, confirm, or cancel for Bilibili account switching."
                        )
                    operation = getattr(account_switch, value["operation"])
                    return self.send(200, json.dumps(operation(), ensure_ascii=False))
                if transfer:
                    from broader_vids.learning.transfer import (
                        export_preferences,
                        import_preferences,
                        parse_bundle,
                        preview_import,
                    )

                    if not isinstance(value, dict):
                        raise ValueError("Preference operations require a JSON object.")
                    store = Store(root)
                    if self.path == "/api/preferences/export":
                        result = {
                            "file_text": json.dumps(
                                export_preferences(store),
                                ensure_ascii=False,
                                separators=(",", ":"),
                            )
                        }
                    else:
                        bundle = parse_bundle(value.get("file_text"))
                        if self.path == "/api/preferences/import" and not isinstance(
                            value.get("revision"), str
                        ):
                            raise ValueError(
                                "Preview the preference file before importing it."
                            )
                        result = (
                            import_preferences(
                                store,
                                bundle,
                                expected_revision=value.get("revision"),
                                _validated=True,
                            )
                            if self.path == "/api/preferences/import"
                            else preview_import(store, bundle, _validated=True)
                        )
                    if self.path == "/api/preferences/import":
                        result["profile"] = get_profile(store)
                    return self.send(200, json.dumps(result, ensure_ascii=False))
                if not isinstance(value, dict) or not all(
                    isinstance(value.get(k), str) for k in ("id", "action")
                ):
                    raise ValueError("An action needs a video ID and action name.")
                store = Store(root)
                if value["action"] == "creator_rule":
                    creator = video_creator(store, value["id"])
                    current = checkbox_state(creator, exclusion_status(store))
                    if current["imported"]:
                        raise ValueError(
                            "Unblock this creator on Bilibili, then sync its blacklist."
                        )
                    return self.send(
                        200,
                        json.dumps(
                            set_exclusion(
                                store,
                                creator["platform"],
                                creator["creator_id"],
                                value.get("excluded"),
                                creator["name"],
                            )
                        ),
                    )
                if value["action"] == "remove_creator":
                    return self.send(
                        200,
                        json.dumps(
                            set_exclusion(
                                store,
                                value.get("platform"),
                                value.get("creator_id"),
                                False,
                            )
                        ),
                    )
                if value["action"] == "sync_blacklist":
                    from broader_vids.blacklist import sync_blacklist

                    return self.send(200, json.dumps(sync_blacklist(store)))
                if value["action"] in {"add_tag", "remove_tag"}:
                    from broader_vids.preferences import update_tag_rule

                    update_tag_rule(
                        store,
                        value.get("platform"),
                        value.get("tag"),
                        remove=value["action"] == "remove_tag",
                    )
                    profile = get_profile(store)
                    return self.send(
                        200,
                        json.dumps(
                            {
                                **profile.get("excluded_tags", {}),
                                "tag_revision": profile["revision"],
                                "tags": {
                                    platform: tag_rules(profile, platform)
                                    for platform in ("youtube", "bilibili")
                                },
                            },
                            ensure_ascii=False,
                        ),
                    )
                if value["action"] == "rate":
                    from broader_vids.learning.feedback import save_detail

                    result = save_detail(
                        store,
                        value["id"],
                        value.get("kind"),
                        value.get("value"),
                        target=value.get("target", ""),
                        level=None
                        if value.get("kind") == "depth"
                        and value.get("level_source") == "ai"
                        else value.get("level"),
                        fit_model=False,
                        correction=value.get("correction", False),
                        expected_topic=value.get("expected_topic"),
                    )
                    self.send(
                        200, json.dumps({"saved": True, "details": result["details"]})
                    )
                    return
                else:
                    if value["action"] not in {
                        "watched",
                        "unwatched",
                        "dismiss",
                        "restore",
                    }:
                        raise ValueError(
                            "Use the separate topic, depth, and quality fields instead of binary votes."
                        )
                    user_action(
                        store,
                        value["id"],
                        value["action"],
                    )
                self.send(200, '{"saved":true}')
            except ProfileConflict as error:
                self.send(409, json.dumps({"error": str(error)}))
            except (ValueError, OSError, sqlite3.Error, EvidencePending) as error:
                self.send(400, json.dumps({"error": str(error)}))
            finally:
                if store:
                    store.close()

    server = LocalServer(("127.0.0.1", port), Handler)
    server.account_switch = account_switch
    return server
