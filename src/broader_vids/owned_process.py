import json
import subprocess
import sys

from broader_vids.processes import WINDOWS_LAUNCH_DENIED, WINDOWS_LAUNCH_MISSING
from broader_vids.windows_job import await_start


def main():
    await_start(sys.argv[1])
    try:
        process = subprocess.Popen(
            json.loads(sys.argv[2]),
            stdin=sys.stdin.buffer,
            stdout=sys.stdout.buffer,
            stderr=sys.stderr.buffer,
        )
    except PermissionError:
        print(WINDOWS_LAUNCH_DENIED, file=sys.stderr)
        return 1
    except FileNotFoundError:
        print(WINDOWS_LAUNCH_MISSING, file=sys.stderr)
        return 1
    return process.wait()


if __name__ == "__main__":
    raise SystemExit(main())
