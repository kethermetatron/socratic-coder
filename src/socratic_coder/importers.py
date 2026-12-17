"""Importers for open-source coding benchmarks (MBPP, HumanEval, Socratic/LeetCode JSON/JSONL)."""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field
from typing import Any, List, Literal, Optional

from socratic_coder.sandbox import check_code_safety
from socratic_coder.schemas import AssertionTest, ProblemSpec, TestCase

ImportFormat = Literal["auto", "socratic", "mbpp", "humaneval", "leetcode"]

_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")


@dataclass
class ImportReport:
    """Summary returned after parsing and importing an external problem file."""

    detected_formats: List[str] = field(default_factory=list)
    imported_problems: List[ProblemSpec] = field(default_factory=list)
    skipped_count: int = 0
    warnings: List[str] = field(default_factory=list)


def _slugify(raw_id: str) -> str:
    cleaned = _SLUG_RE.sub("_", raw_id.strip().lower()).strip("_")
    return cleaned or "problem"


def parse_json_or_jsonl(raw_text: str) -> List[dict[str, Any]]:
    """Parse a JSON array, JSON object (with optional 'problems'/'data' key), or JSONL text."""
    text = raw_text.strip()
    if not text:
        return []

    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
        if isinstance(parsed, dict):
            for key in ("problems", "data", "items"):
                if isinstance(parsed.get(key), list):
                    return [item for item in parsed[key] if isinstance(item, dict)]
            return [parsed]
    except json.JSONDecodeError:
        pass

    records: List[dict[str, Any]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
            if isinstance(obj, dict):
                records.append(obj)
        except json.JSONDecodeError as exc:
            raise ValueError(f"第 {line_no} 行不是合法的 JSON 对象：{exc.msg}") from exc
    return records


def detect_record_format(record: dict[str, Any]) -> Literal["socratic", "humaneval", "mbpp", "leetcode"]:
    """Heuristically identify which open-source schema a record follows."""
    if "entry_point" in record and "prompt" in record and "test" in record:
        return "humaneval"
    if "test_list" in record or "challenge_test_list" in record:
        return "mbpp"
    if "function_name" in record and ("test_cases" in record or "assertion_tests" in record):
        return "socratic"
    return "leetcode"


def _try_convert_assert_to_testcase(
    assertion_code: str,
    target_names: set[str],
    is_hidden: bool,
    description: str,
) -> Optional[TestCase]:
    """Safely convert `assert func(lit1, lit2) == lit_expected` into a structured TestCase."""
    try:
        tree = ast.parse(assertion_code.strip())
    except SyntaxError:
        return None
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.Assert):
        return None

    test_expr = tree.body[0].test
    if not isinstance(test_expr, ast.Compare):
        return None
    if len(test_expr.ops) != 1 or not isinstance(test_expr.ops[0], ast.Eq):
        return None
    if len(test_expr.comparators) != 1:
        return None

    left, right = test_expr.left, test_expr.comparators[0]
    call_node: Optional[ast.Call] = None
    expected_node: Optional[ast.AST] = None

    if isinstance(left, ast.Call) and isinstance(left.func, ast.Name) and left.func.id in target_names:
        call_node, expected_node = left, right
    elif isinstance(right, ast.Call) and isinstance(right.func, ast.Name) and right.func.id in target_names:
        call_node, expected_node = right, left
    else:
        return None

    if call_node.keywords:
        return None

    try:
        args = [ast.literal_eval(arg) for arg in call_node.args]
        expected = ast.literal_eval(expected_node)
    except (ValueError, SyntaxError):
        return None

    # Ensure JSON serializability for Pydantic / JSON persistence
    try:
        json.dumps(args)
        json.dumps(expected)
    except TypeError:
        return None

    return TestCase(
        input_args=args,
        expected=expected,
        is_hidden=is_hidden,
        description=description,
    )


def _extract_primary_function_from_code(
    code: str,
    hint_assertions: List[str],
) -> tuple[str, str]:
    """Extract primary function name and clean starter stub from Python reference code."""
    tree = ast.parse(code)
    func_defs = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    if not func_defs:
        raise ValueError("参考代码中未找到顶层函数定义。")

    chosen = func_defs[-1]
    joined_tests = "\n".join(hint_assertions)
    for fn in func_defs:
        if re.search(rf"\b{re.escape(fn.name)}\s*\(", joined_tests):
            chosen = fn
            break

    args_str = ast.unparse(chosen.args)
    ret_ann = f" -> {ast.unparse(chosen.returns)}" if chosen.returns else ""
    starter = f"def {chosen.name}({args_str}){ret_ann}:\n    # 请在此实现你的算法\n    pass\n"
    return chosen.name, starter


