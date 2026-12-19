from contextlib import closing
from http.cookiejar import Cookie
from http.client import HTTPMessage
from urllib.response import addinfourl
import io
import json
import tempfile
import threading
import unittest
from unittest.mock import patch

from broader_vids.discovery.service import create_discovery
from broader_vids.http import BudgetExhausted, PublicHttp
from broader_vids.preferences import set_profile
from broader_vids.recommendations.service import (
    create_recommendation,
    execute_recommendation,
)
from broader_vids.recommendations.engagement import MetadataUnavailable
from broader_vids.recommendations.metadata import SnapshotPool
from broader_vids.storage import Store
from test_discovery import video
from test_recommendations import candidate


def cookie(name, value="private-session-value", domain=".youtube.com"):
    return Cookie(
        0,
        name,
        value,
        None,
        False,
        domain,
        True,
        True,
        "/",
        True,
        True,
        None,
        True,
        None,
        None,
        {},
    )


class Reply(io.BytesIO):
    def __init__(self, url):
        self.url = url
        super().__init__(b"{}")

    def geturl(self):
        return self.url


class MetadataSessionTests(unittest.TestCase):
    def test_evidence_receives_only_anonymous_youtube_visitor_cookies(self):
        from types import SimpleNamespace
        from broader_vids.recommendations.parallel import visitor_cookies

        expired = cookie("YSC")
        expired.expires = 1
        session = SimpleNamespace(
            run={"platform": "youtube"},
            transport="anonymous_http",
            request_gate=None,
            clock=None,
            sleeper=None,
            cookies=[
                cookie("VISITOR_INFO1_LIVE"),
                cookie("SID"),
                expired,
                cookie("YSC", domain=".notyoutube.com"),
            ],
        )
        self.assertEqual(
            [c.name for c in visitor_cookies(session, "youtube")],
            ["VISITOR_INFO1_LIVE"],
        )
        self.assertIsNone(visitor_cookies(session, "bilibili"))
        self.assertIsNone(visitor_cookies(None, "youtube"))

    def test_parallel_workers_keep_server_cookies_and_bilibili_remains_concurrent(self):
        for platform in ("youtube", "bilibili"):
            with (
                self.subTest(platform=platform),
                tempfile.TemporaryDirectory() as directory,
                closing(Store(directory)) as store,
            ):
                identifier = store.create(
                    platform, {"max_seconds": 60, "max_requests": 20}, {}
                )
                parent = PublicHttp(
                    store, store.get(identifier), anonymous_session=True
                )
                items = [
                    candidate(index + 1, platform)
                    for index in range(3 if platform == "youtube" else 2)
                ]
                barrier = threading.Barrier(2)
                calls = []
                openers = set()
                lock = threading.Lock()

                def collect(client, item):
                    self.assertIs(client.cookies, parent.cookies)
                    self.assertIs(client.request_gate, parent.request_gate)
                    if platform == "bilibili":
                        barrier.wait(timeout=3)
                        client.cookies.set_cookie(
                            cookie(item["canonical_id"], domain=".bilibili.com")
                        )
                    else:
                        with lock:
                            if calls:
                                self.assertIn(
                                    "VISITOR_INFO1_LIVE",
                                    {c.name for c in client.cookies},
                                )
                            client.cookies.set_cookie(cookie("VISITOR_INFO1_LIVE"))
                    with lock:
                        openers.add(client.opener)
                        calls.append(item["canonical_id"])
                    return {"views": 1000, "likes": 30}

                with SnapshotPool(
                    store, parent, lambda: 60, collect, enabled=True
                ) as pool:
                    pool.prefetch(items, lambda _: True, max_pending=len(items))
                    results = [pool.get(item, lambda: None) for item in items]
                self.assertEqual(pool.futures, {})
                self.assertEqual(len(calls), len(items))
                self.assertEqual(len(openers), 1 if platform == "youtube" else 2)
                if platform == "youtube":
                    self.assertEqual(calls, [item["canonical_id"] for item in items])
                self.assertNotIn("private-session-value", json.dumps(results))
                self.assertEqual(
                    len(list(parent.cookies)), 1 if platform == "youtube" else 2
                )

    def test_unavailable_bilibili_video_does_not_cancel_other_metadata_workers(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            closing(Store(directory)) as store,
        ):
            identifier = store.create(
                "bilibili", {"max_seconds": 60, "max_requests": 20}, {}
            )
            parent = PublicHttp(store, store.get(identifier), anonymous_session=True)
            items = [candidate(index + 1, "bilibili") for index in range(3)]

            def collect(client, item):
                if item["canonical_id"] == items[0]["canonical_id"]:
                    raise MetadataUnavailable("Temporary request failed (HTTP 504).", 4)
                return {"views": 1000, "likes": 30}

            with SnapshotPool(store, parent, lambda: 60, collect, enabled=True) as pool:
                pool.prefetch(items, lambda _: True)
                with self.assertRaises(MetadataUnavailable):
                    pool.get(items[0], lambda: None)
                self.assertFalse(pool.cancelled.is_set())
                self.assertIsNone(pool.first_error)
                self.assertEqual(pool.get(items[1], lambda: None)["likes"], 30)
                pool.prefetch(items[2:], lambda _: True)
                self.assertEqual(pool.get(items[2], lambda: None)["likes"], 30)
            self.assertEqual(pool.futures, {})

    def test_search_session_reaches_watch_requests_and_recovery_tracks_current_video(
        self,
    ):
        self.enterContext(
            patch("broader_vids.youtube_api.provider_settings", return_value={})
        )
        now, calls = [0.0], []
        videos = [video(1), video(2)]
        for item in videos:
            del item["videoRenderer"]["ownerText"]

        def sleep(delay):
            now[0] += delay

        def client(*args, **kwargs):
            return PublicHttp(*args, **kwargs, clock=lambda: now[0], sleeper=sleep)

        def respond(handler, request):
            headers = HTTPMessage()
            calls.append((now[0], request.get_header("Cookie")))
            if request.data:
                headers["Set-Cookie"] = "visitor=private-fixture; Path=/; Secure"
                body = json.dumps({"contents": videos})
            else:
                identifier = request.full_url.split("v=")[1][:11]
                player = {
                    "videoDetails": {"videoId": identifier, "lengthSeconds": "900"}
                }
                if len(calls) == 2:
                    player = {
                        "playabilityStatus": {
                            "status": "LOGIN_REQUIRED",
                            "reason": "Sign in to confirm you are not a bot",
                        }
                    }
                if len(calls) == 4:
                    player["playabilityStatus"] = {
                        "status": "LOGIN_REQUIRED",
                        "reason": "Sign in to confirm your age",
                    }
                body = "ytInitialPlayerResponse = " + json.dumps(player) + ";"
            response = addinfourl(
                io.BytesIO(body.encode()), headers, request.full_url, 200
            )
            response.msg = "OK"
            return response

        with (
            tempfile.TemporaryDirectory() as directory,
            closing(Store(directory)) as store,
            patch("urllib.request.HTTPSHandler.https_open", new=respond),
        ):
            set_profile(store, ["math"])
            discovery = create_discovery(store, "youtube", curated=True)
            source = store.get(discovery)
            source["state"].update(
                phase="queries",
                plan=source["state"]["plan"][:1],
                client_version="fixture",
            )
            store.save(source)
            rid = create_recommendation(
                store,
                "youtube",
                discovery,
                assessment_model="fixture",
                reasoning_effort="low",
            )
            first = execute_recommendation(store, rid, client)
            self.assertEqual(calls, [(0, None), (1, "visitor=private-fixture")])
            self.assertEqual(store.request_count(discovery), 1)
            self.assertEqual(store.request_count(rid), 1)
            failure = first["state"]["first_failure"]
            recovery = first["state"]["recovery"]
            self.assertFalse(failure["retryable"])
            self.assertEqual(failure["recovery"], recovery)
            self.assertEqual(recovery["action"], "review_youtube_access")
            self.assertIn("do not need to open", recovery["message"])
            second = execute_recommendation(store, rid, client)
            self.assertEqual(
                second["state"]["first_failure"], first["state"]["first_failure"]
            )
            current = second["state"]["recovery"]
            self.assertIn("after access is restored", current["message"])
            self.assertIn("LOGIN_REQUIRED", second["reason"])
            self.assertEqual(
                {current["url"], recovery["url"]}, {candidate(i)["url"] for i in (1, 2)}
            )
            self.assertIsNone(calls[2][1])
            final = execute_recommendation(store, rid, client)
            self.assertNotIn("recovery", final["state"])
            self.assertEqual(store.request_count(rid), 4)
            self.assertNotIn(
                "private-fixture",
                json.dumps([final, store.requests(rid), store.requests(discovery)]),
            )

    def test_metadata_requests_use_one_second_pacing_and_respect_deadline(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            closing(Store(directory)) as store,
        ):
            for platform, interval, seconds in (
                ("youtube", 1, 30),
                ("bilibili", 1, 30),
                ("youtube", 1, 0.5),
            ):
                with self.subTest(platform=platform, seconds=seconds):
                    now, starts = [0.0], []

                    def sleep(delay):
                        now[0] += delay

                    identifier = store.create(
                        platform, {"max_seconds": seconds, "max_requests": 4}, {}
                    )
                    first = PublicHttp(
                        store,
                        store.get(identifier),
                        clock=lambda: now[0],
                        sleeper=sleep,
                        anonymous_session=True,
                    )
                    other = store.create(
                        platform, {"max_seconds": seconds, "max_requests": 4}, {}
                    )
                    second = PublicHttp(
                        store,
                        store.get(other),
                        anonymous_session=True,
                        clock=first.clock,
                        sleeper=sleep,
                        request_gate=first.request_gate,
                    )
                    url = (
                        "https://www.youtube.com/watch?v=0000000001A"
                        if platform == "youtube"
                        else "https://api.bilibili.com/x/web-interface/view"
                    )

                    def reply(request, timeout):
                        starts.append(now[0])
                        return Reply(request.full_url)

                    with patch("urllib.request.OpenerDirector.open", side_effect=reply):
                        first.get(url)
                        if seconds < interval:
                            with self.assertRaises(BudgetExhausted):
                                second.get(url)
                            self.assertEqual(now[0], seconds)
                            self.assertEqual(starts, [0.0])
                        else:
                            second.get(url)
                            self.assertEqual(starts, [0.0, interval])
                            self.assertEqual(store.request_count(other), 1)
                        self.assertEqual(store.request_count(identifier), 1)
