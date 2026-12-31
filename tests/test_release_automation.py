import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import shutil
from string import Template
from types import SimpleNamespace
import subprocess
import sys
import tempfile
import tarfile
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import release_ci


class ReleaseAutomationTests(unittest.TestCase):
    def test_version_allocation_rollover_and_source_retries(self):
        source = "a" * 40
        for declared, public, expected in (
            ("0.1.19", "0.1.19", "1.0.0"),
            ("1.0.0", "0.9.99", "1.0.0"),
            ("1.0.0", "1.0.0", "1.0.1"),
            ("1.0.0", "1.0.9", "1.1.0"),
            ("1.0.0", "1.9.9", "2.0.0"),
            ("3.0.0", "1.9.9", "3.0.0"),
        ):
            with self.subTest(declared=declared, public=public):
                self.assertEqual(
                    release_ci.choose_version(declared, {"version": public}, source),
                    {"version": expected, "reused": False},
                )

        latest = {"version": "1.0.1", "broaderVidsRelease": {"sourceCommit": source}}
        self.assertEqual(
            release_ci.choose_version("1.0.0", latest, source),
            {"version": "1.0.1", "reused": True},
        )
        for declared, public, sha in (
            ("2.0.0", latest, source),
            ("1.0.0", None, source),
            ("1.0.0", {"version": "0.0.0-stage"}, source),
            ("1.0.0", latest, "bad"),
        ):
            with (
                self.subTest(declared=declared, public=public),
                self.assertRaises(ValueError),
            ):
                release_ci.choose_version(declared, public, sha)

    def test_tagged_unpublished_versions_are_reserved_and_same_source_retries_reuse_them(
        self,
    ):
        source, other = "a" * 40, "b" * 40
        for public, tagged_sources, expected, reused in (
            ({"version": "0.1.19"}, {"v0.1.19": other}, "1.0.0", False),
            ({"version": "0.1.19"}, {"v1.0.0": other}, "1.0.1", False),
            ({"version": "0.1.19"}, {"v1.0.0": other, "v1.0.1": source}, "1.0.1", True),
            (
                {"version": "1.0.0"},
                {"v1.0.9": other, "v2.0.0-beta.1": other},
                "1.1.0",
                False,
            ),
            ({"version": "1.0.0"}, {"v1.9.9": other}, "2.0.0", False),
            (
                {"version": "1.0.1", "broaderVidsRelease": {"sourceCommit": source}},
                {"v1.0.1": other},
                None,
                False,
            ),
        ):

            def git(*args):
                if args[0] == "tag":
                    return "\n".join(tagged_sources)
                return tagged_sources[
                    args[1].removeprefix("refs/tags/").removesuffix("^{commit}")
                ]

            with (
                self.subTest(public=public, tags=tagged_sources),
                patch.object(release_ci, "check", return_value={"version": "0.1.19"}),
                patch.object(release_ci, "registry", return_value=public),
                patch.object(release_ci, "git_value", side_effect=git),
                patch.object(
                    release_ci,
                    "source_commit",
                    side_effect=lambda commit: {"source_sha": commit, "recovery": True},
                ),
            ):
                if expected is None:
                    with self.assertRaisesRegex(ValueError, "immutable release tag"):
                        release_ci.plan(source)
                else:
                    result = release_ci.plan(source)
                    self.assertEqual(result["version"], expected)
                    self.assertEqual(result["tag"], "v" + expected)
                    self.assertEqual(result["reused"], reused)

    def test_completed_release_sync_preserves_dev_and_fails_on_conflict(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, origin = root / "repo", root / "origin"
            repo.mkdir()

            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args],
                    text=True,
                    stderr=subprocess.PIPE,
                ).strip()

            def commit_version(value):
                (repo / "version.txt").write_text(value, encoding="utf-8")
                git("add", "version.txt")
                git("commit", "-m", value)
                return git("rev-parse", "HEAD")

            def remote_dev():
                return git("ls-remote", "origin", "refs/heads/dev").split()[0]

            git("init", "--initial-branch=main")
            git("config", "user.name", "Test Release")
            git("config", "user.email", "test@example.org")
            git("init", "--bare", str(origin))
            git("remote", "add", "origin", str(origin))
            base = commit_version("0.1.19")
            git("branch", "dev", base)
            git("push", "origin", "dev")
            first = commit_version("1.0.0")
            with patch.object(release_ci, "ROOT", repo):
                self.assertEqual(release_ci.sync_dev(first)["status"], "updated")
                self.assertEqual(remote_dev(), first)
                self.assertEqual(release_ci.sync_dev(first)["status"], "up-to-date")
                second = commit_version("1.0.1")
                git("switch", "--detach", first)
                (repo / "work.txt").write_text("dev work", encoding="utf-8")
                git("add", "work.txt")
                git("commit", "-m", "Develop")
                dev_work = git("rev-parse", "HEAD")
                git("push", "origin", "HEAD:refs/heads/dev")

                self.assertEqual(release_ci.sync_dev(second)["status"], "updated")
                merged = remote_dev()
                self.assertEqual(
                    git("rev-list", "--parents", "-n", "1", merged).split(),
                    [merged, dev_work, second],
                )
                self.assertEqual(git("show", f"{merged}:version.txt"), "1.0.1")
                self.assertEqual(git("show", f"{merged}:work.txt"), "dev work")

                git("switch", "--detach", second)
                third = commit_version("1.0.2")
                git("switch", "--detach", merged)
                (repo / "concurrent.txt").write_text("later work", encoding="utf-8")
                git("add", "concurrent.txt")
                git("commit", "-m", "Concurrent dev update")
                concurrent = git("rev-parse", "HEAD")
                run = subprocess.run

                def advance_dev_before_push(command, *args, **kwargs):
                    if command[-3:] == ["push", "origin", "HEAD:refs/heads/dev"]:
                        git("push", "origin", f"{concurrent}:refs/heads/dev")
                    return run(command, *args, **kwargs)

                with (
                    patch.object(
                        release_ci.subprocess,
                        "run",
                        side_effect=advance_dev_before_push,
                    ),
                    self.assertRaisesRegex(ValueError, "concurrent push"),
                ):
                    release_ci.sync_dev(third)
                self.assertEqual(remote_dev(), concurrent)

                git("switch", "--detach", concurrent)
                divergent = commit_version("dev-only change")
                git("push", "origin", "HEAD:refs/heads/dev")
                with self.assertRaisesRegex(ValueError, "Resolve the merge"):
                    release_ci.sync_dev(third)
                self.assertEqual(remote_dev(), divergent)

    def test_dev_sync_job_requires_a_completed_github_release(self):
        workflow = yaml.safe_load(
            (release_ci.ROOT / ".github/workflows/release.yml").read_text()
        )
        job = workflow["jobs"]["sync-dev"]
        self.assertEqual(job["needs"], ["prepare", "github-release"])
        self.assertIn("needs.github-release.result == 'success'", job["if"])
        self.assertEqual(job["steps"][0]["with"]["fetch-depth"], 0)

    def test_publication_jobs_survive_skipped_ancestor_but_require_success_and_no_cancellation(
        self,
    ):
        workflow = yaml.safe_load(
            (release_ci.ROOT / ".github/workflows/release.yml").read_text()
        )
        self.assertIn("!cancelled()", workflow["jobs"]["prepare"]["if"])
        for name in ("publish", "github-release"):
            condition = workflow["jobs"][name]["if"]
            self.assertIn("!cancelled()", condition)
            for prepared, published, ready, cancelled, expected in (
                ("success", "success", "true", False, True),
                ("failure", "success", "true", False, False),
                ("skipped", "success", "true", False, False),
                ("success", "success", "false", False, False),
                ("success", "success", "true", True, False),
                ("success", "failure", "true", False, name == "publish"),
                ("success", "skipped", "true", False, name == "publish"),
            ):
                with self.subTest(
                    name=name,
                    prepared=prepared,
                    published=published,
                    ready=ready,
                    cancelled=cancelled,
                ):
                    expression = condition.replace("!cancelled()", repr(not cancelled))
                    expression = expression.replace(
                        "needs.prepare.result", repr(prepared)
                    )
                    expression = expression.replace(
                        "needs.publish.result", repr(published)
                    )
                    expression = expression.replace(
                        "needs.prepare.outputs.ready", repr(ready)
                    )
                    self.assertEqual(
                        eval(
                            expression.replace("&&", " and "), {"__builtins__": {}}, {}
                        ),
                        expected,
                    )

    def test_workflow_publishes_a_local_tarball_in_an_offline_npm_dry_run(self):
        workflow = yaml.safe_load(
            (release_ci.ROOT / ".github/workflows/release.yml").read_text()
        )
        script = next(
            step["run"]
            for step in workflow["jobs"]["publish"]["steps"]
            if step.get("name") == "Verify and publish the exact archive"
        )
        assignment = next(
            line.strip()
            for line in script.splitlines()
            if line.strip().startswith("archive=")
        )
        archive = Template(shlex.split(assignment)[0].partition("=")[2]).substitute(
            RELEASE_VERSION="0.0.0"
        )
        command = next(
            line.strip()
            for line in script.splitlines()
            if line.strip().startswith("npm publish ")
        )
        arguments = shlex.split(Template(command).substitute(archive=archive))
        npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
        self.assertIsNotNone(npm, "Release validation requires npm.")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / archive
            target.parent.mkdir()
            package = json.dumps(
                {
                    "name": "broader-vids-release-fixture",
                    "version": "0.0.0",
                    "license": "MIT",
                }
            ).encode()
            with tarfile.open(target, "w:gz") as packed:
                member = tarfile.TarInfo("package/package.json")
                member.size = len(package)
                packed.addfile(member, io.BytesIO(package))
            user_config, global_config = root / "user.npmrc", root / "global.npmrc"
            user_config.touch()
            global_config.touch()
            result = subprocess.run(
                [
                    npm,
                    *arguments[1:],
                    "--dry-run",
                    "--json",
                    "--registry=http://127.0.0.1:1",
                ],
                cwd=root,
                env={
                    **os.environ,
                    "NPM_CONFIG_USERCONFIG": str(user_config),
                    "NPM_CONFIG_GLOBALCONFIG": str(global_config),
                    "NPM_CONFIG_CACHE": str(root / "cache"),
                    "NPM_CONFIG_OFFLINE": "true",
                    "GIT_CONFIG_COUNT": "1",
                    "GIT_CONFIG_KEY_0": "protocol.allow",
                    "GIT_CONFIG_VALUE_0": "never",
                },
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            report = json.loads(result.stdout)
            published = report.get("broader-vids-release-fixture", report)
            self.assertEqual(published["name"], "broader-vids-release-fixture")
            self.assertEqual(published["version"], "0.0.0")

    def test_published_versions_are_reused_only_when_archive_matches_and_never_downgrade_latest(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "release.tgz"
            archive.write_bytes(b"verified")
            existing = {"dist": {"integrity": release_ci.integrity(archive)}}
            with patch.object(release_ci, "registry", return_value=existing):
                self.assertEqual(
                    release_ci.publication("0.1.1", archive)["action"], "reuse"
                )
                archive.write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "immutable"):
                    release_ci.publication("0.1.1", archive)
            for latest, succeeds in (
                ({"version": "0.1.0"}, True),
                ({"version": "0.2.0"}, False),
            ):
                with patch.object(release_ci, "registry", side_effect=[None, latest]):
                    if succeeds:
                        self.assertEqual(
                            release_ci.publication("0.1.1", archive)["action"],
                            "publish",
                        )
                    else:
                        with self.assertRaisesRegex(ValueError, "backwards"):
                            release_ci.publication("0.1.1", archive)

    def test_registry_propagation_is_bounded_and_wrong_integrity_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "release.tgz"
            archive.write_bytes(b"verified")
            existing = {"dist": {"integrity": release_ci.integrity(archive)}}
            clock = SimpleNamespace(value=0.0)

            def sleep(seconds):
                clock.value += seconds

            def processing(version, **kwargs):
                if clock.value < 360:
                    return None
                if version == "latest":
                    return {"version": "0.1.0" if clock.value < 420 else "0.1.1"}
                return existing

            with (
                patch.object(
                    release_ci,
                    "time",
                    SimpleNamespace(monotonic=lambda: clock.value, sleep=sleep),
                ),
                patch.object(release_ci.sys, "stderr", io.StringIO()) as log,
            ):
                with patch.object(
                    release_ci, "registry", side_effect=processing
                ) as lookup:
                    self.assertTrue(
                        release_ci.verify_published("0.1.1", archive)["verified"]
                    )
                    self.assertGreaterEqual(clock.value, 420)
                    self.assertLess(clock.value, 480)
                    self.assertIn(
                        "does not yet list broader-vids@0.1.1", log.getvalue()
                    )
                    self.assertIn("latest tag is 0.1.0", log.getvalue())
                    queries = [call.args[0] for call in lookup.call_args_list]
                    self.assertNotIn("0.1.1", queries[queries.index("latest") :])
                clock.value = 0
                with patch.object(release_ci, "registry", return_value=None):
                    with self.assertRaisesRegex(
                        ValueError, "15 minutes.*does not yet list"
                    ):
                        release_ci.verify_published("0.1.1", archive)
                    self.assertEqual(clock.value, 900)
                clock.value = 0
                with patch.object(
                    release_ci,
                    "registry",
                    side_effect=lambda version, **kwargs: None
                    if version == "latest"
                    else processing(version, **kwargs),
                ):
                    with self.assertRaisesRegex(ValueError, "latest tag is missing"):
                        release_ci.verify_published("0.1.1", archive)
                    self.assertEqual(clock.value, 900)
                clock.value = 0
                with patch.object(
                    release_ci,
                    "registry",
                    return_value={"dist": {"integrity": "wrong"}},
                ):
                    with self.assertRaisesRegex(ValueError, "differs"):
                        release_ci.verify_published("0.1.1", archive)
                    self.assertEqual(clock.value, 0)

    def test_github_assets_upload_once_and_reject_existing_differences(self):
        with tempfile.TemporaryDirectory() as directory:
            names = [*release_ci.filenames("0.1.1"), "release.json", "SHA256SUMS"]
            for name in names:
                (Path(directory) / name).write_bytes(name.encode())
            source = "a" * 40
            release = {
                "assets": [],
                "upload_url": "https://uploads.github.com/repos/antidemosthenes/broader-vids/releases/1/assets{?name}",
                "html_url": "https://github.com/antidemosthenes/broader-vids/releases/tag/v0.1.1",
            }
            assets = []

            def upload(request, **kwargs):
                name = urllib.parse.parse_qs(
                    urllib.parse.urlsplit(request.full_url).query
                )["name"][0]
                asset = {
                    "name": name,
                    "size": len(request.data),
                    "digest": "sha256:" + hashlib.sha256(request.data).hexdigest(),
                }
                assets.append(asset)
                return io.BytesIO(json.dumps(asset).encode())

            with (
                patch.dict(
                    os.environ, {"GH_TOKEN": "fixture-token", "RELEASE_SHA": source}
                ),
                patch.object(release_ci, "verify_artifacts"),
                patch.object(release_ci, "registry", return_value={"version": "0.1.1"}),
            ):
                with (
                    patch.object(
                        release_ci,
                        "request_json",
                        side_effect=[{"sha": source}, None, release],
                    ),
                    patch("urllib.request.urlopen", side_effect=upload),
                ):
                    self.assertTrue(
                        release_ci.github_release("0.1.1", directory)["verified"]
                    )
                self.assertEqual(len(assets), 5)
                release["assets"] = assets
                with (
                    patch.object(
                        release_ci,
                        "request_json",
                        side_effect=[{"sha": source}, release],
                    ),
                    patch(
                        "urllib.request.urlopen",
                        side_effect=AssertionError("Unexpected repeated upload"),
                    ),
                ):
                    self.assertTrue(
                        release_ci.github_release("0.1.1", directory)["verified"]
                    )
                assets[0]["digest"] = "wrong"
                with patch.object(
                    release_ci, "request_json", side_effect=[{"sha": source}, release]
                ):
                    with self.assertRaisesRegex(ValueError, "existing GitHub"):
                        release_ci.github_release("0.1.1", directory)
                with patch.object(
                    release_ci, "request_json", return_value={"sha": "b" * 40}
                ):
                    with self.assertRaisesRegex(ValueError, "tag"):
                        release_ci.github_release("0.1.1", directory)

    def test_ci_routes_development_pushes_and_separates_cancellation(self):
        workflow = yaml.safe_load(
            (release_ci.ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        )
        self.assertEqual(workflow[True]["push"]["branches"], ["**"])
        self.assertEqual(workflow[True]["pull_request"]["branches"], ["main"])
        for event, ref, quick, full in (
            ("push", "refs/heads/dev", True, False),
            ("push", "refs/heads/feature/test", True, False),
            ("push", "refs/heads/main", False, True),
            ("pull_request", "refs/pull/12/merge", False, True),
        ):
            for name, expected in (("quick-checks", quick), ("checks", full)):
                with self.subTest(event=event, ref=ref, job=name):
                    condition = workflow["jobs"][name]["if"]
                    condition = condition.replace("github.event_name", repr(event))
                    condition = condition.replace("github.ref", repr(ref))
                    self.assertEqual(
                        eval(
                            condition.replace("&&", " and ").replace("||", " or "),
                            {"__builtins__": {}},
                            {},
                        ),
                        expected,
                    )
        group = workflow["concurrency"]["group"]
        self.assertIn("github.event_name", group)
        self.assertIn("github.event.pull_request.number || github.ref", group)
        self.assertTrue(workflow["concurrency"]["cancel-in-progress"])
        self.assertEqual(
            workflow["jobs"]["checks"]["strategy"]["matrix"]["os"],
            ["ubuntu-latest", "windows-latest"],
        )
        commands = [
            step.get("run", "") for step in workflow["jobs"]["quick-checks"]["steps"]
        ]
        for test_file in (
            "test_youtube_api.py",
            "test_downloader_updates.py",
            "test_collection_series.py",
            "test_interest_alignment.py",
            "test_duration_ranking.py",
            "test_dashboard_rounds.py",
        ):
            self.assertIn(test_file, "\n".join(commands))
        for file in ("ci.yml", "release.yml"):
            workflow = yaml.safe_load(
                (release_ci.ROOT / ".github/workflows" / file).read_text(
                    encoding="utf-8"
                )
            )
            for job in workflow["jobs"].values():
                for step in job["steps"]:
                    if "uses" in step:
                        self.assertRegex(step["uses"], r"@[0-9a-f]{40}$")
            checks = [
                step.get("run", "") for step in workflow["jobs"]["checks"]["steps"]
            ]
            self.assertLess(
                checks.index("npm run check:web"),
                checks.index("npm run release:prepare"),
            )
        self.assertIn("npm test", commands)
        self.assertIn("npm run check:web", commands)
        self.assertNotIn("uv sync --locked --extra evidence", commands)
        self.assertFalse(any("playwright install" in command for command in commands))

    def test_workflow_releases_only_successful_push_checks_on_main(self):
        workflow = yaml.safe_load(
            (release_ci.ROOT / ".github/workflows/release.yml").read_text()
        )
        trigger = workflow[True]["workflow_run"]
        self.assertEqual(trigger["branches"], ["main"])
        self.assertEqual(trigger["workflows"], ["checks"])
        self.assertEqual(trigger["types"], ["completed"])
        condition = workflow["jobs"]["resolve"]["if"]
        for guard in (
            "github.event.workflow_run.conclusion == 'success'",
            "github.event.workflow_run.event == 'push'",
            "github.event.workflow_run.head_branch == 'main'",
            "github.event.workflow_run.head_repository.full_name == github.repository",
            "github.ref == 'refs/heads/main'",
        ):
            self.assertIn(guard, condition)

    def test_version_commits_resolve_to_their_source_and_do_not_release_newer_main(
        self,
    ):
        source, commit, newer = "a" * 40, "b" * 40, "c" * 40
        package = {"version": "0.1.1", "broaderVidsRelease": {"sourceCommit": source}}
        with patch.object(
            release_ci, "git_value", side_effect=[json.dumps(package), commit, source]
        ):
            self.assertEqual(
                release_ci.source_commit(commit),
                {"source_sha": source, "recovery": True},
            )
        with patch.object(
            release_ci, "git_value", side_effect=[json.dumps(package), commit, newer]
        ):
            self.assertEqual(
                release_ci.source_commit(newer),
                {"source_sha": newer, "recovery": False},
            )
        with (
            patch.object(
                release_ci,
                "source_commit",
                return_value={"source_sha": source, "recovery": True},
            ),
        ):
            self.assertTrue(release_ci.readiness(source, commit)["eligible"])
        with (
            patch.object(
                release_ci,
                "source_commit",
                return_value={"source_sha": newer, "recovery": False},
            ),
        ):
            self.assertFalse(release_ci.readiness(source, newer)["eligible"])
