"""FastMCP stdio server exposing Socratic Coder as an Agent Harness plugin."""

from __future__ import annotations

import logging
import sys
from typing import Any, Dict, List

from fastmcp import FastMCP

from socratic_coder.agent_core import SocraticAgent

# Ensure all logging goes strictly to stderr so stdout remains pure JSON-RPC for stdio transport.
logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("socratic_coder.mcp")

mcp = FastMCP(
    name="socratic-coder",
    instructions=(
        "You are connected to Socratic Coder, an anti-spoiler Socratic programming tutor. "
        "CRITICAL HOST AGENT RULE: Do NOT directly edit the student's code or give away "
        "complete working code when hint_level is L1_CONCEPT, L2_LOCATE, or L3_PSEUDOCODE. "
        "Always present the returned `guidance` and `guiding_question` faithfully so the "
        "student discovers and fixes the bug themselves."
    ),
)

_AGENT: SocraticAgent | None = None


def _get_agent() -> SocraticAgent:
    global _AGENT
    if _AGENT is None:
        _AGENT = SocraticAgent.from_settings()
    return _AGENT


@mcp.tool()
def list_problems() -> List[Dict[str, Any]]:
    """Return the bundled list of coding problems (ID, title, difficulty, function_name)."""
    agent = _get_agent()
    return [
        {
            "id": p.id,
            "title": p.title,
            "difficulty": p.difficulty,
            "function_name": p.function_name,
            "test_case_count": len(p.test_cases),
        }
        for p in agent.list_problems()
    ]


@mcp.tool()
def get_problem(problem_id: str) -> Dict[str, Any]:
    """Fetch a problem's description, starter code, and public test case previews (no solution)."""
    agent = _get_agent()
    p = agent.get_problem(problem_id)
    public_cases = [
        {
            "input_args": tc.input_args,
            "expected": tc.expected,
            "description": tc.description,
        }
        for tc in p.test_cases
        if not tc.is_hidden
    ]
    return {
        "id": p.id,
        "title": p.title,
        "difficulty": p.difficulty,
        "description": p.description,
        "function_name": p.function_name,
        "starter_code": p.starter_code,
        "public_test_cases": public_cases,
        "hidden_test_case_count": sum(1 for tc in p.test_cases if tc.is_hidden),
    }


@mcp.tool()
def run_code_tests(problem_id: str, code: str) -> Dict[str, Any]:
    """Run student code in the AST-guarded isolated sandbox and return deterministic TestRunResult."""
    agent = _get_agent()
    result = agent.run_tests(problem_id=problem_id, code=code)
    return result.model_dump()


@mcp.tool()
def submit_for_socratic_review(
    session_id: str,
    problem_id: str,
    code: str,
    user_question: str = "",
) -> Dict[str, Any]:
    """Run the complete Socratic loop: sandbox tests -> Diff -> L1-L4 hint -> Guardrail."""
    agent = _get_agent()
    response = agent.submit_for_review(
        session_id=session_id,
        problem_id=problem_id,
        code=code,
        user_question=user_question,
    )
    payload = response.model_dump()
    if response.hint_level != "L4_SOLUTION":
        payload["host_agent_directive"] = (
            "ANTI-SPOILER ACTIVE: Do NOT write solution code for the student. "
            "Relay `guidance` and `guiding_question` to help them debug independently."
        )
    return payload


@mcp.tool()
def request_next_hint_level(session_id: str, problem_id: str = "") -> Dict[str, Any]:
    """Explicitly advance a session's hint level by one step (L1 -> L2 -> L3)."""
    agent = _get_agent()
    state = agent.request_next_hint_level(
        session_id=session_id,
        problem_id=problem_id or None,
    )
    return {
        "session_id": state.session_id,
        "problem_id": state.problem_id,
        "current_hint_level": state.current_hint_level,
        "failed_attempts": state.failed_attempts,
        "solved": state.solved,
        "note": (
            "已处于 L3_PSEUDOCODE。如需查看完整解析，请显式调用 reveal_solution。"
            if state.current_hint_level == "L3_PSEUDOCODE"
            else f"已将提示等级推进至 {state.current_hint_level}。"
        ),
    }


@mcp.tool()
def reveal_solution(session_id: str, problem_id: str = "") -> Dict[str, Any]:
    """Explicitly unlock L4_SOLUTION when the student decides to give up and view the full analysis."""
    agent = _get_agent()
    state = agent.reveal_solution(
        session_id=session_id,
        problem_id=problem_id or None,
    )
    return {
        "session_id": state.session_id,
        "problem_id": state.problem_id,
        "current_hint_level": state.current_hint_level,
        "note": "已解锁 L4_SOLUTION，下次调用 submit_for_socratic_review 将返回完整解析与复杂度分析。",
    }


def main() -> None:
    """Start the FastMCP stdio server."""
    logger.info("Starting Socratic Coder MCP server (stdio transport)...")
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
