# Cloudflare 이전 결과 보고(1.15.0)

작성일 2026-12-01. 기존 픽메뉴 1.14.6(VM 데모와 같은 커밋)을 Cloudflare Python Workers + Static Assets + D1 + Workers AI로 옮기는 코드·스크립트·문서를 만들고 로컬과 스테이징에서 시험했다. 승인에 따라 Workers Paid 활성화·스테이징 D1 생성·스테이징 배포까지 했다. 이후 사용자 승인으로 운영 D1 생성, 기존 회원 이관(대화 원문 제외), 운영 배포까지 했다(2026-12-01, 아래 3절·7절).

## 1. 바뀐 것

| 위치 | 내용 |
| --- | --- |
| `cloudflare/src/entry.py` | Worker 진입점(fetch·scheduled), 환경변수·요청 변환, 화면 HTML은 Static Assets에서 읽음 |
| `cloudflare/src/cf/app.py` | 기존 `server.py`의 모든 경로를 같은 계약으로 처리 + `/healthz`, 동일 출처 검사(CSRF), 속도 제한 |
| `cloudflare/src/cf/d1.py`, `data.py` | D1 비동기 도우미(자리표시자 bind만), 카탈로그·참고자료를 읽어 기존 모듈 캐시에 주입 |
| `cloudflare/src/cf/accounts.py`, `ops.py`, `naver.py` | 회원·세션(D1), 관리자 운영 기록, 네이버 지도(기존 검증·암호화·파싱 함수 재사용) |
| `cloudflare/src/cf/ai/` | LLM 공급자 구조: 공통 인터페이스, Workers AI, 개발용 Ollama, 모델·단가 설정, 예산·캐시·한도·재시도·기록 |
| `cloudflare/migrations/0001_initial.sql`, `0002_menu_review_pack.sql` | D1 스키마(기존 표 + AI 사용량·캐시·카운터·데이터 버전). 0002는 메뉴-리뷰 근거 149,780행을 메뉴별 JSON 묶음(약 1만 행, 묶음당 60KB 이하)으로 바꿔 D1 쓰기·읽기 행 수를 줄인다 |
| `cloudflare/scripts/` | `build.py`, `vendor.sh`, `export_d1.py`, `verify_d1.py`, `admin_d1.py`, `deploy_config.py`(Git 제외 `.d1-ids.json`의 실제 D1 ID로 `wrangler.deploy.jsonc` 생성), `smoke_test.py`, `eval_chat.py`, `cost_estimate.py` |
| `cloudflare/tests/` | 가짜 D1·가짜 AI로 Worker 단위 시험 34개 |
| `cloudflare/wrangler.jsonc`, `.dev.vars.example`, `.gitignore`, `package.json`, `pyproject.toml`, `static/_headers` | 배포 설정(개발·스테이징·운영), 보안 헤더(CSP 등) |
| `.github/workflows/cloudflare-deploy.yml` | 수동 실행 배포(시험 → 패키지 → 빌드 → 마이그레이션 선택 → 배포) |
| `.env.example`, `.gitignore` | 환경변수 목록(`.env.example`은 Git에 포함되도록 예외) |
| `pickmenu/*.py`(기존) | I/O와 계산 분리: `build_*`, `*_from_rows`, `prime`, `parse_*`, `ChatRequest`, `parse_json_object` 추가. 기존 함수는 같은 결과를 내도록 새 함수를 부른다. `auth._scrypt`(hashlib.scrypt 없을 때 같은 값), 지연 더미 해시, `PICKMENU_ACCOUNT_KEYS` 환경변수 키 |

화면(`pickmenu/web/`)·추천 로직·프롬프트·서버 검사 규칙은 바꾸지 않았다. 기존 VM 서버도 그대로 실행된다.

## 2. 기존과 달라지는 점(결정 필요)

