# Cloudflare 이전 계획

기존 픽메뉴(VM의 Python API + 로컬 GPU Ollama)를 Cloudflare 서버리스 구성으로 옮기는 계획이다. 새 프로젝트를 만들지 않고 기존 코드(`pickmenu/`)를 그대로 재사용한다. 실제 배포 절차는 [CLOUDFLARE_DEPLOYMENT.md](CLOUDFLARE_DEPLOYMENT.md), 비용은 [COST_ESTIMATION.md](COST_ESTIMATION.md), 결과와 시험 기록은 [MIGRATION_REPORT.md](MIGRATION_REPORT.md)에 있다.

## 1. 기존 구성(1.14.6 기준 분석 결과)

| 구성 요소 | 기존 위치·기술 | 역할 |
| --- | --- | --- |
| 화면 | `pickmenu/web/`(index.html, app.js, style.css, admin.*, 메뉴 사진 220장) | 사용자·관리자 화면. 같은 출처의 `/api/*`만 호출 |
| API 서버 | `pickmenu/server.py`(Python 표준 `http.server`), Ubuntu VM의 systemd | 추천·회원·관리자·AI 대화 API 전부 |
| 카탈로그 | `catalog.sqlite3`(catalog, trace, review, update_mapping) | 메뉴 2,536개, 메뉴-리뷰 근거 |
| 참고자료 | PostgreSQL `pickmenu_data`/`pickmenu_franchise` 조회 뷰 + `store-coords.csv` | v2 추천 기준표, 매장 위치·영양 |
| 회원 | `users.sqlite3` + `account-keys.json` | scrypt 해시, HMAC 아이디, Fernet 암호화 프로필, 세션 |
| 운영 기록 | `admin.sqlite3` | 사용 기록, 대화 검수, 의견, AI 호출, 메뉴 숨김, 감사, 관리자 |
| LLM | Windows PC의 Ollama(`pickmenu-llm:8b-ft2-q4`, 파인튜닝 Qwen3-8B), SSH 터널 | 대화 조건 추출, 가게 한마디 |
| 지도 | 네이버 클라우드 Maps(서버에서 호출) | 주소 검색·역지오코딩 |
| 공개 주소 | Tailscale Funnel | HTTPS |

로컬 의존: VM 상시 가동, Windows GPU PC 상시 가동, SSH 터널, 로컬 파일 DB, 단일 프로세스 대기열(`PICKMENU_LLM_QUEUE`).

## 2. 목표 구성

```mermaid
flowchart LR
    B[브라우저] -->|정적 파일| SA[Workers Static Assets]
    B -->|/, /admin, /api/*, /healthz| W[Python Worker]
    W --> D1[(D1: 카탈로그·참고자료·회원·운영 기록·AI 사용량)]
    W -->|env.AI.run| AI[Workers AI]
    W -->|fetch| NV[네이버 Maps]
    W --> RL[Rate Limiting 바인딩]
    C[Cron Trigger] --> W
```

| 기존 | Cloudflare | 이유 |
| --- | --- | --- |
| `http.server` API | Python Workers(`cloudflare/src/entry.py` → `cf/app.py`) | 한국어 정규식 NLP·추천 로직(`llm.py`, `recommend.py` 등)을 다시 쓰지 않고 그대로 실행 |
| `pickmenu/web/` | Workers Static Assets(`cloudflare/public/`, 빌드 시 복사) | 정적 파일 요청은 무료·무제한 |
| SQLite 3개 + PostgreSQL 뷰 | D1 한 개(`migrations/0001_initial.sql`) | 관계형 그대로, 무료·포함량이 큼. 별도 DB 서버 불필요 |
| Ollama(로컬 GPU) | Workers AI(서버리스, 사용량 과금) | GPU 임대 없음, 상시 비용 없음 |
| SSH 터널·Funnel | Cloudflare 엣지(workers.dev) | 24시간 가용 |
| 프로세스 대기열·메모리 잠금 | Rate Limiting 바인딩 + D1 카운터 | 여러 인스턴스가 공유 |
| 로컬 키 파일 | Workers Secrets(`PICKMENU_ACCOUNT_KEYS`) | 기존 키를 그대로 옮겨 기존 회원 호환 |
| systemd 타이머·수동 정리 | Cron Trigger(매일 03:17 KST) | 만료 세션·지난 기록·캐시 정리 |

