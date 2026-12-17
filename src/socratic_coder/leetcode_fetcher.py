"""Direct single-problem importer from LeetCode (leetcode.cn / leetcode.com) GraphQL API."""

from __future__ import annotations

import ast
import html
import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, List, Literal, Optional

from socratic_coder.schemas import ProblemSpec, TestCase

_LC_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(leetcode\.cn|leetcode\.com)/problems/([a-zA-Z0-9-]+)",
    re.IGNORECASE,
)
_SLUG_ONLY_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

_OUTPUT_LINE_RE = re.compile(
    r"(?:^|\n)\s*(?:输出|Output)\s*[:：]\s*([^\n]+)",
    re.IGNORECASE,
)
_INPUT_OUTPUT_BLOCK_RE = re.compile(
    r"(?:输入|Input)\s*[:：]\s*(.+?)\s*(?:输出|Output)\s*[:：]\s*([^\n]+)",
    re.IGNORECASE | re.DOTALL,
)

_UNSUPPORTED_PARAM_TYPES = {"ListNode", "TreeNode", "Node", "NestedInteger"}

_QUESTION_DATA_QUERY = """
query questionData($titleSlug: String!) {
  question(titleSlug: $titleSlug) {
    questionId
    questionFrontendId
    title
    translatedTitle
    titleSlug
    content
    translatedContent
    isPaidOnly
    difficulty
    codeSnippets {
      lang
      langSlug
      code
    }
    sampleTestCase
    exampleTestcaseList
    metaData
  }
}
"""


@dataclass
class LeetCodeImportResult:
    """Result returned when importing a single problem from a LeetCode URL or slug."""

    problem: ProblemSpec
    warnings: List[str] = field(default_factory=list)


