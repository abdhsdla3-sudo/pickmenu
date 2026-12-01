"""LLM 공통 인터페이스.

요청은 기존 `llm.ChatRequest`(프롬프트·입력·출력 형식)를 그대로 쓴다. 공급자는 그 요청을 자기 API로 보내고
`Completion`을 돌려준다. 실패는 `ProviderError`로 알리고, 다시 시도해도 되는 실패(시간 초과·과부하)는 transient=True.
"""

from dataclasses import dataclass
from typing import Any, Protocol

from llm import ChatRequest


@dataclass
class Completion:
    data: dict[str, Any]           # 파싱한 JSON 객체
    model: str
    prompt_tokens: int | None = None
    output_tokens: int | None = None  # 추론(생각) 토큰이 있으면 포함된다
    cached: bool = False


class ProviderError(Exception):
    def __init__(self, message: str, *, transient: bool = False, status: str = "error") -> None:
        super().__init__(message)
        self.transient = transient
        self.status = status  # 운영 기록 상태: error | timeout | busy | off | budget


class LLMProvider(Protocol):
    name: str

    def model_for(self, request: ChatRequest) -> str: ...

    async def complete(self, request: ChatRequest, model: str) -> Completion: ...