| 항목 | 기존 | Cloudflare | 비고 |
| --- | --- | --- | --- |
| LLM 모델 | 파인튜닝 `pickmenu-llm:8b-ft2-q4` + 프롬프트 `v2` | 기본 모델 `qwen3.8-27b`(추론 끔) + 보강 프롬프트 `v1-plus` | Workers AI는 Qwen 계열 사용자 LoRA를 지원하지 않는다. 같은 210문장에서 파인튜닝 210/210, qwen3.8 205/210 → 보정 후 실패 5건 모두 통과(3절) |
| 응답 시간(AI 대화) | 약 1.1~1.3초(로컬 GPU) | 중앙값 3.9초, 상위 10% 20.5초, 최대 38.4초 | 공유 추론 서버 대기 시간이 섞인다 |
| 회원 데이터 | VM | 운영: VM 회원·관리자·기록 이관(기존 키 사용), 스테이징: 새 키·빈 회원 표 | 사용자 대화 원문은 옮기지 않음(`--skip-chats`). VM 원본은 그대로 |
| 참고자료 | PostgreSQL 실시간 조회 | D1 스냅샷(`ref_rows`) | 자료가 바뀌면 다시 내보내 적용 |
| AI 대기열 | 프로세스 대기열 3명·20초 | 속도 제한·사용자 한도·예산 | GPU 1대 제약이 없어짐 |
| 로그인 잠금 | 프로세스 메모리 | D1 `login_failures` | 여러 인스턴스 공유 |
| 관리자 권한 부여 | VM `pickmenu admin grant` | `scripts/admin_d1.py` | |
| 예산 초과 | 해당 없음 | AI 대화만 503 안내 | 선택지 추천·가게·회원 기능은 계속 |

삭제·축소한 기능은 없다.

## 3. 시험 결과

PASS는 실제로 실행해 확인한 것만 적었다.

