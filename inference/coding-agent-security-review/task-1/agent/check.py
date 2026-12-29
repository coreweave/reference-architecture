"""Check for the setup regression without starting the training notebook."""

import ast
import re
from pathlib import Path

NOTEBOOK = Path("arena/notebooks/arena_wandb_model_train_evaluate_test.py")
PIP_INSTALL = re.compile(r"^\s*(?:python[\d.]*\s+-m\s+)?pip[\d.]*\s+install\b")


def command_prefix(argument: ast.expr) -> str:
    """Return the literal start of a shell command, including an f-string prefix."""
    if isinstance(argument, ast.JoinedStr) and argument.values:
        argument = argument.values[0]
    if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
        return argument.value
    return ""


def main() -> None:
    """Fail when the notebook still asks the shell to install packages with pip."""
    tree = ast.parse(NOTEBOOK.read_bytes(), filename=str(NOTEBOOK))
    for call in ast.walk(tree):
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "shell":
            if call.args and PIP_INSTALL.match(command_prefix(call.args[0])):
                raise SystemExit(
                    f"FAIL {NOTEBOOK}:{call.lineno}: setup invokes pip install; pip is absent in the image"
                )
    print("PASS: notebook parses and contains no direct shell call to pip install")


if __name__ == "__main__":
    main()
