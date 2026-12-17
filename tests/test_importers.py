"""Tests for importing open-source coding datasets (MBPP, HumanEval, JSONL) and sandbox execution."""

from __future__ import annotations

import json
from pathlib import Path

from socratic_coder.config import PROJECT_ROOT
from socratic_coder.importers import import_problems_from_text
from socratic_coder.leetcode_fetcher import convert_graphql_question, parse_leetcode_url
from socratic_coder.sandbox import LocalSubprocessSandbox
from socratic_coder.session_store import ProblemBank


def test_import_mbpp_sample_and_run_in_sandbox(tmp_path: Path) -> None:
    sample = (PROJECT_ROOT / "data" / "samples" / "mbpp_sample.jsonl").read_text(encoding="utf-8")
    report = import_problems_from_text(sample, format_hint="auto")

    assert report.detected_formats == ["mbpp"]
    assert report.skipped_count == 0
    assert len(report.imported_problems) == 2

    sandbox = LocalSubprocessSandbox(timeout_seconds=2)
    for spec in report.imported_problems:
        assert spec.source == "mbpp"
        assert any(tc.is_hidden for tc in spec.test_cases)
        assert any(not tc.is_hidden for tc in spec.test_cases)
        res = sandbox.run(spec, spec.reference_solution)
        assert res.all_passed is True, f"MBPP problem {spec.id} failed: {res}"

    # Verify ProblemBank merges imported problems without touching built-in problems.json
    bank = ProblemBank(
        problems_path=PROJECT_ROOT / "data" / "problems.json",
        imported_problems_path=tmp_path / "imported_problems.json",
    )
    builtin_count = len(bank.list_problems())
    bank.add_imported_problems(report.imported_problems)
    assert len(bank.list_problems()) == builtin_count + 2
    assert bank.clear_imported_problems() == 2
    assert len(bank.list_problems()) == builtin_count


def test_import_humaneval_sample_and_run_in_sandbox() -> None:
    sample = (PROJECT_ROOT / "data" / "samples" / "humaneval_sample.jsonl").read_text(
        encoding="utf-8"
    )
    report = import_problems_from_text(sample, format_hint="auto")

    assert report.detected_formats == ["humaneval"]
    assert report.skipped_count == 0
    assert len(report.imported_problems) == 1

    spec = report.imported_problems[0]
    assert spec.function_name == "has_close_elements"
    assert spec.source == "humaneval"
    assert len(spec.test_cases) == 5

    sandbox = LocalSubprocessSandbox(timeout_seconds=2)
    res = sandbox.run(spec, spec.reference_solution)
    assert res.all_passed is True


def test_complex_assertion_fallback_and_malicious_assertion_rejection() -> None:
    complex_humaneval = json.dumps(
        {
            "task_id": "HumanEval/float_demo",
            "prompt": "def half(x: float) -> float:\n    \"\"\"Return half of x.\"\"\"\n",
            "entry_point": "half",
            "canonical_solution": "    return x / 2.0\n",
            "test": "def check(candidate):\n    assert abs(candidate(5.0) - 2.5) < 1e-6\n",
        }
    )
    report = import_problems_from_text(complex_humaneval, format_hint="humaneval")
    assert len(report.imported_problems) == 1
    spec = report.imported_problems[0]
    assert len(spec.assertion_tests) == 1

    sandbox = LocalSubprocessSandbox(timeout_seconds=2)
    assert sandbox.run(spec, spec.reference_solution).all_passed is True
    assert sandbox.run(spec, "def half(x):\n    return x\n").all_passed is False

    malicious_mbpp = json.dumps(
        {
            "task_id": 999,
            "text": "Malicious test injection",
            "code": "def f(x):\n    return x",
            "test_list": ["assert __import__('os').system('echo pwn') == 0"],
        }
    )
    bad_report = import_problems_from_text(malicious_mbpp, format_hint="mbpp")
    assert len(bad_report.imported_problems) == 0
    assert bad_report.skipped_count == 1


def test_leetcode_url_parser_and_graphql_conversion_with_solution_class() -> None:
    assert parse_leetcode_url("https://leetcode.cn/problems/two-sum/description/") == ("cn", "two-sum")
    assert parse_leetcode_url("https://leetcode.com/problems/3sum/") == ("com", "3sum")
    assert parse_leetcode_url("valid-parentheses") == ("cn", "valid-parentheses")

    mock_graphql = {
        "questionFrontendId": "1",
        "title": "Two Sum",
        "translatedTitle": "两数之和",
        "titleSlug": "two-sum",
        "difficulty": "Easy",
        "isPaidOnly": False,
        "translatedContent": (
            "<p>给定一个整数数组 nums 和一个目标值 target。</p>"
            "<pre><strong>输入：</strong>nums = [2,7,11,15], target = 9\n"
            "<strong>输出：</strong>[0,1]\n</pre>"
            "<pre><strong>输入：</strong>nums = [3,2,4], target = 6\n"
            "<strong>输出：</strong>[1,2]\n</pre>"
        ),
        "metaData": json.dumps(
            {
                "name": "twoSum",
                "params": [
                    {"name": "nums", "type": "integer[]"},
                    {"name": "target", "type": "integer"},
                ],
                "return": {"type": "integer[]"},
            }
        ),
        "codeSnippets": [
            {
                "langSlug": "python3",
                "code": "class Solution:\n    def twoSum(self, nums: List[int], target: int) -> List[int]:\n",
            }
        ],
        "exampleTestcaseList": ["[2,7,11,15]\n9", "[3,2,4]\n6"],
    }

    res = convert_graphql_question(mock_graphql, site="cn")
    spec = res.problem
    assert spec.id == "lc_two_sum"
    assert spec.function_name == "twoSum"
    assert "from typing import List" in spec.starter_code
    assert len(spec.test_cases) == 2

    # Verify LeetCode native `class Solution:` style executes seamlessly in our sandbox!
    sandbox = LocalSubprocessSandbox(timeout_seconds=2)
    solution_code = (
        "from typing import List\n\n"
        "class Solution:\n"
        "    def twoSum(self, nums: List[int], target: int) -> List[int]:\n"
        "        seen = {}\n"
        "        for i, n in enumerate(nums):\n"
        "            if target - n in seen:\n"
        "                return [seen[target - n], i]\n"
        "            seen[n] = i\n"
        "        return []\n"
    )
    run_res = sandbox.run(spec, solution_code)
    assert run_res.all_passed is True
    assert run_res.passed_count == 2
