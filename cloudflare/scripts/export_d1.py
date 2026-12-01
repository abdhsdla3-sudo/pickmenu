"""기존 데이터 → Cloudflare D1 가져오기용 SQL 파일 만들기(원본은 읽기만 한다).

데이터가 있는 곳(현재 Ubuntu VM)에서 실행한다. 결과는 export/<시각>/ 아래에 생긴다.

  python3 -X utf8 export_d1.py --catalog ~/pickmenu-releases/v1.14.6/catalog.sqlite3 \
      --users ~/.local/share/pickmenu/users.sqlite3 --admin ~/.local/share/pickmenu/admin.sqlite3 \
      --coords ~/.local/share/pickmenu/store-coords.csv --reference-dsn service=pickmenu --out export

파일(순서대로 적용):
  10_catalog.sql    카탈로그(catalog)·메뉴-리뷰 근거(menu_review_pack, 메뉴별 JSON 묶음): 먼저 지우고 다시 넣는다(읽기 전용 자료, 반복 실행 안전)
  20_reference.sql  참고자료(ref_rows): PostgreSQL 조회 결과를 JSON으로(타입 보존), 지우고 다시 넣는다
  30_users.sql      회원·세션: INSERT OR IGNORE(같은 id는 건너뜀 → 중복 없음). 암호문·해시 그대로
  40_admin.sql      운영 기록: INSERT OR IGNORE. --skip-chats면 대화 검수 기록(14일 보관분)을 뺀다
  90_meta.sql       data_version
  manifest.json     표별 행 수·검증값(verify_d1.py가 D1과 비교)

생성한 SQL은 같은 마이그레이션으로 만든 임시 SQLite에 먼저 적용해 문법과 행 수를 확인한다.
개인정보: 회원 아이디는 HMAC, 프로필은 암호문 그대로다. 결과 폴더는 Git에 올리지 않는다(.gitignore).
"""

import argparse
import csv
import hashlib
import json
import os
import sqlite3
import time
from collections.abc import Iterable, Iterator
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "migrations"
MAX_STATEMENT = 90_000  # D1 한 문장 100KB(바이트) 제한보다 작게
PACK_BYTES = 60_000  # 메뉴-리뷰 묶음 한 조각(한 문장에 들어가도록)

USER_TABLES = (("users", "id,username,password_hash,profile,username_masked,nickname_masked,created_at"),
               ("sessions", "token_hash,user_id,expires_at"))
ADMIN_TABLES = (("admins", "user_id,label,granted_at"), ("events", "id,at,kind,visitor,detail"),
                ("past_requests", "day,home,recommend,chat,stores"),
                ("ai_calls", "id,at,purpose,model,ms,prompt_tokens,output_tokens,status,error"),
                ("chats", "id,at,messages,ai_output,conditions,clarified,menus,status,note,reviewed_at,reviewer"),
                ("feedback", "id,at,kind,message,context,status,note,updated_at,updated_by"),
                ("menu_overrides", "menu_id,hidden,display_name,note,updated_at,updated_by"),
                ("audit", "id,at,actor,action,target,before,after"))

# 참고자료 조회(서버 코드 menu_reco.load_from_db / menu_stores.load_* 와 같은 SQL)
REFERENCE_QUERIES: dict[str, tuple[str, bool]] = {  # kind → (SQL, 딕셔너리 행인지)
    "batch": ("SELECT batch_id FROM pickmenu_data.active_dataset LIMIT 1", False),
    "menus": ("""SELECT integrated_store_id, store_name, district, column_name, upper_food, detail_food, display_name,
                 rating_display, rating, review_count, few_reviews, disappointing_reviews,
                 repeat_ratio, store_repeat_ratio, recommendation_score, spiciness, broth, balance_score,
                 protein_score, rice_included, portion_g
                 FROM pickmenu_data.current_menu_scores""", True),
    "columns": ("""SELECT column_name, display_name, is_meal, is_side, eligible, meat_preferred,
                   data->>'선호음식군' AS groups, data->>'국물' AS broth, data->>'맵기' AS spiciness
                   FROM pickmenu_data.current_food_columns""", True),
    "groups": ("SELECT group_name, visible FROM pickmenu_data.current_preference_groups ORDER BY row_number", True),
    "pairs": ("SELECT group_name, column_name FROM pickmenu_data.current_preference_candidates", True),
    "names_scores": ("SELECT integrated_store_id, store_name FROM pickmenu_data.current_menu_scores", False),
    "names_review": ("SELECT integrated_store_id, store_name FROM pickmenu_data.current_store_id_review", False),
    "names_survey": ("SELECT store_id, store_name FROM pickmenu_data.current_survey_stores", False),
    "facts": ("""SELECT integrated_store_id, review_count, positive, store_repeat_ratio, repeat_sample_count,
                 quantity_review FROM pickmenu_data.current_menu_scores""", False),
    "summaries": ("""SELECT integrated_store_id, detail_food, review_count, few_reviews, positive, mixed, negative,
                     disappointing_reviews, repeat_ratio, repeat_sample_count, quantity_review
                     FROM pickmenu_data.current_menu_scores""", False),
    "nutrition": ("SELECT * FROM pickmenu_franchise.public_store_nutrition", True),
}


def literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, bytes):
        return "X'" + value.hex() + "'"
    return "'" + str(value).replace("'", "''") + "'"


def jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {key: jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    return value


def inserts(table: str, columns: str, rows: Iterable[tuple[Any, ...]], verb: str = "INSERT") -> Iterator[str]:
    """여러 행 INSERT 문(한 문장 MAX_STATEMENT 이하)."""
    head = f"{verb} INTO {table} ({columns}) VALUES "
    chunk: list[str] = []
    size = len(head.encode("utf-8"))
    for row in rows:
        values = "(" + ",".join(literal(value) for value in row) + ")"
        length = len(values.encode("utf-8")) + 1  # D1 한도는 UTF-8 바이트 기준
        if chunk and size + length > MAX_STATEMENT:
            yield head + ",".join(chunk) + ";"
            chunk, size = [], len(head.encode("utf-8"))
        chunk.append(values)
        size += length
    if chunk:
        yield head + ",".join(chunk) + ";"


def read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.expanduser().resolve().as_uri() + "?mode=ro", uri=True)


def catalog_sql(path: Path) -> list[str]:
    with closing(read_only(path)) as db:
        catalog = db.execute("SELECT id, data FROM catalog ORDER BY id").fetchall()
        # trace JOIN review USING(review_id): menu_stores.store_rows와 같은 행 집합
        joined = db.execute("""SELECT trace.menu_id, trace.review_id, trace.store_id, review.district
                               FROM trace JOIN review USING(review_id)
                               ORDER BY trace.menu_id, trace.review_id""").fetchall()
    return ["DELETE FROM catalog;", "DELETE FROM menu_review_pack;",
            *inserts("catalog", "id,data", catalog),
            *inserts("menu_review_pack", "menu_id,part,data", pack_rows(joined))]


def pack_rows(joined: list[tuple[Any, ...]]) -> Iterator[tuple[str, int, str]]:
    """메뉴별 [[review_id, store_id, district], ...] JSON 조각(조각당 PACK_BYTES 이하, 메뉴·리뷰 순)."""
    by_menu: dict[str, list[list[Any]]] = {}
    for menu_id, review_id, store_id, district in joined:
        by_menu.setdefault(menu_id, []).append([review_id, store_id, district])
    for menu_id, triples in by_menu.items():
        part, size = 0, 2
        chunk: list[list[Any]] = []
        for triple in triples:
            length = len(json.dumps(triple, ensure_ascii=False).encode("utf-8")) + 1
            if chunk and size + length > PACK_BYTES:
                yield menu_id, part, json.dumps(chunk, ensure_ascii=False, separators=(",", ":"))
                part, chunk, size = part + 1, [], 2
            chunk.append(triple)
            size += length
        yield menu_id, part, json.dumps(chunk, ensure_ascii=False, separators=(",", ":"))


def reference_rows(dsn: str, coords: Path | None) -> dict[str, list[Any]]:
    grouped: dict[str, list[Any]] = {}
    if dsn:
        import psycopg
        from psycopg.rows import dict_row, tuple_row

        with psycopg.connect(dsn, connect_timeout=5) as db:
            db.read_only = True
            for kind, (sql, as_dict) in REFERENCE_QUERIES.items():
                with db.cursor(row_factory=dict_row if as_dict else tuple_row) as cursor:
                    rows: list[Any] = list(cursor.execute(sql).fetchall())
                if kind == "batch":
                    grouped[kind] = [rows[0][0]] if rows else []
                else:
                    grouped[kind] = [jsonable(row) for row in rows]
    if coords is not None:
        with coords.expanduser().open(encoding="utf-8-sig", newline="") as handle:
            grouped["coords"] = [{key: row.get(key) for key in
                                  ("store_id", "latitude", "longitude", "status", "road_address", "address_used")}
                                 for row in csv.DictReader(handle)]
    return grouped


def reference_sql(grouped: dict[str, list[Any]]) -> list[str]:
    statements = []
    for kind, rows in grouped.items():
        statements.append(f"DELETE FROM ref_rows WHERE kind={literal(kind)};")
        statements.extend(inserts("ref_rows", "kind,seq,data",
                                  ((kind, seq, json.dumps(row, ensure_ascii=False)) for seq, row in enumerate(rows))))
    return statements