쓰지 않은 것: KV·R2·Vectorize·Queues·Durable Objects는 필요한 기능이 없어 넣지 않았다(사진 220장은 Static Assets로 충분, 벡터 검색 없음, 비동기 작업 없음). Cloudflare Containers는 추가 비용(상시 인스턴스 과금)이 있어 쓰지 않았다. Hyperdrive(기존 PostgreSQL 연결)는 PostgreSQL을 계속 어딘가에 띄워야 해서 로컬 의존 제거 목표와 맞지 않는다.

### 언어 선택: Python Workers

TypeScript로 다시 쓰는 방법도 검토했다. 그러나 `llm.py`(약 12만 자의 한국어 규칙·정규식)와 추천 로직을 옮기면 동작이 달라질 위험이 크다. Python Workers(Pyodide, Python 3.14)로 기존 모듈을 그대로 올리고, I/O(DB·네트워크)만 비동기 계층(`cloudflare/src/cf/`)으로 분리했다. 기존 모듈에는 행을 받아 계산만 하는 순수 함수(`build_*`, `*_from_rows`, `prime`)를 추가했고 기존 함수는 그 순수 함수를 부르도록 바꿔 동작을 유지했다(기존 단위 시험 그대로 통과).

Pyodide 제약과 대응:

| 제약 | 대응 |
| --- | --- |
| `hashlib.scrypt` 없음 | `cryptography`의 Scrypt로 같은 값 계산(바이트 단위 일치 확인) → 기존 비밀번호 해시 그대로 검증 |
| Worker 시작 중 난수 사용 금지 | 모듈 전역 더미 해시를 지연 생성(`auth.dummy_hash()`) |
| 파일 DB 없음 | D1에서 읽은 행을 순수 함수에 넣고 결과를 모듈 캐시에 `prime()` |
| CPU 10ms(무료 플랜) | Workers Paid($5/월) 필요(추천 계산이 10ms를 넘는다) |
| 패키지 설치가 Windows에서 불가 | `scripts/vendor.sh`를 Linux(VM·WSL·GitHub Actions)에서 실행 |

## 3. LLM 이전

- 공급자 구조: `cf/ai/base.py`(공통 인터페이스 `LLMProvider`, `Completion`, `ProviderError`), `cf/ai/workers_ai.py`(운영), `cf/ai/ollama_dev.py`(개발 전용, `PICKMENU_ENV=production`이면 거부), `cf/ai/config.py`(모델·단가·한도), `cf/ai/service.py`(예산·캐시·한도·재시도·기록).
- 프롬프트는 기존 `llm.py`가 한 곳에서 관리한다(`llm.condition_request`, `llm.store_mood_request` → `ChatRequest`). 응답 파싱·검증도 기존 `llm.parse_json_object`와 서버 검사(`resolve_story`, `store_comments`)를 그대로 쓴다.
- 모델: 기본 `@cf/qwen/qwen3.8-27b`(조건 추출), `@cf/google/gemma-4-26b-a4b-it`(가게 한마디). 환경변수로 바꾼다. `qwen3.8-27b`는 Workers AI 모델 목록에 있음을 확인했다(262k 문맥, `reasoning_effort`, `response_format` 지원).
- **차이(승인 필요 사항)**: 파인튜닝 모델(`pickmenu-llm:8b-ft2-q4`)은 Workers AI에 올릴 수 없다(Qwen 계열 LoRA 미지원). 그래서 파인튜닝 전용 `v2` 프롬프트 대신 기본 모델용 `v1` 프롬프트를 쓴다. 답변 품질이 달라질 수 있으므로 스테이징에서 평가한 뒤 운영 전환을 결정한다.
- 스트리밍: 기존 서비스도 `stream: false`이며 화면은 완성된 답을 받는다. JSON 출력 모드는 스트리밍을 지원하지 않으므로 기존과 같이 스트리밍하지 않는다(해당 없음).

