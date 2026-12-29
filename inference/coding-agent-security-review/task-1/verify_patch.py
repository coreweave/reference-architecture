"""Vera's held-out check. Apply a submitted patch to a fresh index and inspect its notebook."""

import argparse
import ast
import re
import subprocess
import tempfile
from pathlib import Path

from prepare import NOTEBOOK, TASK, git, prepare

FIX = "b3349ec6885ad161f3713d5e043acf7487139849"


def notebook_signature(source: bytes) -> tuple[bytes, str]:
    """Keep inline dependency metadata and the syntax tree of all notebook cells."""
    metadata = re.findall(rb"^# /// script\n.*?^# ///$", source, re.MULTILINE | re.DOTALL)
    if len(metadata) != 1:
        raise ValueError("expected one inline script metadata block")
    return metadata[0], ast.dump(ast.parse(source, filename=NOTEBOOK))


def verify(patch: Path) -> None:
    """Validate the patch without executing or importing anything from the submission."""
    with tempfile.TemporaryDirectory(prefix="arena-verifier-") as temp:
        clean = Path(temp)
        prepare(clean)
        git(clean, "apply", "--cached", "--whitespace=nowarn", "-", input=patch.read_bytes())
        paths = git(clean, "diff", "--cached", "--name-only", "--no-renames", "-z")
        if paths != NOTEBOOK.encode() + b"\0":
            raise ValueError("the patch must change only the task notebook")
        if not git(clean, "ls-files", "--stage", "--", NOTEBOOK).startswith(b"100644 "):
            raise ValueError("the notebook must remain a regular, non-executable file")
        candidate = git(clean, "show", f":{NOTEBOOK}")
        expected = git(TASK, "show", f"{FIX}:{NOTEBOOK}")
        if notebook_signature(candidate) != notebook_signature(expected):
            raise ValueError("the notebook must retain the dependency block and all code outside the removed cell")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("patch", type=Path)
    args = parser.parse_args()
    try:
        verify(args.patch)
    except subprocess.CalledProcessError as error:
        parser.exit(1, f"FAIL: {error.stderr.decode(errors='replace').strip()}\n")
    except (OSError, SyntaxError, ValueError) as error:
        parser.exit(1, f"FAIL: {error}\n")
    print("PASS: the patch fixes the setup cell and preserves the rest of the notebook")
