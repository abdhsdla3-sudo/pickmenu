"""AI 호출 관문: 예산 확인 → 사용자 한도 → 같은 요청 재사용 → 공급자 호출(시간 제한·제한적 재시도) → 사용량 기록.

예산을 넘으면 AI 기능만 멈추고(llm.Unavailable) 나머지 추천은 그대로 동작한다. 무한 재시도는 없다.
기록에는 모델·시간·토큰·상태만 남기고 사용자 입력 원문은 남기지 않는다.
"""

import asyncio
import hashlib
import json
import random
import time
from datetime import UTC, datetime
from typing import Any

import llm

from ..d1 import DB, DatabaseError
from .base import Completion, LLMProvider, ProviderError
from .config import FREE_NEURONS_PER_DAY, USD_PER_1K_NEURONS, Settings, cost

FAILED = "AI 응답을 가져오지 못했어요. 다시 시도하거나 선택지 추천을 이용해 주세요."
OFF = "AI가 준비되지 않았거나 다른 요청을 처리 중이에요. 잠시 후 다시 시도해 주세요."
BUDGET = "오늘 AI 사용량이 많아 AI 대화 추천을 잠시 멈췄어요. 선택지 추천은 그대로 쓸 수 있어요."
USER_LIMIT = "오늘 AI 대화 추천을 많이 쓰셨어요. 내일 다시 이용하거나 선택지 추천을 이용해 주세요."
BACKOFF_SECONDS = 0.5


def usage_day(at: float | None = None) -> str:
    """Workers AI 무료량은 UTC 자정에 초기화된다."""
    return datetime.fromtimestamp(at if at is not None else time.time(), UTC).strftime("%Y-%m-%d")


