# 픽메뉴 | 캡스톤디자인 5조

픽메뉴는 수원 지역의 리뷰 집계와 공개 영양 자료를 바탕으로 메뉴와 가게를 추천한다. 조건을 직접 고르거나 하고 싶은 말을 입력할 수 있다. 이 제출본은 기존 VM 서비스와 Cloudflare 이전 코드, AI 모델 설정 및 평가 도구를 포함한다.

## 1. 실행 방법

### Windows CMD에서 화면과 메뉴 추천 확인

Python 3.11 이상과 Git이 필요하다. ZIP을 풀었다면 해당 폴더에서 시작한다. GitHub에서 받는 경우 아래 브랜치를 체크아웃한다.

```bat
git clone --branch submission/5-pickmenu https://github.com/abdhsdla3-sudo/pickmenu.git pickmenu-dev
cd /d pickmenu-dev
```

저장소 루트에서 설치하고 가상 메뉴 3개가 든 SQLite 카탈로그를 만든다. 인터넷은 패키지 설치에만 필요하다.

```bat
python -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install -r pickmenu\requirements-runtime.txt
python -X utf8 -c "import sqlite3; from pathlib import Path; p=Path('pickmenu/local'); p.mkdir(exist_ok=True); db=sqlite3.connect(p/'submission-sample.sqlite3'); db.executescript('CREATE TABLE IF NOT EXISTS catalog(id TEXT PRIMARY KEY, data TEXT);' + Path('cloudflare/samples/catalog.sql').read_text(encoding='utf-8')); db.close()"
set "PICKMENU_CATALOG_PATH=%CD%\pickmenu\local\submission-sample.sqlite3"
set "PICKMENU_ENV=development"
set "PICKMENU_REQUIRE_LOGIN=0"
set "PICKMENU_LLM_URL="
pickmenu\start.cmd --port 8766
```