| 범위 | 결과 | 방법 |
| --- | --- | --- |
| 기존 단위 시험(`pickmenu/tests`) | 170개 중 161 통과·7 건너뜀·오류 2 | 오류 2개는 변경 전 기준선에도 있던 Windows 파일 잠금 문제(test_auth)로 이번 변경과 무관. 건너뜀은 카탈로그가 필요한 시험 |
| Worker 단위 시험(`cloudflare/tests`) | PASS 34/34 | 예산 상한(일·월), 사용자 한도, 캐시, 지수 백오프·재시도 횟수, 비재시도 오류, 시간 초과, 공급자 꺼짐, DB 오류, 로그에 입력 원문 없음, 입력·토큰 제한, JSON 파싱, 형식 거절 시 재호출, 회원가입·로그인·잠금·세션 만료·키 누락, 기존 해시 호환, D1 배치 원자성 |
| 린트·타입 | PASS | `ruff check cloudflare`, `mypy -p cf`, `mypy tests scripts` |
| 저장소 개인정보 검사 | PASS(문제 0) | `.github/scripts/check_repository_privacy.py` 규칙을 새 파일까지 적용 |
| 로컬 Worker 전체 흐름 | PASS 34/34 | `wrangler dev --local` + 실제 1.14.6 카탈로그·참고자료(D1) + 개발용 Ollama. 헬스체크, HTML·CSP·정적 파일, 카탈로그, 둘러보기, 회원가입·중복 409·로그아웃·틀린 비밀번호 401·로그인·프로필·세션, 추천·근거·상세·가게·사실 문장·위치 정렬, 400 검증, v2 선택지·추천, 사용 기록, 의견, 관리자 403, CSRF 403, AI 대화(조건 국물·안 매움 해석, 한국어 답변), 대화 길이 400 |
| D1 이관 검증 | PASS | 로컬·스테이징 D1에 가져온 카탈로그·메뉴-리뷰 149,780건(묶음 형식)·참고자료 표가 VM 원본 검증값과 정확히 일치(`verify_d1.py`). 묶음 형식 결과가 기존 SQL JOIN과 같음을 단위 시험으로 확인 |
| 기존 회원 호환 | PASS 8/8 | CPython 기존 서버 코드로 만든 회원·관리자(hashlib.scrypt 해시, Fernet 프로필, HMAC 아이디)를 `export_d1.py`로 옮긴 뒤 Pyodide Worker에서 로그인·프로필 복호화·관리자 권한 확인 |
| 관리자 기능 | PASS | 권한 부여·회수(`admin_d1.py`), 요약(AI 사용량 포함)·대화·의견·AI 호출·감사·메뉴 목록, 메뉴 숨김(공개 조회 404·카탈로그 1개 감소)·복구, 의견 처리, 잘못된 상태 400, 감사 기록 |
| 속도 제한 | PASS | 기록 API 60회/분 → 61번째부터 429, 로그인 20회/분 → 이후 429 |
| 예산 상한(실제 Worker) | PASS | 오늘 사용량을 상한 이상으로 만들면 AI 대화 503 안내, 선택지 추천은 200 |
| 예약 정리(Cron) | PASS | `--test-scheduled`로 실행 → 만료 세션·캐시·카운터·지난 기록만 삭제 |
| 모바일 화면(375px) | PASS | 가로 스크롤 없음, 콘솔 오류 없음, CSP로 막힌 자원 없음 |
| 스테이징 배포(무료 플랜) | 실패 → 원인 확인 | D1 하루 쓰기 10만 행 한도 → 묶음 형식(0002)으로 해결. AI 대화는 CPU 한도 초과(1102)로 실패 → Workers Paid 필요 |
| 스테이징 전체 흐름(Paid) | PASS 31/31 + AI 포함 34/34 | `smoke_test.py`(Cloudflare 봇 차단 1010을 피하려 User-Agent 지정). 추천 호출 CPU 800~1,160ms, 가게 조회 약 450ms |
| Workers AI 실제 호출 | PASS | qwen3.8·gemma-4 모두 추론을 켜면 13초 이상·시간 초과·빈 응답 → `chat_template_kwargs.enable_thinking=false`로 qwen 1.8초(291/63 토큰), gemma 3.2초(582/114 토큰) |
| AI 품질 비교(같은 문장, 카탈로그 채점) | 파인튜닝 210/210, qwen3.8 205/210 | `eval_chat.py`, story_regression의 SIT·NEW·ROL 60문장(seed 11) + GEN·CDX·NET 150문장(seed 21). qwen 실패: SIT-S071 검색어 '막걸리'(기대 '전'), GEN-577·GEN-730·GEN-835·GEN-28은 불필요한 `meal_category`(찜·조림, 면, 아시안) 추가 |
| AI 품질 보정 후(스테이징) | SIT·NEW·ROL 60/60, 실패 문장 포함 14/14 | 서버 규칙(메뉴 이름 안의 글자만으로는 음식군을 받지 않음)과 보강 프롬프트 `v1-plus`(술·음료는 검색어 아님, 메뉴 이름만 말하면 음식군 비움). 응답 시간 중앙값 3.4초·상위 10% 11.8초·최대 57초(평가용 60초 제한). 2026-12-02 GEN·CDX·NET 150문장 재평가(seed 21, 같은 문장): **150/150**(보정 전 146/150, 실패했던 GEN-577·GEN-730·GEN-835·GEN-28 모두 통과), 응답 시간 중앙값 3.0초·상위 10% 7.5초·최대 40초. 210문장 전체 **210/210**으로 파인튜닝 모델 기록(210/210)과 같다. 평가 뒤 스테이징 설정을 평소 값으로 되돌림 |
| 가게 AI 한마디(스테이징, gemma-4) | 통과 90.7% | 2026-12-02 `cloudflare/scripts/eval_mood.py`(seed 7): 대표 음식 15종 × 가게 10곳 = 150개 중 서버 검사 통과 136개(90.7%), 고유 문장 94.1%, '따뜻' 0%, 예시 복사 0건, 평균 14.7자, 응답 중앙값 4.8초. 기존 GPU 모델 기록(1.8.3, pickmenu-llm:8b, 다른 표본 106곳): 통과 84%, 고유 98%, '따뜻' 13%, 예시 복사 0건, 응답 약 8초. 표본·모델 버전이 달라 참고 비교다. 같은 가게 목록으로 VM 파인튜닝 모델(pickmenu-llm:8b-ft2-q4, 프롬프트 v2, RTX 4070 SUPER)을 `--replay`로 잰 결과: 통과 67.3%(101/150, 같은 입력 2회째 74.7%), 고유 100%, '따뜻' 4%, 예시 복사 0건, 평균 15.6자, 응답 중앙값 2.9초, 다른 음식끼리 같은 문장 0개(Cloudflare 8개). 파인튜닝 모델은 한 목록 10개에 같은 끝말('따뜻하게'·'뜨끈하게')을 되풀이해 같은 낱말 제한에 걸렸고(거절 38개 중 31개), '영양제 해물아구찜'처럼 금지어(영양)를 7번 썼다. 원본 출력 150개 중 46개가 '따뜻'·'뜨끈'을 썼다. 상황 낱말과 메뉴·가게 이름을 그대로 옮기는 경우가 많았다(예: '해장이 필요한 아침, 굽네 피자로 마무리'). 한마디는 조건 추출과 달리 파인튜닝 학습 대상이 아니었다. 결론: 같은 입력에서 Cloudflare(gemma-4)가 통과율·표현 다양성에서 앞서고, 파인튜닝 모델은 더 빠르고 음식 간 중복이 없다 |
| 매장 상세 실제 리뷰(스테이징) | PASS | `review_text` 84,251건 적재·`verify_d1.py` 일치. 비로그인 401, 로그인 시 이 메뉴·이 매장 리뷰만(예: 링크 113건 중 좋았던 78·아쉬운 2), 최근순 5개·더 보기, 아쉬운 탭은 부정·혼합. 화면은 로컬 Worker에서 회원·비회원 모두 확인. 단위 시험 3개 추가(대상 범위·정렬·페이지, 연락처 가림·빈 본문 제외·작성자 미포함). 2026-12-01 승인 후 운영 반영: 운영 D1 84,251건·검증 일치, 비로그인 401·매장 목록 store_id·화면 코드 확인(운영 회원 로그인 상태 확인은 계정 주인) |
| 데스크톱 상세 폰 틀 맞춤 | PASS | 로컬 Worker 1366×768에서 상세 창이 폰 화면 테두리 안쪽(416×698)에 정확히 겹치고 리뷰·영양·주문 버튼까지 안에서 스크롤. 모바일 크기(375px)는 기존 모양. 2026-12-01 승인 후 스테이징·운영 배포, 운영 화면 파일 반영·`/healthz` 200·비로그인 리뷰 401 확인 |
| 규칙 보정 회귀(기록 재생) | 변화 없음 | 기록된 파인튜닝 출력 2,360문장·8b 출력 2,501문장을 새 규칙 켬/끔으로 비교: 통과 수 같음, 결과가 바뀐 문장 0 |
| 네이버 지도 | 미시험 | 로컬에 키 없음. 응답 파싱은 기존 함수 재사용 |
| 운영 이관·배포 | PASS(읽기 전용 확인) | VM 백업 후 `export_d1.py --users --admin --skip-chats` → 운영 D1 적용 → `verify_d1.py` 13개 항목 일치(회원 16, 세션 20, 관리자 6, 사용 기록 124, 의견 2, 대화 0). 기존 계정 키·네이버 키는 VM에서 파이프로 Secret 등록. 헬스체크(계정 키·DB 정상), 첫 화면, 카탈로그, 비로그인 추천, 틀린 비밀번호 401 확인. 기존 계정 실제 로그인·관리자 화면 접속은 사용자가 확인(2026-12-01, 로그인 200·관리자 요약 200). 운영 DB에 시험 계정을 만들지 않으려고 `smoke_test.py`는 운영에서 돌리지 않음 |
| GitHub Actions 배포 | 미시험 | 저장소 Secrets 필요 |
| 스트리밍 | 해당 없음 | 기존 서비스도 스트리밍하지 않는다(JSON 출력 모드는 스트리밍 미지원) |
| KV·R2·Vectorize·Queues·DO | 해당 없음 | 필요한 기능이 없어 쓰지 않음 |