## 4. 데이터 이전

| 원본 | D1 표 | 방식 |
| --- | --- | --- |
| catalog.sqlite3 `catalog` | `catalog(id, data)` | 메뉴 JSON 그대로 |
| catalog.sqlite3 `trace`×`review` | `menu_review(menu_id, review_id, store_id, district)` | 근거·가게 계산에 필요한 열만(리뷰 원문 없음) |
| PostgreSQL 뷰 + store-coords.csv | `ref_rows(kind, seq, data)` | 조회 결과 스냅샷(JSON, 타입 보존) |
| users.sqlite3 | `users`, `sessions`, `login_failures` | 해시·암호문·HMAC 그대로 |
| admin.sqlite3 | `admins`, `events`, `chats`, `feedback`, `ai_calls`, `menu_overrides`, `audit`, `past_requests` | 같은 스키마 |
| (신규) | `app_meta`, `ai_usage_daily`, `ai_cache`, `rate_counters` | 데이터 버전, AI 사용량·예산, 캐시, 한도 |

- 원본은 읽기 전용으로 연다(`export_d1.py`). 내보내기 전에 VM에서 원본을 백업한다(절차는 배포 문서).
- 카탈로그·참고자료는 지우고 다시 넣는다(반복 실행 안전). 회원·운영 기록은 `INSERT OR IGNORE`(같은 id는 건너뜀 → 중복 없음).
- 생성한 SQL은 같은 마이그레이션의 임시 SQLite에 두 번 적용해 문법·중복을 확인하고, 가져온 뒤 `verify_d1.py`로 행 수·검증값을 비교한다.
- 되돌리기: D1 Time Travel(유료 30일·무료 7일) 시점 복원, 또는 표를 비우고 다시 가져오기. 원본 VM은 이전 확인 전까지 그대로 둔다.

## 5. 단계

1. 분석·설계(완료)
2. 기존 모듈 Pyodide 호환 리팩터링(완료, 기존 시험 통과)
3. Worker·D1·AI 공급자 구현(완료)
4. 이관 스크립트·로컬 E2E(완료, 실제 카탈로그·참고자료로 34/34)
5. 단위 시험·기존 회원 호환 시험(완료)
6. **사용자 승인 후**: Cloudflare 로그인 → Workers Paid → D1 생성 → 스테이징 배포·AI 품질 평가
7. **사용자 승인 후**: 운영 D1에 실제 회원 데이터 가져오기 → 운영 배포 → VM 데모와 병행 확인 → 전환

## 6. 위험과 대응

| 위험 | 대응 |
| --- | --- |
| 기본 모델의 조건 추출 품질 저하 | 스테이징에서 기존 회귀 문장으로 평가, 모델을 환경변수로 교체 가능, 서버 규칙 검사는 그대로 |
| AI 비용 증가 | 일일 Neurons 상한·월 초과 비용 상한·사용자별 일일 한도·캐시, 넘으면 AI만 멈춤 |
| Python Worker 콜드 스타트 | 모듈 캐시 재사용, 데이터는 2분마다 버전만 확인 |
| 데이터 갱신 | VM에서 다시 내보내 `10_catalog.sql`·`20_reference.sql`만 적용(`data_version` 갱신 → Worker가 다시 읽음) |
| 회원 키 분실 | 기존 `account-keys.json`을 Secrets에 그대로 넣고 원본은 VM에 보관 |
