"""Process-level regression for interrupted worker supervision."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest

from scripts.runtime import ROOT


CHILD = """
from pathlib import Path
import sys
from time import sleep
from backend.app.supervisor import watch_worker

watch_worker()
Path(sys.argv[1]).touch()
sleep(20)
"""

SUPERVISOR = """
import sys
from backend.app.supervisor import start_job

with start_job([sys.executable, "-B", "-c", *sys.argv[1:]]) as child:
    child.wait()
"""


class WorkerSupervisionTests(unittest.TestCase):
    def test_supervised_child_loads_native_model_dependencies_and_exits(self):
        from backend.app.supervisor import start_job

        command = "from backend.app.supervisor import watch_worker; watch_worker(); import pyarrow"
        with start_job([sys.executable, "-B", "-c", command], cwd=ROOT) as child:
            self.assertEqual(child.wait(timeout=15), 0)

    def test_child_exits_when_supervising_process_is_killed(self):
        # Both processes inherit the output pipe. EOF proves that the child
        # exited too, independently of the supervising process's exit status.
        scratch = ROOT / ".cache"
        scratch.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=scratch, prefix="worker-liveness-") as folder:
            ready = Path(folder) / "child-started"
            with subprocess.Popen(
                [sys.executable, "-B", "-c", SUPERVISOR, CHILD, str(ready)],
                cwd=ROOT, stdout=subprocess.PIPE,
            ) as worker:
                try:
                    deadline = monotonic() + 10
                    while not ready.exists() and worker.poll() is None and monotonic() < deadline:
                        sleep(0.05)
                    self.assertTrue(ready.exists(), "The supervised child did not start.")
                    self.assertIsNone(worker.poll())
                finally:
                    if worker.poll() is None:
                        worker.kill()
                    worker.wait(timeout=5)
                self.assertEqual(worker.communicate(timeout=5)[0], b"")
