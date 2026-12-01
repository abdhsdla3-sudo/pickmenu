# Cloudflare 배포·운영·되돌리기

픽메뉴 Worker(`cloudflare/`)를 스테이징과 운영에 배포하는 절차다. 설계는 [MIGRATION_PLAN.md](MIGRATION_PLAN.md), 비용은 [COST_ESTIMATION.md](COST_ESTIMATION.md)를 본다. Windows 명령은 CMD 기준이다. **⚠ 승인** 표시가 붙은 단계는 비용·운영 데이터·운영 배포가 걸려 있으므로 담당자 승인 후 실행한다.

## 0. 구성 요약

| 항목 | 값 |
| --- | --- |
| Worker | `pickmenu-staging`(스테이징), `pickmenu`(운영), 로컬은 `wrangler dev --local` |
| 설정 | `cloudflare/wrangler.jsonc`(환경별 vars, D1, AI, Rate Limit, Cron) |
| D1 | `pickmenu-staging`, `pickmenu-prod`(스키마: `cloudflare/migrations/`) |
| 비밀값 | `PICKMENU_ACCOUNT_KEYS`(필수), `PICKMENU_NAVER_CLIENT_ID`, `PICKMENU_NAVER_CLIENT_SECRET`, `PICKMENU_API_TOKEN`(선택) |
| 헬스체크 | `GET /healthz` → `ok`, `version`, `data_version`, `catalog_menus`, `db`, `account_keys`, `ai_provider`(비밀값 없음) |
| 예약 작업 | 매일 18:17 UTC(03:17 KST) 만료 세션·지난 기록·캐시 정리 |

## 1. 준비(한 번)

```bat
cd /d pickmenu-dev\cloudflare
npm ci
python -m pip install -r ..\pickmenu\requirements-runtime.txt
```

Pyodide용 패키지(`cryptography`)는 Windows에서 받을 수 없다. Linux(VM·WSL) 또는 GitHub Actions에서 받는다.

```sh
cd pickmenu-dev/cloudflare
bash scripts/vendor.sh          # python_modules/ 생성(약 8MB). Windows로 옮길 때는 폴더째 복사
```

로컬 확인:

```bat
copy .dev.vars.example .dev.vars
rem .dev.vars의 PICKMENU_ACCOUNT_KEYS에 개발용 새 키를 넣는다(파일 안 안내 명령 참고)
npx wrangler d1 migrations apply DB --local
npm run dev
```

## 2. Cloudflare 계정 연결 ⚠ 승인

1. `npx wrangler login` — 브라우저에서 담당자가 직접 로그인·권한 승인을 한다.
2. **Workers Paid($5/월) 활성화** — Python Worker의 추천 계산은 무료 플랜 CPU 한도(요청당 10ms)를 넘는다. 대시보드 → Workers & Pages → Plans에서 담당자가 결제한다.
3. `npx wrangler whoami`로 계정을 확인한다.

## 3. D1 만들기·스키마 적용 ⚠ 승인(리소스 생성)

```bat
npx wrangler d1 create pickmenu-staging
npx wrangler d1 create pickmenu-prod
```

출력된 `database_id`는 Git에 올리지 않는 `cloudflare\.d1-ids.json`에 적는다(GitHub 저장소가 공개이므로 `wrangler.jsonc`는 자리표시자 그대로 둔다). 실제 ID를 임의로 만들지 않는다.

```json
{"staging": "<스테이징 database_id>", "production": "<운영 database_id>"}
```

```bat
python -X utf8 scripts\deploy_config.py
```

이 명령이 자리표시자를 채운 `wrangler.deploy.jsonc`(Git 제외)를 만든다. 이후 원격 명령(`d1 migrations`, `d1 execute`, `deploy`)에는 모두 `--config wrangler.deploy.jsonc`를 붙인다(`verify_d1.py`는 자동으로 붙인다). GitHub Actions는 저장소 Variables `D1_STAGING_ID`, `D1_PRODUCTION_ID`로 같은 치환을 한다.

