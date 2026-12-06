import os
from pathlib import Path, PureWindowsPath
import shutil


_WINDOWS = os.name == "nt"
MISSING_CODEX_REMEDY = (
    "Run setup --check to find the current Codex CLI. Omit an old desktop path from that check. "
    "If the check finds no CLI, install Codex CLI and add it to PATH."
)


def codex_command():
    if not _WINDOWS:
        executable = shutil.which("codex")
        return [executable] if executable else None

    configured = os.environ.get("BROADER_VIDS_CODEX_EXE", "").strip()
    if configured:
        path = PureWindowsPath(configured)
        if not path.is_absolute() or path.suffix.lower() != ".exe":
            raise ValueError(
                "Set BROADER_VIDS_CODEX_EXE to the full path of a Windows .exe file."
            )
        try:
            Path(configured).stat()
        except PermissionError:
            # Let the subprocess verify execute access under the host policy.
            pass
        return [configured]

    npm_script = None
    for directory in os.get_exec_path():
        if not directory:
            continue
        folder = Path(directory.strip('"'))
        executable = folder / "codex.exe"
        try:
            if executable.is_file():
                return [str(executable)]
            if npm_script is None:
                script = (
                    folder / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
                )
                if script.is_file():
                    npm_script = script
        except OSError:
            continue
    node = shutil.which("node") if npm_script else None
    return [node, str(npm_script)] if node else None
