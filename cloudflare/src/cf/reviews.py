"""매장 상세의 실제 리뷰: 이 매장에서 이 메뉴를 주문한 리뷰 원문을 긍정·아쉬움으로 나눠 보여 준다(로그인 회원만).

원문은 D1 review_text(작성자 없음, 연락처는 내보낼 때 가림). 대상 리뷰는 매장 목록의 리뷰 수와 같은 집합
(menu_review_pack에서 이 메뉴·이 매장)이다. 최근 리뷰부터 PAGE개씩 넘긴다.
"""

import re
from typing import Any

from . import data
from .d1 import DB

PAGE = 5
KINDS = {"positive": ("긍정",), "negative": ("부정", "혼합")}
STORE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
IN_CHUNK = 90


async def store_reviews(db: DB, menu_id: str, store_id: str, kind: str, offset: int) -> dict[str, Any]:
    ids = await data.store_review_ids(db, menu_id, store_id)
    rows: list[tuple[Any, ...]] = []
    for start in range(0, len(ids), IN_CHUNK):
        chunk = ids[start:start + IN_CHUNK]
        rows.extend(await db.rows(
            f"SELECT review_id, sentiment, rating, day, platform, text FROM review_text "
            f"WHERE review_id IN ({','.join('?' * len(chunk))})", *chunk))
    counts = {"positive": 0, "mixed": 0, "negative": 0, "neutral": 0, "other": 0}
    names = {"긍정": "positive", "혼합": "mixed", "부정": "negative", "중립": "neutral"}
    for row in rows:
        counts[names.get(str(row[1] or ""), "other")] += 1
    picked = [row for row in rows if row[1] in KINDS[kind]]
    picked.sort(key=lambda row: (str(row[3] or ""), str(row[0])), reverse=True)
    page = picked[offset:offset + PAGE]
    return {
        "kind": kind, "total": len(picked), "counts": counts, "linked": len(ids), "offset": offset,
        "next": offset + PAGE if offset + PAGE < len(picked) else None,
        "reviews": [{"text": row[5], "sentiment": row[1], "rating": row[2], "date": row[3],
                     "platform": row[4]} for row in page],
    }
