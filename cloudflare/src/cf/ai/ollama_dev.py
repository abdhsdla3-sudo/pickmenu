"""개발용 공급자: 개발자 PC의 Ollama(기존 로컬 GPU 모델)를 `wrangler dev`에서 부른다.

운영(PICKMENU_ENV=production)에서는 만들지 않는다. 로컬 서버·GPU에 접근하지 않게 하기 위해서다.
요청 본문은 기존 llm.generate와 같다(format=JSON 스키마, think=False, num_predict 제한).
"""

import json
import os
from typing import Any

import llm

from .base import Completion, ProviderError
from .config import Settings


class OllamaDevProvider:
    name = "ollama"

    def __init__(self, settings: Settings) -> None:
        if os.environ.get("PICKMENU_ENV") == "production":
            raise ProviderError("ollama provider is development only", status="off")
        self.base = os.environ.get("PICKMENU_LLM_URL", "").rstrip("/")
        if not self.base:
            raise ProviderError("PICKMENU_LLM_URL missing", status="off")
        self.settings = settings

    def model_for(self, request: llm.ChatRequest) -> str:
        return os.environ.get("PICKMENU_LLM_MODEL", "pickmenu-llm:8b")

    async def complete(self, request: llm.ChatRequest, model: str) -> Completion:
        from js import fetch  # type: ignore[import-not-found]

        from .workers_ai import _js

        payload = {"model": model, "stream": False, "think": False, "format": request.schema or "json",
                   "keep_alive": "5m",
                   "options": {"num_ctx": 8192, "num_predict": self.settings.max_tokens(request),
                               "temperature": request.temperature},
                   "messages": [{"role": "system", "content": request.instruction},
                                {"role": "user", "content": request.user_content()}]}
        try:
            response = await fetch(self.base + "/api/chat", _js({
                "method": "POST", "headers": {"Content-Type": "application/json"}, "body": json.dumps(payload)}))
            text = await response.text()
        except Exception as error:
            raise ProviderError(f"ollama: {type(error).__name__}", transient=True) from error
        if not response.ok:
            raise ProviderError(f"ollama status {response.status}", transient=response.status >= 500)
        if len(text) > 65536:
            raise ProviderError("large response")
        try:
            body: Any = json.loads(text)
            data = llm.parse_json_object(body["message"]["content"])
        except (ValueError, KeyError, TypeError) as error:
            raise ProviderError("invalid json") from error
        prompt, output = body.get("prompt_eval_count"), body.get("eval_count")
        return Completion(data, model, prompt if isinstance(prompt, int) else None,
                          output if isinstance(output, int) else None)