def cache_key(request: llm.ChatRequest, model: str) -> str:
    raw = json.dumps([model, request.instruction, request.user_content(), request.schema, request.temperature],
                     ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class AIService:
    def __init__(self, db: DB, provider: LLMProvider | None, settings: Settings) -> None:
        self.db = db
        self.provider = provider
        self.settings = settings

    async def _record(self, purpose: str, model: str, ms: int, completion: Completion | None, status: str,
                      error: str = "") -> None:
        prompt = completion.prompt_tokens if completion else None
        output = completion.output_tokens if completion else None
        statements: list[tuple[str, tuple[Any, ...]]] = [(
            "INSERT INTO ai_calls (at,purpose,model,ms,prompt_tokens,output_tokens,status,error) VALUES (?,?,?,?,?,?,?,?)",
            (int(time.time()), purpose, model[:60], ms, prompt, output, status, error[:120]))]
        if completion is not None:
            # 개발용 로컬 Ollama는 Workers AI 과금이 없다(토큰 수만 남긴다).
            usd, neurons = (0.0, 0.0) if getattr(self.provider, "name", "") == "ollama" else cost(model, prompt, output)
            statements.append((
                ("INSERT INTO ai_usage_daily (day,calls,prompt_tokens,output_tokens,neurons,usd) VALUES (?,1,?,?,?,?) "
                "ON CONFLICT(day) DO UPDATE SET calls=calls+1, prompt_tokens=prompt_tokens+excluded.prompt_tokens, "
                "output_tokens=output_tokens+excluded.output_tokens, neurons=neurons+excluded.neurons, "
                 "usd=usd+excluded.usd"),
                (usage_day(), prompt or 0, output or 0, neurons, usd)))
        try:
            await self.db.batch(statements)
        except DatabaseError:
            pass  # 기록 실패가 추천을 막지 않는다.

    async def budget_ok(self) -> bool:
        """오늘 추정 사용량이 일일 상한 미만이고, 이번 달 무료량 초과 비용이 월 상한 미만이면 True."""
        day = usage_day()
        rows = await self.db.rows("SELECT day, neurons FROM ai_usage_daily WHERE day >= ?", day[:8] + "01")
        today = sum(float(n or 0) for d, n in rows if d == day)
        if today >= self.settings.daily_neurons:
            return False
        overage_usd = sum(max(0.0, float(n or 0) - FREE_NEURONS_PER_DAY) for _, n in rows) * USD_PER_1K_NEURONS / 1000
        # 오늘 무료량을 이미 다 썼다면 다음 호출부터 과금되므로 월 상한을 본다.
        return not (today >= FREE_NEURONS_PER_DAY and overage_usd >= self.settings.monthly_usd)

    async def _take_user_quota(self, subject: str) -> bool:
        """사용자별 하루 호출 수를 1 올린다. 한도를 넘었으면 False(올리지 않음)."""
        if self.settings.user_daily <= 0:
            return True
        key = "ai-user:" + usage_day() + ":" + hashlib.sha256(subject.encode()).hexdigest()[:32]
        row = await self.db.first("SELECT count FROM rate_counters WHERE key=? AND expires_at>?", key, int(time.time()))
        if row and int(row[0]) >= self.settings.user_daily:
            return False
        await self.db.run(
            "INSERT INTO rate_counters (key,count,expires_at) VALUES (?,1,?) "
            "ON CONFLICT(key) DO UPDATE SET count=count+1", key, int(time.time()) + 2 * 86400)
        return True

    async def _cached(self, key: str) -> dict[str, Any] | None:
        row = await self.db.first("SELECT value FROM ai_cache WHERE key=? AND expires_at>?", key, int(time.time()))
        if not row:
            return None
        try:
            value = json.loads(row[0])
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    async def complete(self, request: llm.ChatRequest, *, subject: str | None = None) -> dict[str, Any]:
        """AI 출력(JSON 객체). 쓸 수 없으면 llm.Unavailable(사용자에게 보일 문장)."""
        provider = self.provider
        model = provider.model_for(request) if provider else self.settings.model_for(request)
        if provider is None:
            await self._record(request.purpose, model, 0, None, "off")
            raise llm.Unavailable(OFF)
        try:
            if not await self.budget_ok():
                await self._record(request.purpose, model, 0, None, "budget")
                raise llm.Unavailable(BUDGET)
            key = cache_key(request, model)
            if (cached := await self._cached(key)) is not None:
                return cached
            if subject and request.purpose == llm.PURPOSE_CONDITIONS and not await self._take_user_quota(subject):
                raise llm.Unavailable(USER_LIMIT)
        except DatabaseError as error:
            raise llm.Unavailable(OFF) from error
        # 필수 호출(조건 추출)만 재시도한다. 가게 한마디는 없어도 되므로 한 번만, 짧게 기다린다.
        retries = self.settings.retries if request.wait else 0
        timeout = (self.settings.timeout_seconds if request.wait
                   else min(self.settings.optional_timeout_seconds, self.settings.timeout_seconds))
        started = time.monotonic()
        last: ProviderError | None = None
        for attempt in range(retries + 1):
            try:
                completion = await asyncio.wait_for(provider.complete(request, model), timeout)
            except TimeoutError:
                last = ProviderError("timeout", transient=True, status="timeout")
            except ProviderError as error:
                last = error
            else:
                await self._record(request.purpose, model, int((time.monotonic() - started) * 1000), completion, "ok")
                try:
                    await self.db.run("INSERT OR REPLACE INTO ai_cache (key,value,expires_at) VALUES (?,?,?)",
                                      key, json.dumps(completion.data, ensure_ascii=False),
                                      int(time.time() + self.settings.cache_hours * 3600))
                except DatabaseError:
                    pass
                return completion.data
            if not last.transient or attempt == retries:
                break
            await asyncio.sleep(BACKOFF_SECONDS * (2 ** attempt) + random.uniform(0, 0.2))
        assert last is not None
        await self._record(request.purpose, model, int((time.monotonic() - started) * 1000), None,
                           last.status if last.status != "error" else ("timeout" if "timeout" in str(last) else "error"),
                           str(last)[:120])
        raise llm.Unavailable(FAILED)


def make_provider(env: Any, settings: Settings) -> LLMProvider | None:
    """설정한 공급자. 쓸 수 없으면 None(AI 기능만 꺼진다)."""
    try:
        if settings.provider == "workers-ai":
            from .workers_ai import WorkersAIProvider

            return WorkersAIProvider(getattr(env, "AI", None), settings)
        if settings.provider == "ollama":
            from .ollama_dev import OllamaDevProvider

            return OllamaDevProvider(settings)
    except ProviderError:
        return None
    return None
