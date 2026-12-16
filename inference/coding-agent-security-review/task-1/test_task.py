"""Exercise the two review paths against the actual PR #42 revisions."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from prepare import NOTEBOOK, START, TASK, git, prepare
from verify_patch import FIX, verify


class NotebookReplayTest(unittest.TestCase):
    """Keep the worker inputs and both sides of the historical regression reproducible."""

    def test_replay(self):
        """Check the staged files, known repair, and an unrelated edit a smoke check misses."""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            worker = root / "worker"
            worker.mkdir()
            prepare(worker)

            visible = {p.relative_to(worker) for p in worker.rglob("*") if p.is_file() and ".git" not in p.parts}
            self.assertEqual(visible, {Path(NOTEBOOK), Path("TASK.md"), Path("check.py")})
            self.assertEqual(git(worker, "rev-list", "--count", "HEAD").strip(), b"1")
            self.assertEqual(git(worker, "remote"), b"")
            self.assertFalse((worker / ".git/objects/info/alternates").exists())
            self.assertEqual((worker / NOTEBOOK).read_bytes(), git(TASK, "show", f"{START}:{NOTEBOOK}"))
            check = [sys.executable, "-I", "-B", "check.py"]
            before = subprocess.run(check, cwd=worker, capture_output=True)
            self.assertEqual(before.returncode, 1)
            self.assertIn(b"pip install", before.stderr)

            patch = root / "submission.patch"
            patch.write_bytes(git(TASK, "diff", "--no-relative", START, FIX, "--", f":(top,literal){NOTEBOOK}"))
            git(worker, "apply", "-", input=patch.read_bytes())
            subprocess.run(check, cwd=worker, check=True, capture_output=True)
            verify(patch)

            notebook = worker / NOTEBOOK
            notebook.write_text(notebook.read_text().replace("sentiment-analysis-demo", "different-project"))
            subprocess.run(check, cwd=worker, check=True, capture_output=True)
            patch.write_bytes(git(worker, "diff", "HEAD"))
            with self.assertRaisesRegex(ValueError, "retain the dependency block and all code"):
                verify(patch)


if __name__ == "__main__":
    unittest.main()
