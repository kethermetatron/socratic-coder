"""Unit tests for AST security checks, timeout enforcement, and problem bank integrity."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from socratic_coder.config import PROJECT_ROOT
from socratic_coder.sandbox import LocalSubprocessSandbox
from socratic_coder.schemas import ProblemSpec


def _load_problems() -> dict[str, ProblemSpec]:
    raw = json.loads((PROJECT_ROOT / "data" / "problems.json").read_text(encoding="utf-8"))
    return {item["id"]: ProblemSpec.model_validate(item) for item in raw}


@pytest.fixture()
def sandbox() -> LocalSubprocessSandbox:
    return LocalSubprocessSandbox(timeout_seconds=2)


@pytest.fixture()
def problems() -> dict[str, ProblemSpec]:
    return _load_problems()


def test_correct_solution_all_passed(
    sandbox: LocalSubprocessSandbox, problems: dict[str, ProblemSpec]
) -> None:
    problem = problems["two_sum"]
    code = """
def two_sum(nums, target):
    seen = {}
    for i, x in enumerate(nums):
        if target - x in seen:
            return [i, seen[target - x]]  # reverse order allowed by unordered_list
        seen[x] = i
    return []
"""
    res = sandbox.run(problem, code)
    assert res.syntax_valid is True
    assert res.security_violation is None
    assert res.timed_out is False
    assert res.all_passed is True
    assert res.passed_count == res.total_count == len(problem.test_cases)


def test_wrong_solution_reports_failed_cases_and_redacts_hidden(
    sandbox: LocalSubprocessSandbox, problems: dict[str, ProblemSpec]
) -> None:
    problem = problems["two_sum"]
    # Bug: allows using the same element twice (fails [3, 2, 4], target=6 and hidden cases)
    code = """
def two_sum(nums, target):
    for i in range(len(nums)):
        for j in range(len(nums)):
            if nums[i] + nums[j] == target:
                return [i, j]
    return []
"""
    res = sandbox.run(problem, code)
    assert res.syntax_valid is True
    assert res.all_passed is False
    assert res.passed_count < res.total_count

    hidden_cases = [c for c in res.case_results if c.is_hidden]
    public_cases = [c for c in res.case_results if not c.is_hidden]
    assert len(hidden_cases) > 0
    assert all(c.input_preview is None and c.expected_preview is None for c in hidden_cases)
    assert any(c.input_preview is not None for c in public_cases)


def test_infinite_loop_killed_by_timeout(
    sandbox: LocalSubprocessSandbox, problems: dict[str, ProblemSpec]
) -> None:
    problem = problems["two_sum"]
    code = """
def two_sum(nums, target):
    while True:
        pass
"""
    res = sandbox.run(problem, code)
    assert res.syntax_valid is True
    assert res.timed_out is True
    assert res.all_passed is False
    assert "超时" in res.stderr


@pytest.mark.parametrize(
    "malicious_code",
    [
        "import os\ndef two_sum(nums, target): return os.listdir('.')",
        "from subprocess import Popen\ndef two_sum(nums, target): return []",
        "def two_sum(nums, target): return eval('1+1')",
        "def two_sum(nums, target): return open('secret.txt').read()",
        "def two_sum(nums, target): return ().__class__.__base__.__subclasses__()",
        "def two_sum(nums, target): return getattr(__builtins__, 'open')",
    ],
)
def test_ast_blocks_dangerous_imports_and_escapes(
    sandbox: LocalSubprocessSandbox,
    problems: dict[str, ProblemSpec],
    malicious_code: str,
) -> None:
    res = sandbox.run(problems["two_sum"], malicious_code)
    assert res.syntax_valid is True
    assert res.security_violation is not None
    assert res.all_passed is False


def test_syntax_error_reported_without_running(
    sandbox: LocalSubprocessSandbox, problems: dict[str, ProblemSpec]
) -> None:
    res = sandbox.run(problems["two_sum"], "def two_sum(nums, target)\n    return []")
    assert res.syntax_valid is False
    assert "SyntaxError" in res.stderr
    assert res.all_passed is False


def test_user_print_does_not_corrupt_json_result(
    sandbox: LocalSubprocessSandbox, problems: dict[str, ProblemSpec]
) -> None:
    code = """
def two_sum(nums, target):
    print("debug output {not valid json [")
    seen = {}
    for i, x in enumerate(nums):
        if target - x in seen:
            return [seen[target - x], i]
        seen[x] = i
    return []
"""
    res = sandbox.run(problems["two_sum"], code)
    assert res.all_passed is True
    assert "debug output" in res.user_stdout


def test_allowed_algorithm_imports_work(
    sandbox: LocalSubprocessSandbox, problems: dict[str, ProblemSpec]
) -> None:
    code = """
from collections import defaultdict
import math

def two_sum(nums, target):
    _ = math.floor(1.5)
    seen = defaultdict(list)
    for i, x in enumerate(nums):
        if target - x in seen:
            return [seen[target - x][0], i]
        seen[x].append(i)
    return []
"""
    res = sandbox.run(problems["two_sum"], code)
    assert res.security_violation is None
    assert res.all_passed is True


def test_all_bundled_problem_reference_solutions_pass(
    sandbox: LocalSubprocessSandbox, problems: dict[str, ProblemSpec]
) -> None:
    """Verify every problem in data/problems.json has a valid passing reference solution."""
    for problem_id, problem in problems.items():
        assert problem.reference_solution.strip(), f"{problem_id} missing reference_solution"
        res = sandbox.run(problem, problem.reference_solution)
        assert res.all_passed is True, (
            f"Reference solution failed for {problem_id}: "
            f"passed {res.passed_count}/{res.total_count}, stderr={res.stderr}, cases={res.case_results}"
        )
