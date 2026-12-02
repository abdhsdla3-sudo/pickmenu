"""가게 추천이유 AI 한마디(`comment_mood`) 평가 — 배포한 Worker 또는 로컬 모델(VM)로 같은 표본을 잰다.

지표는 기존 `pickmenu/eval/store_mood_eval.py`(1.8.3)와 같다: 최종 통과율(서버 검사를 통과해 화면에 보인 비율),
고유 문장 비율, '따뜻' 비율, 프롬프트 예시 복사 수, 자주 쓴 낱말. 원본 리뷰는 읽지 않는다.

1) Worker(스테이징): 카탈로그에서 가게 10곳 이상인 대표 음식을 seed로 골라 실제 `/api/recommend/stores`를 부른다.
   시험 계정을 하나 만든다(스테이징에서만). 화면과 같이 그 음식의 메뉴 ID(최대 30개)를 보낸다.

  python -X utf8 scripts/eval_mood.py https://pickmenu-staging.<계정>.workers.dev --db <D1 sqlite> --out <폴더>

2) 같은 가게 목록을 다른 모델로(VM의 파인튜닝 모델 등): 1)이 남긴 batches.jsonl을 로컬 `llm.store_comments`에 넣는다.

  PICKMENU_LLM_URL=http://127.0.0.1:11435 python -X utf8 scripts/eval_mood.py --replay <batches.jsonl> --out <폴더>

결과: <out>/batches.jsonl(가게 목록·한마디), <out>/summary.json
"""

import argparse
import json
import random
import re
import secrets
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PICKMENU = HERE.parents[1] / "pickmenu"
sys.path[:0] = [str(HERE), str(PICKMENU)]

STORES = 10
MEMBERS = 30


def pick_foods(db_path: str, count: int, seed: int) -> list[tuple[str, list[str]]]:
    families: dict[str, list[str]] = defaultdict(list)
    stores: dict[str, int] = defaultdict(int)
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as db:
        for value, in db.execute("SELECT data FROM catalog ORDER BY id"):
            menu = json.loads(value)
            if menu.get("side"):
                continue
            name = menu["components"][0]
            families[name].append(menu["standard_menu_id"])
            stores[name] = max(stores[name], (menu["regions"].get("수원시") or {}).get("stores", 0))
    names = sorted(name for name in families if stores[name] >= STORES)
    random.Random(seed).shuffle(names)
    return [(name, families[name][:MEMBERS]) for name in names[:count]]


def remote(base: str, foods: list[tuple[str, list[str]]], gap: float) -> list[dict[str, Any]]:
    from smoke_test import Client

    client = Client(base)
    status, body, _ = client.call("POST", "/api/auth/signup", {"username": "mood_" + secrets.token_hex(4),
                                                                "password": secrets.token_urlsafe(12), "profile": {}})
    if status != 201:
        sys.exit(f"시험 계정을 만들지 못했어요: {status} {body}")
    batches = []
    for number, (food, ids) in enumerate(foods, 1):
        started = time.monotonic()
        status, body, _ = client.call("POST", "/api/recommend/stores", {"menu_ids": ids, "district": ""}, timeout=120)
        seconds = round(time.monotonic() - started, 1)
        rows = body.get("stores", [])[:STORES] if status == 200 and isinstance(body, dict) else []
        moods = [row.get("comment_mood") or "" for row in rows]
        print(f"[{number}/{len(foods)}] {food} {status} 가게 {len(rows)} 통과 {sum(map(bool, moods))} ({seconds}s)")
        batches.append({"food": food, "status": status, "seconds": seconds, "district": "", "stores": rows,
                        "moods": moods})
        time.sleep(gap)
    return batches


def replay(path: Path) -> list[dict[str, Any]]:
    import llm

    batches = []
    for line in path.read_text(encoding="utf-8").splitlines():
        batch = json.loads(line)
        if not batch["stores"]:
            continue
        keep = ("comment", "comment_facts", "comment_mood")
        result = {"district": batch["district"],
                  "stores": [{k: v for k, v in row.items() if k not in keep} for row in batch["stores"]]}
        started = time.monotonic()
        llm.store_comments(result)
        seconds = round(time.monotonic() - started, 1)
        moods = [row.get("comment_mood") or "" for row in result["stores"]]
        print(f"{batch['food']} 통과 {sum(map(bool, moods))}/{len(moods)} ({seconds}s)")
        batches.append({**batch, "seconds": seconds, "stores": result["stores"], "moods": moods})
    return batches


def summarize(batches: list[dict[str, Any]]) -> dict[str, Any]:
    import llm

    total = sum(len(b["moods"]) for b in batches)
    moods = [m for b in batches for m in b["moods"] if m]
    words = Counter(word for mood in moods for word in re.findall(r"[가-힣]{2,}", mood))
    seconds = sorted(b["seconds"] for b in batches if b["moods"])
    return {
        "foods": len(batches), "stores": total, "passed": len(moods),
        "pass_rate": round(100 * len(moods) / max(total, 1), 1),
        "unique_rate": round(100 * len(set(moods)) / max(len(moods), 1), 1),
        "warm_rate": round(100 * sum("따뜻" in mood for mood in moods) / max(len(moods), 1), 1),
        "example_copies": sum(mood in llm.MOOD_EXAMPLES for mood in moods),
        "length_avg": round(sum(map(len, moods)) / max(len(moods), 1), 1),
        "seconds_median": seconds[len(seconds) // 2] if seconds else None,
        "top_words": words.most_common(12),
        "samples": moods[:30],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("base", nargs="?", default="")
    parser.add_argument("--db", default="", help="카탈로그가 든 D1 sqlite(음식 고르기)")
    parser.add_argument("--replay", type=Path, help="batches.jsonl을 로컬 모델로 다시 잰다")
    parser.add_argument("--foods", type=int, default=15)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--gap", type=float, default=2.0)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.replay:
        batches = replay(args.replay)
    elif args.base and args.db:
        batches = remote(args.base, pick_foods(args.db, args.foods, args.seed), args.gap)
    else:
        parser.error("base와 --db, 또는 --replay가 필요해요")
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "batches.jsonl").open("w", encoding="utf-8") as handle:
        for batch in batches:
            handle.write(json.dumps(batch, ensure_ascii=False) + "\n")
    summary = summarize(batches)
    (args.out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "samples"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
