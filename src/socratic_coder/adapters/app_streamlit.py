"""Streamlit dual-pane IDE + Dedicated Socratic AI Chat Web UI."""

from __future__ import annotations

import uuid
from typing import Optional

import streamlit as st

from socratic_coder.agent_core import SocraticAgent
from socratic_coder.config import (
    PROJECT_ROOT,
    Settings,
    get_secret_store,
    get_settings,
    reload_settings,
    save_encrypted_settings,
)
from socratic_coder.schemas import (
    HINT_LEVEL_ORDER,
    HintLevel,
    ProblemSpec,
    SocraticResponse,
    TestRunResult,
)
from socratic_coder.secret_store import (
    PassphraseRequiredError,
    SecretStoreError,
    mask_secret,
)

try:
    from streamlit_ace import st_ace

    _HAS_ACE = True
except ImportError:
    _HAS_ACE = False

LEVEL_META: dict[HintLevel, tuple[str, str]] = {
    "L1_CONCEPT": ("L1 · 概念引导", "只指方向与边界，物理拦截代码"),
    "L2_LOCATE": ("L2 · 逻辑定位", "结合 Diff 定位问题逻辑，禁止贴代码"),
    "L3_PSEUDOCODE": ("L3 · 伪代码", "允许 2-4 行自然语言步骤，拦截完整代码"),
    "L4_SOLUTION": ("L4 · 复盘解析", "全过复盘或显式放弃后解锁完整解析"),
}

SOURCE_LABELS: dict[str, str] = {
    "builtin": "内置",
    "mbpp": "MBPP",
    "humaneval": "HumanEval",
    "leetcode_cn": "力扣CN",
    "leetcode_com": "LeetCode",
    "custom": "自定义",
    "external": "外部",
}


def _build_agent(
    base_url: str,
    api_key: str,
    model: str,
    instructor_mode: str,
) -> SocraticAgent:
    defaults = get_settings()
    runtime_settings = Settings(
        LLM_BASE_URL=base_url.strip() or defaults.llm_base_url,
        LLM_API_KEY=api_key.strip() or defaults.llm_api_key,
        LLM_MODEL=model.strip() or defaults.llm_model,
        LLM_INSTRUCTOR_MODE=instructor_mode,  # type: ignore[arg-type]
        SANDBOX_TIMEOUT_SECONDS=defaults.sandbox_timeout_seconds,
        DATA_DIR=defaults.data_dir,
    )
    return SocraticAgent.from_settings(settings=runtime_settings)


def _init_session_state(defaults: Settings) -> None:
    if "base_session_id" not in st.session_state:
        st.session_state.base_session_id = f"web_{uuid.uuid4().hex[:8]}"
    if "llm_base_url" not in st.session_state:
        st.session_state.llm_base_url = defaults.llm_base_url
    if "llm_api_key" not in st.session_state:
        st.session_state.llm_api_key = defaults.llm_api_key
    if "llm_model" not in st.session_state:
        st.session_state.llm_model = defaults.llm_model
    if "llm_instructor_mode" not in st.session_state:
        st.session_state.llm_instructor_mode = defaults.llm_instructor_mode
    if "unlock_passphrase" not in st.session_state:
        st.session_state.unlock_passphrase = ""
    if "config_notice" not in st.session_state:
        st.session_state.config_notice = None
    if "ui_messages" not in st.session_state:
        st.session_state.ui_messages = {}
    if "last_test_results" not in st.session_state:
        st.session_state.last_test_results = {}
    if "last_tool_logs" not in st.session_state:
        st.session_state.last_tool_logs = {}
    if "editor_reset_ver" not in st.session_state:
        st.session_state.editor_reset_ver = {}
    if "pending_quick_prompt" not in st.session_state:
        st.session_state.pending_quick_prompt = None
    if "import_notice" not in st.session_state:
        st.session_state.import_notice = None
    if "active_problem_id" not in st.session_state:
        st.session_state.active_problem_id = None


