"""배포한 Worker의 AI 대화 추천 품질 평가(기존 회귀 시험 문장과 채점 규칙을 그대로 쓴다).

`pickmenu/eval/story_regression.jsonl`의 문장을 실제 `/api/chat`으로 보내고, 응답의 조건·추천 메뉴를
`story_regression.judge`로 채점한다. 시험 계정을 하나 만들어 쓴다(스테이징에서만 실행 권장).
Workers AI를 실제로 부르므로 비용이 든다: 기본 모델로 1문장 ≈ 100 Neurons(무료량 하루 10,000).
대화 제한(분당 8회)에 맞춰 문장 사이를 기다린다. 사용자별 하루 한도(기본 40)를 넘지 않게 --limit을 둔다.

  python -X utf8 scripts/eval_chat.py https://pickmenu-staging.<계정>.workers.dev --only SIT,ROL --limit 35 \
      --catalog <catalog.sqlite3 경로>
결과: 통과율과 틀린 문장 목록, --out 폴더의 결과.jsonl
"""

import argparse
import json
import os
import random
import secrets
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PICKMENU = HERE.parents[1] / "pickmenu"
sys.path[:0] = [str(HERE), str(PICKMENU), str(PICKMENU / "eval")]

from smoke_test import Client


def load_foods(catalog: str) -> dict[str, set[str]]:
    if not catalog:
        print("카탈로그 없이 채점한다(음식군 이름 비교 일부가 엄격해진다).")
        return {}
    os.environ["PICKMENU_CATALOG_PATH"] = catalog
    import server

    return server.foods(server.prepared_menus())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("base")
    parser.add_argument("--only", default="SIT,ROL", help="id 앞부분(쉼표로 여럿)")
    parser.add_argument("--limit", type=int, default=35)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--gap", type=float, default=8.0, help="문장 사이 대기(초)")
    parser.add_argument("--catalog", default="")
    parser.add_argument("--out", type=Path, default=Path("eval-out"))
    args = parser.parse_args()

    import story_regression as sr

    foods = load_foods(args.catalog)
    cases = [json.loads(line) for line in (PICKMENU / "eval" / "story_regression.jsonl").read_text(encoding="utf-8")
             .splitlines() if line.strip()]
    if prefixes := tuple(p for p in args.only.split(",") if p):
        cases = [case for case in cases if case["id"].startswith(prefixes)]
    random.Random(args.seed).shuffle(cases)
    cases = cases[:args.limit]

    client = Client(args.base)
    status, body, _ = client.call("POST", "/api/auth/signup", {"username": "eval_" + secrets.token_hex(4),
                                                                "password": secrets.token_urlsafe(12), "profile": {}})
    if status != 201:
        sys.exit(f"시험 계정을 만들지 못했어요: {status} {body}")

    records: list[dict[str, Any]] = []
    for number, case in enumerate(cases, 1):
        profile = {**sr.DEFAULT, "district": "", **case["profile"]}
        started = time.monotonic()
        status, body, _ = client.call("POST", "/api/chat", {"messages": case["messages"], "profile": profile},
                                      timeout=120)
        seconds = time.monotonic() - started
        if status == 200 and isinstance(body, dict) and "conditions" in body:
            got = {k: v for k, v in body["conditions"].items() if k in sr.KEYS and v}
            families = [f["name"] for f in (body.get("result") or {}).get("families", [])[:5]]
            wrong = sr.judge(case, got, families, foods)
        elif status == 200 and isinstance(body, dict) and "clarify" in body:
            got, families, wrong = {}, [], ["되물음(조건 부족 판단)"]
        else:
            got, families, wrong = {}, [], [f"오류({status} {str(body)[:80]})"]
        records.append({"id": case["id"], "messages": case["messages"], "expect": case["expect"], "conditions": got,
                        "families": families, "wrong": wrong, "sec": round(seconds, 1)})
        print(f"[{number}/{len(cases)}] {case['id']} {'PASS' if not wrong else 'FAIL ' + '; '.join(wrong)[:120]}"
              f" ({seconds:.1f}s)")
        if number < len(cases):
            time.sleep(max(0.0, args.gap - seconds))
    client.call("POST", "/api/auth/logout", {})

    passed = sum(1 for r in records if not r["wrong"])
    args.out.mkdir(parents=True, exist_ok=True)
    with open(args.out / "결과.jsonl", "w", encoding="utf-8") as handle:
        handle.writelines(json.dumps(record, ensure_ascii=False) + "\n" for record in records)
    average = sum(r["sec"] for r in records) / max(1, len(records))
    print(f"\n통과 {passed}/{len(records)} ({passed / max(1, len(records)):.0%}) · 평균 응답 {average:.1f}s · "
          f"결과 {args.out / '결과.jsonl'}")


if __name__ == "__main__":
    main()
