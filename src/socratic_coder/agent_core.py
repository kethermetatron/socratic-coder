"""Core Socratic tutoring state machine orchestrating sandbox, diff, LLM, and guardrail."""

from __future__ import annotations

from typing import List, Optional

from socratic_coder.adversarial import (
    enrich_problem_with_adversarial_cases,
    hack_student_code,
)
from socratic_coder.config import Settings, get_settings
from socratic_coder.guardrail import build_deterministic_fallback, inspect_guidance
from socratic_coder.importers import ImportFormat, ImportReport, import_problems_from_text
from socratic_coder.leetcode_fetcher import LeetCodeImportResult, fetch_leetcode_problem
from socratic_coder.llm_client import LLMClientProtocol, OpenAILLMClient
from socratic_coder.prompts import (
    build_chat_user_prompt,
    build_rewrite_system_prompt,
    build_submission_user_prompt,
    build_tutor_system_prompt,
)
from socratic_coder.sandbox import LocalSubprocessSandbox, SandboxInterface
from socratic_coder.schemas import (
    HINT_LEVEL_ORDER,
    AdversarialEnrichResult,
    HackResult,
    HintLevel,
    LLMGuidanceDraft,
    ProblemSpec,
    SessionState,
    SocraticResponse,
    TestRunResult,
)
from socratic_coder.session_store import ProblemBank, SessionStore, compute_code_diff


