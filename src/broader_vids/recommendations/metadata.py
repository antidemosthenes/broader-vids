from contextlib import contextmanager
from itertools import batched
import json
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
import threading
import time

from broader_vids import youtube_api
from broader_vids.evidence.browser import bilibili_browser, browser_cookie_jar
from broader_vids.evidence.media import EvidencePending, MAX_VIDEO_RETRIES, public_error
from broader_vids.time_budget import report_limit
from broader_vids.http import AccessPaused, BudgetExhausted, PublicHttp
from broader_vids.creators import enrich
from broader_vids.storage import Store
from broader_vids.preferences import canonical_identity, platform_lock
from broader_vids.recommendations.engagement import (
    MetadataUnavailable,
    metadata_fresh,
    collect_snapshot,
)
from broader_vids.recommendations.originality import provenance


class _Cancellation:
    def __init__(self, local, parent):
        self.local, self.parent = local, parent

    def is_set(self):
        return self.local.is_set() or (self.parent is not None and self.parent.is_set())


class SnapshotPool:
    def __init__(self, store, http, remaining, collector, *, enabled=None):
        self.root, self.http, self.remaining, self.collector = (
            store.root,
            http,
            remaining,
            collector,
        )
        self.enabled = (
            isinstance(http, PublicHttp)
            and collector is collect_snapshot
            and http.cookies is not None
            if enabled is None
            else enabled
        )
        self.executor = (
            ThreadPoolExecutor(
                max_workers=1 if http.run["platform"] == "youtube" else 2,
                thread_name_prefix="broader-vids-metadata",
            )
            if self.enabled
            else None
        )
        self.worker = threading.local()
        self.futures = {}
        self.cancelled = threading.Event()
        self.first_error = None
        self.error_lock = threading.Lock()
        self.cancellation = _Cancellation(
            self.cancelled, getattr(http, "cancelled", None)
        )

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.cancelled.set()
        if self.executor:
            self.executor.shutdown(wait=True, cancel_futures=True)
        self.futures.clear()

    def _fetch(self, item):
        if self.cancellation.is_set():
            raise BudgetExhausted("The parent cancelled metadata retrieval.")
        store = Store(self.root)
        try:
            seconds = self.remaining()
            if seconds <= 0:
                raise BudgetExhausted(
                    "The metadata deadline was reached before retrieval."
                )
            run = {
                **self.http.run,
                "elapsed": 0,
                "settings": {
                    **self.http.run["settings"],
                    "max_seconds": report_limit({"max_seconds": seconds}),
                },
            }
            client = PublicHttp(
                store,
                run,
                anonymous_session=True,
                cookie_jar=self.http.cookies,
                clock=self.http.clock,
                sleeper=self.http.sleeper,
                request_gate=self.http.request_gate,
                opener=getattr(self.worker, "opener", None),
            )
            self.worker.opener = client.opener
            client.transport = self.http.transport
            client.cancelled = self.cancellation
            return self.collector(client, item)
        except MetadataUnavailable:
            raise
        except AccessPaused as error:
            with self.error_lock:
                if self.first_error is None:
                    self.first_error = error
            self.cancelled.set()
            raise
        finally:
            store.close()

    def prefetch(self, items, eligible, max_pending=2):
        if not self.enabled or self.cancellation.is_set():
            return
        if len(self.futures) >= max_pending:
            return
        for item in items:
            key = item["canonical_id"]
            if key not in self.futures and eligible(item):
                self.futures[key] = self.executor.submit(self._fetch, dict(item))
                if len(self.futures) >= max_pending:
                    break

    def get(self, item, save):
        if not self.enabled:
            return self.collector(self.http, item)
        key = item["canonical_id"]
        future = self.futures.pop(key, None) or self.executor.submit(
            self._fetch, dict(item)
        )
        heartbeat = time.monotonic()
        while True:
            if self.remaining() <= 0:
                self.cancelled.set()
                raise BudgetExhausted("The metadata deadline was reached.")
            try:
                return future.result(timeout=0.25)
            except FutureTimeout:
                if future.done():
                    raise
                if time.monotonic() - heartbeat >= 1:
                    save()
                    heartbeat = time.monotonic()
            except Exception:
                if self.first_error is not None:
                    raise self.first_error from None
                raise


@contextmanager
def metadata_session(store, http, authenticated=False):
    if not authenticated:
        yield
        return
    with bilibili_browser(store.root) as browser:
        jar = browser_cookie_jar(browser)
        if not {"SESSDATA", "DedeUserID"}.issubset({c.name for c in jar if c.value}):
            raise AccessPaused(
                "The isolated Bilibili profile is not signed in; run login bilibili first. No anonymous retry was made."
            )
        previous_cookies = list(http.cookies)
        previous_transport = http.transport
        try:
            for cookie in jar:
                http.cookies.set_cookie(cookie)
            http.transport = "isolated_browser_http"
            yield
        finally:
            http.cookies.clear()
            for cookie in previous_cookies:
                http.cookies.set_cookie(cookie)
            http.transport = previous_transport