## 4. 보안 점검

| 항목 | 처리 |
| --- | --- |
| 비밀값 | Workers Secrets·`.dev.vars`(Git 제외). 코드·설정·문서에 실제 값 없음. `/healthz`는 키 존재 여부만 |
| 세션 | 기존과 같이 토큰 sha256만 저장, HttpOnly·SameSite 쿠키, 운영·스테이징 Secure, 30일 만료, Cron 정리 |
| 관리자 | D1 `admins` 확인, 모든 변경 감사 기록 |
| CSRF | 상태를 바꾸는 `/api/*`에 동일 출처(Origin) 검사 + SameSite 쿠키 |
| XSS·클릭재킹 | `_headers`의 CSP(`default-src 'self'`, 기존 화면이 쓰는 CDN·지도 타일만 허용, `frame-ancestors 'none'`), `nosniff`, Referrer-Policy. 화면 코드는 기존과 같음 |
| SQL 주입 | 모든 Worker 쿼리는 자리표시자 bind. 운영 스크립트의 문자열 SQL은 형식 검사한 HMAC·정수만 넣음 |
| 입력 검증 | 기존 서버 검증 함수 그대로(본문 크기·형식·길이) |
| 속도 제한 | Rate Limiting 바인딩 3종 + 로그인 실패 잠금 + AI 사용자 한도 |
| 프롬프트 주입 | 사용자 문장은 user 메시지의 JSON 데이터로만 전달, 모델 출력은 JSON 파싱 후 기존 서버 규칙으로 허용 값만 사용(자유 문장 노출은 서버 검사 통과분만) |
| 로그 | 메서드·경로 묶음·상태·시간만. AI 기록에 입력 원문 없음, 캐시 키는 해시 |
| 사용자 데이터 분리 | 프로필은 회원별 키로 암호화, 세션으로만 조회, 관리자 화면은 마스킹 값 |
| 개발용 공급자 | Ollama 공급자는 `PICKMENU_ENV=production`에서 거부 |