def table_sql(path: Path, tables: tuple[tuple[str, str], ...], skip: set[str]) -> list[str]:
    statements: list[str] = []
    with closing(read_only(path)) as db:
        present = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, columns in tables:
            if table in skip or table not in present:
                continue
            available = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            wanted = [column for column in columns.split(",") if column in available]
            rows = db.execute(f"SELECT {','.join(wanted)} FROM {table}").fetchall()
            statements.extend(inserts(table, ",".join(wanted), rows, "INSERT OR IGNORE"))
    return statements


METRICS = {
    "catalog": "SELECT count(*), coalesce(sum(length(data)),0) FROM catalog",
    "menu_review": ("SELECT count(*), count(DISTINCT menu_review_pack.menu_id), "
                    "count(DISTINCT json_extract(value, '$[1]')) FROM menu_review_pack, json_each(menu_review_pack.data)"),
    "ref_rows": "SELECT kind, count(*), coalesce(sum(length(data)),0) FROM ref_rows GROUP BY kind ORDER BY kind",
    "users": "SELECT count(*), coalesce(max(id),0), coalesce(sum(length(password_hash)),0) FROM users",
    "sessions": "SELECT count(*) FROM sessions",
    "admins": "SELECT count(*) FROM admins",
    "events": "SELECT count(*), coalesce(max(id),0) FROM events",
    "chats": "SELECT count(*) FROM chats",
    "feedback": "SELECT count(*) FROM feedback",
    "ai_calls": "SELECT count(*) FROM ai_calls",
    "menu_overrides": "SELECT count(*) FROM menu_overrides",
    "audit": "SELECT count(*) FROM audit",
    "past_requests": "SELECT count(*) FROM past_requests",
}


def metrics(db: sqlite3.Connection) -> dict[str, Any]:
    return {name: [list(row) for row in db.execute(sql).fetchall()] for name, sql in METRICS.items()}


def check(files: list[Path]) -> dict[str, Any]:
    """빈 SQLite에 마이그레이션과 생성 SQL을 적용해 문법·제약을 확인하고 검증값을 계산한다."""
    with closing(sqlite3.connect(":memory:")) as db:
        for migration in sorted(MIGRATIONS.glob("*.sql")):
            db.executescript(migration.read_text(encoding="utf-8"))
        for path in files:
            db.executescript(path.read_text(encoding="utf-8"))
        # 두 번 적용해도 행 수가 같아야 한다(중복 없음).
        first = metrics(db)
        for path in files:
            db.executescript(path.read_text(encoding="utf-8"))
        second = metrics(db)
        if first != second:
            raise SystemExit("같은 파일을 두 번 적용했을 때 행 수가 달라요(중복 위험).")
        return first


def write(path: Path, statements: list[str]) -> Path:
    path.write_text("\n".join(statements) + "\n", encoding="utf-8")
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--users", type=Path)
    parser.add_argument("--admin", type=Path)
    parser.add_argument("--coords", type=Path)
    parser.add_argument("--reference-dsn", default="")
    parser.add_argument("--skip-chats", action="store_true", help="대화 검수 기록(사용자 대화 원문)을 옮기지 않는다")
    parser.add_argument("--out", type=Path, default=ROOT / "export")
    args = parser.parse_args()
    os.umask(0o077)  # 회원 해시·암호문이 들어가므로 실행한 계정만 읽게 한다.
    out = args.out / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, mode=0o700)
    files = []
    if args.catalog:
        files.append(write(out / "10_catalog.sql", catalog_sql(args.catalog)))
    if args.reference_dsn or args.coords:
        files.append(write(out / "20_reference.sql", reference_sql(reference_rows(args.reference_dsn, args.coords))))
    if args.users:
        files.append(write(out / "30_users.sql", table_sql(args.users, USER_TABLES, set())))
    if args.admin:
        files.append(write(out / "40_admin.sql",
                           table_sql(args.admin, ADMIN_TABLES, {"chats"} if args.skip_chats else set())))
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.read_bytes())
    version = time.strftime("%Y%m%d%H%M%S") + "-" + digest.hexdigest()[:12]
    files.append(write(out / "90_meta.sql", [
        f"INSERT OR REPLACE INTO app_meta (key,value) VALUES ('data_version',{literal(version)});"]))
    expected = check(files)
    manifest = {"data_version": version, "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "files": {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files},
                "metrics": expected, "metric_sql": METRICS}
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    for path in files:
        print(f"{path.name}: {path.stat().st_size / 1e6:.1f} MB")
    print(json.dumps(expected, ensure_ascii=False))
    print(f"완료: {out}")


if __name__ == "__main__":
    main()