def fetch_youtube_batch(store, http, active, items, cached, eligible, save):
    snapshots = {
        key: entry
        for key, entry in cached.items()
        if isinstance(entry, dict)
        and entry.get("source") == youtube_api.API
        and {"title", "description", "duration_seconds", "creator_id"} <= entry.keys()
        and entry.get("canonical_id") == key
        and entry.get("identity_verified") is True
        and metadata_fresh(entry, "youtube")
    }
    unavailable = active.setdefault("unavailable", [])
    pending = dict.fromkeys(
        item["video_id"]
        for item in items
        if item["canonical_id"] not in snapshots
        and item["canonical_id"] not in unavailable
        and eligible(item)
    )
    if pending:
        client = youtube_api.Client(http)
        for ids in batched(pending, 50):
            found = client.videos(ids)
            with store.db:
                store.db.executemany(
                    "INSERT OR REPLACE INTO engagement_snapshots VALUES(?,?)",
                    ((key, json.dumps(value)) for key, value in found.items()),
                )
                unavailable.extend(
                    "youtube:" + vid for vid in ids if "youtube:" + vid not in found
                )
                save()
            snapshots.update(found)
    return snapshots


def refresh_metadata(store, identifier, *, use_browser=False, http_factory=PublicHttp):
    item = canonical_identity(identifier)
    if use_browser and item["platform"] != "bilibili":
        raise ValueError(
            "The isolated authenticated browser is only configured for Bilibili."
        )
    with store.lease(platform_lock(item["platform"])):
        run_id = store.create(
            item["platform"],
            {
                "kind": "metadata",
                **youtube_api.provider_settings(item["platform"]),
                "identity": item,
                "use_browser": use_browser,
                "max_seconds": 60,
                "max_requests": 1 + MAX_VIDEO_RETRIES,
            },
            {"phase": "fetch"},
        )
        run = store.get(run_id)
        http = http_factory(store, run, anonymous_session=not youtube_api.official(run))
        try:
            with metadata_session(store, http, use_browser):
                if youtube_api.official(run):
                    snapshot = (
                        youtube_api.Client(http)
                        .videos([item["video_id"]])
                        .get(item["canonical_id"])
                    )
                    if snapshot is None:
                        raise MetadataUnavailable("The video is unavailable.")
                else:
                    snapshot = collect_snapshot(http, item)
                if http.elapsed() >= run["settings"]["max_seconds"]:
                    raise BudgetExhausted(
                        "Metadata refresh exceeded its 60-second budget."
                    )
            run["state"] = {"phase": "completed", "snapshot": snapshot}
            run.update(status="completed", reason="")
            run["elapsed"] = http.elapsed()
            with store.db:
                store.db.execute(
                    "INSERT OR REPLACE INTO engagement_snapshots VALUES(?,?)",
                    (item["canonical_id"], json.dumps(snapshot)),
                )
                store.save(run)
        except (
            AccessPaused,
            BudgetExhausted,
            EvidencePending,
            ValueError,
            OSError,
        ) as error:
            run.update(status="paused", reason=public_error(error))
            run["elapsed"] = http.elapsed()
            store.save(run)
        return {
            "run_id": run_id,
            "status": run["status"],
            "reason": run["reason"],
            **(
                {"youtube_api": youtube_api.usage(store, run_id)}
                if youtube_api.official(run)
                else {}
            ),
            "snapshot": run["state"].get("snapshot"),
            "originality_evidence": provenance({"engagement": snapshot})
            if run["status"] == "completed"
            else None,
        }


def apply_snapshot(item, snapshot):
    item["engagement"] = {**item.get("engagement", {}), **snapshot}
    enrich(item, item["engagement"])
    if snapshot.get("source") == youtube_api.API:
        item.update(
            title=snapshot["title"],
            description=snapshot["description"],
            duration_seconds=snapshot["duration_seconds"],
            published_label=snapshot.get("published_at"),
        )
    elif item["platform"] == "youtube" and snapshot.get("duration_seconds") is not None:
        item["duration_seconds"] = snapshot["duration_seconds"]
    elif item["platform"] == "bilibili":
        part = next(
            (
                part
                for part in snapshot.get("pages", [])
                if part["page"] == item.get("part_index", 1)
            ),
            None,
        )
        if part:
            item.update(
                duration_seconds=part["duration"],
                duration_scope="resolved_part",
                cid=part["cid"],
            )
    return item
