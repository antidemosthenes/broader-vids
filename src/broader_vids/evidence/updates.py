import gzip
import http.client
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zlib

from broader_vids import __version__
from broader_vids.http import AccessPaused, NoRedirect
from broader_vids.processes import run_bounded
from broader_vids.storage import exclusive_file

STABLE = re.compile(r"20\d{2}\.\d{1,2}\.\d{1,2}(?:\.\d+)?")
INDEX = "https://pypi.org/pypi/yt-dlp/json"
MAX_RESPONSE = 4 * 1024 * 1024


def release_key(value):
    if not isinstance(value, str) or not STABLE.fullmatch(value):
        raise ValueError("Unexpected yt-dlp version.")
    return tuple(map(int, value.split(".")))


def latest_release(timeout):
    request = urllib.request.Request(INDEX, headers={"Accept-Encoding": "gzip"})
    with urllib.request.build_opener(NoRedirect()).open(
        request, timeout=timeout
    ) as response:
        if response.headers.get("Content-Encoding") == "gzip":
            with gzip.GzipFile(fileobj=response) as compressed:
                data = compressed.read(MAX_RESPONSE + 1)
        else:
            data = response.read(MAX_RESPONSE + 1)
    if len(data) > MAX_RESPONSE:
        raise ValueError("Oversized release metadata.")
    info = json.loads(data)["info"]
    if info["name"] != "yt-dlp" or info["yanked"] is not False:
        raise ValueError("Unavailable yt-dlp release.")
    return info["version"]


def install_release(folder, release, deadline):
    with tempfile.TemporaryDirectory(dir=folder, prefix=".install-") as temp:
        target = Path(temp) / "packages"
        result = run_bounded(
            [
                "uv",
                "--no-config",
                "pip",
                "install",
                "--python",
                sys.executable,
                "--refresh-package",
                "yt-dlp",
                "--refresh-package",
                "yt-dlp-ejs",
                "--target",
                str(target),
                "--only-binary",
                ":all:",
                "--default-index",
                "https://pypi.org/simple",
                "--prerelease",
                "disallow",
                f"yt-dlp[default]=={release}",
            ],
            timeout=max(0.1, deadline - time.monotonic()),
            env={
                k: v for k, v in os.environ.items() if not k.upper().startswith("UV_")
            },
        )
        if result.returncode:
            raise ValueError("Downloader installation failed.")
        result = run_bounded(
            [
                sys.executable,
                "-I",
                "-c",
                "import sys; sys.path.insert(0,sys.argv[1]); "
                "from broader_vids.evidence.downloader import ManagedYoutubeDL; "
                "from broader_vids.evidence.bilibili_download import ReliableBilibiliIE; "
                "from importlib.metadata import version; print(version('yt-dlp'))",
                str(target),
            ],
            timeout=max(0.1, deadline - time.monotonic()),
        )
        if result.returncode or result.stdout.strip() != release:
            raise ValueError("Downloader compatibility check failed.")
        (target / ".verified").touch()
        for delay in (0, 0.1, 0.3, 0.6):
            if time.monotonic() + delay >= deadline:
                raise TimeoutError
            if delay:
                time.sleep(delay)
            try:
                target.rename(folder / release)
                return
            except PermissionError:
                if delay == 0.6:
                    raise


def installed_release(folder, baseline):
    current = baseline
    if folder.is_dir():
        for item in folder.iterdir():
            if (
                STABLE.fullmatch(item.name)
                and release_key(item.name) > release_key(current)
                and item.resolve() == item
                and (item / ".verified").is_file()
                and (item / "yt_dlp" / "__init__.py").is_file()
            ):
                current = item.name
    return current


def check_downloader(root, remaining):
    runtime = Path(sys.prefix).resolve()
    if (
        runtime != root / "runtimes" / __version__
        or not (runtime / "broader-vids-build.json").is_file()
    ):
        return None
    folder = runtime / "downloader"
    current = version("yt-dlp")
    deadline = time.monotonic() + min(45, remaining)
    try:
        folder.mkdir(exist_ok=True)
        if folder.resolve() != folder:
            raise ValueError("Invalid downloader folder.")
        with exclusive_file(folder / "update.lock", 0) as lock:
            current = installed_release(folder, current)
            if not lock or remaining < 1:
                return {"status": "deferred", "version": current}
            latest = latest_release(min(5, remaining))
            status = "current"
            if release_key(latest) > release_key(current):
                install_release(folder, latest, deadline)
                current = latest
                status = "updated"
            if len(list((root / ".launcher").glob("*.use.json"))) == 1:
                for entry in folder.iterdir():
                    if (
                        STABLE.fullmatch(entry.name)
                        and release_key(entry.name) < release_key(current)
                        and (entry / ".verified").is_file()
                        and entry.resolve() == entry
                        and entry.is_dir()
                    ):
                        shutil.rmtree(entry, ignore_errors=True)
            return {"status": status, "version": current}
    except (
        AccessPaused,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        EOFError,
        RecursionError,
        http.client.HTTPException,
        zlib.error,
        subprocess.SubprocessError,
    ):
        return {
            "status": "fallback",
            "version": current,
            "warning": "Could not check or install the latest yt-dlp. Keeping the working release.",
        }


def activate_downloader():
    folder = Path(sys.prefix).resolve() / "downloader"
    if folder.is_dir() and folder.resolve() == folder:
        baseline = version("yt-dlp")
        current = installed_release(folder, baseline)
        if current != baseline:
            sys.path.insert(0, str(folder / current))
