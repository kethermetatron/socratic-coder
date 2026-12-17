"""OpenAI-compatible LLM client with instructor structured output and JSON fallback."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Protocol, Type, TypeVar

from pydantic import BaseModel

from socratic_coder.config import Settings
from socratic_coder.schemas import LLMGuidanceDraft

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
TModel = TypeVar("TModel", bound=BaseModel)


class LLMClientProtocol(Protocol):
    """Abstract protocol for LLM clients (enables deterministic mock testing)."""

    def generate_structured(
        self,
        system_prompt: str,
        messages: List[Dict[str, str]],
        temperature: float = 0.3,
    ) -> LLMGuidanceDraft:
        """Generate a structured LLMGuidanceDraft from system prompt and chat messages."""
        ...

    def generate_model(
        self,
        response_model: Type[TModel],
        system_prompt: str,
        messages: List[Dict[str, str]],
        temperature: float = 0.2,
    ) -> TModel:
        """Generate any Pydantic structured model from system prompt and chat messages."""
        ...


def _extract_json_object(raw_text: str) -> str:
    """Strip Markdown code fences or surrounding prose to locate a JSON object."""
    text = raw_text.strip()
    match = _JSON_BLOCK_RE.search(text)
    if match:
        return match.group(1).strip()

    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
        return text[first_brace : last_brace + 1]
    return text


def _resolve_instructor_mode(mode_name: str) -> Any:
    import instructor

    mapping = {
        "md_json": instructor.Mode.MD_JSON,
        "json": instructor.Mode.JSON,
        "tools": instructor.Mode.TOOLS,
    }
    return mapping.get(mode_name.lower(), instructor.Mode.MD_JSON)


class OpenAILLMClient:
    """Thin wrapper over official OpenAI SDK + instructor with resilient JSON parsing."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        instructor_mode: str = "md_json",
        timeout: float = 45.0,
    ) -> None:
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self.instructor_mode_name = instructor_mode
        self.timeout = timeout
        self._raw_client: Any = None
        self._instructor_client: Any = None

    @classmethod
    def from_settings(cls, settings: Settings) -> "OpenAILLMClient":
        """Build client from Settings."""
        return cls(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
            model=settings.llm_model,
            instructor_mode=settings.llm_instructor_mode,
        )

    def _ensure_clients(self) -> tuple[Any, Any]:
        if not self.api_key:
            raise ValueError(
                "LLM_API_KEY 未配置。请在 .env 文件或界面侧边栏中填写 OpenAI 兼容 API Key。"
            )
        if self._raw_client is None:
            import instructor
            from openai import OpenAI

            self._raw_client = OpenAI(
                base_url=self.base_url,
                api_key=self.api_key,
                timeout=self.timeout,
            )
            mode = _resolve_instructor_mode(self.instructor_mode_name)
            self._instructor_client = instructor.from_openai(self._raw_client, mode=mode)
        return self._raw_client, self._instructor_client

    def generate_structured(
        self,
        system_prompt: str,
        messages: List[Dict[str, str]],
        temperature: float = 0.3,
    ) -> LLMGuidanceDraft:
        """Request structured LLMGuidanceDraft with instructor + manual JSON fallback."""
        return self.generate_model(
            response_model=LLMGuidanceDraft,
            system_prompt=system_prompt,
            messages=messages,
            temperature=temperature,
        )

    def generate_model(
        self,
        response_model: Type[TModel],
        system_prompt: str,
        messages: List[Dict[str, str]],
        temperature: float = 0.2,
    ) -> TModel:
        """Request any Pydantic BaseModel with instructor + manual JSON-fence fallback."""
        raw_client, inst_client = self._ensure_clients()
        full_messages: List[Dict[str, str]] = [
            {"role": "system", "content": system_prompt},
            *messages,
        ]

        # Primary path: instructor structured output
        try:
            return inst_client.chat.completions.create(
                model=self.model,
                response_model=response_model,
                messages=full_messages,
                temperature=temperature,
                max_retries=2,
            )
        except Exception as primary_exc:
            schema_json = json.dumps(response_model.model_json_schema(), ensure_ascii=False)
            fallback_system = (
                f"{system_prompt}\n\n"
                "【输出格式强制要求】请严格只输出一个合法的 JSON 对象，不要包含任何额外解释，"
                f"必须符合以下 JSON Schema：\n{schema_json}"
            )
            fallback_messages: List[Dict[str, str]] = [
                {"role": "system", "content": fallback_system},
                *messages,
            ]
            try:
                completion = raw_client.chat.completions.create(
                    model=self.model,
                    messages=fallback_messages,
                    temperature=temperature,
                )
                content = completion.choices[0].message.content or ""
                cleaned = _extract_json_object(content)
                data = json.loads(cleaned)
                return response_model.model_validate(data)
            except Exception as fallback_exc:
                raise RuntimeError(
                    f"LLM 结构化输出解析失败 (instructor: {primary_exc}; fallback: {fallback_exc})"
                ) from fallback_exc
