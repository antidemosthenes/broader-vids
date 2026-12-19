import io
import json
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import Mock, patch

from broader_vids import __version__
from broader_vids.evidence import updates


class DownloaderUpdates(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.runtime = self.root / "runtimes" / __version__
        self.runtime.mkdir(parents=True)
        (self.runtime / "broader-vids-build.json").touch()
        self.folder = self.runtime / "downloader"
        self.enterContext(patch.object(sys, "prefix", str(self.runtime)))
        self.enterContext(patch.object(updates, "version", return_value="2026.9.30"))

    def test_setup_and_project_lock_are_consistent(self):
        root = Path(__file__).resolve().parents[1]
        packages = tomllib.loads((root / "uv.lock").read_text(encoding="utf8"))[
            "package"
        ]
        requirements = (root / "python/evidence-requirements.txt").read_text(
            encoding="utf8"
        )
        for name in ("yt-dlp", "yt-dlp-ejs"):
            package = next(item for item in packages if item["name"] == name)
            self.assertIn(name + "==" + package["version"] + " ", requirements)
            for wheel in package["wheels"]:
                self.assertIn(wheel["hash"], requirements)

    def test_updates_once_and_checks_every_time_without_downgrading(self):
        def install(command, **options):
            if command[0] == "uv":
                self.assertIn("--only-binary", command)
                self.assertIn("yt-dlp[default]==2026.12.12", command)
                target = Path(command[command.index("--target") + 1])
                (target / "yt_dlp").mkdir(parents=True)
                (target / "yt_dlp/__init__.py").touch()
            return Mock(returncode=0, stdout="2026.12.12")

        with (
            patch.object(
                updates,
                "latest_release",
                side_effect=["2026.12.12", "2026.12.12", "2026.8.1", TimeoutError()],
            ) as query,
            patch.object(updates, "run_bounded", side_effect=install) as runner,
        ):
            for status in ["updated", "current", "current", "fallback"]:
                result = updates.check_downloader(self.root, 60)
                self.assertEqual(result["status"], status)
                self.assertEqual(result["version"], "2026.12.12")
            self.assertEqual(query.call_count, 4)
            self.assertEqual(runner.call_count, 2)
        with patch.object(sys, "path", list(sys.path)):
            updates.activate_downloader()
            self.assertEqual(sys.path[0], str(self.folder / "2026.12.12"))

    def test_incomplete_failed_or_unstable_updates_keep_the_previous_version(self):
        partial = self.folder / "2027.1.1" / "yt_dlp"
        partial.mkdir(parents=True)
        (partial / "__init__.py").touch()
        with (
            patch.object(
                updates,
                "latest_release",
                side_effect=["2026.12.12.dev1", "2026.12.12", "2026.12.12"],
            ),
            patch.object(
                updates,
                "run_bounded",
                side_effect=[
                    Mock(returncode=1),
                    Mock(returncode=0),
                    Mock(returncode=1),
                ],
            ) as runner,
        ):
            for _ in range(3):
                result = updates.check_downloader(self.root, 60)
                self.assertEqual(result["status"], "fallback")
                self.assertEqual(result["version"], "2026.9.30")
                self.assertFalse((self.folder / "2026.12.12").exists())
            self.assertEqual(runner.call_count, 3)
        self.assertFalse(list(self.folder.glob(".install-*")))

    def test_skips_busy_expired_and_unmanaged_environments(self):
        self.folder.mkdir()
        with patch.object(updates, "latest_release") as query:
            self.assertIsNone(updates.check_downloader(self.root / "other", 30))
            self.assertEqual(
                updates.check_downloader(self.root, 0)["status"], "deferred"
            )
            with updates.exclusive_file(self.folder / "update.lock", 0):
                self.assertEqual(
                    updates.check_downloader(self.root, 30)["status"], "deferred"
                )
            query.assert_not_called()

    def test_damaged_compressed_reply_keeps_working_version(self):
        response = io.BytesIO(b"\x1f\x8b\x08" + bytes(7) + b"\xff" * 12)
        response.headers = {"Content-Encoding": "gzip"}
        with patch("urllib.request.build_opener") as opener:
            opener.return_value.open.return_value = response
            self.assertEqual(
                updates.check_downloader(self.root, 60)["status"], "fallback"
            )
        self.assertTrue(response.closed)

    def test_yanked_release_is_ignored(self):
        response = io.BytesIO(
            json.dumps(
                {"info": {"name": "yt-dlp", "version": "2026.12.12", "yanked": True}}
            ).encode()
        )
        response.headers = {}
        with patch("urllib.request.build_opener") as opener:
            opener.return_value.open.return_value = response
            self.assertEqual(
                updates.check_downloader(self.root, 60)["status"], "fallback"
            )
