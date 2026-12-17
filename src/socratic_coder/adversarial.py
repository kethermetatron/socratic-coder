"""Adversarial boundary test synthesis and dynamic counterexample hacking with sandbox oracle."""

from __future__ import annotations

import json
from typing import Any, List, Optional

from socratic_coder.llm_client import LLMClientProtocol
from socratic_coder.sandbox import SandboxInterface
from socratic_coder.schemas import (
    AdversarialEnrichResult,
    AdversarialSuiteDraft,
    CompareMode,
    CounterexampleDraft,
    HackResult,
    ProblemSpec,
    TestCase,
)

_ENRICH_SYSTEM_PROMPT = (
    "你是算法竞赛级测试用例设计师（专精构造反贪心反例与极端边界测试）。\n"
    "给定一道编程题及其公开示例，请你：\n"
    "1. 若题目尚未提供参考实现，先给出一份 100% 正确的 Python 参考实现（保持题目给定的函数名或 `class Solution` 签名，禁止导入危险模块）。\n"
    "2. 设计 5-8 组**小规模、合法且极具针对性**的对抗测试输入（仅给 `input_args`，无需手算期望输出，系统会用沙箱内的参考解精确计算）：\n"
    "   - 重点构造【反贪心反例】（例如局部最优无法推出全局最优的特例，如找零 [1,3,4]/6、重叠区间、跳跃决策等）；\n"
    "   - 覆盖退化/边界输入（空、单元素、全负数、全零、全相同元素）；\n"
    "   - 覆盖乱序输入、重复值去重、指针回退或相等边界。\n"
    "严格保证每组 `input_args` 的参数个数和类型与题目示例完全一致，且满足题目约束条件。"
)

_HACK_SYSTEM_PROMPT = (
    "你是算法竞赛 Hack 专家（专精阅读选手代码并构造最小反例击穿错误假设）。\n"
    "给定一道编程题和学生的当前代码，请你：\n"
    "1. 精准分析学生代码中隐藏的算法漏洞——尤其警惕：\n"
    "   - 错误的贪心策略（在简单示例上恰好成立，但在特定组合下局部最优导致全局次优）；\n"
    "   - 遗漏特殊边界（全负数、重复元素、未排序输入、空输入、平局/相等分支）；\n"
    "   - 状态转移/双指针回退/去重遗漏。\n"
    "2. 构造 3-6 组**极小、合法、直击该漏洞**的反例输入 `input_args`。\n"
    "3. 若题目缺少参考解，同时提供一份绝对正确的参考解（保持题目给定签名，系统会先用已有用例验证参考解，再在隔离沙箱中双端对拍确认反例真实有效）。\n"
    "严格保证每组 `input_args` 合法且参数个数/类型与题目完全匹配。"
)


def _outputs_match(actual: Any, expected: Any, mode: CompareMode) -> bool:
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


def _expected_arity(problem: ProblemSpec) -> Optional[int]:
    if problem.test_cases:
        return len(problem.test_cases[0].input_args)
    return None


def _args_key(input_args: List[Any]) -> str:
    return json.dumps(input_args, sort_keys=True, ensure_ascii=False)


def _format_problem_context(problem: ProblemSpec) -> str:
    examples = []
    for idx, tc in enumerate(problem.test_cases[:5], start=1):
        examples.append(
            f"示例 #{idx}: input_args={json.dumps(tc.input_args, ensure_ascii=False)} -> expected={json.dumps(tc.expected, ensure_ascii=False)}"
        )
    examples_block = "\n".join(examples) if examples else "（仅包含断言测试）"
    return (
        f"【题目】{problem.title}\n"
        f"【描述】\n{problem.description}\n\n"
        f"【函数名】{problem.function_name}\n"
        f"【初始代码模板】\n```python\n{problem.starter_code.rstrip()}\n```\n\n"
        f"【已有测试用例示例】\n{examples_block}"
    )


