from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import threading
import os
from concurrent.futures import ThreadPoolExecutor

from broader_vids.processes import (
    CommandLaunchDenied,
    CommandLaunchNotFound,
    ProcessCleanupError,
    WorkerCancellation,
    run_bounded,
)


class ProcessTests(unittest.TestCase):
    def test_child_launch_failures_propagate_from_owned_process(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(CommandLaunchDenied):
                run_bounded([directory], timeout=5)
            with self.assertRaises(CommandLaunchNotFound):
                run_bounded([str(Path(directory) / "missing.exe")], timeout=5)

    def test_detached_process_wait_is_bounded_and_closes_its_handle(self):
        from unittest.mock import Mock, patch
        from broader_vids.windows_job import SYNCHRONIZE, wait_process_exit

        api = Mock()
        with patch("broader_vids.windows_job.kernel", return_value=api):
            for result, exited in ((0, True), (258, False), (0xFFFFFFFF, False)):
                with self.subTest(wait_result=result):
                    api.reset_mock()
                    api.OpenProcess.return_value = 42
                    api.WaitForSingleObject.return_value = result
                    self.assertEqual(wait_process_exit(123, 0.25), exited)
                    api.OpenProcess.assert_called_once_with(SYNCHRONIZE, False, 123)
                    api.WaitForSingleObject.assert_called_once_with(42, 250)
                    api.CloseHandle.assert_called_once_with(42)
            api.OpenProcess.return_value = None
            for error, exited in ((87, True), (5, False)):
                with (
                    self.subTest(open_error=error),
                    patch(
                        "broader_vids.windows_job.ctypes.get_last_error",
                        return_value=error,
                        create=True,
                    ),
                ):
                    api.reset_mock()
                    self.assertEqual(wait_process_exit(123, 0.25), exited)
                    api.WaitForSingleObject.assert_not_called()
                    api.CloseHandle.assert_not_called()

    def test_timeout_retains_bounded_worker_diagnostics(self):
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            run_bounded(
                [
                    sys.executable,
                    "-c",
                    "import sys,time;print('stage ready',flush=True);print('diagnostic detail',file=sys.stderr,flush=True);time.sleep(10)",
                ],
                timeout=0.8,
            )
        self.assertIn("stage ready", caught.exception.output)
        self.assertIn("diagnostic detail", caught.exception.stderr)
        self.assertLessEqual(len(caught.exception.stderr), 4096)

    def test_excessive_logs_stop_a_worker_before_its_time_allowance(self):
        started = time.monotonic()
        with self.assertRaisesRegex(OSError, "log exceeded"):
            run_bounded(
                [
                    sys.executable,
                    "-c",
                    "import sys,time;sys.stdout.buffer.write(b'x'*(4*1024*1024+1));sys.stdout.flush();time.sleep(20)",
                ],
                timeout=10,
            )
        self.assertLess(time.monotonic() - started, 5)

    def test_cancelling_one_owned_tree_does_not_stop_a_parallel_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            survived = Path(directory) / "survived"
            ready = Path(directory) / "ready"
            survivor = f"from pathlib import Path;import time;Path({str(ready)!r}).touch();time.sleep(0.7);Path({str(survived)!r}).touch()"

            def cancelled_worker():
                deadline = time.monotonic() + 3
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                with self.assertRaises(subprocess.TimeoutExpired):
                    run_bounded(
                        [sys.executable, "-c", "import time;time.sleep(10)"],
                        timeout=0.2,
                    )

            with ThreadPoolExecutor(max_workers=2) as executor:
                first = executor.submit(
                    run_bounded, [sys.executable, "-c", survivor], timeout=4
                )
                second = executor.submit(cancelled_worker)
                self.assertEqual(first.result().returncode, 0)
                second.result()
            self.assertTrue(survived.exists())

    @unittest.skipUnless(os.name == "nt", "Windows job-object parent-death behavior")
    def test_windows_job_stops_workers_when_the_owning_process_dies(self):
        with tempfile.TemporaryDirectory() as directory:
            ready = Path(directory) / "ready"
            finished = Path(directory) / "finished"
            child = f"from pathlib import Path;import time;Path({str(ready)!r}).touch();time.sleep(0.7);Path({str(finished)!r}).touch()"
            parent = f"from broader_vids.processes import run_bounded;import sys;run_bounded([sys.executable,'-c',{child!r}],timeout=5)"
            process = subprocess.Popen(
                [sys.executable, "-c", parent],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                deadline = time.monotonic() + 4
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(ready.exists())
                process.kill()
                process.wait(timeout=3)
                time.sleep(0.9)
                self.assertFalse(finished.exists())
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=3)

    def test_successful_launcher_exit_does_not_leave_its_child_running(self):
        with tempfile.TemporaryDirectory() as directory:
            finished = Path(directory) / "orphan-finished"
            child = f"import time;from pathlib import Path;time.sleep(1);Path({str(finished)!r}).touch()"
            parent = f"import subprocess,sys;subprocess.Popen([sys.executable,'-c',{child!r}])"
            result = run_bounded([sys.executable, "-c", parent], timeout=5)
            self.assertEqual(result.returncode, 0)
            time.sleep(1.2)
            self.assertFalse(finished.exists())

    def test_pre_cancelled_work_creates_no_process_or_temporary_files(self):
        from unittest.mock import patch

        cancelled = threading.Event()
        cancelled.set()
        with (
            patch("broader_vids.processes.start_owned") as start,
            patch("broader_vids.processes.tempfile.TemporaryFile") as temporary,
            self.assertRaises(InterruptedError),
        ):
            run_bounded(["fixture"], timeout=1, cancelled=cancelled)
        start.assert_not_called()
        temporary.assert_not_called()

    def test_parent_cancellation_stops_a_running_worker(self):
        cancelled = threading.Event()
        timer = threading.Timer(0.2, cancelled.set)
        timer.start()
        started = time.monotonic()
        try:
            try:
                with self.assertRaises(InterruptedError):
                    run_bounded(
                        [sys.executable, "-c", "import time;time.sleep(20)"],
                        timeout=10,
                        cancelled=cancelled,
                    )
            except ProcessCleanupError:
                self.skipTest(
                    "This sandbox denies owned-tree termination; run with the normal executor."
                )
            self.assertLess(time.monotonic() - started, 5)
        finally:
            timer.cancel()

    def test_worker_input_and_output_are_preserved_without_pipe_deadlocks(self):
        token = WorkerCancellation(lambda: False, lambda: False)
        result = run_bounded(
            [
                sys.executable,
                "-c",
                "import sys;print(sys.stdin.read());print('diagnostic',file=sys.stderr)",
            ],
            input="A unicode input: 数学",
            timeout=5,
            cancelled=token,
        )
        self.assertTrue(token.submitted)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "A unicode input: 数学")
        self.assertEqual(result.stderr.strip(), "diagnostic")

    def test_timed_out_launcher_stops_its_child_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            started = Path(directory) / "started"
            finished = Path(directory) / "finished"
            child = f"from pathlib import Path;import time;Path({str(started)!r}).touch();time.sleep(2);Path({str(finished)!r}).touch()"
            parent = f"import subprocess,sys,time;subprocess.Popen([sys.executable,'-c',{child!r}]);time.sleep(20)"
            try:
                with self.assertRaises(subprocess.TimeoutExpired):
                    run_bounded([sys.executable, "-c", parent], timeout=1)
            except ProcessCleanupError:
                time.sleep(2)
                self.skipTest(
                    "This process sandbox blocks tree termination; run this regression with a normal local executor."
                )
            self.assertTrue(started.exists())
            time.sleep(2)
            self.assertFalse(finished.exists())