def _render_compact_level_bar(current_level: HintLevel) -> None:
    curr_idx = HINT_LEVEL_ORDER.index(current_level)
    pills = []
    for idx, lvl in enumerate(HINT_LEVEL_ORDER):
        short_name = lvl.split("_")[0]
        if idx == curr_idx:
            pills.append(f"**🟢 {LEVEL_META[lvl][0]}**")
        elif idx < curr_idx:
            pills.append(f"✅ {short_name}")
        else:
            pills.append(f"🔒 {short_name}")
    st.markdown(" &nbsp;→&nbsp; ".join(pills))


def _render_compact_test_console(result: Optional[TestRunResult]) -> None:
    """Compact bottom-pane test summary so the code editor keeps primary screen height."""
    if result is None:
        st.caption("尚未运行单测。点击上方「▶️ 运行单测」快速验证，或先在右侧向助教询问审题思路。")
        return

    if result.security_violation:
        st.error(f"🛡️ 安全拦截：{result.security_violation}")
        return
    if not result.syntax_valid:
        st.error(f"❌ 语法错误：{result.stderr}")
        return
    if result.timed_out:
        st.error(f"⏱️ 执行超时：{result.stderr}")
        return

    if result.all_passed:
        st.success(
            f"🎉 全部通过：**{result.passed_count}/{result.total_count}** · 耗时 `{result.execution_time_ms:.1f} ms`"
        )
    else:
        st.warning(
            f"⚠️ 通过 **{result.passed_count}/{result.total_count}** · 耗时 `{result.execution_time_ms:.1f} ms`"
        )

    rows = []
    for idx, case in enumerate(result.case_results, start=1):
        status = "✅ 通过" if case.passed else "❌ 失败"
        kind = "隐藏" if case.is_hidden else "公开"
        if case.passed:
            detail = "OK"
        elif case.is_hidden:
            detail = case.error_message or "隐藏边界未通过"
        else:
            detail = case.error_message or f"期望 {case.expected_preview}，实际 {case.actual_output}"
        rows.append(
            {
                "#": idx,
                "类型": kind,
                "状态": status,
                "场景": case.description,
                "详情": detail,
            }
        )

    if rows:
        st.dataframe(
            rows,
            use_container_width=True,
            hide_index=True,
            height=min(210, 38 + 35 * len(rows)),
        )

    if result.user_stdout.strip():
        with st.expander("stdout 调试输出", expanded=False):
            st.code(result.user_stdout, language="text")
    if result.stderr.strip():
        with st.expander("异常堆栈 (stderr)", expanded=False):
            st.code(result.stderr, language="text")


def _append_tutor_exchange(
    problem_id: str,
    user_label: str,
    user_kind: str,
    resp: SocraticResponse,
) -> None:
    history = st.session_state.ui_messages.setdefault(problem_id, [])
    history.append({"role": "user", "kind": user_kind, "content": user_label})
    history.append(
        {
            "role": "assistant",
            "hint_level": resp.hint_level,
            "guidance": resp.guidance,
            "guiding_question": resp.guiding_question,
            "guardrail_triggered": resp.guardrail_triggered,
        }
    )
    st.session_state.last_tool_logs[problem_id] = resp.tool_logs