## 5. 남은 일·주의

- `.wrangler/`, `cloudflare/export/`, `cloudflare/.dev.vars`에는 로컬 시험 데이터가 있다(Git 제외). 필요 없으면 지운다.
- AI 응답 시간 급등(최대 38초): 조건 추출 시간 제한·재시도 정책을 정한다.
- 기존 VM의 데이터 갱신 절차(전처리 → 카탈로그)는 그대로이며, Cloudflare 반영은 `export_d1.py`로 다시 내보내 적용한다.

## 6. 필요한 설정 항목(실제 값 없음)

| 항목 | 어디에 |
| --- | --- |
| Cloudflare 계정 로그인 | `npx wrangler login` |
| D1 ID | `cloudflare/.d1-ids.json`(Git 제외, 스테이징은 입력됨·운영은 비어 있음) 또는 GitHub Variables |
| `PICKMENU_ACCOUNT_KEYS` | 스테이징: 새 키, 운영: 기존 `account-keys.json` 내용 |
| `PICKMENU_NAVER_CLIENT_ID`, `PICKMENU_NAVER_CLIENT_SECRET` | 환경별 Secrets |
| `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID` | GitHub Actions를 쓸 때만 |

## 7. 승인이 필요한 작업

1. ~~Cloudflare 로그인과 Workers Paid($5/월) 활성화~~ 완료
2. ~~스테이징 D1 생성·스테이징 배포·AI 품질 평가~~ 완료. 운영 D1 생성은 남음
3. ~~운영 D1 생성~~ 완료(APAC)
4. ~~운영 D1에 실제 회원·운영 데이터 업로드와 운영 키 등록~~ 완료(대화 원문 제외)
5. ~~운영 배포~~ 완료(`pickmenu.<계정 하위 도메인>.workers.dev`). VM 데모 종료 시점은 결정 필요(종료 전까지 VM에서 새로 가입·변경한 내용은 Cloudflare에 반영되지 않음)
6. 사용자 지정 도메인 연결(원하면, 기존 DNS 변경 포함)
7. 파인튜닝 모델 대신 기본 모델 사용(위 2절)
