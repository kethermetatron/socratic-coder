"""Typer CLI adapter for local testing and Socratic coding practice."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table

from socratic_coder.agent_core import SocraticAgent
from socratic_coder.config import (
    PROJECT_ROOT,
    get_secret_store,
    get_settings,
    reload_settings,
    save_encrypted_settings,
)
from socratic_coder.secret_store import (
    PassphraseRequiredError,
    SecretStoreError,
    mask_secret,
    parse_dotenv_file,
)

app = typer.Typer(
    name="socratic-cli",
    help="Socratic Coder - 确定性沙箱驱动的苏格拉底式编程助教 CLI",
    no_args_is_help=True,
)
config_app = typer.Typer(help="管理本地加密存储的模型配置与 API 密钥（Windows DPAPI / PBKDF2-Fernet）")
app.add_typer(config_app, name="config")
console = Console()


def _resolve_code_input(file: Optional[Path], code: Optional[str]) -> str:
    if file is not None:
        if not file.exists():
            console.print(f"[red]代码文件不存在：{file}[/red]")
            raise typer.Exit(code=1)
        return file.read_text(encoding="utf-8")
    if code is not None:
        return code
    console.print("[red]请通过 --file 或 --code 提供待评测的 Python 代码。[/red]")
    raise typer.Exit(code=1)


@config_app.command("show")
def cmd_config_show(
    passphrase: Optional[str] = typer.Option(None, "--passphrase", help="可选：自定义加密口令"),
) -> None:
    """查看当前生效配置（API 密钥自动脱敏）。"""
    store = get_secret_store()
    mode = store.get_encryption_mode() or "未初始化"
    try:
        cfg = reload_settings(passphrase=passphrase)
    except PassphraseRequiredError as exc:
        console.print(f"[yellow]{exc}[/yellow]")
        raise typer.Exit(code=1) from exc

    table = Table(title="Socratic Coder 加密配置状态")
    table.add_column("配置项", style="cyan")
    table.add_column("当前值")
    table.add_row("加密存储文件", str(store.store_path))
    table.add_row("加密模式", str(mode))
    table.add_row("LLM_BASE_URL", cfg.llm_base_url)
    table.add_row("LLM_MODEL", cfg.llm_model)
    table.add_row("LLM_API_KEY", mask_secret(cfg.llm_api_key))
    table.add_row("LLM_INSTRUCTOR_MODE", cfg.llm_instructor_mode)
    table.add_row("SANDBOX_TIMEOUT_SECONDS", str(cfg.sandbox_timeout_seconds))
    console.print(table)


@config_app.command("set")
def cmd_config_set(
    base_url: Optional[str] = typer.Option(None, "--base-url", help="OpenAI 兼容 Base URL"),
    api_key: Optional[str] = typer.Option(None, "--api-key", help="API Key（加密存储，不落盘明文）"),
    model: Optional[str] = typer.Option(None, "--model", help="模型名称"),
    instructor_mode: Optional[str] = typer.Option(None, "--mode", help="md_json | json | tools"),
    passphrase: Optional[str] = typer.Option(None, "--passphrase", help="可选：使用自定义口令加密"),
) -> None:
    """加密保存模型与 API Key 到本地 ./data/secrets.enc.json。"""
    updates = {}
    if base_url is not None:
        updates["llm_base_url"] = base_url.strip()
    if api_key is not None:
        updates["llm_api_key"] = api_key.strip()
    if model is not None:
        updates["llm_model"] = model.strip()
    if instructor_mode is not None:
        updates["llm_instructor_mode"] = instructor_mode.strip()

    if not updates:
        console.print("[yellow]未提供任何待更新的配置项。[/yellow]")
        raise typer.Exit(code=1)

    try:
        cfg, enc_mode = save_encrypted_settings(updates, passphrase=passphrase)
    except SecretStoreError as exc:
        console.print(f"[red]保存失败：{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]已通过 {enc_mode} 加密保存配置！当前 API Key：{mask_secret(cfg.llm_api_key)}[/green]"
    )


@config_app.command("clear")
def cmd_config_clear() -> None:
    """删除本地加密密钥文件 ./data/secrets.enc.json。"""
    store = get_secret_store()
    if store.clear():
        reload_settings()
        console.print("[green]已清除本地加密配置文件。[/green]")
    else:
        console.print("[yellow]本地加密配置文件不存在，无需清除。[/yellow]")


@config_app.command("migrate-dotenv")
def cmd_config_migrate_dotenv(
    dotenv_path: Path = typer.Option(PROJECT_ROOT / ".env", "--file", help="旧 .env 文件路径"),
    delete_source: bool = typer.Option(False, "--delete", help="迁移成功后删除明文 .env 文件"),
    passphrase: Optional[str] = typer.Option(None, "--passphrase", help="可选：使用自定义口令加密"),
) -> None:
    """将旧明文 .env 一键迁移至加密存储 secrets.enc.json。"""
    parsed = parse_dotenv_file(dotenv_path)
    if not parsed:
        console.print(f"[yellow]未在 {dotenv_path} 中找到可迁移的配置项。[/yellow]")
        raise typer.Exit(code=1)
    cfg, enc_mode = save_encrypted_settings(parsed, passphrase=passphrase)
    if delete_source and dotenv_path.exists():
        dotenv_path.unlink()
        console.print(f"[yellow]已删除明文文件：{dotenv_path}[/yellow]")
    console.print(
        f"[green]已迁移 {len(parsed)} 项配置至 {enc_mode} 加密存储（API Key: {mask_secret(cfg.llm_api_key)}）。[/green]"
    )


@app.command("problems")
def cmd_list_problems() -> None:
    """列出题库中的所有编程题。"""
    agent = SocraticAgent.from_settings()
    table = Table(title="Socratic Coder 题库")
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("标题", style="bold")
    table.add_column("难度", style="magenta")
    table.add_column("函数名", style="green")
    table.add_column("用例数(公开/隐藏)", justify="right")

    for p in agent.list_problems():
        pub = sum(1 for tc in p.test_cases if not tc.is_hidden)
        hid = sum(1 for tc in p.test_cases if tc.is_hidden)
        table.add_row(p.id, p.title, p.difficulty, p.function_name, f"{pub} / {hid}")

    console.print(table)


@app.command("show")
def cmd_show_problem(problem_id: str = typer.Argument(..., help="题目 ID")) -> None:
    """查看题目详情与初始代码模板。"""
    agent = SocraticAgent.from_settings()
    try:
        p = agent.get_problem(problem_id)
    except KeyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(Panel(p.description, title=f"{p.title} ({p.difficulty})", border_style="cyan"))
    console.print(Syntax(p.starter_code, "python", theme="monokai", line_numbers=True))


@app.command("test")
def cmd_run_tests(
    problem_id: str = typer.Argument(..., help="题目 ID"),
    file: Optional[Path] = typer.Option(None, "--file", "-f", help="学生代码文件路径"),
    code: Optional[str] = typer.Option(None, "--code", "-c", help="直接传入代码字符串"),
) -> None:
    """仅运行安全沙箱单元测试（无需 LLM API Key）。"""
    source = _resolve_code_input(file, code)
    agent = SocraticAgent.from_settings()
    try:
        result = agent.run_tests(problem_id=problem_id, code=source)
    except KeyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    if result.security_violation:
        console.print(Panel(result.security_violation, title="安全拦截", border_style="red"))
        raise typer.Exit(code=2)
    if not result.syntax_valid or result.timed_out:
        console.print(Panel(result.stderr, title="运行异常", border_style="red"))
        raise typer.Exit(code=1)

    status_color = "green" if result.all_passed else "yellow"
    table = Table(
        title=f"沙箱测试报告 ({result.passed_count}/{result.total_count} 通过 | {result.execution_time_ms:.1f} ms)",
        border_style=status_color,
    )
    table.add_column("#", justify="right")
    table.add_column("类型")
    table.add_column("场景说明")
    table.add_column("状态")
    table.add_column("详情")

    for idx, c in enumerate(result.case_results, start=1):
        tag = "隐藏" if c.is_hidden else "公开"
        state_str = "[green]PASS[/green]" if c.passed else "[red]FAIL[/red]"
        detail = c.error_message or ("OK" if c.passed else "")
        table.add_row(str(idx), tag, c.description, state_str, detail)

    console.print(table)


@app.command("review")
def cmd_submit_review(
    problem_id: str = typer.Argument(..., help="题目 ID"),
    session_id: str = typer.Option("cli_default", "--session", "-s", help="会话 ID"),
    file: Optional[Path] = typer.Option(None, "--file", "-f", help="学生代码文件路径"),
    code: Optional[str] = typer.Option(None, "--code", "-c", help="直接传入代码字符串"),
    question: str = typer.Option("", "--question", "-q", help="附带提问"),
) -> None:
    """运行完整苏格拉底式助教闭环（沙箱测试 -> Diff -> 分级引导 -> Guardrail）。"""
    source = _resolve_code_input(file, code)
    agent = SocraticAgent.from_settings()
    try:
        resp = agent.submit_for_review(
            session_id=session_id,
            problem_id=problem_id,
            code=source,
            user_question=question,
        )
    except Exception as exc:
        console.print(f"[red]执行失败：{exc}[/red]")
        raise typer.Exit(code=1) from exc

    badge = f"{resp.hint_level} | 通过 {resp.test_result.passed_count}/{resp.test_result.total_count}"
    if resp.guardrail_triggered:
        badge += " | Guardrail 已拦截重写"

    console.print(Panel(resp.guidance, title=f"助教引导 ({badge})", border_style="cyan"))
    console.print(Panel(resp.guiding_question, title="思考题", border_style="green"))
    console.print(Panel("\n".join(resp.tool_logs), title="Tool Logs", border_style="dim"))


@app.command("next-hint")
def cmd_next_hint(
    session_id: str = typer.Argument(..., help="会话 ID"),
    problem_id: Optional[str] = typer.Option(None, "--problem", "-p", help="可选题目 ID"),
) -> None:
    """显式推进会话的提示等级（L1 -> L2 -> L3）。"""
    agent = SocraticAgent.from_settings()
    try:
        state = agent.request_next_hint_level(session_id=session_id, problem_id=problem_id)
    except Exception as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(
        f"[green]会话 {state.session_id} ({state.problem_id}) 当前提示等级：{state.current_hint_level}[/green]"
    )


@app.command("reveal")
def cmd_reveal_solution(
    session_id: str = typer.Argument(..., help="会话 ID"),
    problem_id: Optional[str] = typer.Option(None, "--problem", "-p", help="可选题目 ID"),
) -> None:
    """放弃并解锁 L4_SOLUTION 完整解析。"""
    agent = SocraticAgent.from_settings()
    try:
        state = agent.reveal_solution(session_id=session_id, problem_id=problem_id)
    except Exception as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(
        f"[yellow]会话 {state.session_id} ({state.problem_id}) 已解锁：{state.current_hint_level}[/yellow]"
    )


@app.command("import-bank")
def cmd_import_bank(
    file: Path = typer.Argument(..., help="开源题库 JSON / JSONL 文件路径（MBPP / HumanEval / LeetCode）"),
    fmt: str = typer.Option("auto", "--format", "-t", help="格式：auto | mbpp | humaneval | leetcode | socratic"),
) -> None:
    """导入本地开源题库并合并到题库中（不覆盖内置题库）。"""
    if not file.exists():
        console.print(f"[red]文件不存在：{file}[/red]")
        raise typer.Exit(code=1)
    agent = SocraticAgent.from_settings()
    try:
        report = agent.import_problem_bank(file.read_text(encoding="utf-8"), format_hint=fmt)  # type: ignore[arg-type]
    except Exception as exc:
        console.print(f"[red]导入失败：{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]成功导入 {len(report.imported_problems)} 道题目"
        f"（识别格式：{', '.join(report.detected_formats)}，跳过 {report.skipped_count} 条）。[/green]"
    )
    for warn in report.warnings[:5]:
        console.print(f"[yellow]- {warn}[/yellow]")


@app.command("import-lc")
def cmd_import_leetcode(
    url_or_slug: str = typer.Argument(..., help="LeetCode 题目链接或 slug，如 https://leetcode.cn/problems/two-sum/"),
    enrich: bool = typer.Option(False, "--enrich", "-e", help="同步生成并通过沙箱校验对抗性隐藏边界用例"),
) -> None:
    """直接从 LeetCode 官网（CN/Global）拉取单道公开题并导入本地题库。"""
    agent = SocraticAgent.from_settings()
    try:
        res = agent.import_leetcode_url(url_or_slug, enrich_adversarial=enrich)
    except Exception as exc:
        console.print(f"[red]拉取失败：{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]成功导入：{res.problem.title} (id={res.problem.id}, 函数={res.problem.function_name}, "
        f"总用例={len(res.problem.test_cases)})[/green]"
    )
    for warn in res.warnings:
        console.print(f"[yellow]- {warn}[/yellow]")


@app.command("hack")
def cmd_hack_code(
    problem_id: str = typer.Argument(..., help="题目 ID"),
    session_id: str = typer.Option("cli_default", "--session", "-s", help="会话 ID"),
    file: Optional[Path] = typer.Option(None, "--file", "-f", help="学生代码文件路径"),
    code: Optional[str] = typer.Option(None, "--code", "-c", help="直接传入代码字符串"),
) -> None:
    """针对当前代码构造并沙箱验证反例（专克错误贪心与隐蔽边界漏洞）。"""
    source = _resolve_code_input(file, code)
    agent = SocraticAgent.from_settings()
    try:
        hack_res, resp = agent.hack_submission(session_id, problem_id, source)
    except Exception as exc:
        console.print(f"[red]Hack 执行失败：{exc}[/red]")
        raise typer.Exit(code=1) from exc

    if hack_res.hacked and hack_res.counterexample is not None:
        ce = hack_res.counterexample
        console.print(
            Panel(
                f"漏洞假设：{hack_res.suspected_flaw}\n"
                f"反例输入：{ce.input_args}\n"
                f"你的输出：{hack_res.student_output}\n"
                f"参考真值：{hack_res.expected_output}",
                title="🎯 构造反例成功（已在沙箱双端对拍验证）",
                border_style="red",
            )
        )
        if resp is not None:
            console.print(Panel(resp.guidance, title=f"引导 ({resp.hint_level})", border_style="cyan"))
            console.print(Panel(resp.guiding_question, title="思考题", border_style="green"))
    else:
        console.print(
            Panel(
                f"共对拍 {hack_res.probed_count} 组对抗输入，均未击穿当前实现。\n"
                + "\n".join(hack_res.logs),
                title="🛡️ 未找到反例",
                border_style="green",
            )
        )


if __name__ == "__main__":
    app()