class _SimpleHTMLToText(HTMLParser):
    """Lightweight stdlib HTML-to-readable-text converter for LeetCode problem descriptions."""

    def __init__(self) -> None:
        super().__init__()
        self._parts: List[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        if tag in ("p", "div", "pre", "li", "br", "h1", "h2", "h3", "h4"):
            self._parts.append("\n")
        if tag == "li":
            self._parts.append("- ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("p", "pre", "div", "ul", "ol"):
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        self._parts.append(data)

    def get_text(self) -> str:
        raw = html.unescape("".join(self._parts))
        raw = raw.replace("\xa0", " ")
        lines = [line.rstrip() for line in raw.splitlines()]
        collapsed: List[str] = []
        blank_run = 0
        for line in lines:
            if not line.strip():
                blank_run += 1
                if blank_run <= 1:
                    collapsed.append("")
            else:
                blank_run = 0
                collapsed.append(line)
        return "\n".join(collapsed).strip()


def html_to_clean_text(raw_html: str) -> str:
    """Convert LeetCode HTML content to clean plain text."""
    parser = _SimpleHTMLToText()
    parser.feed(raw_html or "")
    return parser.get_text()


def parse_leetcode_url(url_or_slug: str) -> tuple[Literal["cn", "com"], str]:
    """Parse a LeetCode URL or bare slug into (site, title_slug)."""
    text = url_or_slug.strip()
    if not text:
        raise ValueError("请输入 LeetCode 题目链接或题目 slug（例如 https://leetcode.cn/problems/two-sum/）。")

    match = _LC_URL_RE.search(text)
    if match:
        domain = match.group(1).lower()
        slug = match.group(2).lower()
        site: Literal["cn", "com"] = "cn" if domain.endswith(".cn") else "com"
        return site, slug

    cleaned_slug = text.strip("/").lower()
    if _SLUG_ONLY_RE.match(cleaned_slug):
        return "cn", cleaned_slug

    raise ValueError(
        "无法识别的 LeetCode 链接格式。示例：https://leetcode.cn/problems/two-sum/ 或 two-sum"
    )


def _parse_value_literal(raw: str) -> Any:
    """Parse a JSON or Python literal token from LeetCode testcase strings."""
    cleaned = raw.strip().rstrip(",;。")
    if not cleaned:
        raise ValueError("空值")
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    # Normalize JSON booleans/null in Python-style expressions if needed
    py_candidate = re.sub(r"\btrue\b", "True", cleaned)
    py_candidate = re.sub(r"\bfalse\b", "False", py_candidate)
    py_candidate = re.sub(r"\bnull\b", "None", py_candidate)
    return ast.literal_eval(py_candidate)


def _extract_expected_outputs(plain_text: str) -> List[Any]:
    """Extract expected output values from LeetCode example blocks in problem text."""
    outputs: List[Any] = []
    for match in _OUTPUT_LINE_RE.finditer(plain_text):
        raw_out = match.group(1).strip()
        try:
            outputs.append(_parse_value_literal(raw_out))
        except Exception:
            continue
    return outputs


def _parse_example_inputs(
    example_list: List[str],
    expected_param_count: int,
) -> List[List[Any]]:
    """Parse LeetCode exampleTestcaseList entries into argument lists."""
    parsed_inputs: List[List[Any]] = []
    for raw_case in example_list:
        lines = [line.strip() for line in str(raw_case).splitlines() if line.strip()]
        if not lines:
            continue
        try:
            args = [_parse_value_literal(line) for line in lines]
        except Exception:
            continue
        if expected_param_count > 0 and len(args) != expected_param_count:
            continue
        parsed_inputs.append(args)
    return parsed_inputs


def _normalize_python_starter(code: str, func_name: str) -> str:
    """Ensure LeetCode Python3 starter code has typing imports and an explicit pass body."""
    snippet = code.rstrip()
    if not snippet:
        return f"class Solution:\n    def {func_name}(self):\n        pass\n"

    # Inject typing imports when List/Optional/Dict/Tuple/Set annotations are used
    needed = [
        t for t in ("List", "Optional", "Dict", "Tuple", "Set")
        if re.search(rf"\b{t}\b", snippet) and f"import {t}" not in snippet
    ]
    prefix = f"from typing import {', '.join(needed)}\n\n" if needed else ""

    lines = snippet.splitlines()
    # Add `pass` if the method signature has an empty body
    if lines and lines[-1].rstrip().endswith(":"):
        indent = len(lines[-1]) - len(lines[-1].lstrip())
        lines.append(" " * (indent + 4) + "# 请在此实现你的算法")
        lines.append(" " * (indent + 4) + "pass")
    return prefix + "\n".join(lines) + "\n"


def convert_graphql_question(
    question: dict[str, Any],
    site: Literal["cn", "com"] = "cn",
) -> LeetCodeImportResult:
    """Convert raw LeetCode GraphQL `questionData` JSON into a validated ProblemSpec."""
    if not question:
        raise ValueError("未在 LeetCode 上找到该题目，请确认链接或 slug 是否正确。")
    if question.get("isPaidOnly"):
        raise ValueError("该题目为 LeetCode 会员专享题（Paid Only），公开接口无法获取题面与代码模板。")

    slug = str(question.get("titleSlug") or "").strip()
    frontend_id = str(question.get("questionFrontendId") or question.get("questionId") or "").strip()
    title = str(question.get("translatedTitle") or question.get("title") or slug).strip()
    raw_html = str(question.get("translatedContent") or question.get("content") or "")
    description = html_to_clean_text(raw_html)
    diff_raw = str(question.get("difficulty") or "Medium").strip().lower()
    difficulty: Literal["easy", "medium", "hard"] = (
        diff_raw if diff_raw in ("easy", "medium", "hard") else "medium"  # type: ignore[assignment]
    )

    warnings: List[str] = []

    # Parse metaData for function name, param count, and special types
    meta: dict[str, Any] = {}
    raw_meta = question.get("metaData")
    if isinstance(raw_meta, str) and raw_meta.strip():
        try:
            meta = json.loads(raw_meta)
        except json.JSONDecodeError:
            meta = {}
    elif isinstance(raw_meta, dict):
        meta = raw_meta

    func_name = str(meta.get("name") or "").strip()
    params = meta.get("params") or []
    return_type = str((meta.get("return") or {}).get("type") or "")

    param_types = {str(p.get("type") or "") for p in params if isinstance(p, dict)}
    unsupported_found = [
        t for t in _UNSUPPORTED_PARAM_TYPES
        if any(t in pt for pt in param_types) or (t in return_type)
    ]
    if unsupported_found:
        raise ValueError(
            f"该题目依赖 LeetCode 专有数据结构（{', '.join(unsupported_found)}），"
            "当前轻量本地沙箱暂不支持链表/树节点自动反序列化。"
        )
    if return_type == "void":
        warnings.append("该题为原地修改（void 返回）类型，建议确认测试期望值是否需要调整。")

    # Find Python3 starter snippet
    snippets = question.get("codeSnippets") or []
    py_code = ""
    for snip in snippets:
        if isinstance(snip, dict) and snip.get("langSlug") in ("python3", "python"):
            py_code = str(snip.get("code") or "")
            if snip.get("langSlug") == "python3":
                break

    if not func_name and py_code:
        m = re.search(r"def\s+([a-zA-Z_]\w*)\s*\(", py_code)
        if m:
            func_name = m.group(1)
    if not func_name:
        raise ValueError("未能从 LeetCode 返回数据中解析出目标 Python 函数名（可能为系统设计类题目）。")

    starter_code = _normalize_python_starter(py_code, func_name)

    # Extract runnable public test cases from exampleTestcaseList + description Output lines
    example_list = question.get("exampleTestcaseList") or []
    if not example_list and question.get("sampleTestCase"):
        example_list = [str(question["sampleTestCase"])]

    parsed_inputs = _parse_example_inputs(example_list, expected_param_count=len(params))
    parsed_outputs = _extract_expected_outputs(description)

    test_cases: List[TestCase] = []
    pair_count = min(len(parsed_inputs), len(parsed_outputs))
    for idx in range(pair_count):
        test_cases.append(
            TestCase(
                input_args=parsed_inputs[idx],
                expected=parsed_outputs[idx],
                is_hidden=False,
                description=f"LeetCode 官方示例 #{idx + 1}",
            )
        )

    if not test_cases:
        raise ValueError(
            "成功拉取了题面与代码模板，但未能自动解析出结构化的示例输入/输出（可能是多解说明或非 JSON 输出格式）。"
        )

    warnings.append(
        f"已导入 {len(test_cases)} 个 LeetCode 官方公开示例（LeetCode 公开接口不提供后台隐藏判题用例）。"
    )

    display_title = f"[LC #{frontend_id}] {title}" if frontend_id else f"[LC] {title}"
    spec = ProblemSpec(
        id=f"lc_{slug.replace('-', '_')}",
        title=display_title,
        difficulty=difficulty,
        source="leetcode_cn" if site == "cn" else "leetcode_com",
        description=description,
        function_name=func_name,
        starter_code=starter_code,
        reference_solution="",
        test_cases=test_cases,
    )
    return LeetCodeImportResult(problem=spec, warnings=warnings)


def fetch_leetcode_problem(
    url_or_slug: str,
    timeout: float = 12.0,
) -> LeetCodeImportResult:
    """Fetch a single public problem directly from LeetCode CN/Global GraphQL API."""
    import httpx

    site, slug = parse_leetcode_url(url_or_slug)
    endpoint = "https://leetcode.cn/graphql/" if site == "cn" else "https://leetcode.com/graphql"
    referer = f"https://leetcode.{'cn' if site == 'cn' else 'com'}/problems/{slug}/"

    headers = {
        "Content-Type": "application/json",
        "Referer": referer,
        "Origin": f"https://leetcode.{'cn' if site == 'cn' else 'com'}",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
    }
    payload = {
        "operationName": "questionData",
        "variables": {"titleSlug": slug},
        "query": _QUESTION_DATA_QUERY,
    }

    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            resp = client.post(endpoint, json=payload, headers=headers)
            resp.raise_for_status()
            body = resp.json()
    except httpx.HTTPStatusError as exc:
        raise RuntimeError(
            f"LeetCode 接口返回 HTTP {exc.response.status_code}（可能触发限流或站点访问受限）。"
        ) from exc
    except Exception as exc:
        raise RuntimeError(f"无法连接 LeetCode GraphQL 接口（{endpoint}）：{exc}") from exc

    question = (body.get("data") or {}).get("question")
    return convert_graphql_question(question=question, site=site)