[로컬 화면](http://127.0.0.1:8766/)에서 조건 추천을 확인한다. 별도 CMD에서 아래 명령으로 추천 JSON을 확인할 수 있다. 가상 메뉴 이름은 두부덮밥, 김치찌개, 들기름막국수다.

```bat
curl.exe -sS -H "Content-Type: application/json" -d "{}" http://127.0.0.1:8766/api/recommend
```

실제 데이터로 실행하려면 팀에서 접근을 허가한 카탈로그를 `PICKMENU_CATALOG_PATH`에 지정한다. 가게 세부 추천에는 권한 있는 PostgreSQL 참고자료와 운영 데이터가 필요하다. 변수는 [.env.example](.env.example), 데이터 생성법은 [전처리 안내](pickmenu/README.md#데이터-준비와-갱신)에 있다. CMD 예시는 환경변수를 직접 설정한다.

### Cloudflare Worker와 D1을 로컬에서 확인

Node.js, Python 3.12 이상, Wrangler 및 Python Workers용 패키지가 필요하다. [배포 문서 1절](docs/CLOUDFLARE_DEPLOYMENT.md#1-준비한-번)에 따라 VM·WSL·CI의 Linux 환경에서 `scripts/vendor.sh`를 실행해 `python_modules/`를 준비한다. 아래는 기존 운영 환경과 분리한 로컬 검사 명령이다.

```bat
cd cloudflare
npm ci
copy .dev.vars.example .dev.vars
echo PICKMENU_AI_PROVIDER=off>>.dev.vars
npm run build
npx wrangler d1 migrations apply DB --local
npx wrangler d1 execute DB --local --file samples\catalog.sql
npm run dev
```

[로컬 Worker](http://127.0.0.1:8787/)에서 둘러보기를 선택하거나 `GET /api/catalog`에서 샘플을 확인한다. 로컬 회원 기능을 시험하려면 `.dev.vars.example`의 안내로 새 개발 키를 만든다. 스테이징·운영 절차와 라이브 모델의 검증 기록은 [배포 문서](docs/CLOUDFLARE_DEPLOYMENT.md)와 [이전 보고서](docs/MIGRATION_REPORT.md)에 있다.

### 검사

아래 명령은 저장소 루트에서 시작한다. 단위 테스트는 AI·지도 키 없이 실행할 수 있다. 원본 데이터가 필요한 검사는 환경에 따라 건너뛴다.

```bat
set "PICKMENU_CATALOG_PATH="
python -m pip install -r pickmenu\requirements-runtime.txt -r pickmenu\requirements-preprocess.txt ruff mypy
cd pickmenu
python -X utf8 -m unittest discover -s tests
python -m ruff check .
python -m mypy raw.py drive_data.py prepare.py refresh.py recommend.py server.py tests
node --check web\app.js
node --check web\admin.js
cd ..\cloudflare
npm test
npm run build
```

## 2. 기술 스택 및 구성도

```mermaid
flowchart LR
    Browser["브라우저 · HTML/CSS/JavaScript"] -->|"운영 · 동일 출처 API"| Worker["Cloudflare Python Workers · Static Assets"]
    Worker --> D1["Cloudflare D1"]
    Worker --> AI["Cloudflare Workers AI"]
    Worker --> Maps["네이버 클라우드 Maps"]
    Browser -->|"기존 데모"| VM["Ubuntu VM · Python HTTP API"]
    VM --> DB["SQLite 카탈로그 · PostgreSQL 참고자료"]
    VM --> Ollama["Windows GPU · Ollama"]
    VM --> Maps
    Inputs["제공 리뷰 · 팀 정제 자료 · 공공 영양 자료"] --> Prep["Python 감사·정제·집계"]
    Prep --> DB
    DB -->|"검증된 자료 이관"| D1
```

| 경로 | 내용 |
| --- | --- |
| [pickmenu/web/](pickmenu/web/) | 프론트엔드 및 관리자 화면 원본 |
| [pickmenu/server.py](pickmenu/server.py), [pickmenu/recommend.py](pickmenu/recommend.py), [pickmenu/menu_reco.py](pickmenu/menu_reco.py) | VM 백엔드, 조건 필터와 추천 점수, 메뉴·가게 연결 |
| [pickmenu-share/](pickmenu-share/) | 초기 공유 데모용 Sites Worker와 내보내기 코드 |
| [cloudflare/](cloudflare/) | Cloudflare 백엔드, D1 마이그레이션 및 배포·비용·평가 도구 |
| [cloudflare/migrations/](cloudflare/migrations/) | D1 SQL 스키마 |
| [pickmenu/prepare.py](pickmenu/prepare.py), [pickmenu/auth.py](pickmenu/auth.py), [pickmenu/admin.py](pickmenu/admin.py) | SQLite 카탈로그·계정·관리자 DB 생성 스키마 |
| [pickmenu/import_reference.py](pickmenu/import_reference.py), [deploy/sql/](deploy/sql/) | PostgreSQL 참고자료 및 프랜차이즈 영양 스키마 |
| [pickmenu/raw.py](pickmenu/raw.py), [pickmenu/drive_data.py](pickmenu/drive_data.py), [pickmenu/prepare.py](pickmenu/prepare.py), [pickmenu/geocode_stores.py](pickmenu/geocode_stores.py) | 리뷰 CSV 및 Drive/Sheets 내보내기 파일 검사·정제·집계, 매장 좌표 수집 |
| [cloudflare/scripts/export_d1.py](cloudflare/scripts/export_d1.py), [cloudflare/scripts/export_reviews.py](cloudflare/scripts/export_reviews.py) | D1 이관용 데이터 변환 및 내보내기 |

세부 구조는 [architecture.md](docs/architecture.md), 운영 기능은 [관리자 문서](docs/admin.md)에서 확인할 수 있다.

## 3. 사용한 외부 API

| API | 사용처 및 인증 |
| --- | --- |
| 네이버 클라우드 Maps Geocoding | 주소를 좌표로 변환. 서버에서 `PICKMENU_NAVER_CLIENT_ID`와 `PICKMENU_NAVER_CLIENT_SECRET` 사용. 웹에는 매장 위치 지도와 길찾기 링크 제공 |
| Cloudflare Workers AI | Worker의 `AI` 바인딩에서 조건 추출 및 한마디 생성 |
| Ollama `/api/chat` | 기존 VM 구성에서 Windows GPU 모델을 호출. 개발환경의 `PICKMENU_LLM_URL`과 모델명 필요 |
| 식약처 공개 영양·레시피 데이터 | Open API 및 내려받은 표를 적재하는 사전 처리에 사용. 실시간 추천은 적재한 자료를 조회 |

## 4. AI 모델과 개발 작업

| 환경 | 모델 및 용도 |
| --- | --- |
| 기존 VM + Ollama | Qwen3-8B 기반 `pickmenu-llm:8b` 및 QLoRA 2차 `pickmenu-llm:8b-ft2-q4`. `v1`·`v2` 프롬프트와 서버에서 검사하는 JSON 조건 |
| Cloudflare Workers AI | `@cf/qwen/qwen3.8-27b` + `v1-plus`로 추천 조건 추출, `@cf/google/gemma-4-26b-a4b-it`으로 가게 AI 한마디 생성. 운영 설정은 [wrangler.jsonc](cloudflare/wrangler.jsonc) |

[AI 변경 및 작업 기록](docs/ai-work.md)에 Claude·Codex 작업의 확인 근거와 Cloudflare용으로 추가하거나 수정한 파일을 적었다. 실제 프롬프트는 [pickmenu/llm.py](pickmenu/llm.py), VM 학습·모델 설정은 [pickmenu/training/](pickmenu/training/)에서 확인할 수 있다.

## 5. 데이터 출처

- 순천향대 제공 배달 리뷰 중 수원 4개 구의 2026년 7~9월 자료, 팀의 매장 기준정보·메뉴 정규화·리뷰 평가 분류·재주문 및 매장 메뉴 집계 자료를 사용했다.
- 식약처 공개 영양성분·레시피 자료와 일부 프랜차이즈 공식 영양 표를 비교·연결했다.
- [데이터 인벤토리](pickmenu/DATA.md), [PostgreSQL 참고자료](docs/reference-database.md), [영양 연결 근거](docs/nutrition-links-20261123.md)에 원천별 가공·검증 내역이 있다.
- 제출 샘플은 [가상 메뉴 3개](cloudflare/samples/catalog.sql)다. 리뷰 원문, 회원·로그 DB, 실제 키, 생성 카탈로그, 전체 학습데이터 및 모델 가중치는 별도 관리한다. `.gitignore` 및 GitHub의 저장소 점검이 실제 설정과 데이터 파일의 유입을 막는 데 쓰인다.

## 6. 한계 및 미완성 기능

- 샘플은 화면·카탈로그·조건 추천을 확인하는 용도다. 실제 가게 목록, 거리, 리뷰 원문, AI 응답, 회원 이관에는 권한 있는 데이터와 별도 설정이 필요하다.
- 서비스의 리뷰 근거는 수원과 제공 기간에 한정된다. 메뉴 영양값은 매장 실측치 대신 공개 자료와 연결한 참고값을 포함한다. 알레르기 및 교차접촉 정보에는 확인되지 않은 항목이 있다.
- 추천 가중치는 합성 선택 조합으로 민감도를 비교했다. 실제 이용자를 통한 추가 검증이 남아 있다. AI는 응답 시간 초과, 사용량 한도, 출력 검사에 따라 일부 문장을 생략한다. 평가 수치는 사용한 표본의 결과다.
- 이전 보고서에는 Cloudflare 운영 이관과 스테이징 모델 평가가 기록돼 있다. GitHub Actions를 통한 배포는 해당 보고서에 미시험으로 기록돼 있다. 이번 제출 갱신에는 운영 배포가 포함되지 않는다.

관련 문서 [변경 이력](CHANGELOG.md) · [VM·Worker 배포 관리](docs/releases.md) · [Cloudflare 이전 결과](docs/MIGRATION_REPORT.md)
