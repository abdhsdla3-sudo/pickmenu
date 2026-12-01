-- 매장 상세의 실제 리뷰(로그인 회원만 조회). scripts/export_reviews.py가 원본 리뷰 CSV와 감성 라벨에서 만든다.
-- 작성자 표기는 넣지 않고, 본문 속 전화번호·이메일은 내보낼 때 가린다. review_id는 menu_review_pack의 리뷰 ID와 같다.
CREATE TABLE IF NOT EXISTS review_text (
    review_id TEXT PRIMARY KEY,
    sentiment TEXT NOT NULL DEFAULT '',  -- 긍정·혼합·부정·중립(감성분류 최종라벨의 전체감성), 없으면 빈칸
    rating INTEGER,                      -- 원본 별점(1~5), 결측이면 NULL
    day TEXT,                            -- 작성일(YYYY-MM-DD, 한국시간)
    platform TEXT,                       -- BAEMIN·CPEATS·YOGIYO·NAVER 등
    text TEXT NOT NULL
) WITHOUT ROWID;
