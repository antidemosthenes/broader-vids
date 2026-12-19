import io
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from broader_vids import youtube_api as api
from broader_vids.discovery.service import (
    create_discovery,
    execute_discovery,
    discovery_report,
)
from broader_vids.http import AccessPaused, BudgetExhausted, PublicHttp
from broader_vids.onboarding import configure, complete
from broader_vids.preferences import set_profile
from broader_vids.recommendations.collection import (
    collect_eligible_buffer,
    refill_candidates,
)
from broader_vids.recommendations.service import (
    create_recommendation,
    enrich_buffer,
    execute_recommendation,
)
from broader_vids.recommendations.reports import recommendation_report
from broader_vids.recommendations.metadata import refresh_metadata
from broader_vids.recommendations.engagement import rate_scores
from broader_vids.storage import Store
from broader_vids.youtube_key import Credentials, manage

KEY = "fixture_credential_1234"
CHANNEL = "UC" + "a" * 22


def video(n):
    return f"{n:010d}A"


def snippet():
    return {
        "title": "Topic study",
        "channelId": CHANNEL,
        "channelTitle": "Creator",
        "publishedAt": "2025-01-01T00:00:00Z",
        "tags": ["topic"],
        "description": "Study",
    }


def metadata(identifier):
    return {
        "id": identifier,
        "snippet": snippet(),
        "statistics": {"viewCount": "1000", "likeCount": "40"},
        "contentDetails": {"duration": "PT10M2S"},
    }


def error(code, reason, headers=None):
    body = json.dumps(
        {"error": {"errors": [{"reason": reason}], "message": KEY}}
    ).encode()
    return HTTPError(api.BASE, code, "failure", headers or {}, io.BytesIO(body))


class ApiTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(folder.name)
        self.addCleanup(self.store.close)
        self.calls = []
        self.read = self.enterContext(
            patch.object(Credentials, "read", return_value=KEY)
        )
        self.enterContext(
            patch("urllib.request.OpenerDirector.open", side_effect=self.open)
        )
        self.reply = lambda endpoint, params: {"items": []}

    def open(self, request, timeout):
        url = request.full_url
        self.assertTrue(url.startswith(api.BASE))
        self.assertNotIn(KEY, url)
        self.assertEqual(request.get_header("X-goog-api-key"), KEY)
        self.assertIsNone(request.get_header("Cookie"))
        self.assertNotIn("X-goog-api-key", request.headers)
        parsed = urlsplit(url)
        args = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        self.calls.append((parsed.path.split("/")[-1], args))
        response = io.BytesIO(json.dumps(self.reply(*self.calls[-1])).encode())
        response.geturl = lambda: url
        return response

    def test_setup_requires_a_saved_key_only_for_youtube(self):
        set_profile(self.store, ["math"])
        with patch(
            "broader_vids.preflight.external_checks",
            return_value={"checks": {}, "warnings": {}},
        ):
            for platform in ("youtube", "both", "bilibili"):
                configure(self.store, platform)
                result = complete(self.store, model="fixture", effort="low")
                self.assertEqual(
                    result["status"], "ready" if platform == "bilibili" else "blocked"
                )
            self.assertFalse(self.calls)

    def test_setup_rejects_revoked_keys_and_skips_validation_for_bilibili(self):
        set_profile(self.store, ["math"])
        with patch(
            "broader_vids.preflight.external_checks",
            return_value={"checks": {}, "warnings": {}},
        ):
            vault = Credentials(self.store.root)
            vault.path.parent.mkdir(parents=True, exist_ok=True)
            vault.path.touch()
            for platform in ("youtube", "both", "bilibili"):
                configure(self.store, platform)

                def revoked(*args):
                    raise error(400, "keyInvalid")

                self.reply = revoked
                result = complete(self.store, model="fixture", effort="low")
                self.assertEqual(
                    result["status"], "ready" if platform == "bilibili" else "blocked"
                )
                self.reply = lambda *args: {
                    "items": [{"id": "UCBR8-60-B28hp2BmDPdntcQ"}]
                }
                self.assertEqual(
                    complete(self.store, model="fixture", effort="low")["status"],
                    "ready",
                )
            self.assertEqual(
                [endpoint for endpoint, args in self.calls], ["channels"] * 4
            )

    def test_discovery_quota_checkpoint_creator_pages_and_refill(self):
        def respond(endpoint, args):
            if endpoint == "search":
                self.assertEqual(
                    [
                        args[k]
                        for k in ("order", "type", "relevanceLanguage", "maxResults")
                    ],
                    ["relevance", "video", "en", "40"],
                )
                return {
                    "items": [
                        {
                            "id": {
                                "videoId": video(1 if "pageToken" not in args else 4)
                            },
                            "snippet": snippet(),
                        }
                    ],
                    "nextPageToken": "search-next",
                }
            if endpoint == "channels":
                return {
                    "items": [
                        {
                            "id": CHANNEL,
                            "contentDetails": {
                                "relatedPlaylists": {"uploads": "uploads"}
                            },
                        }
                    ]
                }
            self.assertEqual(endpoint, "playlistItems")
            self.assertEqual(args["playlistId"], "uploads")
            if len(self.calls) == 3:
                raise error(403, "quotaExceeded")
            return {
                "items": [
                    {
                        "snippet": {
                            **snippet(),
                            "resourceId": {
                                "videoId": video(2 if "pageToken" not in args else 3)
                            },
                            "videoOwnerChannelId": CHANNEL,
                            "videoOwnerChannelTitle": "Creator",
                        }
                    }
                ],
                "nextPageToken": "next",
            }

        self.reply = respond
        identifier = create_discovery(self.store, "youtube", curated=True)
        source = self.store.get(identifier)
        source["state"]["plan"] = source["state"]["plan"][:1]
        self.store.save(source)
        paused = execute_discovery(self.store, identifier)
        self.assertIn("quota", paused["reason"])
        self.assertNotIn(KEY, json.dumps(paused))
        resumed = execute_discovery(self.store, identifier)
        self.assertEqual(len(resumed["state"]["candidates"]), 3)
        self.assertEqual(resumed, self.store.get(identifier))
        self.assertEqual(
            [call[0] for call in self.calls],
            ["search", "channels", "playlistItems", "playlistItems", "playlistItems"],
        )
        self.assertEqual(self.calls[-1][1]["pageToken"], "next")
        report = discovery_report(self.store, identifier)
        self.assertEqual(
            report["youtube_api"], {"search_requests": 1, "other_requests": 4}
        )
        set_profile(self.store, ["math"])
        run = self.store.get(
            create_recommendation(
                self.store,
                "youtube",
                identifier,
                assessment_model="fixture",
                reasoning_effort="low",
            )
        )
        self.assertEqual(
            recommendation_report(self.store, run["id"])["youtube_api"],
            {"search_requests": 0, "other_requests": 0},
        )
        run["state"]["candidate_pool"] = []
        self.assertTrue(refill_candidates(self.store, run, lambda: 60, lambda: None))
        self.assertEqual(self.calls[-1][1]["pageToken"], "search-next")
        self.assertEqual(
            recommendation_report(self.store, run["id"])["youtube_api"],
            {"search_requests": 1, "other_requests": 0},
        )
        self.assertEqual(self.store.get(identifier)["state"], resumed["state"])
        registry = {
            key: json.loads(payload)
            for key, payload in self.store.db.execute(
                "SELECT item_key,payload FROM discovery_registry WHERE kind='candidate'"
            )
        }
        self.assertEqual(registry, resumed["state"]["candidates"])
        self.assertFalse(refill_candidates(self.store, run, lambda: 60, lambda: None))
        self.assertNotIn(
            KEY, json.dumps(report) + json.dumps(self.store.requests(identifier))
        )

    def test_balanced_collection_resumes_after_first_batch_without_duplicate_requests(
        self,
    ):
        set_profile(self.store, ["math"])
        rid = create_recommendation(
            self.store, "youtube", assessment_model="fixture", reasoning_effort="low"
        )
        run = self.store.get(rid)
        pool = []
        for i in range(120):
            item = api.listings([{"id": {"videoId": video(i)}, "snippet": snippet()}])[
                0
            ]
            item["origins"] = [
                {
                    "family_id": "math",
                    "domains": ["mathematics"] if i < 80 else ["music"],
                }
            ]
            pool.append(item)
        run["state"].update(phase="enrich", candidate_pool=pool)

        def reply(endpoint, args):
            self.assertEqual(endpoint, "videos")
            ids = args["id"].split(",")
            self.assertLessEqual(len(ids), 50)
            if len(self.calls) == 2:
                raise error(403, "quotaExceeded")
            items = [metadata(v) for v in reversed(ids)]
            if len(self.calls) == 1:
                items.pop()
                items[0]["statistics"].pop("likeCount")
            return {"items": items}

        self.reply = reply

        def collect(run):
            collect_eligible_buffer(
                self.store,
                run,
                PublicHttp(self.store, run),
                lambda: 60,
                lambda: self.store.save(run),
            )

        with self.assertRaisesRegex(AccessPaused, "quota"):
            collect(run)
        self.assertEqual(
            self.store.db.execute(
                "SELECT count(*) FROM engagement_snapshots"
            ).fetchone()[0],
            49,
        )
        run = self.store.get(rid)
        collect(run)
        self.assertEqual(
            run["state"]["collection"]["counts"], {"familiar": 71, "exploratory": 29}
        )
        self.assertEqual(len(run["state"]["buffer"]), 100)
        ids = [args["id"].split(",") for _, args in self.calls]
        self.assertEqual(ids[1], ids[2])
        self.assertFalse(set(ids[0]) & set(ids[2]))
        self.assertEqual(len(ids[0]), 50)
        self.assertEqual(len(ids[2]), 50)
        self.assertEqual(len(run["state"]["screening_rejections"]), 2)
        values = run["state"]["buffer"]
        self.assertEqual(
            rate_scores(values),
            rate_scores(
                [{**i, "engagement": {"views": 1000, "likes": 40}} for i in values]
            ),
        )
        self.assertTrue(all(v["duration_seconds"] == 602 for v in values))

        with patch(
            "broader_vids.recommendations.relevance_screening.select_shortlist",
            side_effect=AccessPaused("relevance paused"),
        ):
            for _ in range(2):
                run = self.store.get(rid)
                with self.assertRaisesRegex(AccessPaused, "relevance paused"):
                    enrich_buffer(
                        self.store,
                        run,
                        PublicHttp(self.store, run),
                        lambda: 60,
                        lambda: self.store.save(run),
                    )
                self.assertNotIn("candidate_pool", run["state"])
                self.assertEqual(len(self.calls), len(ids))
                self.assertTrue(run["state"]["shortlist_relevance"]["eligible"])

    def test_official_discovery_through_publication_with_cached_assessments(self):
        set_profile(self.store, ["math"])
        source = self.store.get(create_discovery(self.store, "youtube", curated=True))
        source["state"]["plan"] = [
            {"family_id": str(i), "query": f"Topic {i}", "domains": [domain]}
            for i, domain in enumerate(("mathematics", "mathematics", "ecology"))
        ]
        self.store.save(source)
        with self.store.db:
            for i in range(120):
                self.store.create(
                    "youtube",
                    {
                        "kind": "evidence",
                        "identity": {"canonical_id": "youtube:" + video(i)},
                    },
                    {},
                    commit=False,
                )

        def respond(endpoint, args):
            if endpoint == "channels":
                return {"items": []}
            if endpoint == "search":
                start = 40 * int(args["q"][-1])
                ids = [video(i) for i in range(start, start + 40)]
            else:
                self.assertEqual(endpoint, "videos")
                ids = reversed(args["id"].split(","))
            items = []
            for identifier in ids:
                entry = metadata(identifier)
                entry["snippet"].update(
                    title="Topic " + identifier, channelId="UC" + identifier * 2
                )
                if endpoint == "search":
                    entry = {"id": {"videoId": identifier}, "snippet": entry["snippet"]}
                items.append(entry)
            return {"items": items}

        def relevance(prompt, *_):
            self.assertNotIn(KEY, prompt)
            rows = json.loads(prompt.split("\n", 1)[1])["videos"]
            return {
                "videos": [
                    {
                        "index": row["index"],
                        "matches": row["intent_ids"],
                        "uncertain": [],
                    }
                    for row in rows
                ]
            }, None

        self.reply = respond
        identifier = create_recommendation(
            self.store,
            "youtube",
            source["id"],
            assessment_model="fixture",
            reasoning_effort="low",
        )
        with (
            patch(
                "broader_vids.recommendations.relevance_screening.worker_runner",
                return_value=relevance,
            ),
            patch(
                "broader_vids.recommendations.service.cached_quality",
                side_effect=lambda store, evidence: {
                    "evidence_run": evidence,
                    "quality": 80,
                    "duration_seconds": 602,
                    "summary": "Fixture assessment",
                    "unknowns": [],
                },
            ),
        ):
            result = execute_recommendation(self.store, identifier)
        self.assertEqual(result["status"], "completed", result["reason"])
        report = recommendation_report(self.store, identifier)
        self.assertEqual(
            report["youtube_api"], {"search_requests": 3, "other_requests": 3}
        )
        self.assertEqual(
            report["collection"]["counts"], {"familiar": 71, "exploratory": 29}
        )
        self.assertEqual(len(report["shortlist"]), 35)
        self.assertEqual(len(report["selected"]), 10)
        self.assertNotIn(KEY, json.dumps(report))

    def test_malformed_responses_do_not_produce_successful_receipts(self):
        with self.assertRaises(AccessPaused):
            api.test_key(KEY)
        run = self.store.get(create_discovery(self.store, "youtube", curated=True))
        session = PublicHttp(self.store, run)
        client = api.Client(session)
        for items, fetch in [
            (
                [
                    {
                        "id": {"videoId": video(1)},
                        "snippet": {**snippet(), "title": None},
                    }
                ],
                lambda: client.search("math"),
            ),
            ([{}] * 41, lambda: client.search("math")),
            (
                [
                    {
                        "id": CHANNEL,
                        "contentDetails": {"relatedPlaylists": {"uploads": []}},
                    }
                ],
                lambda: client.playlists([{"creator_id": CHANNEL}]),
            ),
            (
                [{**metadata(video(1)), "snippet": {**snippet(), "tags": [None]}}],
                lambda: client.videos([video(1)]),
            ),
        ]:
            self.reply = lambda *_: {"items": items}
            with self.assertRaises(AccessPaused):
                fetch()
            self.assertIsNone(session.last_receipt)
            self.assertNotEqual(self.store.requests(run["id"])[-1]["outcome"], "ok")

    def test_fresh_cache_exclusions_and_untrusted_entries(self):
        from broader_vids.recommendations.metadata import fetch_youtube_batch

        run = self.store.get(create_discovery(self.store, "youtube", curated=True))
        http = PublicHttp(self.store, run)
        items = api.listings(
            [{"id": {"videoId": video(i)}, "snippet": snippet()} for i in range(6)]
        )
        cached = {
            item["canonical_id"]: api.snapshot(metadata(item["video_id"]), {})
            for item in items[:4]
        }
        keys = list(cached)
        cached[keys[1]]["observed_at"] = "2001-01-01T00:00:00Z"
        cached[keys[2]]["source"] = "public_video_metadata"
        cached[keys[3]]["canonical_id"] = keys[0]
        self.reply = lambda endpoint, args: {
            "items": [metadata(vid) for vid in args["id"].split(",")]
        }
        results = fetch_youtube_batch(
            self.store,
            http,
            {},
            items + [items[4]],
            cached,
            lambda item: item != items[5],
            lambda: None,
        )
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(
            self.calls[0][1]["id"].split(","), [video(i) for i in range(1, 5)]
        )
        self.assertEqual(len(results), 5)

    def test_missing_uploads_skip_only_the_affected_creator(self):
        run = self.store.get(create_discovery(self.store, "youtube", curated=True))
        session = PublicHttp(self.store, run)
        client = api.Client(session)
        self.reply = Mock(
            side_effect=[
                error(404, "playlistNotFound"),
                error(403, "playlistItemsNotAccessible"),
                error(403, "quotaExceeded"),
                error(403, "forbidden"),
            ]
        )
        for _ in range(2):
            self.assertEqual(client.uploads(CHANNEL, "uploads", None), ([], None))
            self.assertIsNone(session.last_receipt)
        for reason in ("quota", "Preferences"):
            with self.assertRaisesRegex(AccessPaused, reason):
                client.uploads(CHANNEL, "uploads", None)
        receipts = self.store.requests(run["id"])
        self.assertEqual(
            [r["detail"] for r in receipts], ["HTTP 404"] + ["HTTP 403"] * 3
        )

    def test_channel_batch_response_order_and_redirect_rejection(self):
        creators = [{"creator_id": "UC" + str(i) * 22} for i in range(4)]
        self.reply = lambda endpoint, args: {
            "items": [
                {
                    "id": entry["creator_id"],
                    "contentDetails": {
                        "relatedPlaylists": {"uploads": "UU" + entry["creator_id"][2:]}
                    },
                }
                for entry in reversed(creators)
            ]
        }
        client = api.Client(key=KEY)
        result = client.playlists(creators)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(result), 4)
        self.assertEqual(result["UC" + "2" * 22], "UU" + "2" * 22)
        with patch.object(client.opener, "open") as opener:
            opener.return_value.__enter__.return_value.geturl.return_value = (
                "https://example.org/"
            )
            with self.assertRaisesRegex(AccessPaused, "redirect"):
                client.playlists(creators)
            self.assertEqual(opener.call_count, 1)

    def test_single_video_and_mismatched_or_duplicate_ids(self):
        for items, status in [
            ([metadata(video(1))], "completed"),
            ([metadata(video(2))], "paused"),
            ([metadata(video(1))] * 2, "paused"),
            ([], "paused"),
        ]:
            self.reply = lambda *args: {"items": items}
            result = refresh_metadata(self.store, "youtube:" + video(1))
            self.assertEqual(result["status"], status)
        self.assertEqual(api.duration("P1DT2H3M4S"), 93784)
        self.assertIsNone(api.duration("PT"))
        self.assertEqual(
            self.store.db.execute(
                "SELECT count(*) FROM engagement_snapshots"
            ).fetchone()[0],
            1,
        )

    def test_retries_cancellation_and_redacted_errors(self):
        run = self.store.get(create_discovery(self.store, "youtube", curated=True))
        sleeper = Mock()
        http = PublicHttp(self.store, run, sleeper=sleeper)
        client = api.Client(http)
        self.reply = Mock(
            side_effect=[
                TimeoutError(),
                error(503, "server"),
                error(429, "rateLimitExceeded", {"Retry-After": "6"}),
                {"items": []},
            ]
        )
        self.assertEqual(client.search("English query"), ([], None))
        self.assertEqual([call.args[0] for call in sleeper.call_args_list], [1, 2, 6])
        for code, reason, message in [
            (403, "accessNotConfigured", "Enable"),
            (400, "keyInvalid", "Preferences"),
            (403, "quotaExceeded", "quota"),
        ]:
            self.reply = Mock(side_effect=error(code, reason))
            with self.assertRaisesRegex(AccessPaused, message) as caught:
                client.search("mathematics")
            self.assertNotIn(KEY, str(caught.exception))
        http.cancelled = threading.Event()
        http.cancelled.wait = lambda delay: http.cancelled.set()
        self.reply = Mock(side_effect=TimeoutError)
        with self.assertRaises(BudgetExhausted):
            client.search("mathematics")
        self.assertEqual(self.reply.call_count, 1)
        with self.assertRaises(ValueError):
            client.request("https://example.org")

    def test_review_accepts_video_ids_starting_with_a_hyphen(self):
        from broader_vids.cli.arguments import parser

        args = parser().parse_args(["youtube-review", "a" * 32, "--", "-123456789A"])
        self.assertEqual(args.video_id, "-123456789A")

    def test_guided_review_uses_current_pause_and_never_resumes_on_open(self):
        from broader_vids.cli import main
        from broader_vids.recommendations.batch import create_batch, batch_report
        from broader_vids.recommendations.retries import (
            record_interruption,
            open_browser_review,
        )

        set_profile(self.store, ["math"])
        options = {"assessment_model": "fixture", "reasoning_effort": "low"}
        for combined in (False, True):
            if combined:
                parent = self.store.get(create_batch(self.store, **options))
                parent["status"] = "paused"
                parent["state"]["stop_cause"] = {"platform": "youtube"}
                self.store.save(parent)
                run = self.store.get(parent["state"]["children"]["youtube"])
                owner = parent["id"]
            else:
                owner = create_recommendation(self.store, "youtube", **options)
                run = self.store.get(owner)
            run["status"] = "paused"
            run["state"]["phase"] = "assess"
            record_interruption(
                run,
                "youtube:" + video(1),
                {
                    "category": "access",
                    "stage": "download",
                    "reason": "HTTP Error 403: Forbidden",
                },
            )
            self.store.save(run)
            if combined:
                batch, path = batch_report(self.store, owner)
                report = batch["platforms"]["youtube"]
                self.assertIn(
                    "I can play the video",
                    path.with_name("digest.md").read_text(encoding="utf-8"),
                )
            else:
                report = recommendation_report(self.store, owner)
            recovery = report["recovery"]
            self.assertIn("403", recovery["message"])
            review = recovery["browser_review"]
            self.assertEqual(review["run_id"], owner)
            self.assertEqual(review["stage"], "video download")
            self.assertEqual(
                review["choices"],
                ["I can play the video — resume", "Still checking", "Having trouble"],
            )
            with (
                patch("webbrowser.open", return_value=not combined) as browser,
                patch("broader_vids.cli.app.emit") as emit,
            ):
                self.assertEqual(
                    main(
                        [
                            "--data-dir",
                            str(self.store.root),
                            "youtube-review",
                            owner,
                            video(1),
                        ]
                    ),
                    0,
                )
                self.assertEqual(
                    emit.call_args.args[0], {**review, "browser_opened": not combined}
                )
                self.assertEqual(self.store.get(run["id"])["state"], run["state"])
                with self.assertRaises(ValueError):
                    open_browser_review(self.store, owner, video(2))
                if combined:
                    with self.assertRaises(ValueError):
                        open_browser_review(self.store, run["id"], video(1))
                run["state"]["recovery"]["url"] = "https://example.org/"
                self.store.save(run)
                with self.assertRaises(ValueError):
                    open_browser_review(self.store, owner, video(1))
                run["state"]["recovery"]["url"] = review["url"]
                run["status"] = "running"
                self.store.save(run)
                with self.assertRaises(ValueError):
                    open_browser_review(self.store, owner, video(1))
                browser.assert_called_once_with(
                    "https://www.youtube.com/watch?v=" + video(1), new=2
                )

    def test_missing_key_blocks_before_planning_and_legacy_buffer_is_rejected(self):
        self.read.side_effect = AccessPaused("Missing key")
        set_profile(self.store, ["math"])
        options = {"assessment_model": "fixture", "reasoning_effort": "low"}
        identifier = create_discovery(self.store, "youtube", **options)
        runner = Mock()
        self.assertEqual(
            execute_discovery(self.store, identifier, model_runner=runner)["status"],
            "paused",
        )
        runner.assert_not_called()
        self.assertFalse(self.calls)
        legacy = create_discovery(
            self.store, "youtube", curated=True, legacy_youtube=True
        )
        with self.assertRaisesRegex(ValueError, "provider"):
            create_recommendation(self.store, "youtube", legacy, **options)


