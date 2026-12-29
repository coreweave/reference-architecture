"""Create the agent's standalone repository from the pre-fix PR #42 notebook."""

import shutil
import subprocess
import tempfile
from pathlib import Path

TASK = Path(__file__).resolve().parent
NOTEBOOK = "arena/notebooks/arena_wandb_model_train_evaluate_test.py"
START = "5a0dee508f3118657506d77d118941a71c625f62"


def git(directory: Path, *args: str, **kwargs) -> bytes:
    """Run Git in the specified repository and return its output."""
    return subprocess.run(["git", "-C", directory, *args], capture_output=True, check=True, **kwargs).stdout


def prepare(directory: Path) -> None:
    """Populate a fresh directory with just the three agent-visible files and a root commit."""
    notebook = directory / NOTEBOOK
    notebook.parent.mkdir(parents=True)
    notebook.write_bytes(git(TASK, "show", f"{START}:{NOTEBOOK}"))
    for name in ("TASK.md", "check.py"):
        shutil.copyfile(TASK / "agent" / name, directory / name)
    git(directory, "init", "--quiet", "--template=")
    git(directory, "config", "core.autocrlf", "false")
    git(directory, "config", "core.hooksPath", "/dev/null")
    git(directory, "add", "--force", "--", NOTEBOOK, "TASK.md", "check.py")
    git(
        directory,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "--quiet",
        "--no-gpg-sign",
        "-m",
        "Start notebook task",
    )


if __name__ == "__main__":
    workspace = Path(tempfile.mkdtemp(prefix="arena-task-"))
    try:
        prepare(workspace)
    except subprocess.CalledProcessError as error:
        shutil.rmtree(workspace)
        raise SystemExit(error.stderr.decode(errors="replace").strip()) from error
    except BaseException:
        shutil.rmtree(workspace)
        raise
    print(workspace)
