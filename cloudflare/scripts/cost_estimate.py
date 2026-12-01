"""월 비용 추정표(docs/COST_ESTIMATION.md의 표를 다시 만든다). 단가는 src/cf/ai/config.py의 PRICES를 쓴다.

  python -X utf8 scripts/cost_estimate.py
  python -X utf8 scripts/cost_estimate.py --cond-in 400 --cond-out 300 --mood-in 750 --mood-out 220 --mood-share 1

가정(바꿀 수 있음): AI 대화 1회 = 조건 추출 1회 + 가게 한마디 1회(--mood-share 비율). 캐시 적중 0%(보수적).
Workers AI 무료량 10,000 Neurons/일(UTC), 초과 $0.011/1,000 Neurons. Workers Paid 기본 $5/월.
Workers 요청·CPU는 AI 대화 1회당 Worker 요청 --worker-requests 회, 요청당 CPU --cpu-ms ms로 본다.
"""

import argparse
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).resolve().parents[2] / "pickmenu")]

from cf.ai.config import FREE_NEURONS_PER_DAY, USD_PER_1K_NEURONS, cost

DAYS = 30
VOLUMES = (100, 500, 1_000, 5_000, 10_000)
PLAN_USD = 5.0
INCLUDED_REQUESTS = 10_000_000
INCLUDED_CPU_MS = 30_000_000
USD_PER_M_REQUESTS = 0.30
USD_PER_M_CPU_MS = 0.02
SCENARIOS = (
    ("기본: 조건 qwen3.8-27b + 한마디 gemma-4", "@cf/qwen/qwen3.8-27b", "@cf/google/gemma-4-26b-a4b-it"),
    ("절약: 둘 다 gemma-4-26b", "@cf/google/gemma-4-26b-a4b-it", "@cf/google/gemma-4-26b-a4b-it"),
    ("절약: 둘 다 glm-4.7-flash", "@cf/zai-org/glm-4.7-flash", "@cf/zai-org/glm-4.7-flash"),
    ("참고: 조건 gpt-oss-120b + 한마디 gemma-4", "@cf/openai/gpt-oss-120b", "@cf/google/gemma-4-26b-a4b-it"),
    ("참고: 조건 llama-3.3-70b + 한마디 gemma-4", "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
     "@cf/google/gemma-4-26b-a4b-it"),
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cond-in", type=int, default=300)
    parser.add_argument("--cond-out", type=int, default=50)
    parser.add_argument("--mood-in", type=int, default=600)
    parser.add_argument("--mood-out", type=int, default=120)
    parser.add_argument("--mood-share", type=float, default=1.0)
    parser.add_argument("--worker-requests", type=int, default=10)
    parser.add_argument("--cpu-ms", type=float, default=150.0)
    args = parser.parse_args()

    for title, cond_model, mood_model in SCENARIOS:
        cond_usd, cond_neurons = cost(cond_model, args.cond_in, args.cond_out)
        mood_usd, mood_neurons = cost(mood_model, args.mood_in, args.mood_out)
        per_usd = cond_usd + mood_usd * args.mood_share
        per_neurons = cond_neurons + mood_neurons * args.mood_share
        print(f"\n### {title}\n")
        print(f"AI 대화 1회 ≈ {per_neurons:,.1f} Neurons (${per_usd:.6f}). "
              f"무료량으로 하루 약 {int(FREE_NEURONS_PER_DAY // per_neurons):,}회.\n")
        print("| 하루 AI 요청 | 하루 Neurons | 무료 범위 | 하루 초과 Neurons | AI 월 초과 비용 | Workers 요청·CPU 초과 | 월 합계(Paid $5 포함) |")
        print("| ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for volume in VOLUMES:
            neurons = per_neurons * volume
            over = max(0.0, neurons - FREE_NEURONS_PER_DAY)
            ai_month = over * USD_PER_1K_NEURONS / 1000 * DAYS
            requests = volume * args.worker_requests * DAYS
            cpu = requests * args.cpu_ms
            platform = (max(0, requests - INCLUDED_REQUESTS) / 1e6 * USD_PER_M_REQUESTS
                        + max(0.0, cpu - INCLUDED_CPU_MS) / 1e6 * USD_PER_M_CPU_MS)
            free = min(neurons, FREE_NEURONS_PER_DAY)
            print(f"| {volume:,} | {neurons:,.0f} | {free:,.0f} | {over:,.0f} | ${ai_month:,.2f} | ${platform:,.2f} | "
                  f"${PLAN_USD + ai_month + platform:,.2f} |")


if __name__ == "__main__":
    main()
