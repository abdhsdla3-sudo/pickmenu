"""매장 상세의 실제 리뷰(review_text) → D1 가져오기용 SQL 만들기(원본은 읽기만 한다).

원본 리뷰 CSV(01_수원시_전체리뷰.csv)와 감성분류 최종라벨(최종라벨.csv)이 있는 곳에서 실행한다.

  python -X utf8 scripts\\export_reviews.py --reviews <01_수원시_전체리뷰.csv> --labels <최종라벨.csv> --out export

만드는 파일(export/reviews-<시각>/):
  25_review_text.sql  review_text를 지우고 다시 넣는다(반복 실행 안전)
  manifest.json       행 수·검증값(verify_d1.py가 D1과 비교)

개인정보: 작성자(reviewer)·사업자번호·주소·주문 정보는 넣지 않는다. 본문 속 전화번호·이메일은 가린다.
본문이 빈 리뷰는 넣지 않는다. 결과 폴더는 Git에 올리지 않는다(.gitignore).
"""

import argparse
import csv
import hashlib
import json
import re
import sqlite3
import sys
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from export_d1 import MIGRATIONS, inserts, write

COLUMNS = "review_id,sentiment,rating,day,platform,text"
MAX_TEXT = 1000
PHONE = re.compile(r"(?<!\d)(?:0\d{1,2}|1\d{3})[-.\s]?\d{3,4}[-.\s]?\d{4}(?!\d)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
METRIC_SQL = {"review_text": "SELECT count(*), coalesce(sum(length(text)), 0), "
                              "sum(sentiment='긍정'), sum(sentiment IN ('부정','혼합')) FROM review_text"}

csv.field_size_limit(10_000_000)


def mask(text: str) -> str:
    """본문 속 연락처를 가린다(전화번호·이메일)."""
    return EMAIL.sub("(이메일 가림)", PHONE.sub("(연락처 가림)", text))


def read_labels(path: Path) -> dict[str, str]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return {row["리뷰ID"]: row["전체감성"].strip() for row in csv.DictReader(handle)}


def rating(value: str) -> int | None:
    value = value.strip()
    if not value.isdigit():
        return None
    number = int(value)
    return number if 1 <= number <= 5 else None


def review_rows(reviews: Path, labels: dict[str, str]) -> Iterator[tuple[Any, ...]]:
    seen: set[str] = set()
    with reviews.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            review_id, text = row["review_row_id"].strip(), " ".join(row["content"].split())
            if not review_id or not text or review_id in seen:
                continue
            seen.add(review_id)
            yield (review_id, labels.get(review_id, ""), rating(row["rating"]), row["created_at_KST"][:10] or None,
                   row["platform"].strip() or None, mask(text)[:MAX_TEXT])


def check(path: Path) -> list[list[Any]]:
    """빈 SQLite에 마이그레이션과 SQL을 두 번 적용해 문법·중복을 확인하고 검증값을 계산한다."""
    with closing(sqlite3.connect(":memory:")) as db:
        for migration in sorted(MIGRATIONS.glob("*.sql")):
            db.executescript(migration.read_text(encoding="utf-8"))
        db.executescript(path.read_text(encoding="utf-8"))
        first = [list(row) for row in db.execute(METRIC_SQL["review_text"])]
        db.executescript(path.read_text(encoding="utf-8"))
        if first != [list(row) for row in db.execute(METRIC_SQL["review_text"])]:
            raise SystemExit("같은 파일을 두 번 적용했을 때 행 수가 달라요(중복 위험).")
        return first


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--reviews", type=Path, required=True)
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1] / "export")
    args = parser.parse_args()
    out = args.out / ("reviews-" + time.strftime("%Y%m%d-%H%M%S"))
    out.mkdir(parents=True)
    path = write(out / "25_review_text.sql",
                 ["DELETE FROM review_text;",
                  *inserts("review_text", COLUMNS, review_rows(args.reviews, read_labels(args.labels)))])
    metrics = check(path)
    manifest = {"created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "files": {path.name: hashlib.sha256(path.read_bytes()).hexdigest()},
                "metrics": {"review_text": metrics}, "metric_sql": METRIC_SQL}
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{path.name}: {path.stat().st_size / 1e6:.1f} MB · {json.dumps(metrics, ensure_ascii=False)}")
    print(f"완료: {out}")


if __name__ == "__main__":
    main()
