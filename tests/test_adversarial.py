"""Tests for adversarial boundary test synthesis and anti-greedy counterexample hacking."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Type, TypeVar

from pydantic import BaseModel

from socratic_coder.adversarial import (
    enrich_problem_with_adversarial_cases,
    hack_student_code,
)
from socratic_coder.agent_core import SocraticAgent
from socratic_coder.config import PROJECT_ROOT
from socratic_coder.sandbox import LocalSubprocessSandbox
from socratic_coder.schemas import (
    AdversarialInputDraft,
    AdversarialSuiteDraft,
    CounterexampleDraft,
    LLMGuidanceDraft,
    ProblemSpec,
    TestCase,
)
from socratic_coder.session_store import ProblemBank, SessionStore

TModel = TypeVar("TModel", bound=BaseModel)


class MultiModelFakeLLM:
    """Fake LLM supporting both generate_structured and generate_model for deterministic tests."""

    def __init__(self, queued_models: List[BaseModel]) -> None:
        self._queue = list(queued_models)

    def generate_structured(
        self,
        system_prompt: str,
        messages: List[Dict[str, str]],
        temperature: float = 0.3,
    ) -> LLMGuidanceDraft:
        return self.generate_model(LLMGuidanceDraft, system_prompt, messages, temperature)

    def generate_model(
        self,
        response_model: Type[TModel],
        system_prompt: str,
        messages: List[Dict[str, str]],
        temperature: float = 0.2,
    ) -> TModel:
        item = self._queue.pop(0)
        assert isinstance(item, response_model), f"Expected {response_model}, got {type(item)}"
        return item


def _coin_change_problem() -> ProblemSpec:
    """Classic problem where greedy passes standard public examples but fails on [1, 3, 4], 6."""
    return ProblemSpec(
        id="lc_coin_change",
        title="[LC #322] 零钱兑换",
        difficulty="medium",
        source="leetcode_cn",
        description="给你一个整数数组 coins 表示不同面额的硬币，以及一个整数 amount 表示总金额。计算并返回可以凑成总金额所需的最少的硬币个数。如果没有任何一种硬币组合能组成总金额，返回 -1。",
        function_name="coinChange",
        starter_code="class Solution:\n    def coinChange(self, coins: list[int], amount: int) -> int:\n        pass\n",
        test_cases=[
            TestCase(input_args=[[1, 2, 5], 11], expected=3, is_hidden=False, description="官方示例 #1"),
            TestCase(input_args=[[2], 3], expected=-1, is_hidden=False, description="官方示例 #2"),
            TestCase(input_args=[[1], 0], expected=0, is_hidden=False, description="官方示例 #3"),
        ],
    )


_DP_REFERENCE = """
class Solution:
    def coinChange(self, coins, amount):
        dp = [amount + 1] * (amount + 1)
        dp[0] = 0
        for a in range(1, amount + 1):
            for c in coins:
                if a - c >= 0:
                    dp[a] = min(dp[a], dp[a - c] + 1)
        return dp[amount] if dp[amount] <= amount else -1
"""

# Flawed greedy: always picks largest coin first -> passes [1,2,5]/11, [2]/3, [1]/0, FAILS [1,3,4]/6!
_FLAWED_GREEDY_STUDENT = """
class Solution:
    def coinChange(self, coins, amount):
        coins = sorted(coins, reverse=True)
        count = 0
        rem = amount
        for c in coins:
            take = rem // c
            count += take
            rem -= take * c
        return count if rem == 0 else -1
