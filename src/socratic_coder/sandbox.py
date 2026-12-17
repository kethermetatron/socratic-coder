"""AST static security guard and isolated subprocess code execution sandbox."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, List, Optional

from socratic_coder.schemas import CaseResult, ProblemSpec, TestRunResult

# Whitelist of safe standard-library modules useful for algorithm problems
ALLOWED_IMPORTS: frozenset[str] = frozenset(
    {
        "bisect",
        "collections",
        "copy",
        "dataclasses",
        "decimal",
        "enum",
        "fractions",
        "functools",
        "heapq",
        "itertools",
        "math",
        "operator",
        "re",
        "statistics",
        "string",
        "typing",
    }
)

FORBIDDEN_CALLS: frozenset[str] = frozenset(
    {
        "__import__",
        "breakpoint",
        "compile",
        "delattr",
        "eval",
        "exec",
        "getattr",
        "globals",
        "input",
        "locals",
        "open",
        "setattr",
        "vars",
    }
)

FORBIDDEN_NAMES: frozenset[str] = frozenset(
    {
        "__builtins__",
        "__file__",
        "__import__",
        "__loader__",
        "__package__",
        "__spec__",
    }
)

FORBIDDEN_FRAME_ATTRS: frozenset[str] = frozenset(
    {
        "ag_frame",
        "cr_frame",
        "f_back",
        "f_builtins",
        "f_code",
        "f_globals",
        "f_locals",
        "func_code",
        "func_globals",
        "gi_frame",
        "tb_frame",
    }
)

# Driver script executed strictly inside the isolated child Python process.
_RUNNER_SCRIPT = r'''
import builtins
import contextlib
import copy
import io
import json
import sys
import time
import traceback

ALLOWED_IMPORTS = {
    "bisect", "collections", "copy", "dataclasses", "decimal", "enum",
    "fractions", "functools", "heapq", "itertools", "math", "operator",
    "re", "statistics", "string", "typing",
}

FORBIDDEN_BUILTINS = {
    "__import__", "breakpoint", "compile", "delattr", "eval", "exec",
    "getattr", "globals", "input", "locals", "open", "setattr", "vars",
    "help", "exit", "quit", "license", "credits", "copyright",
}


def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    top = name.split(".")[0]
    if level != 0 or top not in ALLOWED_IMPORTS:
        raise ImportError(f"Blocked import: {name}")
    return builtins.__import__(name, globals, locals, fromlist, level)


def _build_safe_builtins():
    safe = {
        k: v for k, v in vars(builtins).items() if k not in FORBIDDEN_BUILTINS
    }
    safe["__import__"] = _safe_import
    return safe


def _preview(value, limit=200):
    text = repr(value)
    return text if len(text) <= limit else text[:limit] + "...(truncated)"


def _compare(actual, expected, mode):
    # Prevent Python's True == 1 / False == 0 false positives
    if isinstance(expected, bool) or isinstance(actual, bool):
        return type(actual) is type(expected) and actual == expected
    if mode == "unordered_list":
        if not (isinstance(actual, list) and isinstance(expected, list)):
            return False
        if len(actual) != len(expected):
            return False
        try:
            return sorted(actual) == sorted(expected)
        except TypeError:
            return actual == expected
    return actual == expected


def main():
    payload_path = sys.argv[1]
    result_path = sys.argv[2]

    with open(payload_path, "r", encoding="utf-8") as fh:
        payload = json.load(fh)

    code = payload["code"]
    function_name = payload["function_name"]
    compare_mode = payload.get("compare_mode", "exact")
    test_cases = payload.get("test_cases", [])
    assertion_tests = payload.get("assertion_tests", [])
    total_tests = len(test_cases) + len(assertion_tests)

    user_globals = {
        "__builtins__": _build_safe_builtins(),
        "__name__": "__sandbox__",
    }

    t0 = time.perf_counter()
    module_stdout_buf = io.StringIO()
    all_stdout_parts = []
    case_results = []
    stderr_text = ""

    try:
        with contextlib.redirect_stdout(module_stdout_buf):
            compiled = compile(code, "<student_code>", "exec")
            exec(compiled, user_globals)
    except Exception:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        stderr_text = traceback.format_exc(limit=5)
        result = {
            "syntax_valid": True,
            "passed_count": 0,
            "total_count": total_tests,
            "all_passed": False,
            "execution_time_ms": round(elapsed_ms, 2),
            "case_results": [],
            "stderr": stderr_text,
            "user_stdout": module_stdout_buf.getvalue()[:1000],
        }
        with open(result_path, "w", encoding="utf-8") as out:
            json.dump(result, out, ensure_ascii=False)
        return

    mod_out = module_stdout_buf.getvalue().strip()
    if mod_out:
        all_stdout_parts.append(mod_out)

    target_fn = user_globals.get(function_name)
    if not callable(target_fn):
        sol_cls = user_globals.get("Solution")
        if isinstance(sol_cls, type) and hasattr(sol_cls, function_name):
            try:
                target_fn = getattr(sol_cls(), function_name)
            except Exception:
                target_fn = None
    if not callable(target_fn):
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        msg = f"未找到可调用的目标函数 '{function_name}'，请保留题目要求的函数名。"
        for tc in test_cases:
            case_results.append({
                "passed": False,
                "is_hidden": bool(tc.get("is_hidden", False)),
                "description": tc.get("description", ""),
                "input_preview": None if tc.get("is_hidden") else _preview(tc["input_args"]),
                "expected_preview": None if tc.get("is_hidden") else _preview(tc["expected"]),
                "actual_output": None,
                "error_message": msg,
                "stdout": None,
            })
        for at in assertion_tests:
            case_results.append({
                "passed": False,
                "is_hidden": bool(at.get("is_hidden", False)),
                "description": at.get("description", "断言用例"),
                "input_preview": None,
                "expected_preview": None,
                "actual_output": None,
                "error_message": msg,
                "stdout": None,
            })
        result = {
            "syntax_valid": True,
            "passed_count": 0,
            "total_count": total_tests,
            "all_passed": False,
            "execution_time_ms": round(elapsed_ms, 2),
            "case_results": case_results,
            "stderr": msg,
            "user_stdout": "\n".join(all_stdout_parts)[:1000],
        }
        with open(result_path, "w", encoding="utf-8") as out:
            json.dump(result, out, ensure_ascii=False)
        return

    mode = payload.get("mode", "test")
    if mode == "eval_inputs":
        input_list = payload.get("input_args_list", [])
        eval_results = []
        for raw_args in input_list:
            args_copy = copy.deepcopy(raw_args)
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf):
                    val = target_fn(*args_copy)
                json.dumps(val)
                eval_results.append({"ok": True, "output": val, "error": None})
            except Exception as exc:
                eval_results.append({"ok": False, "output": None, "error": f"{type(exc).__name__}: {exc}"})
        with open(result_path, "w", encoding="utf-8") as out:
            json.dump({"ok": True, "results": eval_results}, out, ensure_ascii=False)
        return

    passed_count = 0
    stderr_lines = []

    for idx, tc in enumerate(test_cases):
        is_hidden = bool(tc.get("is_hidden", False))
        desc = tc.get("description", f"Case #{idx + 1}")
        raw_args = copy.deepcopy(tc["input_args"])
        expected = tc["expected"]
        case_stdout_buf = io.StringIO()

        try:
            with contextlib.redirect_stdout(case_stdout_buf):
                actual = target_fn(*raw_args)
            case_out = case_stdout_buf.getvalue().strip()
            if case_out:
                all_stdout_parts.append(case_out[:400])

            passed = _compare(actual, expected, compare_mode)
            if passed:
                passed_count += 1
                err_msg = None
            else:
                if is_hidden:
                    err_msg = f"隐藏边界用例未通过（场景：{desc}）"
                else:
                    err_msg = f"返回值不匹配：期望 {_preview(expected)}，实际 {_preview(actual)}"

            case_results.append({
                "passed": passed,
                "is_hidden": is_hidden,
                "description": desc,
                "input_preview": None if is_hidden else _preview(tc["input_args"]),
                "expected_preview": None if is_hidden else _preview(expected),
                "actual_output": None if is_hidden else _preview(actual),
                "error_message": err_msg,
                "stdout": case_out[:400] if (case_out and not is_hidden) else None,
            })
        except Exception as exc:
            case_out = case_stdout_buf.getvalue().strip()
            if case_out:
                all_stdout_parts.append(case_out[:400])
            exc_line = f"{type(exc).__name__}: {exc}"
            tb_text = traceback.format_exc(limit=4)
            stderr_lines.append(f"[{desc}] {tb_text}")
            case_results.append({
                "passed": False,
                "is_hidden": is_hidden,
                "description": desc,
                "input_preview": None if is_hidden else _preview(tc["input_args"]),
                "expected_preview": None if is_hidden else _preview(expected),
                "actual_output": None,
                "error_message": exc_line,
                "stdout": case_out[:400] if (case_out and not is_hidden) else None,
            })

    # Execute assertion-based tests (used by MBPP / HumanEval imported problems)
    user_globals["candidate"] = target_fn
    for idx, at in enumerate(assertion_tests, start=len(test_cases) + 1):
        is_hidden = bool(at.get("is_hidden", False))
        desc = at.get("description") or f"断言用例 #{idx}"
        stmt = at.get("assertion", "")
        case_stdout_buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(case_stdout_buf):
                exec(compile(stmt, "<assertion_test>", "exec"), user_globals)
            case_out = case_stdout_buf.getvalue().strip()
            if case_out:
                all_stdout_parts.append(case_out[:400])
            passed_count += 1
            case_results.append({
                "passed": True,
                "is_hidden": is_hidden,
                "description": desc,
                "input_preview": None if is_hidden else stmt[:200],
                "expected_preview": None if is_hidden else "Assertion Passed",
                "actual_output": None if is_hidden else "Passed",
                "error_message": None,
                "stdout": case_out[:400] if (case_out and not is_hidden) else None,
            })
        except AssertionError as exc:
            case_out = case_stdout_buf.getvalue().strip()
            if case_out:
                all_stdout_parts.append(case_out[:400])
            detail = str(exc) or (f"隐藏断言未通过（{desc}）" if is_hidden else f"断言失败：{stmt[:160]}")
            case_results.append({
                "passed": False,
                "is_hidden": is_hidden,
                "description": desc,
                "input_preview": None if is_hidden else stmt[:200],
                "expected_preview": None if is_hidden else "Assertion Passed",
                "actual_output": None if is_hidden else "AssertionError",
                "error_message": detail,
                "stdout": case_out[:400] if (case_out and not is_hidden) else None,
            })
        except Exception as exc:
            case_out = case_stdout_buf.getvalue().strip()
            if case_out:
                all_stdout_parts.append(case_out[:400])
            exc_line = f"{type(exc).__name__}: {exc}"
            tb_text = traceback.format_exc(limit=4)
            stderr_lines.append(f"[{desc}] {tb_text}")
            case_results.append({
                "passed": False,
                "is_hidden": is_hidden,
                "description": desc,
                "input_preview": None if is_hidden else stmt[:200],
                "expected_preview": None if is_hidden else "Assertion Passed",
                "actual_output": None,
                "error_message": exc_line,
                "stdout": case_out[:400] if (case_out and not is_hidden) else None,
            })

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    result = {
        "syntax_valid": True,
        "passed_count": passed_count,
        "total_count": total_tests,
        "all_passed": passed_count == total_tests and total_tests > 0,
        "execution_time_ms": round(elapsed_ms, 2),
        "case_results": case_results,
        "stderr": "\n".join(stderr_lines)[:2000],
        "user_stdout": "\n".join(all_stdout_parts)[:1000],
    }
    with open(result_path, "w", encoding="utf-8") as out:
        json.dump(result, out, ensure_ascii=False)


if __name__ == "__main__":
    main()
'''


def check_code_safety(code: str) -> tuple[bool, Optional[str], Optional[str]]:
    """Run AST syntax check and static security inspection.

    Returns:
        (syntax_valid, syntax_error, security_violation)
    """
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        line_info = f"第 {exc.lineno} 行" if exc.lineno else "未知行"
        detail = f"SyntaxError ({line_info}): {exc.msg}"
        return False, detail, None

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top_pkg = alias.name.split(".")[0]
                if top_pkg not in ALLOWED_IMPORTS:
                    return (
                        True,
                        None,
                        f"安全策略拦截：禁止导入模块 '{alias.name}'（仅允许算法常用标准库）。",
                    )

        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                return True, None, "安全策略拦截：禁止使用相对导入。"
            mod_name = node.module or ""
            top_pkg = mod_name.split(".")[0]
            if top_pkg not in ALLOWED_IMPORTS:
                return (
                    True,
                    None,
                    f"安全策略拦截：禁止从模块 '{mod_name}' 导入（仅允许算法常用标准库）。",
                )

        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                return (
                    True,
                    None,
                    f"安全策略拦截：禁止调用危险内置函数 '{node.func.id}()'。",
                )

        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES:
                return (
                    True,
                    None,
                    f"安全策略拦截：禁止访问受限标识符 '{node.id}'。",
                )

        elif isinstance(node, ast.Attribute):
            attr = node.attr
            if (attr.startswith("__") and attr.endswith("__")) or attr in FORBIDDEN_FRAME_ATTRS:
                return (
                    True,
                    None,
                    f"安全策略拦截：禁止访问敏感内部属性 '.{attr}'。",
                )

    return True, None, None


class SandboxInterface(ABC):
    """Abstract sandbox interface allowing drop-in Docker / E2B backends later."""

    @abstractmethod
    def run(self, problem: ProblemSpec, code: str) -> TestRunResult:
        """Execute student code against all test cases in the problem spec."""

    @abstractmethod
    def evaluate_inputs(
        self,
        problem: ProblemSpec,
        code: str,
        input_args_list: List[List[Any]],
    ) -> List[dict[str, Any]]:
        """Evaluate code on candidate input argument lists in the isolated sandbox."""


class LocalSubprocessSandbox(SandboxInterface):
    """Zero-dependency local sandbox using AST pre-check + isolated Python subprocess."""

    def __init__(self, timeout_seconds: int = 3) -> None:
        self.timeout_seconds = timeout_seconds

    def _build_minimal_env(self, tmp_dir: Path) -> dict[str, str]:
        """Build a minimal subprocess env that strips secrets such as LLM_API_KEY."""
        env: dict[str, str] = {
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "TMP": str(tmp_dir),
            "TEMP": str(tmp_dir),
        }
        # Windows Python runtime requires SYSTEMROOT for standard DLL/socket/encoding init
        for key in ("SYSTEMROOT", "WINDIR"):
            val = os.environ.get(key)
            if val:
                env[key] = val
        return env

    def run(self, problem: ProblemSpec, code: str) -> TestRunResult:
        """Validate code statically and execute unit tests in an isolated subprocess."""
        total_cases = len(problem.test_cases) + len(problem.assertion_tests)
        syntax_valid, syntax_error, security_violation = check_code_safety(code)

        if not syntax_valid:
            return TestRunResult(
                syntax_valid=False,
                total_count=total_cases,
                stderr=syntax_error or "SyntaxError",
            )

        if security_violation:
            return TestRunResult(
                syntax_valid=True,
                security_violation=security_violation,
                total_count=total_cases,
                stderr=security_violation,
            )

        # Also validate any external assertion_tests statically before running in subprocess
        for at in problem.assertion_tests:
            at_valid, at_err, at_sec = check_code_safety(at.assertion)
            if not at_valid or at_sec:
                return TestRunResult(
                    syntax_valid=True,
                    security_violation=at_sec or f"外部题库断言语法异常：{at_err}",
                    total_count=total_cases,
                    stderr=at_sec or (at_err or "Invalid assertion test"),
                )

        with tempfile.TemporaryDirectory(prefix="socratic_sandbox_") as tmp_str:
            tmp_dir = Path(tmp_str)
            runner_path = tmp_dir / "runner.py"
            payload_path = tmp_dir / "payload.json"
            result_path = tmp_dir / "result.json"

            runner_path.write_text(_RUNNER_SCRIPT, encoding="utf-8")
            payload = {
                "code": code,
                "function_name": problem.function_name,
                "compare_mode": problem.compare_mode,
                "test_cases": [tc.model_dump() for tc in problem.test_cases],
                "assertion_tests": [at.model_dump() for at in problem.assertion_tests],
            }
            payload_path.write_text(
                json.dumps(payload, ensure_ascii=False),
                encoding="utf-8",
            )

            started = time.perf_counter()
            try:
                proc = subprocess.run(
                    [sys.executable, "-I", str(runner_path), str(payload_path), str(result_path)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout_seconds,
                    env=self._build_minimal_env(tmp_dir),
                    cwd=str(tmp_dir),
                )
            except subprocess.TimeoutExpired:
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                return TestRunResult(
                    syntax_valid=True,
                    timed_out=True,
                    passed_count=0,
                    total_count=total_cases,
                    all_passed=False,
                    execution_time_ms=round(elapsed_ms, 2),
                    stderr=f"执行超时（超过 {self.timeout_seconds} 秒），可能存在死循环或复杂度过高。",
                )

            if not result_path.exists():
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                err_msg = (proc.stderr or proc.stdout or "沙箱子进程异常退出，未产生结果。").strip()
                return TestRunResult(
                    syntax_valid=True,
                    passed_count=0,
                    total_count=total_cases,
                    all_passed=False,
                    execution_time_ms=round(elapsed_ms, 2),
                    stderr=err_msg[:2000],
                )

            raw_result = json.loads(result_path.read_text(encoding="utf-8"))
            case_results = [CaseResult.model_validate(item) for item in raw_result.get("case_results", [])]
            return TestRunResult(
                syntax_valid=bool(raw_result.get("syntax_valid", True)),
                security_violation=None,
                timed_out=False,
                passed_count=int(raw_result.get("passed_count", 0)),
                total_count=int(raw_result.get("total_count", total_cases)),
                all_passed=bool(raw_result.get("all_passed", False)),
                execution_time_ms=float(raw_result.get("execution_time_ms", 0.0)),
                case_results=case_results,
                stderr=str(raw_result.get("stderr", "")),
                user_stdout=str(raw_result.get("user_stdout", "")),
            )

    def evaluate_inputs(
        self,
        problem: ProblemSpec,
        code: str,
        input_args_list: List[List[Any]],
    ) -> List[dict[str, Any]]:
        """Run code on a batch of candidate inputs inside the isolated subprocess sandbox."""
        if not input_args_list:
            return []

        syntax_valid, syntax_error, security_violation = check_code_safety(code)
        if not syntax_valid or security_violation:
            err = security_violation or syntax_error or "Code rejected by sandbox"
            return [{"ok": False, "output": None, "error": err} for _ in input_args_list]

        with tempfile.TemporaryDirectory(prefix="socratic_eval_") as tmp_str:
            tmp_dir = Path(tmp_str)
            runner_path = tmp_dir / "runner.py"
            payload_path = tmp_dir / "payload.json"
            result_path = tmp_dir / "result.json"

            runner_path.write_text(_RUNNER_SCRIPT, encoding="utf-8")
            payload = {
                "mode": "eval_inputs",
                "code": code,
                "function_name": problem.function_name,
                "compare_mode": problem.compare_mode,
                "test_cases": [],
                "assertion_tests": [],
                "input_args_list": input_args_list,
            }
            payload_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

            try:
                subprocess.run(
                    [sys.executable, "-I", str(runner_path), str(payload_path), str(result_path)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout_seconds,
                    env=self._build_minimal_env(tmp_dir),
                    cwd=str(tmp_dir),
                )
            except subprocess.TimeoutExpired:
                return [{"ok": False, "output": None, "error": "TimeoutExpired"} for _ in input_args_list]

            if not result_path.exists():
                return [{"ok": False, "output": None, "error": "Sandbox exited without output"} for _ in input_args_list]

            raw = json.loads(result_path.read_text(encoding="utf-8"))
            if "results" in raw and isinstance(raw["results"], list):
                return raw["results"]
            err = str(raw.get("stderr") or "Evaluation failed")
            return [{"ok": False, "output": None, "error": err} for _ in input_args_list]
