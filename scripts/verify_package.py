import io
import json
from pathlib import Path
import re
import sys
import tarfile
from urllib.parse import unquote
import zipfile


def main(archive_path):
    root = Path(__file__).resolve().parent.parent
    manifest = json.loads((root / "package.json").read_text(encoding="utf-8"))
    expected_python = manifest["version"].replace("-alpha.", "a")
    from broader_vids.learning.presets import starter_preferences

    starter_preferences()
    with tarfile.open(archive_path) as archive:
        names = archive.getnames()
        private = {
            "access",
            "api-key.dat",
            ".localdata",
            ".cache",
            ".venv",
            ".git",
            "node_modules",
            "PHASE3_HANDOVER.md",
            "PROJECT_PLAN.md",
            "PLAN.md",
            "PHASES.md",
            "AUDIT.md",
            "my-plan.md",
            ".test-tmp",
            "research",
            "validation",
            ".env",
        }
        assert not any(private.intersection(Path(name).parts) for name in names), (
            "Private file in package"
        )
        for launcher in (
            "broader-vids",
            "plugin-install",
            "runtime-lock",
            "runtime-storage",
            "profile-data",
        ):
            name = f"package/bin/{launcher}.cjs"
            assert name in names, f"Missing launcher module: {name}"
        for group in ("core", "evidence", "asr"):
            required = f"package/python/{group}-requirements.txt"
            assert required in names, (
                f"Missing runtime dependency file: {required}. "
                "Include it in the source checkout and npm package."
            )
        wheel_names = [name for name in names if name.endswith(".whl")]
        assert (
            len(wheel_names) == 1
            and f"broader_vids-{expected_python}-" in wheel_names[0]
        )
        for name in names:
            item = archive.getmember(name)
            if item.isfile() and not name.endswith(".whl"):
                source = root / Path(name).relative_to("package")
                assert source.resolve().is_relative_to(root), name
                assert (
                    source.is_file()
                    and archive.extractfile(item).read() == source.read_bytes()
                ), name
        with zipfile.ZipFile(
            io.BytesIO(archive.extractfile(wheel_names[0]).read())
        ) as wheel:
            packaged = set(wheel.namelist())
            assert not any(
                private.intersection(Path(name).parts)
                or "__pycache__" in name
                or name.endswith((".pyc", ".sqlite3", ".sqlite3-wal", ".sqlite3-shm"))
                for name in packaged
            ), "Private or generated file in wheel"
            for source in (root / "src/broader_vids").rglob("*"):
                if not source.is_file() or "__pycache__" in source.parts:
                    continue
                name = source.relative_to(root / "src").as_posix()
                assert name in packaged and wheel.read(name) == source.read_bytes(), (
                    name
                )
            for retired in (
                "catalogs",
                "sampling",
                "experiments",
                "diagnostics",
                "audio",
                "audio_worker",
                "readiness",
                "learning/migration",
                "recommendations/legacy",
            ):
                assert f"broader_vids/{retired}.py" not in packaged
        documents = [
            root / "README.md",
            *(root / "skills").rglob("*.md"),
            *(root / "docs").rglob("*.md"),
        ]
        for source in documents:
            for link in re.findall(
                r"\]\(([^)]+)\)", source.read_text(encoding="utf-8")
            ):
                if ":" in link or link.startswith("#"):
                    continue
                target = (source.parent / unquote(link.split("#")[0])).resolve()
                assert target.is_file(), f"Broken link in {source.name}: {link}"
                if target.is_relative_to(root):
                    assert "package/" + target.relative_to(root).as_posix() in names, (
                        f"Unshipped linked file: {link}"
                    )
        plugin = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
        assert plugin["version"] == manifest["version"]
        onboarding = plugin["extensions"]["com.openai"]["onboardingSkill"]
        assert "package/" + onboarding.removeprefix("./") in names
        catalog = json.loads(
            (root / ".agents/plugins/marketplace.json").read_text(encoding="utf-8")
        )
        entry = next(
            item for item in catalog["plugins"] if item["name"] == plugin["name"]
        )
        assert catalog["name"] == "broader-vids"
        assert entry["source"] == {
            "source": "npm",
            "package": "broader-vids",
            "version": "latest",
            "registry": "https://registry.npmjs.org",
        }
        assert entry["policy"] == {
            "installation": "AVAILABLE",
            "authentication": "ON_USE",
        }
        claude_plugin = json.loads(
            (root / ".claude-plugin/plugin.json").read_text(encoding="utf-8")
        )
        assert claude_plugin["name"] == "broader-vids"
        assert claude_plugin["version"] == manifest["version"]
        claude_files = {".claude-plugin/plugin.json", ".claude-plugin/marketplace.json"}
        assert claude_files.issubset(manifest["files"])
        assert {
            name
            for name in names
            if name.startswith("package/.claude-plugin/")
            and archive.getmember(name).isfile()
        } == {"package/" + name for name in claude_files}, (
            "Unexpected Claude metadata or version-recovery files"
        )
        assert "package/.claude-plugin/plugin.json" in names
        claude_catalog = json.loads(
            (root / ".claude-plugin/marketplace.json").read_text(encoding="utf-8")
        )
        assert claude_catalog["name"] == "broader-vids"
        assert claude_catalog["plugins"][0]["name"] == claude_plugin["name"]
        assert claude_catalog["plugins"][0]["source"] == {
            "source": "npm",
            "package": "broader-vids",
            "version": "latest",
            "registry": "https://registry.npmjs.org",
        }
        assert "package/.claude-plugin/marketplace.json" in names
        assert "package/skills/claude-host.md" in names
        routing = "Read [the Claude host guide](../claude-host.md) and follow it instead of the Codex-specific instructions below."
        for skill in (
            "broader-vids",
            "broader-vids-setup",
            "broader-vids-dashboard",
            "broader-vids-reset",
            "broader-vids-clean",
        ):
            for asset in ("SKILL.md", "agents/openai.yaml"):
                name = f"package/skills/{skill}/{asset}"
                assert name in names, f"Missing skill asset: {name}"
            skill_text = (root / "skills" / skill / "SKILL.md").read_text(
                encoding="utf-8"
            )
            assert routing in skill_text, f"Missing Claude host routing: {skill}"
        assert (root / "skills/claude-host.md").is_file()
    print(
        f"Verified {Path(archive_path).name}: current source, assets, documentation links, versions and private-state exclusions."
    )


if __name__ == "__main__":
    if len(sys.argv) > 2:
        raise SystemExit("Usage: uv run scripts/verify_package.py [ARCHIVE.tgz]")
    root = Path(__file__).resolve().parent.parent
    version = json.loads((root / "package.json").read_text(encoding="utf-8"))["version"]
    main(sys.argv[1] if len(sys.argv) == 2 else root / f"broader-vids-{version}.tgz")
