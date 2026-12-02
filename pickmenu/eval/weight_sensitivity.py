"""선택지 추천 점수 가중치 근거 실험(점수 코드는 바꾸지 않고 읽기만 한다).

추천점수 = 100 × (영양 0.40 + 취향 0.30 + 리뷰 근거 0.10 + 리뷰 만족도 0.12 + 단골 주문 0.08) − 감점
이 가중치를 다른 값으로 바꿨을 때 결과(대표 메뉴 5개)가 얼마나 달라지고, 각 요소를 얼마나 얻고 잃는지 잰다.

방법
  1. 선택지 화면에서 고를 수 있는 22,140조합(식단 4 × 영양 목표 3 × 맵기 3 × 국물 3 × 지역 5 ×
     (선호 음식군 없음+20 또는 이번 식사 음식군 20))을 실제 `recommend_relaxed`로 한 번씩 돌린다.
  2. 그때 후보 메뉴마다 점수 다섯 요소(0~1, 자료 없는 값은 화면과 같이 후보 중앙값)와 감점을 기록한다.
  3. 기록한 요소로 여러 가중치 묶음의 점수를 다시 계산해 화면과 같은 정렬·대표 메뉴 묶기로 상위 5개를 만든다.
     현재 가중치로 다시 계산한 결과가 실제 결과와 모든 조합에서 같은지 먼저 확인한다(재계산 검증).

입력은 카탈로그와 참고자료가 든 D1 형식 SQLite(로컬 `wrangler dev` 상태 파일, 운영 D1과 같은 행)다.

  pickmenu\\.venv\\Scripts\\python.exe -X utf8 eval\\weight_sensitivity.py --db <D1 sqlite> --out <결과 폴더>

결과: <out>/summary.json, <out>/report.md. 사용자 만족을 직접 잰 실험이 아니다(사용자 평가 자료 없음).
"""

import argparse
import itertools
import json
import math
import os
import random
import sqlite3
import sys
import time
from multiprocessing import Pool
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import menu_reco  # noqa: E402
import recommend as reco  # noqa: E402

FACTORS = ("nutrition", "preference", "evidence", "satisfaction", "reorder")
LABELS = {"nutrition": "영양", "preference": "취향", "evidence": "리뷰 근거", "satisfaction": "만족도",
          "reorder": "단골 주문"}
CURRENT = tuple(reco.WEIGHTS[name] for name in FACTORS)
DIETS = ("general", "vegetarian", "vegan", "meat")
TOP = 5


def normalize(values: tuple[float, ...]) -> tuple[float, ...]:
    total = sum(values)
    return tuple(round(v / total, 4) for v in values)


def weight_sets(random_count: int, seed: int) -> dict[str, tuple[float, ...]]:
    sets: dict[str, tuple[float, ...]] = {"현재(1.6.0~)": CURRENT, "이전(1.5.x)": (0.50, 0.35, 0.15, 0.0, 0.0),
                                          "모두 같게": (0.2,) * 5}
    for i, name in enumerate(FACTORS):
        sets[f"{LABELS[name]} 빼기"] = normalize(tuple(0.0 if j == i else w for j, w in enumerate(CURRENT)))
        sets[f"{LABELS[name]}만"] = tuple(1.0 if j == i else 0.0 for j in range(5))
        for delta in (-0.10, -0.05, 0.05, 0.10):
            target = CURRENT[i] + delta
            if target < 0:
                continue
            rest = 1 - CURRENT[i]
            # 나머지 요소는 지금 비율을 지키며 합이 1이 되게 줄이거나 늘린다.
            sets[f"{LABELS[name]} {delta:+.2f}"] = tuple(
                round(target if j == i else w * (1 - target) / rest, 4) for j, w in enumerate(CURRENT))
    rng = random.Random(seed)
    for k in range(random_count):
        draw = [rng.expovariate(1.0) for _ in FACTORS]  # Dirichlet(1,...,1): 가능한 가중치 전체에서 고르게
        sets[f"무작위 {k + 1:03d}"] = normalize(tuple(draw))
    return sets


