# 픽메뉴 개발 규칙

- `main`을 원격 기준으로 사용한다. 시작 전 `git status`, `git fetch origin`과 최신 태그를 확인하고 사용자 작업을 보존한다.
- 프론트엔드 원본은 `pickmenu/web/`에 둔다. `pickmenu-share/`는 Sites에서 화면을 제공하고 메뉴 API를 연결한다. 화면 변경 후 필요한 공유 산출물을 `export.py`로 다시 생성한다.
- 메뉴와 매장은 `standard_menu_id`로 연결한다. 매장 API와 LLM은 별도 경계에서 개발한다. 브라우저는 사이트의 동일 출처 API를 호출한다. 연결 방향, 배포 순서와 환경 설정은 `docs/architecture.md`에 유지한다.
- 원본 리뷰, 개인 식별자, DB, 모델 가중치, 생성된 카탈로그, 인증 정보와 비밀 설정은 GitHub에 커밋하지 않는다. 기존 공개 사이트에는 배포에 필요한 공개 집계만 전달한다.
- 응답과 문서는 한국어로 작성한다. 코드 식별자는 원문을 사용한다. Windows 실행 안내는 CMD 기준으로 쓴다. 파일은 UTF-8을 사용한다.
- 관련 테스트, 린트, 타입 검사, 빌드를 실행한다. 정상 반영할 업데이트마다 `VERSION`과 `CHANGELOG.md`를 함께 갱신하고, 검증한 커밋을 push한 뒤 그 커밋에 버전 태그와 GitHub Release를 만든다. 배포가 필요한 업데이트는 호스팅 상태도 확인한다. 자세한 절차는 `docs/releases.md`를 따른다.
- Cloudflare 구성은 `cloudflare/`에 둔다. 기존 `pickmenu/` 모듈이 원본이며 `cloudflare/scripts/build.py`가 복사한다(복사본은 커밋하지 않는다). 기존 모듈을 바꾸면 `pickmenu/tests`와 `cloudflare/tests`를 함께 실행한다. Cloudflare 유료 플랜·리소스 생성·운영 D1 데이터 변경·운영 배포·도메인 변경은 승인 후 진행하고, `.dev.vars`·`cloudflare/export/`·실제 리소스 ID와 키는 커밋하지 않는다. 절차는 `docs/CLOUDFLARE_DEPLOYMENT.md`를 따른다.