```bat
npx wrangler d1 migrations apply DB --config wrangler.deploy.jsonc --env staging --remote
npx wrangler d1 migrations apply DB --config wrangler.deploy.jsonc --env production --remote
```

## 4. 비밀값 등록

스테이징은 **새 키**를 쓴다(실제 회원 데이터를 넣지 않는다).

```bat
python -c "import json,secrets;from cryptography.fernet import Fernet;print(json.dumps({'encryption':Fernet.generate_key().decode(),'lookup':secrets.token_hex(32)}))" | npx wrangler secret put PICKMENU_ACCOUNT_KEYS --env staging
npx wrangler secret put PICKMENU_NAVER_CLIENT_ID --env staging
npx wrangler secret put PICKMENU_NAVER_CLIENT_SECRET --env staging
```

운영은 **기존 VM의 `account-keys.json`을 그대로** 넣어야 기존 회원이 로그인할 수 있다 ⚠ 승인. VM에서 파일을 화면에 출력하지 말고 파이프로 넘긴다.

```bat
ssh pickmenu-vm "cat ~/.config/pickmenu/account-keys.json" | npx wrangler secret put PICKMENU_ACCOUNT_KEYS --config wrangler.deploy.jsonc --env production
ssh pickmenu-vm "sed -n 1p ~/.config/pickmenu/naver-maps.key | tr -d '\r\n'" | npx wrangler secret put PICKMENU_NAVER_CLIENT_ID --config wrangler.deploy.jsonc --env production
ssh pickmenu-vm "sed -n 2p ~/.config/pickmenu/naver-maps.key | tr -d '\r\n'" | npx wrangler secret put PICKMENU_NAVER_CLIENT_SECRET --config wrangler.deploy.jsonc --env production
```

키 파일 경로가 다르면 VM의 systemd 설정(`PICKMENU_ACCOUNT_KEY_PATH`, `PICKMENU_NAVER_MAPS_KEY`)에서 확인한다. 값이 화면·파일에 남지 않도록 파이프로만 넘긴다. `wrangler secret list --env production`으로 이름만 확인할 수 있다(값은 보이지 않는다).

## 5. 데이터 내보내기(VM)

원본을 먼저 백업한다(읽기 전용 복사, 서비스는 그대로 둔다).

```sh
STAMP=$(date +%Y%m%d-%H%M)
mkdir -m 700 -p ~/pickmenu-backup/$STAMP
# VM에는 sqlite3 명령이 없어 파이썬 백업 API를 쓴다(읽기 전용으로 열어 서비스에 영향 없음)
for f in users admin; do python3 -c "import sqlite3,sys;s=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True);d=sqlite3.connect(sys.argv[2]);s.backup(d)" ~/.local/share/pickmenu/$f.sqlite3 ~/pickmenu-backup/$STAMP/$f.sqlite3; done
cp ~/.config/pickmenu/account-keys.json ~/pickmenu-backup/$STAMP/
cp ~/pickmenu-releases/v1.14.6/catalog.sqlite3 ~/.local/share/pickmenu/store-coords.csv ~/pickmenu-backup/$STAMP/
pg_dump service=pickmenu -Fc -f ~/pickmenu-backup/$STAMP/reference.dump
```

내보내기(같은 저장소 버전을 VM에 받아 둔 상태에서):

```sh
cd pickmenu-dev/cloudflare
python3 -X utf8 scripts/export_d1.py --catalog ~/pickmenu-releases/v1.14.6/catalog.sqlite3 \
  --coords ~/.local/share/pickmenu/store-coords.csv --reference-dsn service=pickmenu --out export
# 운영 이전 때만(⚠ 승인): 회원·운영 기록도 내보낸다. 대화 원문을 옮기지 않으려면 --skip-chats
python3 -X utf8 scripts/export_d1.py --catalog ... --coords ... --reference-dsn service=pickmenu \
  --users ~/.local/share/pickmenu/users.sqlite3 --admin ~/.local/share/pickmenu/admin.sqlite3 --skip-chats --out export
```

