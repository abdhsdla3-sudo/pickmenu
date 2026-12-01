"""Cloudflare Workers AI 공급자(운영). Worker의 AI 바인딩(`env.AI.run`)으로 서버리스 추론을 부른다.

- 프롬프트·입력은 기존 Ollama 호출과 같다(system=지시문, user=JSON 입력).
- JSON 출력: response_format(json_schema 또는 json_object)을 먼저 쓰고, 모델이 거절하면 형식 지정 없이 한 번 더 부른다.
- 추론 토큰을 줄이려고 reasoning_effort를 보내거나(off면) 생각 단계를 끈다. 지원하지 않는 모델에는 보내지 않는다.
"""

import re
from typing import Any

import llm

from ..d1 import to_py
from .base import Completion, ProviderError
from .config import Settings

REASONING_MODELS = {"@cf/qwen/qwen3.8-27b", "@cf/openai/gpt-oss-120b", "@cf/openai/gpt-oss-20b"}
# chat_template_kwargs.enable_thinking으로 생각 단계를 끌 수 있는 모델
THINKING_MODELS = {"@cf/qwen/qwen3.8-27b", "@cf/google/gemma-4-26b-a4b-it"}
COMPLETION_TOKEN_MODELS = {"@cf/qwen/qwen3.8-27b", "@cf/google/gemma-4-26b-a4b-it"}
JSON_ONLY = " 출력은 설명 없이 JSON 객체 하나만 쓴다."
# 다시 시도해도 되는 실패. 숫자는 단어 경계로만 본다("5006: invalid input"을 500으로 오인하지 않는다).
TRANSIENT = re.compile(r"timeout|timed out|\b(?:429|500|502|503|504|3040)\b|rate limit|capacity|overload|"
                       r"unavailable|network", re.IGNORECASE)


def _js(value: Any) -> Any:
    try:
        from js import Object  # type: ignore[import-not-found]
        from pyodide.ffi import to_js  # type: ignore[import-not-found]

        return to_js(value, dict_converter=Object.fromEntries)
    except ImportError:  # CPython 시험
        return value


def build_inputs(request: llm.ChatRequest, model: str, settings: Settings, *, structured: bool = True) -> dict[str, Any]:
    instruction = request.instruction if structured else request.instruction + JSON_ONLY
    inputs: dict[str, Any] = {
        "messages": [{"role": "system", "content": instruction},
                     {"role": "user", "content": request.user_content()[:settings.max_input_chars]}],
        "temperature": request.temperature,
        "stream": False,
    }
    # 모델 카드의 매개변수 이름을 따른다(qwen3.8·gemma-4는 max_tokens가 폐지 예정).
    inputs["max_completion_tokens" if model in COMPLETION_TOKEN_MODELS else "max_tokens"] = settings.max_tokens(request)
    if structured:
        inputs["response_format"] = ({"type": "json_schema", "json_schema": request.schema}
                                     if request.schema else {"type": "json_object"})
    effort = settings.reasoning_for(request)
    if effort == "off":
        # 생각(추론) 단계를 끈다: 짧은 JSON·문장에는 추론 토큰이 시간과 비용만 늘린다.
        if model in THINKING_MODELS:
            inputs["chat_template_kwargs"] = {"enable_thinking": False}
    elif effort and model in REASONING_MODELS:
        inputs["reasoning_effort"] = effort
    return inputs


def read_output(raw: Any) -> tuple[Any, int | None, int | None]:
    """Workers AI 응답 → (본문, 입력 토큰, 출력 토큰). 기존 형식({response})과 OpenAI 형식({choices}) 모두 읽는다."""
    body = to_py(raw)
    if not isinstance(body, dict):
        raise ProviderError("unexpected response")
    usage = body.get("usage") or {}
    prompt = usage.get("prompt_tokens") if isinstance(usage, dict) else None
    output = usage.get("completion_tokens") if isinstance(usage, dict) else None
    if "choices" in body:
        choices = body.get("choices") or []
        message = (choices[0] or {}).get("message", {}) if choices else {}
        content = message.get("content") if isinstance(message, dict) else None
    else:
        content = body.get("response")
    if content in (None, ""):
        raise ProviderError("empty response")
    return content, prompt if isinstance(prompt, int) else None, output if isinstance(output, int) else None


def transient(error: BaseException) -> bool:
    return bool(TRANSIENT.search(str(error)))


def format_rejected(error: BaseException) -> bool:
    text = str(error).lower()
    return any(word in text for word in ("response_format", "json mode", "json_schema", "schema"))


class WorkersAIProvider:
    name = "workers-ai"

    def __init__(self, binding: Any, settings: Settings) -> None:
        if binding is None:
            raise ProviderError("AI binding missing", status="off")
        self.binding = binding
        self.settings = settings

    def model_for(self, request: llm.ChatRequest) -> str:
        return self.settings.model_for(request)

    async def _run(self, model: str, inputs: dict[str, Any]) -> Any:
        try:
            return await self.binding.run(model, _js(inputs))
        except Exception as error:
            raise ProviderError(f"workers ai: {type(error).__name__}: {str(error)[:160]}",
                                transient=transient(error)) from error

    async def complete(self, request: llm.ChatRequest, model: str) -> Completion:
        try:
            raw = await self._run(model, build_inputs(request, model, self.settings))
        except ProviderError as error:
            if error.transient or not format_rejected(error):
                raise
            raw = await self._run(model, build_inputs(request, model, self.settings, structured=False))
        content, prompt, output = read_output(raw)
        try:
            data = llm.parse_json_object(content)
        except (ValueError, TypeError) as error:
            raise ProviderError("invalid json") from error
        return Completion(data, model, prompt, output)
