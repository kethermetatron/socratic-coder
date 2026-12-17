"""Architecture boundary tests enforcing strict layering rules."""

from __future__ import annotations

import ast
from pathlib import Path

from socratic_coder.config import PROJECT_ROOT


def test_adapters_do_not_directly_import_openai_or_subprocess() -> None:
    """Rule 8.1: files under adapters/ must interact exclusively through agent_core."""
    adapters_dir = PROJECT_ROOT / "src" / "socratic_coder" / "adapters"
    forbidden = {"openai", "subprocess", "instructor"}

    for py_file in adapters_dir.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top not in forbidden, f"{py_file.name} must not import {top}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                assert top not in forbidden, f"{py_file.name} must not import from {top}"


def test_main_process_code_never_calls_eval_or_exec() -> None:
    """Rule 8.2: main process modules must not directly invoke eval() or exec()."""
    src_dir = PROJECT_ROOT / "src" / "socratic_coder"
    for py_file in src_dir.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"eval", "exec"}, (
                    f"{py_file.name} must not call {node.func.id}() in the main process"
                )
