"""Problem bank loader, local JSON session persistence, and unified code diff computation."""

from __future__ import annotations

import difflib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import List

from socratic_coder.schemas import ChatTurn, ProblemSpec, SessionState

_SESSION_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
MAX_CHAT_HISTORY_TURNS = 12


def compute_code_diff(previous_code: str, current_code: str) -> tuple[str, int]:
    """Compute a unified diff between previous and current submissions.

    Returns:
        (diff_text, changed_line_count)
    """
    prev_norm = previous_code.replace("\r\n", "\n")
    curr_norm = current_code.replace("\r\n", "\n")
    if not prev_norm.strip():
        return "", 0
    if prev_norm == curr_norm:
        return "", 0

    diff_lines = list(
        difflib.unified_diff(
            prev_norm.splitlines(),
            curr_norm.splitlines(),
            fromfile="previous.py",
            tofile="current.py",
            lineterm="",
            n=2,
        )
    )
    changed = sum(
        1
        for line in diff_lines
        if (line.startswith("+") and not line.startswith("+++"))
        or (line.startswith("-") and not line.startswith("---"))
    )
    return "\n".join(diff_lines), changed


class ProblemBank:
    """Loads bundled + locally imported open-source problems without overwriting built-ins."""

    def __init__(
        self,
        problems_path: Path,
        imported_problems_path: Path | None = None,
    ) -> None:
        self.problems_path = problems_path
        self.imported_problems_path = imported_problems_path or (
            problems_path.parent / "imported_problems.json"
        )
        self._builtin_ids: set[str] = set()
        self._problems: dict[str, ProblemSpec] = {}
        self.reload()

    def reload(self) -> None:
        if not self.problems_path.exists():
            raise FileNotFoundError(f"题库文件不存在: {self.problems_path}")
        raw_items = json.loads(self.problems_path.read_text(encoding="utf-8"))
        loaded = [ProblemSpec.model_validate(item) for item in raw_items]
        self._builtin_ids = {p.id for p in loaded}
        self._problems = {p.id: p for p in loaded}

        if self.imported_problems_path.exists():
            ext_raw = json.loads(self.imported_problems_path.read_text(encoding="utf-8"))
            for item in ext_raw:
                spec = ProblemSpec.model_validate(item)
                self._problems[spec.id] = spec

    def add_imported_problems(self, specs: List[ProblemSpec]) -> int:
        """Persist imported open-source problems into imported_problems.json and merge into bank."""
        existing_imported: dict[str, ProblemSpec] = {}
        if self.imported_problems_path.exists():
            ext_raw = json.loads(self.imported_problems_path.read_text(encoding="utf-8"))
            for item in ext_raw:
                p = ProblemSpec.model_validate(item)
                existing_imported[p.id] = p

        for spec in specs:
            existing_imported[spec.id] = spec

        self.imported_problems_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.imported_problems_path.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(
                [p.model_dump() for p in existing_imported.values()],
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        os.replace(tmp_path, self.imported_problems_path)
        self.reload()
        return len(specs)

    def clear_imported_problems(self) -> int:
        """Remove all externally imported problems while keeping built-in problems intact."""
        removed = sum(1 for pid in self._problems if pid not in self._builtin_ids)
        if self.imported_problems_path.exists():
            self.imported_problems_path.unlink()
        self.reload()
        return removed

    def list_problems(self) -> List[ProblemSpec]:
        return list(self._problems.values())

    def get_problem(self, problem_id: str) -> ProblemSpec:
        if problem_id not in self._problems:
            available = ", ".join(self._problems.keys())
            raise KeyError(f"未找到题目 '{problem_id}'，可用题目 ID: {available}")
        return self._problems[problem_id]


class SessionStore:
    """Atomic JSON-backed storage for per-student Socratic tutoring sessions."""

    def __init__(self, sessions_dir: Path) -> None:
        self.sessions_dir = sessions_dir
        self.sessions_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def validate_session_id(session_id: str) -> str:
        if not _SESSION_ID_RE.match(session_id):
            raise ValueError(
                "无效的 session_id：仅允许 1-64 位字母、数字、下划线(_)和连字符(-)。"
            )
        return session_id

    def _session_path(self, session_id: str) -> Path:
        safe_id = self.validate_session_id(session_id)
        return self.sessions_dir / f"{safe_id}.json"

    @staticmethod
    def _utc_now_iso() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def exists(self, session_id: str) -> bool:
        return self._session_path(session_id).exists()

    def load(self, session_id: str) -> SessionState:
        path = self._session_path(session_id)
        if not path.exists():
            raise FileNotFoundError(f"会话 '{session_id}' 不存在。")
        return SessionState.model_validate_json(path.read_text(encoding="utf-8"))

    def load_or_create(self, session_id: str, problem_id: str) -> SessionState:
        path = self._session_path(session_id)
        if path.exists():
            state = SessionState.model_validate_json(path.read_text(encoding="utf-8"))
            if state.problem_id == problem_id:
                return state
        return self.reset(session_id=session_id, problem_id=problem_id)

    def reset(self, session_id: str, problem_id: str) -> SessionState:
        state = SessionState(
            session_id=self.validate_session_id(session_id),
            problem_id=problem_id,
            updated_at=self._utc_now_iso(),
        )
        self.save(state)
        return state

    def save(self, state: SessionState) -> None:
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        path = self._session_path(state.session_id)
        state.updated_at = self._utc_now_iso()
        if len(state.chat_history) > MAX_CHAT_HISTORY_TURNS:
            state.chat_history = state.chat_history[-MAX_CHAT_HISTORY_TURNS:]

        tmp_path = path.with_suffix(".json.tmp")
        tmp_path.write_text(
            state.model_dump_json(indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_path, path)

    @staticmethod
    def make_turn(
        role: str,
        content: str,
        hint_level: str | None = None,
    ) -> ChatTurn:
        return ChatTurn(
            role=role,  # type: ignore[arg-type]
            content=content,
            hint_level=hint_level,  # type: ignore[arg-type]
            timestamp=SessionStore._utc_now_iso(),
        )