class CredentialTests(unittest.TestCase):
    def test_cli_never_echoes_arguments_and_uses_a_hidden_prompt(self):
        from contextlib import redirect_stderr, redirect_stdout
        from broader_vids.cli import main

        with (
            tempfile.TemporaryDirectory() as directory,
            redirect_stdout(io.StringIO()) as output,
            redirect_stderr(io.StringIO()) as errors,
            patch(
                "broader_vids.youtube_key.dpapi",
                side_effect=lambda data, entropy, encrypt: data[::-1],
            ),
            patch("broader_vids.youtube_api.test_key"),
            patch("getpass.getpass", return_value=KEY) as prompt,
            patch("sys.stdin.isatty", return_value=True),
        ):
            prefix = ["--data-dir", directory, "youtube-key"]
            for args in (["set", KEY], [KEY], ["set", "--key=" + KEY]):
                with self.assertRaises(SystemExit):
                    main(prefix + args)
            prompt.assert_not_called()
            for op in ("set", "test", "status", "clear"):
                self.assertEqual(main(prefix + [op]), 0)
            prompt.assert_called_once()
            self.assertNotIn(KEY, output.getvalue() + errors.getvalue())

    def test_replace_test_clear(self):
        with tempfile.TemporaryDirectory() as directory:
            vault = Credentials(directory, lambda data, entropy, encrypt: data[::-1])
            validate = Mock()

            def run(operation, key=None):
                return manage(
                    directory, operation, key, credentials=vault, validate=validate
                )

            self.assertFalse(run("status")["configured"])
            self.assertEqual(run("set", KEY), {"configured": True, "ending": "1234"})
            self.assertNotIn(KEY.encode(), vault.path.read_bytes())
            validate.side_effect = AccessPaused("Rejected")
            with self.assertRaises(ValueError):
                run("set", KEY + "bad")
            self.assertEqual(vault.read(), KEY)
            validate.side_effect = None
            self.assertTrue(run("test")["configured"])
            self.assertEqual(run("set", KEY + "next")["ending"], "next")
            self.assertFalse(run("clear")["configured"])
            self.assertFalse(vault.path.exists())

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_dpapi_profile_binding(self):
        with (
            tempfile.TemporaryDirectory() as first,
            tempfile.TemporaryDirectory() as second,
        ):
            vault = Credentials(first)
            vault.save(KEY)
            self.assertNotIn(KEY.encode(), vault.path.read_bytes())
            self.assertEqual(vault.read(), KEY)
            other = Credentials(second)
            other.path.parent.mkdir(parents=True)
            other.path.write_bytes(vault.path.read_bytes())
            with self.assertRaises(AccessPaused):
                other.read()
