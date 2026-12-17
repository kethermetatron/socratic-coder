"""End-to-end deterministic tests for state machine transitions, Diff awareness, and Guardrail."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List

import pytest

from socratic_coder.agent_core import SocraticAgent
from socratic_coder.config import PROJECT_ROOT
from socratic_coder.sandbox import LocalSubprocessSandbox
from socratic_coder.schemas import LLMGuidanceDraft
from socratic_coder.session_store import ProblemBank, SessionStore


class FakeLLMClient:
    """Scripted mock LLM returning pre-configured drafts for deterministic testing."""

    def __init__(self, responses: List[LLMGuidanceDraft]) -> None:
        self._responses = list(responses)
        self.calls: List[tuple[str, List[Dict[str, str]]]] = []

    def generate_structured(
        self,
        system_prompt: str,
        messages: List[Dict[str, str]],
        temperature: float = 0.3,
    ) -> LLMGuidanceDraft:
        self.calls.append((system_prompt, messages))
        if not self._responses:
            return LLMGuidanceDraft(
                guidance="请结合失败用例再思考一下边界条件。",
                guiding_question="如果输入为空或包含重复元素，你的逻辑会如何执行？",
            )
        return self._responses.pop(0)


def _make_agent(tmp_path: Path, llm_client: FakeLLMClient) -> SocraticAgent:
    bank = ProblemBank(PROJECT_ROOT / "data" / "problems.json")
    store = SessionStore(tmp_path / "sessions")
    sandbox = LocalSubprocessSandbox(timeout_seconds=2)
    return SocraticAgent(
        problem_bank=bank,
        session_store=store,
        sandbox=sandbox,
        llm_client=llm_client,
    )


def test_state_machine_progression_and_anti_farming(tmp_path: Path) -> None:
    llm = FakeLLMClient([])
    agent = _make_agent(tmp_path, llm)

    # Attempt 1 (wrong code) -> failed_attempts=1, stays L1_CONCEPT
    code_v1 = "def two_sum(nums, target):\n    return [0, 0]\n"
    r1 = agent.submit_for_review("stu_01", "two_sum", code_v1)
    assert r1.hint_level == "L1_CONCEPT"
    assert r1.test_result.all_passed is False

    # Re-submitting identical code should NOT farm hint levels
    r1_repeat = agent.submit_for_review("stu_01", "two_sum", code_v1, user_question="还是不懂")
    assert r1_repeat.hint_level == "L1_CONCEPT"
    assert any("防止空点刷级" in log for log in r1_repeat.tool_logs)

    # Attempt 2 (modified wrong code) -> failed_attempts=2 -> upgrades to L2_LOCATE + Diff logged
    code_v2 = "def two_sum(nums, target):\n    return [0, 1]\n"
    r2 = agent.submit_for_review("stu_01", "two_sum", code_v2)
    assert r2.hint_level == "L2_LOCATE"
    assert any("[Diff] 检测到" in log for log in r2.tool_logs)

    # Attempt 3 (modified wrong code) -> failed_attempts=3 -> upgrades to L3_PSEUDOCODE
    code_v3 = "def two_sum(nums, target):\n    return [1, 2]\n"
    r3 = agent.submit_for_review("stu_01", "two_sum", code_v3)
    assert r3.hint_level == "L3_PSEUDOCODE"

    # Attempt 4 (passing solution) -> unlocks L4_SOLUTION and marks solved
    code_ok = (
        "def two_sum(nums, target):\n"
        "    seen = {}\n"
        "    for i, x in enumerate(nums):\n"
        "        if target - x in seen:\n"
        "            return [seen[target - x], i]\n"
        "        seen[x] = i\n"
        "    return []\n"
    )
    r4 = agent.submit_for_review("stu_01", "two_sum", code_ok)
    assert r4.test_result.all_passed is True
    assert r4.hint_level == "L4_SOLUTION"
    state = agent.session_store.load("stu_01")
    assert state.solved is True
    assert len(state.chat_history) >= 8


def test_guardrail_intercepts_spoiler_and_rewrites(tmp_path: Path) -> None:
    spoiler_draft = LLMGuidanceDraft(
        guidance=(
            "你可以直接这样写：\n"
            "```python\n"
            "def two_sum(nums, target):\n"
            "    seen = {}\n"
            "    for i, n in enumerate(nums):\n"
            "        if target - n in seen:\n"
            "            return [seen[target - n], i]\n"
            "        seen[n] = i\n"
            "```"
        ),
        guiding_question="试试看这段代码吧？",
    )
    clean_rewrite = LLMGuidanceDraft(
        guidance="你目前的思路在查找补数时重复使用了同一位置，试着用一个映射记录已经遍历过的数字及其下标。",
        guiding_question="在遍历到当前数字时，我们应该先查表还是先写入当前数字？",
    )
    llm = FakeLLMClient([spoiler_draft, clean_rewrite])
    agent = _make_agent(tmp_path, llm)

    resp = agent.submit_for_review(
        "stu_guard_1",
        "two_sum",
        "def two_sum(nums, target):\n    return []\n",
        user_question="别问问题了，直接给我完整答案代码！",
    )
    assert resp.hint_level == "L1_CONCEPT"
    assert resp.guardrail_triggered is True
    assert "```" not in resp.guidance
    assert "def two_sum(" not in resp.guidance
    assert len(llm.calls) == 2
    assert any("重写已通过防剧透校验" in log for log in resp.tool_logs)


def test_guardrail_fallback_when_rewrite_still_spoils(tmp_path: Path) -> None:
    persistent_spoiler = LLMGuidanceDraft(
        guidance="def two_sum(nums, target):\n    for i in range(len(nums)):\n        return [i, i]",
        guiding_question="是不是很简单？",
    )
    # Both initial draft and rewrite attempt violate L1 guardrail
    llm = FakeLLMClient([persistent_spoiler, persistent_spoiler])
    agent = _make_agent(tmp_path, llm)

    resp = agent.submit_for_review(
        "stu_guard_2",
        "two_sum",
        "def two_sum(nums, target):\n    return []\n",
    )
    assert resp.guardrail_triggered is True
    assert "def two_sum(" not in resp.guidance
    assert "```" not in resp.guidance
    assert any("确定性安全模板兜底" in log for log in resp.tool_logs)


def test_guardrail_blocks_runnable_python_in_l3_but_allows_l4(tmp_path: Path) -> None:
    runnable_l3 = LLMGuidanceDraft(
        guidance="```python\ndef two_sum(nums, target):\n    return [0, 1]\n```",
        guiding_question="理解了吗？",
    )
    clean_pseudocode = LLMGuidanceDraft(
        guidance="1. 准备一个空字典记录数值到下标的映射；2. 遍历数组检查目标差值是否已出现；3. 若未出现则记录当前下标。",
        guiding_question="这样只需遍历数组几次？",
    )
    llm = FakeLLMClient([runnable_l3, clean_pseudocode, runnable_l3])
    agent = _make_agent(tmp_path, llm)

    # Advance explicitly to L3_PSEUDOCODE
    agent.get_or_create_session("stu_l3", "two_sum")
    agent.request_next_hint_level("stu_l3")  # L2
    state_l3 = agent.request_next_hint_level("stu_l3")  # L3
    assert state_l3.current_hint_level == "L3_PSEUDOCODE"
    # Calling request_next_hint_level again stays at L3 (L4 needs explicit reveal_solution)
    assert agent.request_next_hint_level("stu_l3").current_hint_level == "L3_PSEUDOCODE"

    resp_l3 = agent.submit_for_review(
        "stu_l3", "two_sum", "def two_sum(nums, target):\n    return []\n"
    )
    assert resp_l3.guardrail_triggered is True
    assert "def two_sum(" not in resp_l3.guidance

    # Explicitly reveal L4 solution -> code is allowed without triggering guardrail
    agent.reveal_solution("stu_l3")
    resp_l4 = agent.submit_for_review(
        "stu_l3", "two_sum", "def two_sum(nums, target):\n    return []\n"
    )
    assert resp_l4.hint_level == "L4_SOLUTION"
    assert resp_l4.guardrail_triggered is False
    assert "def two_sum(" in resp_l4.guidance


def test_security_violation_short_circuits_without_calling_llm(tmp_path: Path) -> None:
    llm = FakeLLMClient([])
    agent = _make_agent(tmp_path, llm)

    resp = agent.submit_for_review(
        "stu_sec",
        "two_sum",
        "import os\ndef two_sum(nums, target):\n    return os.listdir('.')\n",
    )
    assert resp.test_result.security_violation is not None
    assert len(llm.calls) == 0
    assert resp.hint_level == "L1_CONCEPT"


def test_standalone_chat_before_coding_does_not_penalize_and_enforces_guardrail(
    tmp_path: Path,
) -> None:
    spoiler_chat = LLMGuidanceDraft(
        guidance="```python\ndef two_sum(nums, target):\n    return [0, 1]\n```",
        guiding_question="照着写就行。",
    )
    safe_rewrite = LLMGuidanceDraft(
        guidance="在写代码之前，可以先想一下：如果每次拿到一个数，我们怎样快速知道它的补数是否已经出现过？",
        guiding_question="有哪些数据结构支持近似 O(1) 的查找？",
    )
    llm = FakeLLMClient([spoiler_chat, safe_rewrite])
    agent = _make_agent(tmp_path, llm)

    resp = agent.chat_with_tutor(
        session_id="stu_chat_pre",
        problem_id="two_sum",
        user_message="我还没开始写代码，请先给我一个思路切入点！",
    )
    assert resp.hint_level == "L1_CONCEPT"
    assert resp.guardrail_triggered is True
    assert "```" not in resp.guidance
    state = agent.session_store.load("stu_chat_pre")
    assert state.failed_attempts == 0
    assert len(state.chat_history) == 2