def enrich_problem_with_adversarial_cases(
    problem: ProblemSpec,
    sandbox: SandboxInterface,
    llm_client: LLMClientProtocol,
    max_cases: int = 6,
) -> tuple[ProblemSpec, AdversarialEnrichResult]:
    """Generate targeted anti-greedy & edge test cases and verify every output in sandbox."""
    logs: List[str] = []
    has_existing_ref = bool(problem.reference_solution.strip())

    user_prompt = _format_problem_context(problem)
    if has_existing_ref:
        user_prompt += "\n\n（题目已包含可靠参考实现，reference_solution 字段可留空，重点设计 5-8 组高质量反贪心/边界输入。）"

    draft = llm_client.generate_model(
        response_model=AdversarialSuiteDraft,
        system_prompt=_ENRICH_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_prompt}],
        temperature=0.2,
    )
    logs.append(f"[Adversarial] LLM 已提出 {len(draft.candidate_inputs)} 组候选对抗输入。")

    ref_code = problem.reference_solution.strip() or draft.reference_solution.strip()
    if not ref_code:
        logs.append("[Oracle] 未能获取参考实现，放弃生成以防幻觉。")
        return problem, AdversarialEnrichResult(
            added_count=0, reference_verified=False, logs=logs
        )

    # Gate 1: Verify reference solution against 100% of existing official/bundled tests
    verify_res = sandbox.run(problem, ref_code)
    if not verify_res.all_passed:
        logs.append(
            f"[Oracle] 参考解未通过已有测试（{verify_res.passed_count}/{verify_res.total_count}），"
            "已拒绝入库未验证用例。"
        )
        return problem, AdversarialEnrichResult(
            added_count=0, reference_verified=False, logs=logs
        )
    logs.append(
        f"[Oracle] 参考解已在隔离沙箱通过全部已有用例（{verify_res.passed_count}/{verify_res.total_count}）。"
    )

    # Filter duplicate or wrong-arity candidate inputs
    arity = _expected_arity(problem)
    seen_keys = {_args_key(tc.input_args) for tc in problem.test_cases}
    valid_candidates = []
    for cand in draft.candidate_inputs:
        if arity is not None and len(cand.input_args) != arity:
            continue
        try:
            key = _args_key(cand.input_args)
        except TypeError:
            continue
        if key in seen_keys:
            continue
        seen_keys.add(key)
        valid_candidates.append(cand)
        if len(valid_candidates) >= max_cases:
            break

    if not valid_candidates:
        logs.append("[Oracle] 没有新增的有效候选输入（均与已有用例重复或参数个数不匹配）。")
        updated = problem.model_copy(deep=True)
        if not updated.reference_solution.strip():
            updated.reference_solution = ref_code
        return updated, AdversarialEnrichResult(
            added_count=0, reference_verified=True, logs=logs
        )

    # Gate 2: Compute deterministic ground-truth expected outputs in isolated sandbox
    eval_outputs = sandbox.evaluate_inputs(
        problem,
        ref_code,
        [c.input_args for c in valid_candidates],
    )

    new_cases: List[TestCase] = []
    added_descs: List[str] = []
    for cand, ev in zip(valid_candidates, eval_outputs):
        if not ev.get("ok"):
            logs.append(f"[Oracle] 跳过无效输入（{cand.description}）：{ev.get('error')}")
            continue
        desc = f"[{cand.category}] {cand.description}"
        new_cases.append(
            TestCase(
                input_args=cand.input_args,
                expected=ev["output"],
                is_hidden=True,
                description=desc,
            )
        )
        added_descs.append(desc)

    updated = problem.model_copy(deep=True)
    if not updated.reference_solution.strip():
        updated.reference_solution = ref_code
    updated.test_cases.extend(new_cases)
    logs.append(f"[Oracle] 成功通过沙箱真值计算并追加 {len(new_cases)} 条对抗性隐藏用例。")

    return updated, AdversarialEnrichResult(
        added_count=len(new_cases),
        reference_verified=True,
        added_descriptions=added_descs,
        logs=logs,
    )