def _convert_mbpp_record(record: dict[str, Any], index: int) -> ProblemSpec:
    task_id = str(record.get("task_id", f"mbpp_{index}"))
    prompt = str(record.get("text") or record.get("prompt") or "").strip()
    ref_code = str(record.get("code") or "").strip()
    public_asserts = [str(s).strip() for s in record.get("test_list", []) if str(s).strip()]
    hidden_asserts = [str(s).strip() for s in record.get("challenge_test_list", []) if str(s).strip()]

    if not ref_code:
        raise ValueError(f"MBPP 记录 {task_id} 缺少 code 字段。")

    func_name, starter_code = _extract_primary_function_from_code(
        ref_code, public_asserts + hidden_asserts
    )

    # If no challenge_test_list is provided and there are >= 3 public tests, treat the last one as hidden
    if not hidden_asserts and len(public_asserts) >= 3:
        hidden_asserts = public_asserts[2:]
        public_asserts = public_asserts[:2]

    test_cases: List[TestCase] = []
    assertion_tests: List[AssertionTest] = []
    target_names = {func_name, "candidate"}

    for idx, stmt in enumerate(public_asserts, start=1):
        desc = f"MBPP 公开用例 #{idx}"
        tc = _try_convert_assert_to_testcase(stmt, target_names, False, desc)
        if tc is not None:
            test_cases.append(tc)
        else:
            ok, err, sec = check_code_safety(stmt)
            if not ok or sec:
                raise ValueError(f"MBPP 断言未通过安全检查：{sec or err}")
            assertion_tests.append(AssertionTest(assertion=stmt, is_hidden=False, description=desc))

    for idx, stmt in enumerate(hidden_asserts, start=1):
        desc = f"MBPP 隐藏边界用例 #{idx}"
        tc = _try_convert_assert_to_testcase(stmt, target_names, True, desc)
        if tc is not None:
            test_cases.append(tc)
        else:
            ok, err, sec = check_code_safety(stmt)
            if not ok or sec:
                raise ValueError(f"MBPP 隐藏断言未通过安全检查：{sec or err}")
            assertion_tests.append(AssertionTest(assertion=stmt, is_hidden=True, description=desc))

    if not test_cases and not assertion_tests:
        raise ValueError(f"MBPP 记录 {task_id} 不包含任何有效测试用例。")

    short_title = prompt.splitlines()[0][:48] if prompt else func_name
    return ProblemSpec(
        id=f"mbpp_{_slugify(task_id)}",
        title=f"[MBPP #{task_id}] {short_title}",
        difficulty="easy",
        source="mbpp",
        description=prompt or f"实现函数 `{func_name}` 并通过全部单元测试。",
        function_name=func_name,
        starter_code=starter_code,
        reference_solution=ref_code,
        test_cases=test_cases,
        assertion_tests=assertion_tests,
    )


def _convert_humaneval_record(record: dict[str, Any], index: int) -> ProblemSpec:
    task_id = str(record.get("task_id", f"humaneval_{index}"))
    prompt = str(record.get("prompt") or "")
    entry_point = str(record.get("entry_point") or "").strip()
    canonical = str(record.get("canonical_solution") or "")
    test_script = str(record.get("test") or "")

    if not entry_point or not prompt:
        raise ValueError(f"HumanEval 记录 {task_id} 缺少 entry_point 或 prompt。")

    # Extract docstring for clean Chinese/English description display
    description = ""
    try:
        prompt_tree = ast.parse(prompt + "\n    pass\n")
        for node in prompt_tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == entry_point:
                description = ast.get_docstring(node) or ""
                break
    except SyntaxError:
        description = ""

    if not description:
        description = f"请根据函数签名与注释完成 `{entry_point}` 的实现。"

    starter_code = prompt.rstrip() + "\n    # 请在此实现你的算法\n    pass\n"
    reference_solution = (prompt.rstrip() + "\n" + canonical.rstrip() + "\n") if canonical.strip() else ""

    # Extract individual assert statements from `def check(candidate): ...`
    raw_asserts: List[str] = []
    if test_script.strip():
        test_tree = ast.parse(test_script)
        for node in ast.walk(test_tree):
            if isinstance(node, ast.Assert):
                raw_asserts.append(ast.unparse(node))

    if not raw_asserts:
        raise ValueError(f"HumanEval 记录 {task_id} 的 test 字段中未找到 assert 语句。")

    test_cases: List[TestCase] = []
    assertion_tests: List[AssertionTest] = []
    target_names = {entry_point, "candidate"}

    for idx, stmt in enumerate(raw_asserts, start=1):
        is_hidden = idx > 2
        desc = f"HumanEval {'隐藏边界' if is_hidden else '公开'}用例 #{idx}"
        tc = _try_convert_assert_to_testcase(stmt, target_names, is_hidden, desc)
        if tc is not None:
            test_cases.append(tc)
        else:
            ok, err, sec = check_code_safety(stmt)
            if not ok or sec:
                raise ValueError(f"HumanEval 断言未通过安全检查：{sec or err}")
            assertion_tests.append(AssertionTest(assertion=stmt, is_hidden=is_hidden, description=desc))

    return ProblemSpec(
        id=_slugify(task_id),
        title=f"[{task_id}] {entry_point}",
        difficulty="medium",
        source="humaneval",
        description=description,
        function_name=entry_point,
        starter_code=starter_code,
        reference_solution=reference_solution,
        test_cases=test_cases,
        assertion_tests=assertion_tests,
    )