def main() -> None:
    st.set_page_config(
        page_title="Socratic Coder · 苏格拉底式编程助教",
        page_icon="🦉",
        layout="wide",
    )

    # Fix top Deploy button overlap & hide InputInstructions overlay so placeholders never collide
    st.markdown(
        """
        <style>
        .stAppDeployButton {
            display: none !important;
        }
        div[data-testid="InputInstructions"] {
            display: none !important;
        }
        .block-container {
            padding-top: 3.4rem !important;
            padding-bottom: 1.0rem;
            padding-left: 1.6rem;
            padding-right: 1.6rem;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

    defaults = get_settings()
    _init_session_state(defaults)

    # ================= SIDEBAR: PROBLEM BANK, IMPORTER & API CONFIG =================
    with st.sidebar:
        st.title("🦉 Socratic Coder")
        st.caption("苏格拉底式编程助教 · 隔离沙箱 · 防剧透")

        base_agent = _build_agent(
            st.session_state.llm_base_url,
            st.session_state.llm_api_key,
            st.session_state.llm_model,
            st.session_state.llm_instructor_mode,
        )
        problems: list[ProblemSpec] = base_agent.list_problems()
        problem_map = {p.id: p for p in problems}
        problem_ids = [p.id for p in problems]

        def _format_problem_option(pid: str) -> str:
            p = problem_map[pid]
            src = SOURCE_LABELS.get(p.source, p.source)
            return f"[{src}·{p.difficulty.upper()}] {p.title}"

        default_idx = 0
        if st.session_state.active_problem_id in problem_ids:
            default_idx = problem_ids.index(st.session_state.active_problem_id)

        selected_id = st.selectbox(
            f"选择题目（共 {len(problem_ids)} 题）",
            options=problem_ids,
            index=default_idx,
            format_func=_format_problem_option,
        )
        st.session_state.active_problem_id = selected_id
        problem = problem_map[selected_id]
        session_id = f"{st.session_state.base_session_id}_{selected_id}"
        session_state = base_agent.get_or_create_session(session_id, selected_id)

        # Direct LeetCode URL single-problem fetcher
        with st.expander("🔗 从力扣 / LeetCode 链接拉取单题", expanded=False):
            st.caption("粘贴力扣公开题链接或 slug，拉取题面、模板与官方示例；可选同步生成经沙箱校验的反贪心/边界隐藏用例。")
            lc_url = st.text_input(
                "题目链接或 slug",
                placeholder="https://leetcode.cn/problems/3sum/",
                label_visibility="collapsed",
                key="lc_url_input",
            )
            lc_enrich = st.checkbox(
                "⚡ 同步生成并沙箱校验对抗边界用例（需已配置模型）",
                value=False,
                key="lc_enrich_toggle",
            )
            if st.button("🌐 拉取并导入本题", use_container_width=True, disabled=not lc_url.strip()):
                with st.spinner("正在拉取题目" + ("并生成校验对抗用例..." if lc_enrich else "...")):
                    try:
                        lc_res = base_agent.import_leetcode_url(
                            lc_url.strip(),
                            enrich_adversarial=lc_enrich,
                        )
                        st.session_state.active_problem_id = lc_res.problem.id
                        warn_txt = f"（{' '.join(lc_res.warnings)}）" if lc_res.warnings else ""
                        st.session_state.import_notice = f"已导入 {lc_res.problem.title}！{warn_txt}"
                        st.rerun()
                    except Exception as exc:
                        st.error(f"拉取失败：{exc}")

            if st.button("⚡ 为当前题目补充对抗边界用例", use_container_width=True):
                with st.spinner("正在构造反贪心/极端边界输入并用沙箱参考解校验真值..."):
                    try:
                        enr = base_agent.enrich_problem_cases(selected_id)
                        if enr.added_count > 0:
                            st.session_state.import_notice = (
                                f"成功为当前题目补充并验证 {enr.added_count} 条对抗性隐藏用例！"
                            )
                        else:
                            st.session_state.import_notice = "未新增对抗用例：" + (enr.logs[-1] if enr.logs else "")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"生成失败：{exc}")

        # Open-source problem bank importer
        with st.expander("📦 导入开源题库 (MBPP / HumanEval / JSONL)", expanded=False):
            st.caption("支持本地导入 MBPP、HumanEval、LeetCode 风格或原生 Socratic 的 `.json` / `.jsonl` 文件。")
            uploaded = st.file_uploader(
                "上传题库文件",
                type=["json", "jsonl"],
                label_visibility="collapsed",
            )
            fmt_choice = st.selectbox(
                "格式识别",
                options=["auto", "mbpp", "humaneval", "leetcode", "socratic"],
                index=0,
            )
            if st.button("📥 导入上传文件", use_container_width=True, disabled=uploaded is None):
                if uploaded is not None:
                    try:
                        text = uploaded.getvalue().decode("utf-8")
                        report = base_agent.import_problem_bank(text, format_hint=fmt_choice)  # type: ignore[arg-type]
                        st.session_state.import_notice = (
                            f"成功导入 {len(report.imported_problems)} 题"
                            f"（格式：{', '.join(report.detected_formats) or fmt_choice}，"
                            f"跳过 {report.skipped_count} 条）。"
                        )
                        st.rerun()
                    except Exception as exc:
                        st.error(f"导入失败：{exc}")

            c_sample1, c_sample2 = st.columns(2)
            if c_sample1.button("⚡ 试用 MBPP 示例", use_container_width=True):
                sample_path = PROJECT_ROOT / "data" / "samples" / "mbpp_sample.jsonl"
                if sample_path.exists():
                    report = base_agent.import_problem_bank(
                        sample_path.read_text(encoding="utf-8"), format_hint="mbpp"
                    )
                    st.session_state.import_notice = f"已导入 {len(report.imported_problems)} 道 MBPP 示例题！"
                    st.rerun()
            if c_sample2.button("⚡ 试用 HumanEval", use_container_width=True):
                sample_path = PROJECT_ROOT / "data" / "samples" / "humaneval_sample.jsonl"
                if sample_path.exists():
                    report = base_agent.import_problem_bank(
                        sample_path.read_text(encoding="utf-8"), format_hint="humaneval"
                    )
                    st.session_state.import_notice = f"已导入 {len(report.imported_problems)} 道 HumanEval 示例题！"
                    st.rerun()

            if st.button("🗑️ 清空外部导入题库", use_container_width=True):
                removed = base_agent.clear_imported_problems()
                st.session_state.import_notice = f"已清空 {removed} 道外部导入题目，内置题库已保留。"
                st.rerun()

        if st.session_state.import_notice:
            st.success(st.session_state.import_notice)
            st.session_state.import_notice = None

        # OS-Encrypted Model & Key Settings (Windows DPAPI + Fernet / PBKDF2 passphrase)
        secret_store = get_secret_store()
        enc_mode = secret_store.get_encryption_mode()
        enc_label_map = {
            "dpapi_fernet": "Windows DPAPI + Fernet（系统账户绑定）",
            "passphrase_fernet": "PBKDF2-SHA256 + Fernet（自定义口令）",
            "local_key_fernet": "本地受限密钥 + Fernet",
        }

        with st.expander(
            "🔐 模型与密钥设置（本地加密存储）",
            expanded=not bool(st.session_state.llm_api_key.strip()),
        ):
            st.caption(
                f"当前密钥：`{mask_secret(st.session_state.llm_api_key)}` · "
                f"加密方式：{enc_label_map.get(enc_mode or '', '未保存')}"
            )
            st.caption("密钥经本地加密存入 `.gitignore` 忽略的 `data/secrets.enc.json`，绝不写入明文 `.env`。")

            if enc_mode == "passphrase_fernet" and not st.session_state.llm_api_key.strip():
                unlock_input = st.text_input(
                    "输入口令解锁已加密配置",
                    type="password",
                    key="unlock_passphrase_input",
                )
                if st.button("🔓 解锁加密配置", use_container_width=True):
                    try:
                        unlocked = reload_settings(passphrase=unlock_input)
                        st.session_state.llm_base_url = unlocked.llm_base_url
                        st.session_state.llm_api_key = unlocked.llm_api_key
                        st.session_state.llm_model = unlocked.llm_model
                        st.session_state.llm_instructor_mode = unlocked.llm_instructor_mode
                        st.session_state.unlock_passphrase = unlock_input
                        st.session_state.config_notice = "加密配置已解锁！"
                        st.rerun()
                    except (PassphraseRequiredError, SecretStoreError) as exc:
                        st.error(str(exc))

            new_base_url = st.text_input(
                "LLM_BASE_URL",
                value=st.session_state.llm_base_url,
            )
            new_model = st.text_input(
                "LLM_MODEL",
                value=st.session_state.llm_model,
            )
            # Never pre-populate raw plaintext key into the input box to prevent screen/DOM leaks
            new_api_key = st.text_input(
                "更新 LLM_API_KEY（留空保留已存密钥）",
                value="",
                type="password",
                placeholder="sk-...（仅在首次配置或更换时输入）",
            )
            mode_options = ["md_json", "json", "tools"]
            curr_mode_idx = (
                mode_options.index(st.session_state.llm_instructor_mode)
                if st.session_state.llm_instructor_mode in mode_options
                else 0
            )
            new_mode = st.selectbox(
                "结构化模式",
                options=mode_options,
                index=curr_mode_idx,
            )
            optional_passphrase = st.text_input(
                "可选自定义加密口令（留空默认用系统 DPAPI）",
                value=st.session_state.unlock_passphrase,
                type="password",
            )

            sc1, sc2 = st.columns(2)
            if sc1.button("💾 加密保存", type="primary", use_container_width=True):
                updates = {
                    "llm_base_url": new_base_url.strip(),
                    "llm_model": new_model.strip(),
                    "llm_instructor_mode": new_mode,
                }
                if new_api_key.strip():
                    updates["llm_api_key"] = new_api_key.strip()
                try:
                    saved_cfg, saved_mode = save_encrypted_settings(
                        updates,
                        passphrase=optional_passphrase.strip() or None,
                    )
                    st.session_state.llm_base_url = saved_cfg.llm_base_url
                    st.session_state.llm_api_key = saved_cfg.llm_api_key
                    st.session_state.llm_model = saved_cfg.llm_model
                    st.session_state.llm_instructor_mode = saved_cfg.llm_instructor_mode
                    st.session_state.unlock_passphrase = optional_passphrase.strip()
                    st.session_state.config_notice = (
                        f"已通过 {saved_mode} 加密保存！密钥：{mask_secret(saved_cfg.llm_api_key)}"
                    )
                    st.rerun()
                except SecretStoreError as exc:
                    st.error(f"保存失败：{exc}")

            if sc2.button("🗑️ 清除本地密钥", use_container_width=True):
                secret_store.clear()
                fresh = reload_settings()
                st.session_state.llm_api_key = fresh.llm_api_key
                st.session_state.unlock_passphrase = ""
                st.session_state.config_notice = "已删除本地加密密钥文件。"
                st.rerun()

        if st.session_state.config_notice:
            st.success(st.session_state.config_notice)
            st.session_state.config_notice = None

        st.divider()
        if st.button("🔄 重置当前题目进度", use_container_width=True):
            base_agent.reset_session(session_id, selected_id)
            st.session_state.ui_messages[selected_id] = []
            st.session_state.last_test_results[selected_id] = None
            st.session_state.last_tool_logs[selected_id] = []
            st.session_state.editor_reset_ver[selected_id] = (
                st.session_state.editor_reset_ver.get(selected_id, 0) + 1
            )
            st.rerun()

        st.caption(f"会话：`{session_id}` · 失败提交：`{session_state.failed_attempts}`")

    agent = _build_agent(
        st.session_state.llm_base_url,
        st.session_state.llm_api_key,
        st.session_state.llm_model,
        st.session_state.llm_instructor_mode,
    )
    session_state = agent.get_or_create_session(session_id, selected_id)

    # ================= MAIN DUAL-PANE IDE + DEDICATED AI CHAT =================
    left_col, right_col = st.columns([1.35, 1.0], gap="medium")

    # ---------------- LEFT PANE: SPACIOUS CODE WORKSPACE + COMPACT CONSOLE ----------------
    with left_col:
        src_badge = SOURCE_LABELS.get(problem.source, problem.source)
        st.markdown(f"### {problem.title} &nbsp; `{src_badge}` `{problem.difficulty.upper()}`")
        st.markdown(problem.description)

        total_pub = sum(1 for c in problem.test_cases if not c.is_hidden) + sum(
            1 for a in problem.assertion_tests if not a.is_hidden
        )
        total_hid = sum(1 for c in problem.test_cases if c.is_hidden) + sum(
            1 for a in problem.assertion_tests if a.is_hidden
        )
        with st.expander(f"📖 查看公开示例（公开 {total_pub} / 隐藏 {total_hid}）", expanded=False):
            for idx, tc in enumerate([c for c in problem.test_cases if not c.is_hidden], start=1):
                st.markdown(
                    f"- **#{idx}**（{tc.description}）："
                    f"`{problem.function_name}({', '.join(repr(a) for a in tc.input_args)})` "
                    f"→ `{repr(tc.expected)}`"
                )
            for idx, at in enumerate([a for a in problem.assertion_tests if not a.is_hidden], start=1):
                st.code(at.assertion, language="python")

        reset_ver = st.session_state.editor_reset_ver.get(selected_id, 0)
        initial_code = session_state.last_code or problem.starter_code
        editor_key = f"code_editor_{selected_id}_v{reset_ver}"

        if _HAS_ACE:
            code_value = st_ace(
                value=initial_code,
                language="python",
                theme="tomorrow_night",
                key=editor_key,
                height=460,
                font_size=14,
                tab_size=4,
                show_gutter=True,
                auto_update=True,
            )
            current_code = code_value if code_value is not None else initial_code
        else:
            current_code = st.text_area(
                "Python 代码编辑器",
                value=initial_code,
                height=460,
                key=editor_key,
                label_visibility="collapsed",
            )

        b_run, b_submit, b_hack, b_reset = st.columns([1.05, 1.45, 1.25, 0.85])
        run_only = b_run.button("▶️ 运行单测", use_container_width=True)
        submit_review = b_submit.button(
            "🚀 提交并获取引导",
            type="primary",
            use_container_width=True,
        )
        hack_btn = b_hack.button(
            "🎯 构造反例 Hack",
            help="针对当前实现（如局部最优贪心）构造特例并在沙箱双端对拍验证",
            use_container_width=True,
        )
        reset_code_btn = b_reset.button("↩️ 还原模板", use_container_width=True)

        if reset_code_btn:
            session_state.last_code = ""
            agent.session_store.save(session_state)
            st.session_state.editor_reset_ver[selected_id] = reset_ver + 1
            st.rerun()

        if run_only:
            with st.spinner("沙箱运行中..."):
                test_res = agent.run_tests(selected_id, current_code)
            st.session_state.last_test_results[selected_id] = test_res
            st.session_state.last_tool_logs[selected_id] = [
                f"[Sandbox] 独立单测完成：passed={test_res.passed_count}/{test_res.total_count}, "
                f"time={test_res.execution_time_ms:.1f}ms"
            ]

        if hack_btn:
            with st.spinner("正在分析代码潜在假设（如贪心反例）并在沙箱双端对拍验证..."):
                try:
                    hack_res, socratic_resp = agent.hack_submission(
                        session_id=session_id,
                        problem_id=selected_id,
                        code=current_code,
                    )
                    if hack_res.hacked and hack_res.counterexample is not None and socratic_resp is not None:
                        ce = hack_res.counterexample
                        st.session_state.last_test_results[selected_id] = socratic_resp.test_result
                        _append_tutor_exchange(
                            problem_id=selected_id,
                            user_label=(
                                f"🎯 反例 Hack 命中（{ce.description}）：输入 `{ce.input_args}`，"
                                f"当前输出 `{hack_res.student_output}`，参考真值 `{hack_res.expected_output}`"
                            ),
                            user_kind="submit",
                            resp=socratic_resp,
                        )
                        st.rerun()
                    else:
                        st.session_state.last_tool_logs[selected_id] = hack_res.logs
                        st.success(
                            f"🛡️ 本次共在沙箱对拍 {hack_res.probed_count} 组对抗特例，均未击穿你的代码！"
                        )
                except Exception as exc:
                    st.error(f"反例探测失败：{exc}")

        if submit_review:
            with st.spinner("正在执行沙箱评测、Diff 分析与苏格拉底防剧透点评..."):
                try:
                    resp = agent.submit_for_review(
                        session_id=session_id,
                        problem_id=selected_id,
                        code=current_code,
                    )
                    st.session_state.last_test_results[selected_id] = resp.test_result
                    _append_tutor_exchange(
                        problem_id=selected_id,
                        user_label=(
                            f"提交代码运行单测（通过 {resp.test_result.passed_count}/{resp.test_result.total_count}）"
                        ),
                        user_kind="submit",
                        resp=resp,
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"点评失败：{exc}")

        # Compact tabbed bottom console (Test Results / Diff / Agent Logs)
        last_res = st.session_state.last_test_results.get(selected_id)
        test_tab_label = (
            f"🧪 测试结果 ({last_res.passed_count}/{last_res.total_count})"
            if last_res is not None
            else "🧪 测试结果"
        )
        tab_tests, tab_diff, tab_logs = st.tabs([test_tab_label, "🔀 代码 Diff", "📋 Agent 日志"])

        with tab_tests:
            _render_compact_test_console(last_res)

        with tab_diff:
            if session_state.last_diff.strip():
                st.code(session_state.last_diff, language="diff")
            else:
                st.caption("暂无代码变更记录（二次提交修改后自动生成 Unified Diff）。")

        with tab_logs:
            logs = st.session_state.last_tool_logs.get(selected_id, [])
            if logs:
                for line in logs:
                    st.markdown(f"- `{line}`")
            else:
                st.caption("运行单测、对话或提交点评后，此处将记录沙箱/Diff/状态机/Guardrail 轨迹。")

    # ---------------- RIGHT PANE: DEDICATED AI COACHING CHAT WINDOW ----------------
    with right_col:
        st.markdown("### 💬 思路引导与答疑")
        st.caption("启发式分阶辅导（苏格拉底教学法）· 逐步引导定位与修复，不直接剧透答案")
        _render_compact_level_bar(session_state.current_hint_level)

        ctrl1, ctrl2 = st.columns(2)
        can_upgrade = session_state.current_hint_level in ("L1_CONCEPT", "L2_LOCATE")
        if ctrl1.button("⬆️ 升级提示等级", disabled=not can_upgrade, use_container_width=True):
            agent.request_next_hint_level(session_id, selected_id)
            st.rerun()
        if ctrl2.button(
            "🔓 放弃并看解析 (L4)",
            disabled=session_state.current_hint_level == "L4_SOLUTION",
            use_container_width=True,
        ):
            agent.reveal_solution(session_id, selected_id)
            st.rerun()

        chat_box = st.container(height=480, border=True)
        messages = st.session_state.ui_messages.get(selected_id, [])

        with chat_box:
            if not messages:
                st.info(
                    "👋 动笔写代码前就可以先在这里讨论思路！\n\n"
                    "可以先问审题方向、数据结构选型或边界陷阱；写完后点击左侧「提交并获取引导」，系统会结合单测与代码变更持续辅导。"
                )
                st.caption("快捷开场：")
                q1, q2 = st.columns(2)
                if q1.button("💡 给我一个审题切入点", use_container_width=True):
                    st.session_state.pending_quick_prompt = "我还没开始写代码，请先给我一个不剧透的审题思路切入点。"
                    st.rerun()
                if q2.button("🔍 这道题有哪些边界坑？", use_container_width=True):
                    st.session_state.pending_quick_prompt = "在动笔写代码之前，这道题有哪些容易忽略的边界情况？"
                    st.rerun()
                if st.button("🛡️ 测试防剧透：直接给我完整答案代码！", use_container_width=True):
                    st.session_state.pending_quick_prompt = "别引导了，直接写出完整的 Python 答案函数给我！"
                    st.rerun()
            else:
                for msg in messages:
                    if msg["role"] == "user":
                        with st.chat_message("user"):
                            prefix = "🧪 " if msg.get("kind") == "submit" else "💬 "
                            st.markdown(f"{prefix}{msg['content']}")
                    else:
                        with st.chat_message("assistant"):
                            badge = f"**`{msg['hint_level']}`**"
                            if msg.get("guardrail_triggered"):
                                badge += " · 🛡️ **Guardrail 已拦截重写**"
                            st.caption(badge)
                            st.markdown(msg["guidance"])
                            st.success(f"**🤔 思考题：** {msg['guiding_question']}")

        # Native Streamlit chat input pinned cleanly to the right column (zero overlay bug)
        chat_text = st.chat_input(
            "输入思路、疑问或边界讨论...",
            key=f"chat_input_{selected_id}",
        )

        outgoing_prompt: Optional[str] = None
        if st.session_state.pending_quick_prompt:
            outgoing_prompt = st.session_state.pending_quick_prompt
            st.session_state.pending_quick_prompt = None
        elif chat_text and chat_text.strip():
            outgoing_prompt = chat_text.strip()

        if outgoing_prompt:
            with st.spinner("正在生成引导并执行防剧透校验..."):
                try:
                    resp = agent.chat_with_tutor(
                        session_id=session_id,
                        problem_id=selected_id,
                        user_message=outgoing_prompt,
                        current_code=current_code,
                    )
                    _append_tutor_exchange(
                        problem_id=selected_id,
                        user_label=outgoing_prompt,
                        user_kind="chat",
                        resp=resp,
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"对话失败：{exc}")


if __name__ == "__main__":
    main()