class Recorder:
    """WEIGHTS 값 대신 넣어, 곱해지는 요소 값(0~1)을 기록하고 원래 가중치를 곱한 값을 돌려준다."""

    def __init__(self, weight: float, sink: list[float]) -> None:
        self.weight, self.sink = weight, sink

    def __mul__(self, other: float) -> float:
        self.sink.append(float(other))
        return self.weight * other

    __rmul__ = __mul__


_menus: list[dict[str, Any]] = []
_cats: list[str] = []
_order: dict[str, int] = {}
_sets: list[tuple[float, ...]] = []
_records: list[float] = []
_calls: list[tuple[list[float], list[dict[str, Any]], list[dict[str, Any]]]] = []


def load(db_path: str) -> list[dict[str, Any]]:
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as db:
        catalog = [json.loads(v) for v, in db.execute("SELECT data FROM catalog ORDER BY id")]
        grouped: dict[str, list[Any]] = {}
        for kind, data in db.execute("SELECT kind, data FROM ref_rows ORDER BY kind, seq"):
            grouped.setdefault(kind, []).append(json.loads(data))
    reference = menu_reco.build_data(str(grouped["batch"][0]), grouped["menus"], grouped["columns"],
                                     grouped["groups"], grouped["pairs"])
    return reco.apply_reference(catalog, reco.reference_tags(reference.columns, reference.menus))