def _convert_leetcode_like_record(record: dict[str, Any], index: int) -> ProblemSpec:
    raw_id = str(record.get("id") or record.get("slug") or record.get("question_id") or f"ext_{index}")
    title = str(record.get("title") or raw_id).strip()
    diff_raw = str(record.get("difficulty") or "medium").strip().lower()
    difficulty: Literal["easy", "medium", "hard"] = (
        diff_raw if diff_raw in ("easy", "medium", "hard") else "medium"  # type: ignore[assignment]
    )
    description = str(record.get("description") or record.get("content") or "").strip()
    starter_code = str(record.get("starter_code") or record.get("code_definition") or "").strip()
    ref_code = str(record.get("reference_solution") or record.get("solution") or "").strip()
    func_name = str(record.get("function_name") or "").strip()

    if not func_name and (starter_code or ref_code):
        func_name, extracted_starter = _extract_primary_function_from_code(
            starter_code or ref_code, []
        )
        if not starter_code:
            starter_code = extracted_starter

    if not func_name:
        raise ValueError(f"记录 {raw_id} 缺少 function_name 或可解析的函数签名。")
    if not starter_code:
        starter_code = f"def {func_name}(*args):\n    pass\n"

    raw_cases = record.get("test_cases") or record.get("examples") or []
    test_cases: List[TestCase] = []
    for idx, item in enumerate(raw_cases, start=1):
        if isinstance(item, dict) and "input_args" in item and "expected" in item:
            test_cases.append(TestCase.model_validate(item))
        elif isinstance(item, dict) and "input" in item and "output" in item:
            inp = item["input"]
            args = inp if isinstance(inp, list) else [inp]
            test_cases.append(
                TestCase(
                    input_args=args,
                    expected=item["output"],
                    is_hidden=bool(item.get("is_hidden", idx > 2)),
                    description=str(item.get("description") or f"用例 #{idx}"),
                )
            )

    if not test_cases:
        raise ValueError(f"记录 {raw_id} 缺少可解析的 test_cases/examples。")

    return ProblemSpec(
        id=f"ext_{_slugify(raw_id)}",
        title=title,
        difficulty=difficulty,
        source=str(record.get("source") or "external"),
        description=description or f"请完成 `{func_name}` 的实现。",
        function_name=func_name,
        starter_code=starter_code,
        reference_solution=ref_code,
        test_cases=test_cases,
    )


def import_problems_from_text(
    raw_text: str,
    format_hint: ImportFormat = "auto",
) -> ImportReport:
    """Parse JSON/JSONL text from open-source datasets into validated ProblemSpec objects."""
    records = parse_json_or_jsonl(raw_text)
    report = ImportReport()
    seen_formats: set[str] = set()

    for idx, record in enumerate(records, start=1):
        fmt = detect_record_format(record) if format_hint == "auto" else format_hint
        seen_formats.add(fmt)
        try:
            if fmt == "socratic":
                spec = ProblemSpec.model_validate(record)
                if spec.source == "builtin":
                    spec.source = "custom"
                for at in spec.assertion_tests:
                    ok, err, sec = check_code_safety(at.assertion)
                    if not ok or sec:
                        raise ValueError(sec or (err or "断言未通过安全检查"))
            elif fmt == "mbpp":
                spec = _convert_mbpp_record(record, idx)
            elif fmt == "humaneval":
                spec = _convert_humaneval_record(record, idx)
            else:
                spec = _convert_leetcode_like_record(record, idx)
            report.imported_problems.append(spec)
        except Exception as exc:
            report.skipped_count += 1
            report.warnings.append(f"第 {idx} 条跳过：{exc}")

    report.detected_formats = sorted(seen_formats)
    return report
