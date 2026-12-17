"""Core Pydantic data schemas shared across all Socratic Coder modules."""

from __future__ import annotations

from typing import Any, ClassVar, List, Literal, Optional

from pydantic import BaseModel, Field

HintLevel = Literal["L1_CONCEPT", "L2_LOCATE", "L3_PSEUDOCODE", "L4_SOLUTION"]
CompareMode = Literal["exact", "unordered_list"]

HINT_LEVEL_ORDER: tuple[HintLevel, ...] = (
    "L1_CONCEPT",
    "L2_LOCATE",
    "L3_PSEUDOCODE",
    "L4_SOLUTION",
)


class TestCase(BaseModel):
    """单个单元测试用例。"""

    __test__: ClassVar[bool] = False
    input_args: List[Any] = Field(description="传给目标函数的参数列表")
    expected: Any = Field(description="期望返回值")
    is_hidden: bool = Field(default=False, description="是否为隐藏边界用例")
    description: str = Field(default="", description="用例场景说明，如 '空数组边界'")


class AssertionTest(BaseModel):
    """基于 assert 语句的测试条目（用于无损兼容 MBPP / HumanEval 等开源题库）。"""

    assertion: str = Field(description="单条 Python assert 语句")
    is_hidden: bool = Field(default=False, description="是否为隐藏用例")
    description: str = Field(default="", description="用例场景说明")


class ProblemSpec(BaseModel):
    """题库中的单道编程题定义。"""

    id: str
    title: str
    difficulty: Literal["easy", "medium", "hard"] = "easy"
    source: str = Field(default="builtin", description="题库来源标识，如 builtin / mbpp / humaneval")
    description: str
    function_name: str = Field(description="要求学生实现的函数名，如 'two_sum'")
    compare_mode: CompareMode = Field(
        default="exact",
        description="结果比对策略：exact 精确比对，unordered_list 无序列表比对",
    )
    starter_code: str = Field(description="初始代码模板")
    reference_solution: str = Field(
        default="",
        description="标准参考实现（仅在 L4 复盘或题库自测时使用）",
    )
    test_cases: List[TestCase] = Field(default_factory=list)
    assertion_tests: List[AssertionTest] = Field(
        default_factory=list,
        description="可选的 assert 语句级测试集合（用于 MBPP / HumanEval 等外部开源题库）",
    )


class CaseResult(BaseModel):
    """单个用例的执行结果。"""

    passed: bool
    is_hidden: bool
    description: str
    input_preview: Optional[str] = Field(
        default=None,
        description="公开用例输入摘要（隐藏用例保持为 None 防泄题）",
    )
    expected_preview: Optional[str] = Field(
        default=None,
        description="公开用例期望值摘要（隐藏用例保持为 None 防泄题）",
    )
    actual_output: Optional[str] = None
    error_message: Optional[str] = None
    stdout: Optional[str] = Field(default=None, description="用户代码在该用例下的标准输出")


class TestRunResult(BaseModel):
    """沙箱完整执行报告。"""

    syntax_valid: bool
    security_violation: Optional[str] = None
    timed_out: bool = False
    passed_count: int = 0
    total_count: int = 0
    all_passed: bool = False
    execution_time_ms: float = 0.0
    case_results: List[CaseResult] = Field(default_factory=list)
    stderr: str = ""
    user_stdout: str = ""


class ChatTurn(BaseModel):
    """会话中的单轮对话记录。"""

    role: Literal["student", "tutor"]
    content: str
    hint_level: Optional[HintLevel] = None
    timestamp: str = ""


class SessionState(BaseModel):
    """单个学生的解题会话状态。"""

    session_id: str
    problem_id: str
    current_hint_level: HintLevel = "L1_CONCEPT"
    failed_attempts: int = 0
    last_code: str = ""
    last_diff: str = ""
    solved: bool = False
    chat_history: List[ChatTurn] = Field(default_factory=list)
    updated_at: str = ""


class LLMGuidanceDraft(BaseModel):
    """仅由 LLM 生成的结构化引导草稿，与确定性沙箱结果解耦。"""

    guidance: str = Field(description="苏格拉底式引导回复，严禁在 L1-L3 泄露完整代码")
    guiding_question: str = Field(description="抛给学生思考的单一聚焦问题")


class AdversarialInputDraft(BaseModel):
    """LLM 建议的单个对抗性/边界测试输入（期望值绝不由 LLM 拍脑袋，统一由沙箱参考解计算）。"""

    input_args: List[Any] = Field(description="传给目标函数的合法参数列表")
    category: str = Field(
        default="edge_case",
        description="反例类别，如 anti_greedy / boundary / duplicate / unsorted / extreme",
    )
    description: str = Field(description="简短中文说明该输入针对什么陷阱或假设")


class AdversarialSuiteDraft(BaseModel):
    """导入题目或补充题库时，由 LLM 生成的参考解与对抗性边界输入草稿。"""

    reference_solution: str = Field(
        default="",
        description="可通过全部官方示例的可靠参考实现（若题目已有参考解可留空）",
    )
    candidate_inputs: List[AdversarialInputDraft] = Field(
        default_factory=list,
        description="针对常见错误（如贪心反例、极端边界、重复/乱序输入）设计的测试输入列表",
    )


class CounterexampleDraft(BaseModel):
    """针对学生当前实现构造的定向反例（Hack）草稿。"""

    suspected_flaw: str = Field(
        description="对学生当前算法潜在漏洞的分析（例如贪心局部最优陷阱、未处理负数/重复值等）"
    )
    reference_solution: str = Field(
        default="",
        description="若题目尚无参考解，提供一份经得起官方案例检验的正确参考实现",
    )
    candidate_inputs: List[AdversarialInputDraft] = Field(
        default_factory=list,
        description="3-6 组专门用于击穿学生当前代码逻辑的小规模合法输入",
    )


class AdversarialEnrichResult(BaseModel):
    """静态对抗边界用例生成与沙箱校验结果。"""

    added_count: int = 0
    reference_verified: bool = False
    added_descriptions: List[str] = Field(default_factory=list)
    logs: List[str] = Field(default_factory=list)


class HackResult(BaseModel):
    """针对学生代码的动态反例探测（Hack）结果。"""

    hacked: bool = False
    suspected_flaw: str = ""
    counterexample: Optional[TestCase] = None
    student_output: Optional[str] = None
    expected_output: Optional[str] = None
    probed_count: int = 0
    logs: List[str] = Field(default_factory=list)


class SocraticResponse(BaseModel):
    """Agent 核心引擎的统一返回格式。"""

    hint_level: HintLevel
    guidance: str = Field(description="苏格拉底式引导回复")
    guiding_question: str = Field(description="抛给学生思考的单一聚焦问题")
    test_result: TestRunResult
    guardrail_triggered: bool = Field(
        default=False,
        description="是否触发了防剧透拦截重写",
    )
    tool_logs: List[str] = Field(
        default_factory=list,
        description="沙箱调用、Diff分析与Guardrail日志",
    )