def hack_student_code(
    problem: ProblemSpec,
    student_code: str,
    sandbox: SandboxInterface,
    llm_client: LLMClientProtocol,
) -> tuple[Optional[ProblemSpec], HackResult]:
    """Synthesize a targeted counterexample (e.g. anti-greedy) and prove it in sandbox."""
    logs: List[str] = []

    precheck = sandbox.run(problem, student_code)
    if not precheck.syntax_valid or precheck.security_violation:
        err = precheck.security_violation or precheck.stderr
        logs.append(f"[Hack] 学生代码存在语法或安全问题，无法进行反例探测：{err}")
        return None, HackResult(hacked=False, suspected_flaw=err, logs=logs)

    user_prompt = (
        f"{_format_problem_context(problem)}\n\n"
        f"【学生当前实现（已通过 {precheck.passed_count}/{precheck.total_count} 已有用例）】\n"
        f"```python\n{student_code.rstrip()}\n```\n\n"
        "请深度审查学生代码的算法假设（如错误贪心、局部最优陷阱、边界遗漏等），构造 3-6 组能击穿它的最小合法反例输入。"
    )
    if problem.reference_solution.strip():
        user_prompt += "\n（题目已有参考解，reference_solution 字段可留空。）"

    draft = llm_client.generate_model(
        response_model=CounterexampleDraft,
        system_prompt=_HACK_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_prompt}],
        temperature=0.25,
    )
    logs.append(
        f"[Hack] 疑似漏洞假设：{draft.suspected_flaw}（共提出 {len(draft.candidate_inputs)} 组反例输入）。"
    )

    ref_code = problem.reference_solution.strip() or draft.reference_solution.strip()
    if not ref_code:
        logs.append("[Oracle] 缺少可验证的参考解，停止反例对拍以杜绝误判。")
        return None, HackResult(
            hacked=False,
            suspected_flaw=draft.suspected_flaw,
            logs=logs,
        )

    # Gate 1: Verify reference solution passes 100% of existing tests
    ref_verify = sandbox.run(problem, ref_code)
    if not ref_verify.all_passed:
        logs.append(
            f"[Oracle] 候选参考解未通过已有测试（{ref_verify.passed_count}/{ref_verify.total_count}），拒绝误判。"
        )
        return None, HackResult(
            hacked=False,
            suspected_flaw=draft.suspected_flaw,
            logs=logs,
        )
    logs.append("[Oracle] 参考解通过全部已有用例验证，开始隔离沙箱双端对拍。")

    arity = _expected_arity(problem)
    candidates = [
        c for c in draft.candidate_inputs if (arity is None or len(c.input_args) == arity)
    ]
    if not candidates:
        logs.append("[Hack] 未得到参数匹配的有效候选输入。")
        return None, HackResult(
            hacked=False,
            suspected_flaw=draft.suspected_flaw,
            logs=logs,
        )

    arg_lists = [c.input_args for c in candidates]
    ref_evals = sandbox.evaluate_inputs(problem, ref_code, arg_lists)
    stu_evals = sandbox.evaluate_inputs(problem, student_code, arg_lists)

    probed = 0
    for cand, ref_ev, stu_ev in zip(candidates, ref_evals, stu_evals):
        if not ref_ev.get("ok"):
            logs.append(f"[Oracle] 忽略不合法候选输入（{cand.description}）：{ref_ev.get('error')}")
            continue
        probed += 1
        ref_val = ref_ev["output"]

        if not stu_ev.get("ok"):
            # Student crashed or timed out on a valid input!
            counter_tc = TestCase(
                input_args=cand.input_args,
                expected=ref_val,
                is_hidden=False,
                description=f"[反例Hack·{cand.category}] {cand.description}",
            )
            updated = problem.model_copy(deep=True)
            if not updated.reference_solution.strip():
                updated.reference_solution = ref_code
            updated.test_cases.append(counter_tc)
            logs.append(f"[Hack] 🎯 成功击穿！学生代码在反例上异常/超时：{stu_ev.get('error')}")
            return updated, HackResult(
                hacked=True,
                suspected_flaw=draft.suspected_flaw,
                counterexample=counter_tc,
                student_output=f"运行异常：{stu_ev.get('error')}",
                expected_output=repr(ref_val),
                probed_count=probed,
                logs=logs,
            )

        stu_val = stu_ev["output"]
        if not _outputs_match(stu_val, ref_val, problem.compare_mode):
            counter_tc = TestCase(
                input_args=cand.input_args,
                expected=ref_val,
                is_hidden=False,
                description=f"[反例Hack·{cand.category}] {cand.description}",
            )
            updated = problem.model_copy(deep=True)
            if not updated.reference_solution.strip():
                updated.reference_solution = ref_code
            updated.test_cases.append(counter_tc)
            logs.append(
                f"[Hack] 🎯 成功击穿！输入={cand.input_args}，学生输出={stu_val!r} != 参考真值={ref_val!r}。"
            )
            return updated, HackResult(
                hacked=True,
                suspected_flaw=draft.suspected_flaw,
                counterexample=counter_tc,
                student_output=repr(stu_val),
                expected_output=repr(ref_val),
                probed_count=probed,
                logs=logs,
            )

    logs.append(f"[Hack] 共在隔离沙箱对拍 {probed} 组有效对抗输入，均未击穿学生代码！")
    return None, HackResult(
        hacked=False,
        suspected_flaw=draft.suspected_flaw,
        probed_count=probed,
        logs=logs,
    )
