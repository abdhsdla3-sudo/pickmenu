"""배포용 설정 만들기: wrangler.jsonc의 D1 ID 자리표시자를 로컬 값으로 채운 wrangler.deploy.jsonc를 만든다.

공개 저장소에는 실제 리소스 ID를 넣지 않는다. ID는 Git에서 제외한 .d1-ids.json에 둔다.
  {"staging": "<pickmenu-staging의 database_id>", "production": "<pickmenu-prod의 database_id>"}

  python -X utf8 scripts/deploy_config.py
  npx wrangler deploy --config wrangler.deploy.jsonc --env staging
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLACEHOLDERS = {"staging": "REPLACE_WITH_STAGING_D1_ID", "production": "REPLACE_WITH_PROD_D1_ID"}


def main() -> None:
    ids_file = ROOT / ".d1-ids.json"
    if not ids_file.exists():
        sys.exit(".d1-ids.json이 없어요. `wrangler d1 create` 결과의 database_id를 적어 주세요.")
    ids = json.loads(ids_file.read_text(encoding="utf-8"))
    text = (ROOT / "wrangler.jsonc").read_text(encoding="utf-8")
    filled = []
    for env, placeholder in PLACEHOLDERS.items():
        if value := str(ids.get(env, "")).strip():
            text = text.replace(placeholder, value)
            filled.append(env)
    (ROOT / "wrangler.deploy.jsonc").write_text(text, encoding="utf-8")
    print("wrangler.deploy.jsonc 생성:", ", ".join(filled) or "채운 환경 없음")


if __name__ == "__main__":
    main()
