-- 메뉴-리뷰 근거를 메뉴별 JSON 묶음으로 바꾼다(0001의 menu_review 대체).
-- 이유: 행 단위(약 15만 행)는 D1 무료 플랜의 하루 쓰기 한도(10만 행)를 넘고, 가게·근거 조회마다 수천 행을 읽는다.
-- 묶음은 메뉴당 1행(크면 여러 조각, 조각당 60KB 이하) → 약 8천 행. 집계 결과는 같다(cf/data.py).
-- data: [[review_id, store_id, district], ...] (메뉴 안에서 review_id 순)
CREATE TABLE IF NOT EXISTS menu_review_pack (
    menu_id TEXT NOT NULL, part INTEGER NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY (menu_id, part)
) WITHOUT ROWID;
DROP INDEX IF EXISTS menu_review_district;
DROP TABLE IF EXISTS menu_review;
