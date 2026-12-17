"""Output-layer Anti-Spoiler Guardrail with AST/regex inspection and deterministic fallback."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from typing import List

from socratic_coder.schemas import HintLevel, LLMGuidanceDraft, ProblemSpec, TestRunResult

_FENCED_BLOCK_RE = re.compile(r"```([a-zA-Z0-9_+-]*)\s*\n?(.*?)```", re.DOTALL)
_ANY_DEF_RE = re.compile(r"(?m)^\s*def\s+[a-zA-Z_]\w*\s*\(")
_CODE_STATEMENT_RE = re.compile(
    r"(?m)^\s*(?:for\s+\w+\s+in\s+|while\s+.+:|if\s+.+:|elif\s+.+:|return\s+.+|"
    r"[a-zA-Z_]\w*\s*(?:\[[^\]]+\])?\s*=\s*.+)$"
)


@dataclass
class GuardrailResult:
    """Result of checking LLM guidance text against the active hint level policy."""

    violated: bool = False
    reasons: List[str] = field(default_factory=list)


def _is_runnable_python_solution(snippet: str, function_name: str) -> bool:
    """Detect whether a text snippet parses as substantive Python implementation code."""
    cleaned = snippet.strip()
    if not cleaned:
        return False
    try:
        tree = ast.parse(cleaned)
    except SyntaxError:
        return False

    has_target_def = False
    has_return = False
    stmt_count = len(tree.body)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            if node.name == function_name:
                has_target_def = True
            return True
        if isinstance(node, ast.Return):
            has_return = True

    return has_target_def or has_return or stmt_count >= 3


def inspect_guidance(
    draft: LLMGuidanceDraft,
    hint_level: HintLevel,
    function_name: str,
) -> GuardrailResult:
    """Inspect LLM output for spoiler violations under the current hint level.

    - L4_SOLUTION: full solution allowed (never blocked).
    - L1_CONCEPT / L2_LOCATE: blocks fenced code blocks, any `def ...(` signature,
      and multi-line raw Python control/return code snippets.
    - L3_PSEUDOCODE: allows natural-language pseudocode, but blocks `def <func>(`
      and fenced blocks that parse as runnable Python functions/implementations.
    """
    if hint_level == "L4_SOLUTION":
        return GuardrailResult(violated=False)

    combined = f"{draft.guidance}\n{draft.guiding_question}"
    reasons: List[str] = []

    target_def_re = re.compile(rf"\bdef\s+{re.escape(function_name)}\s*\(")
    if target_def_re.search(combined):
        reasons.append(f"输出包含目标函数定义 `def {function_name}(`")

    fenced_matches = list(_FENCED_BLOCK_RE.finditer(combined))

    if hint_level in ("L1_CONCEPT", "L2_LOCATE"):
        if fenced_matches or "```" in combined:
            reasons.append(f"{hint_level} 阶段禁止输出 Markdown 代码块")
        if _ANY_DEF_RE.search(combined):
            reasons.append(f"{hint_level} 阶段禁止输出函数定义")

        code_like_lines = _CODE_STATEMENT_RE.findall(combined)
        if len(code_like_lines) >= 2 and any("return " in line for line in code_like_lines):
            reasons.append(f"{hint_level} 阶段检测到未加代码块包裹的多行 Python 实现")
        elif len(code_like_lines) >= 3:
            candidate = "\n".join(code_like_lines)
            if _is_runnable_python_solution(candidate, function_name):
                reasons.append(f"{hint_level} 阶段检测到可直接解析的多行 Python 代码")

    elif hint_level == "L3_PSEUDOCODE":
        if _ANY_DEF_RE.search(combined):
            reasons.append("L3 伪代码阶段禁止输出完整 Python 函数定义")
        for match in fenced_matches:
            lang = (match.group(1) or "").strip().lower()
            body = match.group(2)
            if lang in ("python", "py") and _is_runnable_python_solution(body, function_name):
                reasons.append("L3 伪代码阶段禁止输出可运行的 Python 代码块")
            elif _is_runnable_python_solution(body, function_name):
                reasons.append("L3 伪代码阶段代码块包含完整 Python 实现")

    # Deduplicate reasons while preserving order
    unique_reasons = list(dict.fromkeys(reasons))
    return GuardrailResult(violated=bool(unique_reasons), reasons=unique_reasons)


def build_deterministic_fallback(
    hint_level: HintLevel,
    test_result: TestRunResult,
    problem: ProblemSpec,
) -> LLMGuidanceDraft:
    """Guaranteed spoiler-free fallback used when a rewrite still triggers the guardrail."""
    if not test_result.syntax_valid:
        return LLMGuidanceDraft(
            guidance=(
                f"沙箱在解析 `{problem.function_name}` 时发现了语法错误（{test_result.stderr}）。"
                "先检查对应行附近的冒号、括号配对和缩进是否正确。"
            ),
            guiding_question="对照报错提示的行号，你能找出那一行缺少或多余的语法符号吗？",
        )

    if test_result.timed_out:
        return LLMGuidanceDraft(
            guidance=(
                "你的代码在限定时间内没有结束运行，通常意味着循环终止条件没有收敛，"
                "或者算法时间复杂度在较大输入下过高。"
            ),
            guiding_question="检查一下你的循环变量或递归规模：每次迭代后，它是否一定在向终止条件逼近？",
        )

    failed_cases = [c for c in test_result.case_results if not c.passed]
    first_desc = failed_cases[0].description if failed_cases else "部分边界用例"

    if hint_level == "L1_CONCEPT":
        guidance = (
            f"当前测试通过了 {test_result.passed_count}/{test_result.total_count} 个用例，"
            f"但在「{first_desc}」场景下未通过。先不要急着改细节，试着退后一步思考你的算法在该边界场景下的假设是否成立。"
        )
        question = f"面对「{first_desc}」这类输入时，你现在的思路第一步会做出什么判断？它符合题意吗？"
    elif hint_level == "L2_LOCATE":
        guidance = (
            f"目前在「{first_desc}」场景下仍然失败（总通过 {test_result.passed_count}/{test_result.total_count}）。"
            "建议重点追踪核心变量或容器在该场景下的状态变化，看看是在条件判断还是结果返回阶段出现了偏差。"
        )
        question = f"如果手动用纸笔模拟「{first_desc}」，执行到哪一步时你的变量值开始偏离预期？"
    else:
        guidance = (
            f"目前在「{first_desc}」场景下未通过。你可以按以下高层次思路梳理：\n"
            "1. 先处理最特殊的边界输入（如空输入或极小规模输入）；\n"
            "2. 明确循环或遍历过程中要维护的核心状态（如哈希记录、栈顶或区间边界）；\n"
            "3. 核对循环结束后的最终返回值是否覆盖所有情况。"
        )
        question = "对照这三步思路，你觉得自己当前代码在哪一步的边界处理上还缺少保护？"

    return LLMGuidanceDraft(guidance=guidance, guiding_question=question)
