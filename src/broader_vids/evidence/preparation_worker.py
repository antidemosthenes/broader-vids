import http.cookiejar
import json
import os
import subprocess
import sys
import time
import math
import tempfile

from broader_vids.evidence.media import EvidencePending, public_error
from broader_vids.evidence.failures import save_failure
from broader_vids.processes import ProcessCleanupError
from broader_vids.evidence.service import _require_current_rubric, prepare_evidence
from broader_vids.processes import _terminate, start_owned, release_owned
from broader_vids.storage import Store
from broader_vids.storage import utc_now


COOKIE_FIELDS = (
    "version",
    "name",
    "value",
    "port",
    "port_specified",
    "domain",
    "domain_specified",
    "domain_initial_dot",
    "path",
    "path_specified",
    "secure",
    "expires",
    "discard",
    "comment",
    "comment_url",
    "rfc2109",
)


def _prepare_bounded_owned(
    root,
    identifier,
    asr_model,
    seconds,
    byte_limit,
    cookie_jar,
    cancelled,
    attempt_token=None,
    lease_owner=None,
    youtube_pacing=None,
):
    Store.validate_id(identifier)
    if (
        type(byte_limit) is not int
        or byte_limit < 0
        or type(seconds) not in {int, float}
        or not math.isfinite(seconds)
        or seconds <= 0
    ):
        raise ValueError(
            "Preparation requires positive finite time and a nonnegative byte allowance."
        )
    if cancelled.is_set():
        raise InterruptedError("Media preparation was cancelled before launch.")
    cookies = (
        [
            {
                **{field: getattr(cookie, field) for field in COOKIE_FIELDS},
                "rest": cookie._rest,
            }
            for cookie in cookie_jar
        ]
        if cookie_jar is not None
        else None
    )
    payload = json.dumps(
        {
            "root": str(root),
            "run_id": identifier,
            "asr_model": asr_model,
            "seconds": seconds,
            "bytes": byte_limit,
            "cookies": cookies,
            "youtube_pacing": youtube_pacing,
            "attempt_token": attempt_token,
            "lease_owner": lease_owner,
        }
    ).encode()
    if len(payload) > 64 * 1024:
        raise EvidencePending("The in-memory preparation request exceeds 64 KiB.")
    options = (
        {
            "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP
            | subprocess.CREATE_NO_WINDOW
        }
        if os.name == "nt"
        else {"start_new_session": True}
    )
    diagnostics = tempfile.TemporaryFile()
    try:
        process = start_owned(
            [sys.executable, "-m", "broader_vids.evidence.preparation_worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=diagnostics,
            **options,
        )
    except BaseException:
        diagnostics.close()
        raise
    deadline, sent = time.monotonic() + seconds, False
    try:
        while process.poll() is None:
            if cancelled.is_set():
                raise InterruptedError("The parent cancelled media preparation.")
            left = deadline - time.monotonic()
            if os.fstat(diagnostics.fileno()).st_size > 1024 * 1024:
                raise EvidencePending("Preparation diagnostics exceeded 1 MiB.")
            if left <= 0:
                raise subprocess.TimeoutExpired("media preparation", seconds)
            try:
                process.communicate(
                    input=payload if not sent else None, timeout=min(0.2, left)
                )
            except subprocess.TimeoutExpired:
                pass
            sent = True
        if process.returncode:
            diagnostics.seek(max(0, os.fstat(diagnostics.fileno()).st_size - 4096))
            raise EvidencePending(
                "The preparation worker stopped. "
                + public_error(diagnostics.read().decode("utf-8", errors="replace")),
                retryable=True,
            )
    except BaseException as error:
        try:
            _terminate(process)
        finally:
            process.wait(timeout=5)
        diagnostics.seek(max(0, os.fstat(diagnostics.fileno()).st_size - 4096))
        error.stderr = public_error(
            diagnostics.read().decode("utf-8", errors="replace")
        )
        raise
    finally:
        try:
            release_owned(process)
        finally:
            try:
                if process.stdin is not None:
                    process.stdin.close()
            finally:
                diagnostics.close()


def interrupted_usage(progress, token, observed, limit):
    if not token or progress.get("token") != token:
        return limit, True
    uncertainty = progress.get("unreported_byte_bound", 0)
    return min(limit, max(observed, progress.get("new_bytes", 0)) + uncertainty), bool(
        uncertainty
    )


def prepare_bounded(
    root,
    identifier,
    asr_model,
    seconds,
    byte_limit,
    cookie_jar,
    cancelled,
    attempt_token=None,
    lease_owner=None,
    youtube_pacing=None,
):
    Store.validate_id(identifier)
    store = Store(root)
    try:
        with store.lease(identifier, owner=lease_owner) as owner:
            baseline = store.get(identifier)
            _require_current_rubric(baseline["settings"])
            prior = baseline["elapsed"]
            started = time.monotonic()
            try:
                return _prepare_bounded_owned(
                    root,
                    identifier,
                    asr_model,
                    seconds,
                    byte_limit,
                    cookie_jar,
                    cancelled,
                    attempt_token,
                    owner,
                    youtube_pacing,
                )
            except BaseException as error:
                if not isinstance(error, ProcessCleanupError):
                    current = store.get(identifier)
                    state = current["state"]
                    failure = save_failure(
                        current, error, state.get("stage", "preparation")
                    )
                    state["retryable_failure"] = failure["retryable"]
                    current.update(status="pending", reason=failure["reason"])
                    resources = state.setdefault("resources", {})
                    resources["preparation_seconds"] = max(
                        resources.get("preparation_seconds", 0),
                        baseline["state"]
                        .get("resources", {})
                        .get("preparation_seconds", 0)
                        + time.monotonic()
                        - started,
                    )
                    progress = state.get("preparation_progress", {})
                    before = (
                        baseline["state"]
                        .get("resources", {})
                        .get("media_download_bytes", 0)
                    )
                    observed = max(0, resources.get("media_download_bytes", 0) - before)
                    if attempt_token:
                        charge, upper_bound = interrupted_usage(
                            progress, attempt_token, observed, byte_limit
                        )
                        state.setdefault("preparation_usage", {})[attempt_token] = (
                            charge
                        )
                        state.setdefault("preparation_usage_details", {})[
                            attempt_token
                        ] = {
                            "observed_bytes": observed,
                            "charged_bytes": charge,
                            "upper_bound": upper_bound,
                            "interrupted": True,
                        }
                        state["preparation_receipt"] = attempt_token
                    store.save(current, ("preparation_interrupted", failure))
                    from broader_vids.evidence.retention import discard_failed_media

                    discard_failed_media(store, identifier, lease_owner=owner)
                raise
            finally:
                with store.db:
                    store.db.execute(
                        "UPDATE runs SET elapsed=MAX(elapsed,?),updated_at=? WHERE id=?",
                        (prior + time.monotonic() - started, utc_now(), identifier),
                    )
    finally:
        store.close()


def main():
    from broader_vids.evidence.updates import activate_downloader

    activate_downloader()
    payload = sys.stdin.buffer.read(64 * 1024 + 1)
    if len(payload) > 64 * 1024:
        raise ValueError("Preparation input exceeds its size limit.")
    request = json.loads(payload)
    jar = None
    if request["cookies"] is not None:
        jar = http.cookiejar.CookieJar()
        for cookie in request.pop("cookies"):
            jar.set_cookie(http.cookiejar.Cookie(**cookie))
    store = Store(request["root"])
    try:
        before = store.get(request["run_id"])["state"]["resources"][
            "media_download_bytes"
        ]
        prepare_evidence(
            store,
            request["run_id"],
            request["asr_model"],
            max_seconds=request["seconds"],
            max_new_bytes=request["bytes"],
            cookie_jar=jar,
            lease_owner=request.get("lease_owner"),
            attempt_token=request.get("attempt_token"),
            youtube_pacing=request.get("youtube_pacing"),
        )
        record_preparation_receipt(
            store, request["run_id"], request["attempt_token"], before
        )
    finally:
        store.close()


def record_preparation_receipt(store, identifier, token, before):
    if token is None:
        return
    with store.db:
        store.db.execute("BEGIN IMMEDIATE")
        total = store.db.execute(
            "SELECT json_extract(state,'$.resources.media_download_bytes') FROM runs WHERE id=?",
            (identifier,),
        ).fetchone()[0]
        usage = max(0, total - before)
        key = json.dumps(token)
        store.db.execute(
            "UPDATE runs SET state=json_set(state,'$.preparation_receipt',?,?,?, ?,json(?)),updated_at=? WHERE id=?",
            (
                token,
                "$.preparation_usage." + key,
                usage,
                "$.preparation_usage_details." + key,
                json.dumps(
                    {
                        "observed_bytes": usage,
                        "charged_bytes": usage,
                        "upper_bound": False,
                    }
                ),
                utc_now(),
                identifier,
            ),
        )


if __name__ == "__main__":
    main()