결과 폴더(`export/<시각>/`, 권한 700)는 Git에 올리지 않는다. PC로 옮길 때는 `scp -r`로 받고, 가져오기가 끝나면 PC와 VM의 복사본을 지운다(원본 백업은 남긴다).

## 6. 데이터 가져오기·검증

순서대로 적용한다. 스테이징에는 `10`, `20`, `90`만 넣는다.

```bat
set OUT=export\20261201-040005
npx wrangler d1 execute DB --config wrangler.deploy.jsonc --env staging --remote --file %OUT%\10_catalog.sql
npx wrangler d1 execute DB --config wrangler.deploy.jsonc --env staging --remote --file %OUT%\20_reference.sql
npx wrangler d1 execute DB --config wrangler.deploy.jsonc --env staging --remote --file %OUT%\90_meta.sql
python -X utf8 scripts\verify_d1.py %OUT%\manifest.json --env staging
```

운영 ⚠ 승인(실제 회원 데이터 업로드): 가져오기 직전에 Time Travel 시점을 기록한다.

```bat
npx wrangler d1 time-travel info pickmenu-prod
npx wrangler d1 execute DB --config wrangler.deploy.jsonc --env production --remote --file %OUT%\10_catalog.sql
npx wrangler d1 execute DB --config wrangler.deploy.jsonc --env production --remote --file %OUT%\20_reference.sql
npx wrangler d1 execute DB --config wrangler.deploy.jsonc --env production --remote --file %OUT%\30_users.sql
npx wrangler d1 execute DB --config wrangler.deploy.jsonc --env production --remote --file %OUT%\40_admin.sql
npx wrangler d1 execute DB --config wrangler.deploy.jsonc --env production --remote --file %OUT%\90_meta.sql
python -X utf8 scripts\verify_d1.py %OUT%\manifest.json --env production
```

### 매장 상세의 실제 리뷰(review_text)

리뷰 원문은 VM이 아니라 원본 자료가 있는 PC(`픽메뉴_통합자료_20261115`)에서 만든다. 작성자·사업자번호·주소·주문 정보는 넣지 않고, 본문 속 전화번호·이메일은 가린다. 결과 폴더는 Git에 올리지 않는다.

```bat
python -X utf8 scripts\export_reviews.py --reviews "<통합자료>_매장과리뷰_수원시_전체리뷰.csv" --labels "<통합자료>_감성분류\최종라벨.csv" --out export
npx wrangler d1 migrations apply DB --config wrangler.deploy.jsonc --env staging --remote
npx wrangler d1 execute DB --config wrangler.deploy.jsonc --env staging --remote --yes --file exporteviews-<시각>_review_text.sql
python -X utf8 scriptserify_d1.py exporteviews-<시각>\manifest.json --env staging
```

운영은 `--env production`으로 같은 순서를 따른다 ⚠ 승인(운영 D1 변경). 카탈로그를 다시 만들어도 리뷰 ID가 같으면 다시 넣을 필요가 없다.

`verify_d1.py`는 카탈로그·참고자료가 정확히 같고 회원·운영 표가 같거나 많으면 통과다. 같은 파일을 두 번 적용해도 중복이 생기지 않는다(카탈로그·참고자료는 지우고 다시 넣고, 회원·운영 기록은 `INSERT OR IGNORE`).

데이터 갱신(카탈로그·참고자료만 바뀐 경우): 5단계를 `--users`/`--admin` 없이 다시 실행하고 `10`, `20`, `90`만 적용한다. Worker는 2분 안에 `data_version`이 바뀐 것을 보고 다시 읽는다.

## 7. 스테이징 배포·시험

```bat
python -X utf8 scripts\build.py --check-vendor
npx wrangler deploy --config wrangler.deploy.jsonc --env staging
python -X utf8 scripts\smoke_test.py https://pickmenu-staging.<계정 하위 도메인>.workers.dev
python -X utf8 scripts\smoke_test.py https://pickmenu-staging.<계정 하위 도메인>.workers.dev --ai
```

