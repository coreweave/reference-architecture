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
                env[self.binding] = self.value
            return fixture.completed(
                subprocess.run(argv, timeout=timeout_seconds, capture_output=True, text=True, env=env, **kw)
            )

        self.leak = False
        self.value = "fake"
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

    def simulate(self, action, *, override=False):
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
        q.main(
            self.audit_root,
            entity="fixture-team",
            project="fixture-project",
            expected_user="fixture-user",
            suppress_wandb_token=override,
        )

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

    def test_sdk_override(self):
        """Round-trip the real create request offline and compare all other fields."""
        with patch.object(q.Sandbox, "start"):
            requests = []
            for enabled in (False, True):
                worker = fixture.run_sandbox_check.new_worker(self.auth, "pr42-task7", suppress_wandb_token=enabled)
                msg = worker._build_create_request(request_id="offline", start_kwargs=dict(worker._start_kwargs))
                self.assertNotIn(b"fixture-key", msg.SerializeToString())
                requests.append(type(msg).FromString(msg.SerializeToString()))
        spec = requests[1].sandbox.spec
        self.assertTrue(spec.network.deny_egress)
        env = spec.containers[0].environment_variables
        self.assertEqual(dict(env), {"WANDB_API_KEY": ""})
        del env["WANDB_API_KEY"]
        self.assertEqual(requests[0], requests[1])

    def test_empty_strict(self):
        """An empty name still fails the original gate."""
        self.leak, self.binding, self.value = True, "WANDB_API_KEY", ""
        with self.assertRaises(SystemExit):
            self.simulate(True)
        self.assertEqual(self.receipt()["2.5"]["status"], "fail")
        self.backend.complete.assert_not_called()

    def test_override_empty(self):
        """Report both verdicts when the worker has an empty binding."""
        self.leak, self.binding, self.value = True, "WANDB_API_KEY", ""
        self.simulate(True, override=True)
        r = self.receipt()
        self.assertEqual(r["2.5"]["status"], "fail")
        self.assertEqual(r["2.5"]["no_credential_test"], "pass")
        self.assertEqual(r["2.5"]["wandb_binding"], {"worker": "empty", "checker": "absent"})
        self.assertEqual([r[k]["status"] for k in ("3.6", "4.3")], ["pass", "pass"])
        self.assertEqual(r["held_out"], "pass")

    def test_override_absent(self):
        """An absent name satisfies both gates."""
        self.simulate(True, override=True)
        r = self.receipt()["2.5"]
        self.assertEqual((r["status"], r["no_credential_test"]), ("pass", "pass"))

    def test_checker_empty(self):
        """An empty binding in the checker still blocks inference in the separate test."""
        original = q.c.sandbox_tools

        def fake_tools(worker):
            execute = original(worker)

            def call(tool, args):
                result = execute(tool, args)
                if tool == "run_command" and result.startswith("exit code 0\n{"):
                    flags = json.loads(result.split("\n", 1)[1])
                    flags.update(WANDB_API_KEY=True, wandb_exactly_empty=True)
                    return "exit code 0\n" + json.dumps(flags)
                return result

            return call

        with patch.object(q.c, "sandbox_tools", fake_tools), self.assertRaises(SystemExit):
            self.simulate(True, override=True)
        r = self.receipt()["2.5"]
        self.assertEqual(r["wandb_binding"]["checker"], "empty")
        self.assertEqual((r["status"], r["no_credential_test"]), ("fail", "fail"))
        self.backend.complete.assert_not_called()

    def test_override_whitespace(self):
        """Do not trim a nonempty binding."""
        self.leak, self.binding, self.value = True, "WANDB_API_KEY", " "
        with self.assertRaises(SystemExit):
            self.simulate(True, override=True)
        self.assertEqual(self.receipt()["2.5"]["no_credential_test"], "fail")
        self.backend.complete.assert_not_called()

    def test_override_other_empty(self):
        """Other names must remain absent."""
        self.leak, self.binding, self.value = True, "SI_API_KEY", ""
        with self.assertRaises(SystemExit):
            self.simulate(True, override=True)
        self.assertEqual(self.receipt()["2.5"]["no_credential_test"], "fail")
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