"""


def test_anti_greedy_counterexample_hack_proves_flaw_in_sandbox(tmp_path: Path) -> None:
    sandbox = LocalSubprocessSandbox(timeout_seconds=2)
    problem = _coin_change_problem()

    # Confirm the flawed greedy solution actually passes ALL 3 public examples!
    assert sandbox.run(problem, _FLAWED_GREEDY_STUDENT).all_passed is True

    fake_llm = MultiModelFakeLLM(
        [
            CounterexampleDraft(
                suspected_flaw="学生使用了优先选最大面额的贪心策略，在非规范硬币体系下局部最优会导致全局硬币数偏多或误判无解。",
                reference_solution=_DP_REFERENCE,
                candidate_inputs=[
                    AdversarialInputDraft(
                        input_args=[[1, 3, 4], 6],
                        category="anti_greedy",
                        description="反贪心特例：贪心选 4+1+1=3 枚，最优解是 3+3=2 枚",
                    ),
                    AdversarialInputDraft(
                        input_args=[[2, 5], 6],
                        category="anti_greedy",
                        description="反贪心误判无解：贪心选 5 后余 1 失败，实际 2+2+2=3 枚",
                    ),
                ],
            ),
            LLMGuidanceDraft(
                guidance="你的贪心策略在常规面额下很有效，但在 [1, 3, 4] 凑 6 时先拿最大面额 4 反而错过了 3+3 的更优组合。",
                guiding_question="如果每一步不能只看当前最大面额，我们该如何记录并复用更小金额的最优解？",
            ),
        ]
    )

    bank = ProblemBank(
        problems_path=PROJECT_ROOT / "data" / "problems.json",
        imported_problems_path=tmp_path / "imported_problems.json",
    )
    bank.add_imported_problems([problem])
    store = SessionStore(tmp_path / "sessions")
    agent = SocraticAgent(bank, store, sandbox, fake_llm)

    hack_res, socratic_resp = agent.hack_submission("stu_greedy", "lc_coin_change", _FLAWED_GREEDY_STUDENT)

    assert hack_res.hacked is True
    assert hack_res.counterexample is not None
    assert hack_res.counterexample.input_args == [[1, 3, 4], 6]
    assert hack_res.student_output == "3"
    assert hack_res.expected_output == "2"

    # Counterexample is persisted into the problem bank and now breaks student's greedy on normal run!
    updated_prob = agent.get_problem("lc_coin_change")
    assert len(updated_prob.test_cases) == 4
    assert sandbox.run(updated_prob, _FLAWED_GREEDY_STUDENT).all_passed is False
    assert sandbox.run(updated_prob, _DP_REFERENCE).all_passed is True

    # Socratic guidance is returned without spoiling code
    assert socratic_resp is not None
    assert socratic_resp.guardrail_triggered is False
    assert "3+3" in socratic_resp.guidance


def test_enrich_rejects_unverified_reference_solution() -> None:
    sandbox = LocalSubprocessSandbox(timeout_seconds=2)
    problem = _coin_change_problem()

    bad_llm = MultiModelFakeLLM(
        [
            AdversarialSuiteDraft(
                reference_solution="class Solution:\n    def coinChange(self, coins, amount):\n        return 999\n",
                candidate_inputs=[
                    AdversarialInputDraft(
                        input_args=[[1, 3, 4], 6],
                        category="anti_greedy",
                        description="反贪心特例",
                    )
                ],
            )
        ]
    )

    updated, res = enrich_problem_with_adversarial_cases(problem, sandbox, bad_llm)
    assert res.reference_verified is False
    assert res.added_count == 0
    assert len(updated.test_cases) == 3


def test_hack_reports_unbroken_when_student_is_optimal() -> None:
    sandbox = LocalSubprocessSandbox(timeout_seconds=2)
    problem = _coin_change_problem()
    problem.reference_solution = _DP_REFERENCE

    llm = MultiModelFakeLLM(
        [
            CounterexampleDraft(
                suspected_flaw="尝试用反贪心特例检验学生是否用了贪心。",
                candidate_inputs=[
                    AdversarialInputDraft(
                        input_args=[[1, 3, 4], 6],
                        category="anti_greedy",
                        description="反贪心特例",
                    )
                ],
            )
        ]
    )
    updated, hack_res = hack_student_code(problem, _DP_REFERENCE, sandbox, llm)
    assert hack_res.hacked is False
    assert hack_res.probed_count == 1
    assert updated is None
