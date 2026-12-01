"""가져온 D1 데이터 검증: export_d1.py의 manifest.json 검증값과 D1 조회 결과를 비교한다.

  python -X utf8 scripts/verify_d1.py export/<시각>/manifest.json --env staging      # 원격 D1
  python -X utf8 scripts/verify_d1.py export/<시각>/manifest.json --local            # 로컬 D1
  python -X utf8 scripts/verify_d1.py export/reviews-<시각>/manifest.json --env staging  # 실제 리뷰(export_reviews.py)

회원·운영 표는 INSERT OR IGNORE로 넣으므로 D1 쪽이 같거나 많으면(이전 후 새로 생긴 행) 통과로 본다.
카탈로그·참고자료는 정확히 같아야 한다.
"""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
EXACT = {"catalog", "menu_review", "ref_rows", "review_text"}


def query(sql: str, env: str | None, local: bool) -> list[list[Any]]:
    wrangler = shutil.which("npx") or "npx"
    command = [wrangler, "wrangler", "d1", "execute", "DB", "--json", "--command", sql]
    command += ["--local"] if local else ["--remote"]
    if not local and (ROOT / "wrangler.deploy.jsonc").exists():  # 실제 D1 ID를 채운 로컬 설정(scripts/deploy_config.py)
        command += ["--config", "wrangler.deploy.jsonc"]
    if env:
        command += ["--env", env]
    output = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True).stdout
    results = json.loads(output)[0]["results"]
    return [list(row.values()) for row in results]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--env")
    parser.add_argument("--local", action="store_true")
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    failed = False
    for name, sql in manifest["metric_sql"].items():
        expected = manifest["metrics"][name]
        actual = query(sql, args.env, args.local)
        if name in EXACT:
            ok = actual == expected
        else:
            ok = len(actual) == len(expected) and all(a[0] >= e[0] for a, e in zip(actual, expected, strict=True))
        print(f"{'OK ' if ok else 'BAD'} {name}: 기대 {expected} / D1 {actual}")
        failed |= not ok
    if "data_version" not in manifest:  # export_reviews.py 결과에는 data_version이 없다
        sys.exit(1 if failed else 0)
    version = query("SELECT value FROM app_meta WHERE key='data_version'", args.env, args.local)
    if version != [[manifest["data_version"]]]:
        print(f"BAD data_version: 기대 {manifest['data_version']} / D1 {version}")
        failed = True
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