def init(db_path: str, sets: list[tuple[float, ...]]) -> None:
    global _menus, _cats, _order, _sets
    _menus = load(db_path)
    _cats = sorted({menu["category"] for menu in _menus})
    _order = {menu["standard_menu_id"]: i for i, menu in enumerate(_menus)}
    _sets = sets
    reco.WEIGHTS = {name: Recorder(w, _records) for name, w in zip(FACTORS, CURRENT)}  # type: ignore[misc]
    original = reco.families

    def capture(ranked: list[dict[str, Any]], *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        result = original(ranked, *args, **kwargs)
        _calls.append((_records[:], list(ranked), result))
        _records.clear()
        return result

    reco.families = capture  # type: ignore[assignment]


def combos(cats: list[str]) -> list[dict[str, str]]:
    result = []
    for diet, goal, spice, soup, district in itertools.product(DIETS, ("balance", "protein", "light"),
                                                               ("", "mild", "hot"), ("", "yes", "no"),
                                                               ("", "권선구", "영통구", "장안구", "팔달구")):
        base = {"diet": diet, "goal": goal, "spice": spice, "soup": soup, "district": district}
        result += [{**base, "category": pref, "meal_category": ""} for pref in ["", *cats]]
        result += [{**base, "category": meal, "meal_category": meal} for meal in cats]  # 화면과 같이 둘 다 채운다
    return result


def rank(cands: list[tuple[Any, ...]], weights: tuple[float, ...]) -> list[int]:
    """화면과 같은 정렬(선호 음식군 밖 → 점수 → 영양 자료 없음 → 리뷰 수 → ID)로 대표 메뉴 상위 5개의 후보 번호."""
    best: dict[str, tuple[Any, ...]] = {}
    for i, (parts, penalty, outside, no_nutrition, reviews, menu_id, family) in enumerate(cands):
        score = round(max(0.0, 100 * sum(w * p for w, p in zip(weights, parts)) - penalty), 3)
        key = (outside, -score, no_nutrition, -reviews, menu_id, i)
        if family not in best or key < best[family]:
            best[family] = key
    return [key[-1] for key in sorted(best.values())[:TOP]]


def run(conditions: dict[str, str]) -> dict[str, Any] | None:
    _calls.clear()
    profile = reco.Profile.parse(conditions, _cats)
    result, _used = reco.recommend_relaxed(_menus, profile, [])
    if not result["families"]:
        return None
    records, ranked = next((r, k) for r, k, f in _calls if f is result["families"])
    pre_sort = sorted(ranked, key=lambda m: _order[m["standard_menu_id"]])
    assert len(records) == 5 * len(pre_sort)
    parts_by_id = {m["standard_menu_id"]: tuple(records[5 * i:5 * i + 5]) for i, m in enumerate(pre_sort)}
    cands = []
    for menu in ranked:
        reasons = menu["reasons"]
        outside = any(r.startswith("선호 음식군 밖이라") for r in reasons)
        penalty = (reco.UNKNOWN_TASTE_PENALTY * any(r.startswith("국물 정보를 확인할 수 없어") for r in reasons)
                   + (reco.OUTSIDE_PREFERRED_PENALTY if outside else 0))
        cands.append((parts_by_id[menu["standard_menu_id"]], penalty, outside,
                      reasons[1].startswith("참고 영양값 없음"), menu["evidence"]["reviews"],
                      menu["standard_menu_id"], menu["components"][0]))
    actual = [f["name"] for f in result["families"][:TOP]]
    preferred = conditions["category"]
    tops = []
    for weights in _sets:
        picked = rank(cands, weights)
        tops.append({
            "families": [cands[i][6] for i in picked],
            "parts": [sum(cands[i][0][k] for i in picked) / len(picked) for k in range(5)],
            "in_pref": (sum(1 for i in picked if not cands[i][2]) / len(picked)) if preferred else None,
            "has_nutrition": sum(1 for i in picked if not cands[i][3]) / len(picked),
        })
    return {"verified": tops[0]["families"] == actual, "candidates": len(cands),
            "families_total": len({c[6] for c in cands}), "tops": tops}


def summarize(names: list[str], sets: list[tuple[float, ...]], results: list[dict[str, Any]]) -> dict[str, Any]:
    base = [r["tops"][0] for r in results]
    rows = {}
    for j, name in enumerate(names):
        tops = [r["tops"][j] for r in results]
        same1 = sum(t["families"][:1] == b["families"][:1] for t, b in zip(tops, base))
        overlap = sum(len(set(t["families"]) & set(b["families"])) / max(1, len(b["families"]))
                      for t, b in zip(tops, base))
        pref = [t["in_pref"] for t in tops if t["in_pref"] is not None]
        rows[name] = {
            "weights": dict(zip(FACTORS, sets[j])),
            "top1_same": same1 / len(tops), "top5_overlap": overlap / len(tops),
            "parts": {f: sum(t["parts"][k] for t in tops) / len(tops) for k, f in enumerate(FACTORS)},
            "in_pref": sum(pref) / len(pref) if pref else None,
            "has_nutrition": sum(t["has_nutrition"] for t in tops) / len(tops),
        }
    return rows


def balance(rows: dict[str, Any]) -> None:
    """요소마다 '그 요소만' 가중치로 얻는 평균을 100, 가장 낮은 묶음의 값을 0으로 본 달성도."""
    for f in FACTORS:
        top = rows[f"{LABELS[f]}만"]["parts"][f]
        low = min(row["parts"][f] for row in rows.values())
        for row in rows.values():
            row.setdefault("achieve", {})[f] = 100 * (row["parts"][f] - low) / (top - low) if top > low else 100.0
    for row in rows.values():
        values = list(row["achieve"].values())
        row["achieve_min"] = min(values)
        row["achieve_geo"] = math.exp(sum(math.log(max(v, 0.1)) for v in values) / len(values))


def dominated_by(rows: dict[str, Any], name: str) -> list[str]:
    mine = rows[name]["parts"]
    return [other for other, row in rows.items() if other != name
            and all(row["parts"][f] >= mine[f] for f in FACTORS)
            and any(row["parts"][f] > mine[f] + 1e-9 for f in FACTORS)]


def report(rows: dict[str, Any], meta: dict[str, Any]) -> str:
    def line(name: str) -> str:
        row = rows[name]
        w = " / ".join(f"{row['weights'][f]:.2f}" for f in FACTORS)
        parts = " | ".join(f"{row['parts'][f]:.3f}" for f in FACTORS)
        pref = f"{row['in_pref'] * 100:.1f}%" if row["in_pref"] is not None else "-"
        return (f"| {name} | {w} | {row['top1_same'] * 100:.1f}% | {row['top5_overlap'] * 100:.1f}% | {parts} | "
                f"{pref} | {row['achieve_min']:.0f} | {row['achieve_geo']:.0f} |")

    head = ("| 가중치 묶음 | 영양/취향/근거/만족/단골 | 1위 같음 | 상위5 겹침 | 영양 | 취향 | 근거 | 만족 | 단골 | "
            "선호군 안 | 최저 달성 | 고른 달성 |\n|---|---|---|---|---|---|---|---|---|---|---|---|")
    fixed = [n for n in rows if not n.startswith("무작위")]
    randoms = sorted((n for n in rows if n.startswith("무작위")), key=lambda n: -rows[n]["achieve_geo"])
    rank_geo = sorted(rows, key=lambda n: -rows[n]["achieve_geo"]).index("현재(1.6.0~)") + 1
    rank_min = sorted(rows, key=lambda n: -rows[n]["achieve_min"]).index("현재(1.6.0~)") + 1
    beaten = dominated_by(rows, "현재(1.6.0~)")
    text = [f"# 가중치 근거 실험 결과 ({meta['date']})", "",
            f"- 조합 {meta['combos']:,}개 중 결과가 있는 {meta['with_result']:,}개, 가중치 묶음 {len(rows)}개.",
            f"- 재계산 검증: 현재 가중치로 다시 계산한 상위 5개가 실제 추천과 같은 조합 "
            f"{meta['verified']:,}/{meta['with_result']:,}.",
            f"- 현재 가중치의 '고른 달성' 순위 {rank_geo}/{len(rows)}, '최저 달성' 순위 {rank_min}/{len(rows)}.",
            f"- 현재 가중치보다 다섯 요소가 모두 같거나 높은 묶음: {', '.join(beaten) if beaten else '없음'}.",
            "", "요소 값은 상위 5개 대표 메뉴의 평균(0~1). 달성도는 요소마다 '그 요소만' 가중치의 평균을 100, "
            "가장 낮은 묶음을 0으로 본 값이다.", "", "## 정한 묶음", "", head, *map(line, fixed),
            "", "## 무작위 묶음(고른 달성 상위 10개)", "", head, *map(line, randoms[:10]), ""]
    return "\n".join(text)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--random", type=int, default=60)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--limit", type=int, default=0, help="시험용: 앞의 조합 N개만")
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    args = parser.parse_args()
    named = weight_sets(args.random, args.seed)
    names, sets = list(named), list(named.values())
    cats = sorted({menu["category"] for menu in load(args.db)})
    todo = combos(cats)
    if args.limit:
        todo = todo[:args.limit]
    start = time.time()
    with Pool(args.workers, initializer=init, initargs=(args.db, sets)) as pool:
        results = [r for r in pool.imap(run, todo, chunksize=20) if r is not None]
    rows = summarize(names, sets, results)
    balance(rows)
    meta = {"date": time.strftime("%Y-%m-%d"), "combos": len(todo), "with_result": len(results),
            "verified": sum(r["verified"] for r in results), "seconds": round(time.time() - start, 1),
            "candidates_avg": sum(r["candidates"] for r in results) / max(1, len(results)),
            "families_avg": sum(r["families_total"] for r in results) / max(1, len(results)),
            "random": args.random, "seed": args.seed}
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "summary.json").write_text(json.dumps({"meta": meta, "rows": rows}, ensure_ascii=False, indent=1),
                                           encoding="utf-8")
    (args.out / "report.md").write_text(report(rows, meta), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False))


if __name__ == "__main__":
    main()
