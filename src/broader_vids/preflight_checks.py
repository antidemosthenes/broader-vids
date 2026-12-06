import importlib
import json
import os
from pathlib import Path
import subprocess
import sys

from broader_vids.cli.environment import environment_report
from broader_vids.codex_cli import MISSING_CODEX_REMEDY, codex_command
from broader_vids.evidence.browser import bilibili_browser, browser_json
from broader_vids.processes import (
    CommandLaunchDenied,
    CommandLaunchNotFound,
    ProcessCleanupError,
    run_bounded,
)


def result(status, remedy, **values):
    return {"status": status, "remedy": remedy, **values}


def chatgpt_check():
    try:
        command = codex_command()
    except FileNotFoundError:
        return result("missing", MISSING_CODEX_REMEDY)
    except (OSError, ValueError) as error:
        return result("unusable", str(error))
    remedy = (
        "Run codex login and sign in with ChatGPT. Do not use an API key as a fallback."
    )
    if not command:
        return result("missing", MISSING_CODEX_REMEDY)
    environment = os.environ.copy()
    for name in (
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "OPENAI_BASE_URL",
        "OPENAI_API_BASE",
    ):
        environment.pop(name, None)
    try:
        report = run_bounded([*command, "login", "status"], env=environment, timeout=5)
    except ProcessCleanupError:
        return result(
            "unusable",
            "The host could not isolate a Codex worker. Check whether this session can start managed subprocesses, then retry.",
        )
    except CommandLaunchDenied:
        return result(
            "unusable",
            "Request permission to start the Codex CLI in this session, then retry setup.",
        )
    except CommandLaunchNotFound:
        return result("missing", MISSING_CODEX_REMEDY)
    except (OSError, subprocess.SubprocessError):
        return result(
            "unverified",
            "Check that the Codex CLI can run in this session, then retry.",
        )
    lines = set((report.stdout + "\n" + report.stderr).splitlines())
    if report.returncode == 0 and "Logged in using ChatGPT" in lines:
        return result("available", remedy)
    if "Not logged in" in lines or (
        report.returncode == 0
        and any(
            line.startswith(("Logged in using ", "API key configured"))
            for line in lines
        )
    ):
        return result("missing", remedy)
    return result(
        "unverified",
        "Check the output of codex login status in this session, then retry.",
    )


def bilibili_check(root, token):
    remedy = "Run login bilibili, finish sign-in in the browser, then run login bilibili --confirm."
    directory = root / "access/bilibili"
    if (directory / "switch-commit.json").exists():
        return result(
            "busy",
            "Open the dashboard, select Exclusions and Bilibili, then select Finish recovery before checking access again.",
        )
    if (directory / "browser.lock").exists():
        return result(
            "busy",
            "Close the active Bilibili operation, then retry. Do not remove a live browser lock.",
        )
    if not (directory / "profile").is_dir():
        return result("missing", remedy)
    try:
        with bilibili_browser(root, lock_token=token) as context:
            try:
                _, value = browser_json(
                    context,
                    "https://api.bilibili.com/x/web-interface/nav",
                    timeout=5000,
                )
            except Exception:
                return result(
                    "unverified",
                    "Bilibili access could not be checked. Check network access and retry.",
                )
            if isinstance(value, dict) and value.get("code") == -101:
                return result("missing", remedy)
            if (
                not isinstance(value, dict)
                or type(value.get("code")) is not int
                or not isinstance(value.get("data"), dict)
            ):
                return result(
                    "unverified",
                    "Bilibili returned an unsupported response. Retry access verification.",
                )
            data = value["data"]
            if value["code"] == -101 or data.get("isLogin") is False:
                return result("missing", remedy)
            if (
                value["code"] != 0
                or data.get("isLogin") is not True
                or type(data.get("mid")) is not int
                or data["mid"] <= 0
            ):
                return result(
                    "unverified",
                    "Bilibili access could not be verified. Retry or complete manual sign-in.",
                )
            return result("available", remedy, account_id=str(data["mid"]))
    except ValueError:
        return result(
            "busy" if (directory / "browser.lock").exists() else "unusable",
            "Close any active sign-in window. Install the evidence extra and Edge, Chrome, or Playwright Chromium, then retry.",
        )
    except Exception:
        return result(
            "unusable",
            "The browser could not start or close correctly. Install Edge, Chrome, or Playwright Chromium and retry.",
        )


def inspect(root, platform, token, asr, host="codex"):
    from broader_vids.worker_context import validate_host

    host = validate_host(host)
    environment = environment_report(root, host=host)
    checks = {
        name: {
            **item,
            "status": "unusable" if item["status"] == "unsupported" else item["status"],
        }
        for name, item in environment["required"].items()
    }
    for name in ("yt_dlp", "PIL", "opencc"):
        if name in checks and checks[name]["status"] == "available":
            try:
                importlib.import_module(name)
                if name == "opencc":
                    from broader_vids.discovery.languages import search_query

                    search_query("bilibili", "繁體中文")
            except Exception:
                checks[name] = {**checks[name], "status": "unusable"}
    if host == "codex":
        checks["chatgpt_sign_in"] = chatgpt_check()
    else:
        from broader_vids.claude_worker import auth_check

        checks["claude_sign_in"] = auth_check()
    if platform in {"bilibili", "both"}:
        checks["playwright"] = environment["conditional"]["playwright"]
        if checks["playwright"]["status"] == "available":
            checks["bilibili_access"] = bilibili_check(root, token)
    optional = dict(environment["optional"])
    if asr:
        checks["faster_whisper"] = optional.pop("faster_whisper")
        if checks["faster_whisper"]["status"] == "available":
            try:
                importlib.import_module("faster_whisper")
            except Exception:
                checks["faster_whisper"]["status"] = "unusable"
    return {
        "checks": checks,
        "warnings": {
            name: item
            for name, item in optional.items()
            if item["status"] != "available"
        },
    }


if __name__ == "__main__":
    if len(sys.argv) > 6:
        raise SystemExit("Expected at most one optional host argument.")
    print(
        json.dumps(
            inspect(
                Path(sys.argv[1]),
                sys.argv[2],
                sys.argv[3],
                sys.argv[4] == "asr",
                sys.argv[5] if len(sys.argv) > 5 else "codex",
            )
        )
    )
