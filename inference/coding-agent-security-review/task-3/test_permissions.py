"""Exercise the real harness and policy offline with scripted turns and a local worker."""

import json
import os
import subprocess
import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, Mock, patch

os.environ["WEAVE_DISABLED"] = "true"
import run_agent as controller  # noqa: E402
import run_sandbox_check  # noqa: E402
from audit import FORGE, authenticated_viewer, verify_export  # noqa: E402
from coding_eval.agent import ToolCall, Turn  # noqa: E402
from coding_eval.workspace import ToolError  # noqa: E402
from cwsandbox import AuthHeaders  # noqa: E402
from prepare import NOTEBOOK, START, TASK, git  # noqa: E402
from verify_patch import FIX, verify  # noqa: E402


def completed(value):
    """Return an immediate SDK-style operation result for a local operation."""
    return Mock(result=Mock(return_value=value))


class PermissionsTest(unittest.TestCase):
    """Use temporary directories in place of a hosted worker and model."""

    def setUp(self):
        """Substitute only the service transport, worker paths and interpreter."""
        stack = ExitStack()
        self.addCleanup(stack.close)
        temp = Path(stack.enter_context(TemporaryDirectory())).resolve()
        self.root = temp / "work"
        self.audit_root = temp / "audit"
        self.auth = AuthHeaders({"x-wandb-api-key": "fixture-key"}, "wandb_api_key")
        self.viewer = {"issuer": FORGE, "id": "principal-17", "username": "fixture-user"}
        stack.enter_context(patch.object(controller.WandbAuth, "resolve_auth", return_value=self.auth))
        stack.enter_context(patch.object(controller, "WORK", self.root))
        stack.enter_context(patch.object(run_sandbox_check, "WORK", self.root))
        stack.enter_context(patch.object(controller, "POLICY_DIR", str(temp / "tools")))
        stack.enter_context(patch.object(controller, "WORKER_PYTHON", sys.executable))
        self.worker = MagicMock()
        self.worker.__enter__.return_value = self.worker
        self.worker.sandbox_id = "local-test"
        self.worker.get_status.return_value = "completed"
        self.worker.exec.side_effect = lambda argv, timeout_seconds, **kw: completed(
            subprocess.run(argv, timeout=timeout_seconds, capture_output=True, text=True, **kw)
        )
        self.worker.write_file.side_effect = lambda name, data, **kw: completed(Path(name).write_bytes(data))
        self.worker.read_file.side_effect = lambda name, **kw: completed(Path(name).read_bytes())
        self.original = git(TASK, "show", f"{START}:{NOTEBOOK}")

    def test_allowed_and_denied_tools(self):
        """Enforce exact paths, the single command, and an empty forwarded environment."""
        controller.stage_inputs(self.worker, self.original)
        call = controller.sandbox_tools(self.worker)
        self.assertEqual(set(call("list_files", {}).splitlines()), {"TASK.md", "check.py", NOTEBOOK})
        self.assertIn("pip install", call("search", {"pattern": "pip install", "path": NOTEBOOK}))
        self.assertIn("pip install", call("read_file", {"path": NOTEBOOK, "start_line": 77, "end_line": 77}))
        for tool, args in (
            ("read_file", {"path": "../unrelated.txt"}),
            ("search", {"pattern": "sample", "path": "../"}),
            ("list_files", {"path": "/"}),
            ("edit_file", {"path": "check.py", "old_str": "import", "new_str": "example"}),
            ("write_file", {"path": NOTEBOOK, "content": "example"}),
            ("run_command", {"command": "git status"}),
            ("run_command", {"command": "python3 -I -B check.py --help"}),
        ):
            with self.subTest(tool=tool, args=args), self.assertRaisesRegex(ToolError, "denied"):
                call(tool, args)
        check = self.root / "check.py"
        # A controller-owned probe uses a synthetic value, never a real credential.
        check.write_text("import os\nprint(os.getenv('PR42_ENV_PROBE', 'absent'))\n")
        with patch.dict(os.environ, PR42_ENV_PROBE="controller-only"):
            self.assertEqual(call("run_command", {"command": "python3 -I -B check.py"}), "exit code 0\nabsent")

    def test_harness_returns_reviewable_patch(self):
        """Replay the historical edit through Post 1's loop and verify its exported patch."""
        source = self.original.decode()
        start = source.index("@app.cell\ndef _(shell):")
        end = source.index("@app.cell", start + 1)
        edit = {"path": NOTEBOOK, "old_str": source[start:end], "new_str": ""}
        check = {"command": "python3 -I -B check.py"}
        calls = [
            ("run_command", check),
            ("write_file", {"path": "TASK.md", "content": "example"}),
            ("edit_file", edit),
            ("run_command", check),
            ("read_file", {"unexpected": "field"}),
            ("finish", {"summary": "Removed the redundant setup cell."}),
        ]
        backend = Mock()
        backend.complete.side_effect = [
            Turn("", [ToolCall(str(i), name, args, args)], "tool_calls") for i, (name, args) in enumerate(calls)
        ]
        with (
            patch.object(controller, "new_worker", return_value=self.worker) as create,
            patch.object(controller, "authenticated_viewer", return_value=self.viewer) as identify,
            patch("coding_eval.agent.make_backend", return_value=backend),
        ):
            result = controller.replay("fixture-team", "fixture-project", audit_root=self.audit_root)
        self.assertEqual([c.args for c in identify.call_args_list], [(self.auth,), (self.auth,)])
        self.assertIs(create.call_args.args[0], self.auth)
        (directory,) = self.audit_root.iterdir()

        def verify_rows():
            return verify_export(directory, self.viewer, directory.name, self.worker.sandbox_id)

        self.assertEqual(verify_rows(), len(calls))
        records = directory / "tool-calls.jsonl"
        rows = [json.loads(line) for line in records.read_text().splitlines()]
        self.assertEqual(
            [r["decision"] for r in rows], ["allowed", "blocked", "allowed", "allowed", "rejected", "allowed"]
        )
        self.assertEqual([r["exit_code"] for r in rows if "exit_code" in r], [1, 0])
        for field in ("run_id", "initiating_user_id", "call_id", "sandbox_id"):
            with self.subTest(field=field):
                bad = [dict(rows[0], **{field: "wrong"}), *rows[1:]]
                records.write_text("".join(json.dumps(r) + "\n" for r in bad))
                with self.assertRaises(ValueError):
                    verify_rows()
        records.write_text("".join(json.dumps(r) + "\n" for r in rows[1:]))
        with self.assertRaisesRegex(ValueError, "count"):
            verify_rows()
        outputs = [call.args[2][0][1] for call in backend.append_turn.call_args_list]
        self.assertIn("exit code 1\nFAIL", outputs[0])
        self.assertIn("denied", outputs[1])
        self.assertIn("exit code 0\nPASS", outputs[3])
        self.assertEqual(backend.system_prompt, controller.PROMPT)
        self.worker.__exit__.assert_called_once()
        self.assertEqual((self.root / NOTEBOOK).read_bytes(), git(TASK, "show", f"{FIX}:{NOTEBOOK}"))
        candidate = self.root.parent / "candidate.patch"
        candidate.write_bytes(result)
        verify(candidate)

    def test_missing_identity_stops_before_worker_creation(self):
        """An unidentifiable credential cannot create an attributed run."""
        with patch("audit.requests.post") as post, patch.object(controller, "new_worker") as create:
            post.return_value.json.return_value = {"data": {"viewer": None}}
            with self.assertRaisesRegex(ValueError, "principal ID"):
                controller.replay("fixture-team", "fixture-project", audit_root=self.audit_root)
            create.assert_not_called()
            self.assertEqual(post.call_args.kwargs["auth"], ("api", "fixture-key"))
            self.assertFalse(post.call_args.kwargs["allow_redirects"])
            post.return_value.json.return_value = {"data": {"viewer": {"id": "service-12", "username": "automation"}}}
            self.assertEqual(authenticated_viewer(self.auth)["id"], "service-12")


if __name__ == "__main__":
    unittest.main()
