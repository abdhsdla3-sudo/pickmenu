"""모델 설정과 단가. 모델은 환경변수로 바꾼다(코드 수정 없이 wrangler vars만 바꿔 배포).

단가는 Cloudflare Workers AI 공식 가격표(2026-11-18 갱신본)를 옮긴 것이다. 가격이 바뀌면 이 표를 고친다.
Neuron 환산: $0.011 / 1,000 Neurons → neurons = usd / 0.011 * 1000.
"""

import os
from dataclasses import dataclass

import llm

DEFAULT_MODEL = "@cf/qwen/qwen3.8-27b"            # 조건 추출(정확도 우선)
DEFAULT_MOOD_MODEL = "@cf/google/gemma-4-26b-a4b-it"  # 가게 한마디(짧은 문장, 서버 검사 통과분만 노출)
USD_PER_1K_NEURONS = 0.011
FREE_NEURONS_PER_DAY = 10_000

# 모델 → (입력 $/100만 토큰, 출력 $/100만 토큰)
PRICES: dict[str, tuple[float, float]] = {
    "@cf/qwen/qwen3.8-27b": (0.45, 3.20),
    "@cf/google/gemma-4-26b-a4b-it": (0.10, 0.30),
    "@cf/openai/gpt-oss-120b": (0.35, 0.75),
    "@cf/openai/gpt-oss-20b": (0.20, 0.30),
    "@cf/zai-org/glm-4.7-flash": (0.060, 0.40),
    "@cf/meta/llama-3.3-70b-instruct-fp8-fast": (0.293, 2.253),
    "@cf/meta/llama-4-scout-17b-16e-instruct": (0.27, 0.85),
    "@cf/mistralai/mistral-small-3.1-24b-instruct": (0.351, 0.555),
}
# 모르는 모델은 비싼 쪽으로 계산해 예산을 넘기지 않게 한다.
UNKNOWN_PRICE = (1.0, 4.0)
# 지원 종료(예정) 모델은 기본값으로 쓰지 않는다(2026-11-20 종료: qwen3-30b-a3b-fp8, kimi-k2.6).
DEPRECATED = {"@cf/qwen/qwen3-30b-a3b-fp8", "@cf/moonshotai/kimi-k2.6"}


def env(name: str, default: str) -> str:
    value = os.environ.get(name, "").strip()
    return value or default


def env_int(name: str, default: int) -> int:
    try:
        return int(env(name, str(default)))
    except ValueError:
        return default


def env_float(name: str, default: float) -> float:
    try:
        return float(env(name, str(default)))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    provider: str            # workers-ai | ollama | off
    model: str
    mood_model: str
    reasoning: str           # 조건 추출: off | low | medium | xhigh. off면 생각 단계를 끈다(chat_template_kwargs)
    timeout_seconds: float
    retries: int
    max_input_chars: int
    condition_max_tokens: int
    mood_max_tokens: int
    daily_neurons: float     # 하루 AI 추정 사용량 상한(Neurons). 넘으면 AI 기능만 멈춘다.
    monthly_usd: float       # 이번 달 무료량 초과분(추정 $) 상한
    user_daily: int          # 사용자(회원 또는 방문자)별 하루 이야기 추천 AI 호출 수
    cache_hours: float
    optional_timeout_seconds: float = 12.0  # 기다리지 않아도 되는 요청(가게 한마디)
    mood_reasoning: str = "off"  # 가게 한마디: 짧은 문장이라 기본은 생각 단계 끔

    def model_for(self, request: llm.ChatRequest) -> str:
        return self.mood_model if request.purpose == llm.PURPOSE_MOOD else self.model

    def reasoning_for(self, request: llm.ChatRequest) -> str:
        return self.mood_reasoning if request.purpose == llm.PURPOSE_MOOD else self.reasoning

    def max_tokens(self, request: llm.ChatRequest) -> int:
        limit = self.mood_max_tokens if request.purpose == llm.PURPOSE_MOOD else self.condition_max_tokens
        return min(limit, request.max_tokens)


def settings() -> Settings:
    return Settings(
        provider=env("PICKMENU_AI_PROVIDER", "workers-ai"),
        model=env("PICKMENU_AI_MODEL", DEFAULT_MODEL),
        mood_model=env("PICKMENU_AI_MODEL_MOOD", DEFAULT_MOOD_MODEL),
        reasoning=os.environ.get("PICKMENU_AI_REASONING", "off").strip(),
        timeout_seconds=env_float("PICKMENU_AI_TIMEOUT_SECONDS", 25.0),
        retries=max(0, min(env_int("PICKMENU_AI_RETRIES", 2), 3)),
        max_input_chars=env_int("PICKMENU_AI_MAX_INPUT_CHARS", 6000),
        condition_max_tokens=env_int("PICKMENU_AI_CONDITION_MAX_TOKENS", 600),
        mood_max_tokens=env_int("PICKMENU_AI_MOOD_MAX_TOKENS", 700),
        daily_neurons=env_float("PICKMENU_AI_DAILY_NEURONS", 9000.0),
        monthly_usd=env_float("PICKMENU_AI_MONTHLY_USD", 0.0),
        user_daily=env_int("PICKMENU_AI_USER_DAILY", 40),
        cache_hours=env_float("PICKMENU_AI_CACHE_HOURS", 12.0),
        optional_timeout_seconds=env_float("PICKMENU_AI_OPTIONAL_TIMEOUT_SECONDS", 12.0),
        mood_reasoning=os.environ.get("PICKMENU_AI_MOOD_REASONING", "off").strip(),
    )


def cost(model: str, prompt_tokens: int | None, output_tokens: int | None) -> tuple[float, float]:
    """(추정 USD, 추정 Neurons). 토큰 수를 모르면 0."""
    price_in, price_out = PRICES.get(model, UNKNOWN_PRICE)
    usd = ((prompt_tokens or 0) * price_in + (output_tokens or 0) * price_out) / 1_000_000
    return usd, usd / USD_PER_1K_NEURONS * 1000
