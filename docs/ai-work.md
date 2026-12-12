# Claude·Codex 작업 및 Cloudflare AI 변경

이 문서는 5조 픽메뉴 개발 자료에서 근거를 찾을 수 있는 작업을 정리한다. 동일 Git 작성자 이름을 사용하는 커밋이 있으므로 작업별 기여는 공동 작성 트레일러와 개발 문서로 확인한다.

| 작업 | 포함 위치와 근거 |
| --- | --- |
| Codex 개발 | 화면 원본과 공유용 재사용 코드는 `pickmenu/web/`와 `pickmenu-share/`에 있다. [개발 안내](codex-access.md), [변경 이력](../CHANGELOG.md)의 `Codex` 언급, [회귀 시험 데이터](../pickmenu/eval/story_regression.jsonl)의 `CDX` 시험군에서 기록을 확인할 수 있다. 이번 제출 문서와 샘플 구성은 Codex 작업이다. |
| Claude 개발 | Cloudflare 이전 `bf38f3c`, 데스크톱 운영 반영 기록 `c8d0760`, 추천 점수·AI 재평가 `b1a6943`, 한마디 평가 도구 `b405816`, VM 모델과 비교 `d8e6542`에 Claude 공동 작성 표기가 있다. 다른 Claude 작업은 Git 커밋의 공동 작성 표기와 [변경 이력](../CHANGELOG.md)에서 확인할 수 있다. |
| 팀 모델 개발 | 기존 VM에서 Qwen3-8B QLoRA 학습과 Ollama 구성을 사용했다. 관련 코드와 설정은 [training/](../pickmenu/training/)에 있다. |

## Cloudflare용으로 추가하거나 조정한 AI 코드

| 경로 | 변경 내용 |
| --- | --- |
| [pickmenu/llm.py](../pickmenu/llm.py) | 범용 모델을 위한 `v1-plus` 조건 추출 지시를 추가했다. 술·음료 검색어와 메뉴명 안에 포함된 음식군 판정을 보정했다. VM의 기존 프롬프트 버전도 남아 있다. |
| [cloudflare/src/cf/ai/](../cloudflare/src/cf/ai/) | 공급자 인터페이스, Workers AI 연결, 개발용 Ollama, 모델별 설정, 재시도·시간 제한·캐시·사용량 제한을 추가했다. |
| [cloudflare/wrangler.jsonc](../cloudflare/wrangler.jsonc), [.env.example](../.env.example), [.dev.vars.example](../cloudflare/.dev.vars.example) | 모델 선택, Workers AI 바인딩, 프롬프트 버전, 사용량 제한과 환경별 설정 예시다. |
| [cloudflare/scripts/eval_chat.py](../cloudflare/scripts/eval_chat.py), [cloudflare/scripts/eval_mood.py](../cloudflare/scripts/eval_mood.py) | 기존 VM과 Cloudflare의 조건 추출 및 가게 한마디 비교에 사용한 평가 도구다. |
| [cloudflare/tests/test_worker.py](../cloudflare/tests/test_worker.py), [pickmenu/tests/test_llm.py](../pickmenu/tests/test_llm.py) | Worker 및 프롬프트·출력 보정의 회귀 시험이다. |

[이전 보고서](MIGRATION_REPORT.md)의 조건 추출 재평가에서는 Workers AI가 210문장 중 210개를 통과했다. 가게 한마디는 같은 150개 입력에서 Cloudflare의 서버 검사 통과율이 90.7%, VM 파인튜닝 모델은 처음에 67.3%, 두 번째에 74.7%였다. 측정일·설정·비교 조건은 보고서에 있다.
