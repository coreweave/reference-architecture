"""Per-attempt tool containers for the smoke and pilot runners."""

import json
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
from uuid import uuid4

from .workspace import HISTORY_DEPTH, ToolError

WORKER_IMAGE = "python@sha256:d1f53c761efb83cc3c238a8ee02e85384c7482f2b282fcbc817e5a38e3d55cd7"


def check_worker_image():
    if not shutil.which("docker"):
        raise RuntimeError("Install Docker to run isolated agent tools.")
    check = subprocess.run(["docker", "image", "inspect", WORKER_IMAGE],
                           capture_output=True, timeout=20)
    if check.returncode:
        raise RuntimeError(f"Start local Docker and pull the worker image: docker pull {WORKER_IMAGE}")


class IsolatedWorkspace:
    def __init__(self, read_only: bool):
        self.name = f"coding-eval-{uuid4().hex}"
        self.snapshot = tempfile.TemporaryDirectory(prefix="coding-eval-snapshot-")
        self.read_only = read_only

    @classmethod
    def create(cls, mirror: Path, base_sha: str, *, read_only: bool, allow_any_command: bool):
        if allow_any_command:
            raise ValueError("The isolated pilot supports restricted tools only.")
        ws = cls(read_only)
        try:
            # Export just the approved history. No checkout or repository hooks run on the host.
            snapshot = Path(ws.snapshot.name, "source.git")
            env = {"PATH": os.defpath, "HOME": ws.snapshot.name, "GIT_CONFIG_NOSYSTEM": "1",
                   "GIT_CONFIG_GLOBAL": os.devnull, "GIT_ALLOW_PROTOCOL": "file"}
            for command in (
                ["git", "init", "--bare", "--template=", "--initial-branch=base", str(snapshot)],
                ["git", "-C", str(snapshot), "fetch", "--no-tags",
                 "--upload-pack=git -c uploadpack.allowAnySHA1InWant=true upload-pack", f"--depth={HISTORY_DEPTH}",
                 mirror.resolve().as_uri(), f"{base_sha}:refs/heads/base"],
            ):
                subprocess.run(command, env=env, check=True, capture_output=True, timeout=120)
            # The private temp parent protects these read-only inputs on the host.
            for item in [snapshot, *snapshot.rglob("*")]:
                item.chmod(0o755 if item.is_dir() else 0o644)
            helper = Path(__file__).with_name("workspace.py").resolve()
            subprocess.run([
                "docker", "run", "--detach", "--rm", "--pull=never", "--name", ws.name,
                "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--user=65534:65534", "--pids-limit=64", "--memory=512m", "--memory-swap=512m",
                "--cpus=1", "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=256m,mode=1777",
                "--mount", f"type=bind,src={snapshot},dst=/source.git,readonly",
                "--mount", f"type=bind,src={helper},dst=/tool.py,readonly",
                "--env", "HOME=/tmp", "--env", "GIT_CONFIG_NOSYSTEM=1",
                "--entrypoint", "/bin/sleep", WORKER_IMAGE, "1800",
            ], check=True, capture_output=True, timeout=45)
            ws._request("checkout", {"sha": base_sha})
            return ws
        except BaseException:
            ws.cleanup()
            raise

    def _request(self, name: str, args: dict) -> str:
        result = subprocess.run(
            ["docker", "exec", "-i", self.name, "python3", "-I", "/tool.py"],
            input=json.dumps([name, args, self.read_only]), capture_output=True,
            text=True, timeout=75,
        )
        if result.returncode:
            raise ToolError("Tool container failed. Check Docker availability and resource limits.")
        reply = json.loads(result.stdout)
        if "error" in reply:
            raise ToolError(reply["error"])
        return reply["result"]

    def call_tool(self, name: str, args: dict) -> str:
        return self._request(name, args)

    def diff(self) -> str:
        return self._request("diff", {})

    def cleanup(self):
        try:
            subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, timeout=30)
        finally:
            self.snapshot.cleanup()