class SocraticAgent:
    """Deterministic tool-driven Socratic tutoring engine."""

    def __init__(
        self,
        problem_bank: ProblemBank,
        session_store: SessionStore,
        sandbox: SandboxInterface,
        llm_client: Optional[LLMClientProtocol] = None,
    ) -> None:
        self.problem_bank = problem_bank
        self.session_store = session_store
        self.sandbox = sandbox
        self.llm_client = llm_client

    @classmethod
    def from_settings(
        cls,
        settings: Optional[Settings] = None,
        llm_client: Optional[LLMClientProtocol] = None,
    ) -> "SocraticAgent":
        """Construct a ready-to-use SocraticAgent from application settings."""
        cfg = settings or get_settings()
        bank = ProblemBank(cfg.problems_path, cfg.imported_problems_path)
        store = SessionStore(cfg.sessions_dir)
        sandbox = LocalSubprocessSandbox(timeout_seconds=cfg.sandbox_timeout_seconds)
        client = llm_client or OpenAILLMClient.from_settings(cfg)
        return cls(
            problem_bank=bank,
            session_store=store,
            sandbox=sandbox,
            llm_client=client,
        )

    def list_problems(self) -> List[ProblemSpec]:
        """Return all available problems in the bundled problem bank."""
        return self.problem_bank.list_problems()

    def get_problem(self, problem_id: str) -> ProblemSpec:
        """Retrieve a single ProblemSpec by ID."""
        return self.problem_bank.get_problem(problem_id)

    def import_problem_bank(
        self,
        raw_text: str,
        format_hint: ImportFormat = "auto",
    ) -> ImportReport:
        """Parse and persist open-source problems (MBPP / HumanEval / JSONL) into the local bank."""
        report = import_problems_from_text(raw_text=raw_text, format_hint=format_hint)
        if report.imported_problems:
            self.problem_bank.add_imported_problems(report.imported_problems)
        return report

    def import_leetcode_url(
        self,
        url_or_slug: str,
        enrich_adversarial: bool = False,
    ) -> LeetCodeImportResult:
        """Fetch a single public problem directly from LeetCode CN/Global and persist locally."""
        result = fetch_leetcode_problem(url_or_slug=url_or_slug)
        spec = result.problem
        if enrich_adversarial:
            if self.llm_client is None:
                result.warnings.append("未配置 LLM 客户端，已跳过对抗边界用例生成。")
            else:
                try:
                    spec, enrich_res = enrich_problem_with_adversarial_cases(
                        problem=spec,
                        sandbox=self.sandbox,
                        llm_client=self.llm_client,
                    )
                    result.problem = spec
                    if enrich_res.added_count > 0:
                        result.warnings.append(
                            f"已额外生成并通过沙箱真值校验 {enrich_res.added_count} 条对抗性隐藏用例。"
                        )
                    else:
                        result.warnings.append("未能通过沙箱校验新增对抗用例，已保留官方示例。")
                except Exception as exc:
                    result.warnings.append(f"对抗边界用例生成失败（已保留官方示例）：{exc}")

        self.problem_bank.add_imported_problems([spec])
        return result

    def enrich_problem_cases(
        self,
        problem_id: str,
        max_cases: int = 6,
    ) -> AdversarialEnrichResult:
        """Synthesize and sandbox-verify anti-greedy & edge hidden test cases for a problem."""
        if self.llm_client is None:
            raise RuntimeError("未配置 LLM 客户端，无法生成对抗性边界用例。")
        problem = self.problem_bank.get_problem(problem_id)
        updated, result = enrich_problem_with_adversarial_cases(
            problem=problem,
            sandbox=self.sandbox,
            llm_client=self.llm_client,
            max_cases=max_cases,
        )
        if result.added_count > 0 or (
            result.reference_verified and not problem.reference_solution.strip()
        ):
            self.problem_bank.add_imported_problems([updated])
        return result

    def hack_submission(
        self,
        session_id: str,
        problem_id: str,
        code: str,
    ) -> tuple[HackResult, Optional[SocraticResponse]]:
        """Actively try to break student's code with a sandbox-proven counterexample (e.g. anti-greedy).

        If hacked, persists the verified counterexample into the problem test suite and returns
        a Guardrail-checked Socratic review focused on that counterexample.
        """
        if self.llm_client is None:
            raise RuntimeError("未配置 LLM 客户端，无法执行对抗性反例探测。")
        problem = self.problem_bank.get_problem(problem_id)
        updated, hack_res = hack_student_code(
            problem=problem,
            student_code=code,
            sandbox=self.sandbox,
            llm_client=self.llm_client,
        )
        if not hack_res.hacked or updated is None or hack_res.counterexample is None:
            return hack_res, None

        self.problem_bank.add_imported_problems([updated])
        ce = hack_res.counterexample
        hack_question = (
            f"系统针对我的代码构造并沙箱验证了一个对抗反例（{ce.description}）："
            f"输入 {ce.input_args}，我的代码输出 {hack_res.student_output}，但正确真值是 {hack_res.expected_output}。"
            f"请结合这个反例（切勿直接剧透代码），引导我反思自己算法假设的漏洞。"
        )
        socratic_resp = self.submit_for_review(
            session_id=session_id,
            problem_id=problem_id,
            code=code,
            user_question=hack_question,
        )
        socratic_resp.tool_logs = [*hack_res.logs, *socratic_resp.tool_logs]
        return hack_res, socratic_resp

    def clear_imported_problems(self) -> int:
        """Clear externally imported problems while keeping built-in problems untouched."""
        return self.problem_bank.clear_imported_problems()

    def get_or_create_session(self, session_id: str, problem_id: str) -> SessionState:
        """Load an existing session for the problem or create a fresh L1 session."""
        self.problem_bank.get_problem(problem_id)
        return self.session_store.load_or_create(session_id=session_id, problem_id=problem_id)

    def reset_session(self, session_id: str, problem_id: str) -> SessionState:
        """Reset a session back to L1_CONCEPT."""
        self.problem_bank.get_problem(problem_id)
        return self.session_store.reset(session_id=session_id, problem_id=problem_id)

    def run_tests(self, problem_id: str, code: str) -> TestRunResult:
        """Execute student code in the deterministic sandbox without invoking any LLM."""
        problem = self.problem_bank.get_problem(problem_id)
        return self.sandbox.run(problem, code)

    def request_next_hint_level(
        self,
        session_id: str,
        problem_id: Optional[str] = None,
    ) -> SessionState:
        """Explicitly advance the hint level by one step (L1 -> L2 -> L3).

        L4_SOLUTION requires explicit `reveal_solution()` or passing all tests.
        """
        if self.session_store.exists(session_id):
            state = self.session_store.load(session_id)
            if problem_id and state.problem_id != problem_id:
                state = self.session_store.reset(session_id=session_id, problem_id=problem_id)
        else:
            if not problem_id:
                raise FileNotFoundError(f"会话 '{session_id}' 不存在，且未提供 problem_id。")
            self.problem_bank.get_problem(problem_id)
            state = self.session_store.load_or_create(session_id=session_id, problem_id=problem_id)

        if state.current_hint_level == "L1_CONCEPT":
            state.current_hint_level = "L2_LOCATE"
        elif state.current_hint_level == "L2_LOCATE":
            state.current_hint_level = "L3_PSEUDOCODE"
        # L3 stays at L3; unlocking L4 requires explicit reveal_solution or solving the problem.
        self.session_store.save(state)
        return state

    def reveal_solution(
        self,
        session_id: str,
        problem_id: Optional[str] = None,
    ) -> SessionState:
        """Explicitly unlock L4_SOLUTION when the student chooses to give up and view the solution."""
        if self.session_store.exists(session_id):
            state = self.session_store.load(session_id)
            if problem_id and state.problem_id != problem_id:
                state = self.session_store.reset(session_id=session_id, problem_id=problem_id)
        else:
            if not problem_id:
                raise FileNotFoundError(f"会话 '{session_id}' 不存在，且未提供 problem_id。")
            self.problem_bank.get_problem(problem_id)
            state = self.session_store.load_or_create(session_id=session_id, problem_id=problem_id)

        state.current_hint_level = "L4_SOLUTION"
        self.session_store.save(state)
        return state

    @staticmethod
    def _compute_next_level(
        current_level: HintLevel,
        failed_attempts: int,
        all_passed: bool,
    ) -> HintLevel:
        """Pure deterministic state transition logic controlled strictly by code."""
        if all_passed:
            return "L4_SOLUTION"
        if current_level == "L4_SOLUTION":
            return "L4_SOLUTION"

        target_level: HintLevel = "L1_CONCEPT"
        if failed_attempts >= 3:
            target_level = "L3_PSEUDOCODE"
        elif failed_attempts >= 2:
            target_level = "L2_LOCATE"

        # Never downgrade a level that the student already unlocked
        curr_idx = HINT_LEVEL_ORDER.index(current_level)
        target_idx = HINT_LEVEL_ORDER.index(target_level)
        return HINT_LEVEL_ORDER[max(curr_idx, target_idx)]

    def _build_chat_messages(
        self,
        state: SessionState,
        current_user_prompt: str,
    ) -> List[dict[str, str]]:
        messages: List[dict[str, str]] = []
        # Include recent conversation turns (up to last 6 turns) for multi-turn continuity
        for turn in state.chat_history[-6:]:
            role = "user" if turn.role == "student" else "assistant"
            messages.append({"role": role, "content": turn.content})
        messages.append({"role": "user", "content": current_user_prompt})
        return messages

    def _apply_guardrail(
        self,
        draft: LLMGuidanceDraft,
        hint_level: HintLevel,
        problem: ProblemSpec,
        test_result: TestRunResult,
        tool_logs: List[str],
    ) -> tuple[LLMGuidanceDraft, bool]:
        """Enforce anti-spoiler guardrail with at most 1 rewrite + deterministic fallback."""
        check = inspect_guidance(draft, hint_level, problem.function_name)
        if not check.violated:
            tool_logs.append("[Guardrail] 输出通过防剧透校验。")
            return draft, False

        reasons_str = "；".join(check.reasons)
        tool_logs.append(f"[Guardrail] 检测到剧透违规（{reasons_str}），触发轻量重写。")

        rewrite_sys = build_rewrite_system_prompt(
            hint_level=hint_level,
            function_name=problem.function_name,
            violation_reasons=check.reasons,
        )
        rewrite_user = (
            f"原草稿 guidance：\n{draft.guidance}\n\n"
            f"原草稿 guiding_question：\n{draft.guiding_question}\n\n"
            "请严格按防剧透要求重写。"
        )
        assert self.llm_client is not None
        rewritten = self.llm_client.generate_structured(
            system_prompt=rewrite_sys,
            messages=[{"role": "user", "content": rewrite_user}],
            temperature=0.1,
        )
        recheck = inspect_guidance(rewritten, hint_level, problem.function_name)
        if recheck.violated:
            tool_logs.append(
                f"[Guardrail] 重写后仍违规（{'；'.join(recheck.reasons)}），启用确定性安全模板兜底。"
            )
            fallback = build_deterministic_fallback(
                hint_level=hint_level,
                test_result=test_result,
                problem=problem,
            )
            return fallback, True

        tool_logs.append("[Guardrail] 重写已通过防剧透校验。")
        return rewritten, True

    def chat_with_tutor(
        self,
        session_id: str,
        problem_id: str,
        user_message: str,
        current_code: str = "",
    ) -> SocraticResponse:
        """Standalone Socratic Q&A before or during coding without penalizing failed_attempts."""
        cleaned_msg = user_message.strip()
        if not cleaned_msg:
            raise ValueError("请输入你想向助教咨询的问题。")
        if self.llm_client is None:
            raise RuntimeError("未配置 LLM 客户端，无法进行苏格拉底式对话。")

        tool_logs: List[str] = ["[Chat] 独立对话模式（不计入失败提交，严格执行防剧透 Guardrail）。"]
        problem = self.problem_bank.get_problem(problem_id)
        state = self.session_store.load_or_create(session_id=session_id, problem_id=problem_id)

        system_prompt = build_tutor_system_prompt(state.current_hint_level, problem)
        user_prompt = build_chat_user_prompt(
            problem=problem,
            user_message=cleaned_msg,
            current_code=current_code,
            hint_level=state.current_hint_level,
        )
        messages = self._build_chat_messages(state, user_prompt)
        draft = self.llm_client.generate_structured(
            system_prompt=system_prompt,
            messages=messages,
            temperature=0.3,
        )
        tool_logs.append(f"[LLM] 已生成 {state.current_hint_level} 对话引导草稿。")

        placeholder_test = TestRunResult(
            syntax_valid=True,
            total_count=len(problem.test_cases) + len(problem.assertion_tests),
        )
        draft, guardrail_triggered = self._apply_guardrail(
            draft=draft,
            hint_level=state.current_hint_level,
            problem=problem,
            test_result=placeholder_test,
            tool_logs=tool_logs,
        )

        state.chat_history.append(
            SessionStore.make_turn("student", cleaned_msg, state.current_hint_level)
        )
        state.chat_history.append(
            SessionStore.make_turn(
                "tutor",
                f"{draft.guidance}\n思考题：{draft.guiding_question}",
                state.current_hint_level,
            )
        )
        self.session_store.save(state)

        return SocraticResponse(
            hint_level=state.current_hint_level,
            guidance=draft.guidance,
            guiding_question=draft.guiding_question,
            test_result=placeholder_test,
            guardrail_triggered=guardrail_triggered,
            tool_logs=tool_logs,
        )

    def submit_for_review(
        self,
        session_id: str,
        problem_id: str,
        code: str,
        user_question: str = "",
    ) -> SocraticResponse:
        """Execute full Socratic loop: Sandbox -> Diff -> State Machine -> LLM -> Guardrail."""
        tool_logs: List[str] = []
        problem = self.problem_bank.get_problem(problem_id)
        state = self.session_store.load_or_create(session_id=session_id, problem_id=problem_id)

        # 1. Deterministic sandbox execution
        test_result = self.sandbox.run(problem, code)
        tool_logs.append(
            f"[Sandbox] syntax_valid={test_result.syntax_valid}, "
            f"passed={test_result.passed_count}/{test_result.total_count}, "
            f"timed_out={test_result.timed_out}, time={test_result.execution_time_ms:.1f}ms"
        )

        # 2. Code diff computation
        diff_text, changed_lines = compute_code_diff(state.last_code, code)
        is_first_submission = not state.last_code.strip()
        if is_first_submission:
            tool_logs.append("[Diff] 首次代码提交，无历史对照。")
        elif changed_lines > 0:
            tool_logs.append(f"[Diff] 检测到 {changed_lines} 行代码变更。")
        else:
            tool_logs.append("[Diff] 代码相对上次提交无实质修改。")

        # 3. Short-circuit security violation (zero LLM tokens wasted, no hint upgrade)
        if test_result.security_violation:
            tool_logs.append(f"[Security] 静态安全检查拦截：{test_result.security_violation}")
            return SocraticResponse(
                hint_level=state.current_hint_level,
                guidance=(
                    f"代码未通过沙箱安全检查：{test_result.security_violation}\n"
                    "本题仅需使用纯 Python 基础语法与算法常用标准库即可完成，请移除受限导入或危险函数调用。"
                ),
                guiding_question="如果只使用基础数据结构（如列表、字典、集合），你打算如何重新实现核心逻辑？",
                test_result=test_result,
                guardrail_triggered=False,
                tool_logs=tool_logs,
            )

        # 4. Deterministic hint-level state transition
        prev_level = state.current_hint_level
        if test_result.all_passed:
            state.solved = True
            state.current_hint_level = "L4_SOLUTION"
            tool_logs.append(f"[StateMachine] 全部用例通过！状态 {prev_level} -> L4_SOLUTION（进入代码复盘）。")
        else:
            is_new_attempt = is_first_submission or changed_lines > 0
            if is_new_attempt:
                state.failed_attempts += 1
                tool_logs.append(f"[StateMachine] 有效失败提交计数更新为 {state.failed_attempts}。")
            else:
                tool_logs.append(
                    f"[StateMachine] 代码未改动，保持失败计数={state.failed_attempts}（防止空点刷级）。"
                )

            next_level = self._compute_next_level(
                current_level=prev_level,
                failed_attempts=state.failed_attempts,
                all_passed=False,
            )
            state.current_hint_level = next_level
            if next_level != prev_level:
                tool_logs.append(f"[StateMachine] 提示等级自动升级：{prev_level} -> {next_level}。")
            else:
                tool_logs.append(f"[StateMachine] 保持当前提示等级：{next_level}。")

        # 5. Invoke LLM to generate structured guidance draft
        if self.llm_client is None:
            raise RuntimeError("未配置 LLM 客户端，无法生成苏格拉底式引导。")

        system_prompt = build_tutor_system_prompt(state.current_hint_level, problem)
        user_prompt = build_submission_user_prompt(
            problem=problem,
            code=code,
            test_result=test_result,
            diff_text=diff_text,
            user_question=user_question,
            hint_level=state.current_hint_level,
        )
        messages = self._build_chat_messages(state, user_prompt)
        draft: LLMGuidanceDraft = self.llm_client.generate_structured(
            system_prompt=system_prompt,
            messages=messages,
            temperature=0.3,
        )
        tool_logs.append(f"[LLM] 已生成 {state.current_hint_level} 引导草稿。")

        # 6. Output-layer anti-spoiler guardrail check & rewrite/fallback
        draft, guardrail_triggered = self._apply_guardrail(
            draft=draft,
            hint_level=state.current_hint_level,
            problem=problem,
            test_result=test_result,
            tool_logs=tool_logs,
        )

        # 7. Persist updated session state & compact chat history
        state.last_code = code
        state.last_diff = diff_text
        student_summary = user_question.strip() or (
            f"提交了代码（通过 {test_result.passed_count}/{test_result.total_count} 个用例）。"
        )
        state.chat_history.append(
            SessionStore.make_turn("student", student_summary, state.current_hint_level)
        )
        state.chat_history.append(
            SessionStore.make_turn(
                "tutor",
                f"{draft.guidance}\n思考题：{draft.guiding_question}",
                state.current_hint_level,
            )
        )
        self.session_store.save(state)

        return SocraticResponse(
            hint_level=state.current_hint_level,
            guidance=draft.guidance,
            guiding_question=draft.guiding_question,
            test_result=test_result,
            guardrail_triggered=guardrail_triggered,
            tool_logs=tool_logs,
        )
