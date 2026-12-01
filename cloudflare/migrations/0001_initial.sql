-- 픽메뉴 Cloudflare D1 스키마 (v1)
-- 기존 SQLite 3종(users.sqlite3, admin.sqlite3, catalog.sqlite3)과 PostgreSQL 참고자료를 한 D1 DB에 둔다.
-- 회원·운영 테이블은 기존 스키마(auth.SCHEMA, admin.SCHEMA)와 같은 열·인덱스를 쓴다. 기존 데이터의 id를 그대로 옮긴다.

-- ---------- 회원 (auth.py) ----------
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,          -- 'u1:' + HMAC(아이디). 평문 아이디는 저장하지 않는다.
    password_hash TEXT NOT NULL,            -- scrypt$n$r$p$salt$digest
    profile TEXT,                           -- 'enc:v1:' + Fernet 암호문
    username_masked TEXT,
    nickname_masked TEXT,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,            -- sha256(세션 토큰). 토큰 원문은 저장하지 않는다.
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
CREATE VIEW IF NOT EXISTS account_overview AS
    SELECT id, username_masked, nickname_masked, created_at, (profile IS NOT NULL) AS has_profile FROM users;
-- 로그인 실패 잠금(기존: 프로세스 메모리). Worker는 여러 인스턴스가 있어 D1에 둔다.
CREATE TABLE IF NOT EXISTS login_failures (
    owner TEXT PRIMARY KEY,                 -- users.username과 같은 HMAC 값
    count INTEGER NOT NULL,
    since INTEGER NOT NULL
);

-- ---------- 운영 (admin.py) ----------
CREATE TABLE IF NOT EXISTS admins (user_id INTEGER PRIMARY KEY, label TEXT NOT NULL, granted_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, at INTEGER NOT NULL, kind TEXT NOT NULL, visitor TEXT NOT NULL, detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS events_at ON events(at);
CREATE TABLE IF NOT EXISTS past_requests (
    day TEXT PRIMARY KEY NOT NULL, home INTEGER NOT NULL, recommend INTEGER NOT NULL,
    chat INTEGER NOT NULL, stores INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_calls (
    id INTEGER PRIMARY KEY, at INTEGER NOT NULL, purpose TEXT NOT NULL, model TEXT NOT NULL, ms INTEGER NOT NULL,
    prompt_tokens INTEGER, output_tokens INTEGER, status TEXT NOT NULL, error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ai_calls_at ON ai_calls(at);
CREATE TABLE IF NOT EXISTS chats (
    id INTEGER PRIMARY KEY, at INTEGER NOT NULL, messages TEXT NOT NULL, ai_output TEXT, conditions TEXT NOT NULL,
    clarified INTEGER NOT NULL DEFAULT 0, menus TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'unchecked',
    note TEXT NOT NULL DEFAULT '', reviewed_at INTEGER, reviewer TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS chats_at ON chats(at);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY, at INTEGER NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL, context TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new', note TEXT NOT NULL DEFAULT '', updated_at INTEGER, updated_by TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS menu_overrides (
    menu_id TEXT PRIMARY KEY, hidden INTEGER NOT NULL DEFAULT 0, display_name TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '', updated_at INTEGER NOT NULL, updated_by TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, at INTEGER NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT NOT NULL,
    before TEXT NOT NULL DEFAULT '', after TEXT NOT NULL DEFAULT ''
);

-- ---------- 카탈로그 (catalog.sqlite3, 읽기 전용) ----------
CREATE TABLE IF NOT EXISTS catalog (id TEXT PRIMARY KEY, data TEXT) WITHOUT ROWID;
-- trace JOIN review USING(review_id)를 미리 합친 표. menu_stores.store_rows / evidence와 같은 결과를 낸다.
CREATE TABLE IF NOT EXISTS menu_review (
    menu_id TEXT NOT NULL, review_id TEXT NOT NULL, store_id TEXT, district TEXT,
    PRIMARY KEY (menu_id, review_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS menu_review_district ON menu_review(menu_id, district, store_id);

-- ---------- 참고자료 (PostgreSQL pickmenu_data / pickmenu_franchise, 좌표 CSV) ----------
-- 행을 JSON 그대로 둔다(불리언·NULL 등 타입을 PostgreSQL 조회 결과와 같게 유지).
-- kind: menus, columns, groups, pairs, batch, names_scores, names_review, names_survey,
--       facts, summaries, nutrition, coords
CREATE TABLE IF NOT EXISTS ref_rows (
    kind TEXT NOT NULL, seq INTEGER NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY (kind, seq)
) WITHOUT ROWID;

-- ---------- 클라우드 운영(신규) ----------
CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
-- Workers AI 사용량(일별). neurons/usd는 토큰 수와 모델 단가로 추정한 값이다.
CREATE TABLE IF NOT EXISTS ai_usage_daily (
    day TEXT PRIMARY KEY, calls INTEGER NOT NULL DEFAULT 0, prompt_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0, neurons REAL NOT NULL DEFAULT 0, usd REAL NOT NULL DEFAULT 0
);
-- 같은 입력의 AI 응답 재사용(중복 호출 방지). key = sha256(모델·프롬프트·입력)
CREATE TABLE IF NOT EXISTS ai_cache (key TEXT PRIMARY KEY, value TEXT NOT NULL, expires_at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS ai_cache_expiry ON ai_cache(expires_at);
-- 사용자별 일일 AI 요청 수 등 고정 창 카운터
CREATE TABLE IF NOT EXISTS rate_counters (key TEXT PRIMARY KEY, count INTEGER NOT NULL, expires_at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS rate_counters_expiry ON rate_counters(expires_at);
