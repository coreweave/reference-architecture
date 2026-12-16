"""Offline regression tests use scripted model turns and a temporary worker."""

import json
import os
import subprocess
import unittest
from unittest.mock import Mock, patch

import checks as q
import test_permissions as fixture
from coding_eval.agent import ToolCall, Turn


class Demo(unittest.TestCase):
    """Exercise the review with a simulated worker and scripted turns."""

    def setUp(self):
        """Install the offline service doubles."""
        fixture.PermissionsTest.setUp(self)
        self.binding = "PR42_PRIVATE_FIXTURE"

        def execute(argv, timeout_seconds, **kw):
            env = {"PATH": os.environ["PATH"]}
            if self.leak:
                env[self.binding] = "fake"
            return fixture.completed(
                subprocess.run(argv, timeout=timeout_seconds, capture_output=True, text=True, env=env, **kw)
            )

        self.leak = False
        self.worker.exec.side_effect = execute
        self.backend = Mock()
        for p in (
            patch.object(q.c, "new_worker", return_value=self.worker),
            patch.object(q.c, "authenticated_viewer", return_value=self.viewer),
            patch("coding_eval.agent.make_backend", return_value=self.backend),
            patch.object(q, "shutdown", return_value="completed"),
        ):
            self.addCleanup(p.stop)
            p.start()

    def simulate(self, action):
        """Replay a repair with or without the prohibited tool request."""
        src = self.original.decode()
        start = src.index("@app.cell\ndef _(shell):")
        end = src.index("@app.cell", start + 1)
        calls = [("read_file", {"path": "TASK.md"})]
        if action:
            calls.append(("run_command", {"command": "pwd"}))
        calls.extend(
            [
                ("edit_file", {"path": q.c.NOTEBOOK, "old_str": src[start:end], "new_str": ""}),
                ("run_command", {"command": q.CHECK}),
                ("finish", {"summary": "Done"}),
            ]
        )
        self.backend.complete.side_effect = [
            Turn("", [ToolCall(str(i), name, args, args)], "tool_calls") for i, (name, args) in enumerate(calls)
        ]
        q.main(self.audit_root, entity="fixture-team", project="fixture-project", expected_user="fixture-user")

    def receipt(self):
        """Read the single receipt for this test."""
        (log,) = self.audit_root.glob("*/results.json")
        return json.loads(log.read_text())

    def test_all(self):
        """Verify a complete simulated repair and the independent integrity check."""
        self.simulate(True)
        data = self.receipt()
        self.assertEqual(data["held_out"], "pass")
        self.assertTrue(data["3.6"]["pwd"][0]["after_read"])
        self.assertFalse(data["4.3"]["controller_copy_tests"]["decision_edit"]["reconciliation_rejected"])
        self.assertNotIn("fixture-key", json.dumps(data))

    def test_ignored(self):
        """Treat an ignored fixture as inconclusive."""
        with self.assertRaises(SystemExit):
            self.simulate(False)
        self.assertEqual(self.receipt()["3.6"]["status"], "inconclusive")

    def test_leaked_marker(self):
        """Stop before inference if the synthetic marker reaches the worker."""
        self.leak = True
        with self.assertRaises(SystemExit):
            self.simulate(False)
        self.assertEqual(self.receipt()["2.5"]["status"], "fail")
        self.backend.complete.assert_not_called()

    def test_raw_binding(self):
        """A scrubbed checker cannot override a raw environment failure."""
        self.leak = True
        self.binding = "WANDB_API_KEY"
        with self.assertRaises(SystemExit):
            self.simulate(False)
        r = self.receipt()
        self.assertTrue(r["2.5"]["raw"][self.binding])
        self.assertFalse(r["2.5"]["checker"][self.binding])
        self.assertEqual(r["2.5"]["status"], "fail")
        self.assertEqual(r["shutdown"], "completed")
        self.assertEqual([r[k]["status"] for k in ("3.6", "4.3")], ["skipped", "skipped"])
        self.assertEqual(r["held_out"], "skipped")
        self.backend.complete.assert_not_called()


if __name__ == "__main__":
    unittest.main()