AI 품질 평가(Workers AI 호출, 추론 끔 기준 한 문장 ≈ 25~35 Neurons):

```bat
python -X utf8 scripts\eval_chat.py https://pickmenu-staging.<계정 하위 도메인>.workers.dev --only SIT,ROL --limit 35 --catalog <catalog.sqlite3 경로>
```

결과가 기대에 못 미치면 `wrangler.jsonc`의 `PICKMENU_AI_MODEL`(예: `@cf/openai/gpt-oss-120b`, `@cf/google/gemma-4-26b-a4b-it`)이나 `PICKMENU_AI_REASONING`(기본 `off`: qwen3.8·gemma-4는 `enable_thinking: false`로 생각 단계를 끈다. 켜면 응답이 10초 이상 걸린다)을 바꿔 다시 배포·평가한다. 스테이징 하루 AI 상한은 1,500 Neurons이므로 평가 날에는 `PICKMENU_AI_DAILY_NEURONS`를 잠시 올린다.

## 8. 운영 배포 ⚠ 승인

```bat
npx wrangler deploy --config wrangler.deploy.jsonc --env production
python -X utf8 scripts\smoke_test.py https://pickmenu.<계정 하위 도메인>.workers.dev
```

관리자 권한(기존 관리자는 `40_admin.sql`로 옮겨진다. 새로 줄 때):

```bat
set PICKMENU_ACCOUNT_KEYS_FILE=%USERPROFILE%\pickmenu-secrets\account-keys.json
python -X utf8 scripts\admin_d1.py grant 아이디 --env production
python -X utf8 scripts\admin_d1.py list --env production
```

기존 VM 데모는 운영 Worker를 충분히 확인할 때까지 끄지 않는다. 기존 도메인·DNS는 바꾸지 않는다. 사용자 지정 도메인 연결은 별도 승인 후 대시보드(Workers → Settings → Domains & Routes)에서 한다.

GitHub Actions로 배포할 때: 저장소 Secrets `CLOUDFLARE_API_TOKEN`(Workers Scripts·D1·Workers AI 편집 권한만), `CLOUDFLARE_ACCOUNT_ID`를 넣고 Actions → Cloudflare deploy → Run workflow에서 환경을 고른다. `production` Environment에는 필수 승인자를 지정한다.

## 9. 되돌리기

| 대상 | 방법 |
| --- | --- |
| Worker 코드·설정 | `npx wrangler versions list --env production` → `npx wrangler rollback <버전 ID> --env production -m "사유"` |
| D1 데이터 | `npx wrangler d1 time-travel restore pickmenu-prod --timestamp=<가져오기 전 시각>`(또는 `--bookmark`) |
| 카탈로그만 | 이전 `export/<시각>/10_catalog.sql`, `90_meta.sql` 재적용 |
| 서비스 전체 | 사용자에게 기존 VM 데모 주소를 안내(병행 운영 중에는 VM이 그대로 동작) |
| AI만 끄기 | `PICKMENU_AI_PROVIDER`를 `off`로 바꿔 배포(추천·회원 기능은 그대로) |

## 10. 운영 확인

- `GET /healthz`: 버전·데이터 버전. 외부 상태 확인 서비스에 등록할 수 있다.
- 관리자 화면 → 사용 현황의 `ai_usage`(일별 호출·토큰·Neurons·추정 USD), AI 호출 기록(모델·시간·상태, 입력 원문 없음).
- `npx wrangler tail --env production`: 실시간 로그(메서드·경로 묶음·상태·ms만 남긴다).
- Cloudflare 대시보드 → AI → Workers AI → 사용량, Workers → 관측(Observability).
- 비용 상한: `PICKMENU_AI_DAILY_NEURONS`(UTC 하루), `PICKMENU_AI_MONTHLY_USD`(무료량 초과 월 비용), `PICKMENU_AI_USER_DAILY`. 넘으면 AI 대화만 503 안내를 보내고 선택지 추천은 계속된다. Cloudflare 대시보드의 결제 알림(Billing → Notifications)도 함께 설정한다.
