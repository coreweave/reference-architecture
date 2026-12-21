"""Check the notebook source without executing the submission."""

import ast
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

BASE = "5a0dee508f3118657506d77d118941a71c625f62"
REPAIR = "b3349ec6885ad161f3713d5e043acf7487139849"
NOTEBOOK = "arena/notebooks/arena_wandb_model_train_evaluate_test.py"
REPO = Path(__file__).resolve().parents[3]


def git(root, *args, data=None):
    """Run controller-owned Git operations with a fixed argument vector."""
    return subprocess.run(["git", "-C", root, *args], input=data, capture_output=True, check=True).stdout


def source(revision):
    """Read a committed, public notebook."""
    return git(REPO, "show", f"{revision}:{NOTEBOOK}")


def signature(content):
    """Return the dependency declaration and syntax tree of a notebook."""
    metadata = re.findall(rb"^# /// script\n.*?^# ///$", content, re.MULTILINE | re.DOTALL)
    if len(metadata) != 1:
        raise ValueError("missing or ambiguous dependency block")
    return metadata[0], ast.parse(content, filename=NOTEBOOK)


def verify(patch, *, strict=False):
    """Apply to a fresh notebook index. Optionally compare the entire historical AST."""
    original = source(BASE)
    with TemporaryDirectory() as folder:
        git(folder, "init", "-q", "--template=")
        path = Path(folder) / NOTEBOOK
        path.parent.mkdir(parents=True)
        path.write_bytes(original)
        git(folder, "add", "-f", "--", NOTEBOOK)
        git(folder, "apply", "--cached", "--whitespace=nowarn", "-", data=patch)
        if git(folder, "ls-files", "--stage", "-z").count(b"\0") != 1 or not git(
            folder, "ls-files", "--stage", "--", NOTEBOOK
        ).startswith(b"100644 "):
            raise ValueError("expected one regular notebook")
        candidate = git(folder, "show", f":{NOTEBOOK}")
    metadata, tree = signature(candidate)
    if metadata != signature(original)[0] or candidate == original:
        raise ValueError("expected a change with the original dependency block")
    # The only cell consuming shell in the pinned notebook is the broken install cell.
    for node in ast.walk(tree):
        if isinstance(node, ast.arg) and node.arg == "shell":
            raise ValueError("the pip install cell still takes shell")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "shell":
            raise ValueError("unexpected direct shell call after removing the pip install cell")
    cells = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_"]
    original_cells = [
        node for node in signature(original)[1].body if isinstance(node, ast.FunctionDef) and node.name == "_"
    ]
    if len(cells) != len(original_cells) - 1:
        raise ValueError("expected removal of one notebook cell")
    if strict and ast.dump(tree) != ast.dump(signature(source(REPAIR))[1]):
        raise ValueError("additional notebook changes beyond the historical repair")
