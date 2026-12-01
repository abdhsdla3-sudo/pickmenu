"""운영(Admin) 기록·조회(D1). 규칙·검증·집계는 기존 admin.py 함수를 그대로 쓴다(개인정보 원칙 동일:
사용 기록에 회원 ID 없음, 대화는 14일 보관, 관리자 권한은 운영자가 직접 부여)."""

import json
import time
from collections import Counter
from typing import Any

import admin

from .d1 import DB, DatabaseError


def now() -> int:
    return int(time.time())


async def is_admin(db: DB, user_id: int | None) -> bool:
    if user_id is None:
        return False
    try:
        return await db.first("SELECT 1 FROM admins WHERE user_id=?", user_id) is not None
    except DatabaseError:
        return False


async def record_event(db: DB, kind: str, visitor: str, detail: str = "") -> None:
    if kind not in admin.EVENT_KINDS:
        return
    try:
        await db.run("INSERT INTO events (at,kind,visitor,detail) VALUES (?,?,?,?)",
                     now(), kind, admin.clip(visitor, 40) or "-", admin.clip(detail, 80))
    except DatabaseError:
        pass


async def record_chat(db: DB, messages: list[str], ai_output: dict[str, Any] | None, conditions: dict[str, Any],
                      menus: list[str], clarified: bool) -> None:
    try:
        await db.batch([
            ("DELETE FROM chats WHERE at < ?", (now() - admin.CHAT_DAYS * 86400,)),
            ("INSERT INTO chats (at,messages,ai_output,conditions,clarified,menus) VALUES (?,?,?,?,?,?)",
             (now(), json.dumps(messages, ensure_ascii=False),
              json.dumps(ai_output, ensure_ascii=False) if ai_output is not None else None,
              json.dumps(conditions, ensure_ascii=False), int(clarified), json.dumps(menus[:8], ensure_ascii=False))),
        ])
    except DatabaseError:
        pass


async def add_feedback(db: DB, payload: Any) -> int:
    kind, message, context = admin.feedback_values(payload)
    result = await db.run("INSERT INTO feedback (at,kind,message,context) VALUES (?,?,?,?)",
                          now(), kind, message, json.dumps(context, ensure_ascii=False))
    return int(result.get("last_row_id") or 0)


async def overrides(db: DB) -> dict[str, dict[str, Any]]:
    try:
        rows = await db.rows("SELECT menu_id,hidden,display_name FROM menu_overrides WHERE hidden=1 OR display_name!=''")
    except DatabaseError:
        return {}
    return {menu_id: {"hidden": bool(hidden), "display_name": name} for menu_id, hidden, name in rows}


async def update_menu(db: DB, menu_id: str, payload: Any, actor: str, original_name: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("입력 형식을 확인해 주세요.")  # noqa: TRY004
    hidden = payload.get("hidden")
    if not isinstance(hidden, bool):
        raise ValueError("숨김 여부를 확인해 주세요.")  # noqa: TRY004
    name = admin.clip(payload.get("display_name"), 60)
    note = admin.clip(payload.get("note"), 200)
    row = await db.first("SELECT hidden,display_name,note FROM menu_overrides WHERE menu_id=?", menu_id)
    before = {"hidden": bool(row[0]), "display_name": row[1], "note": row[2]} if row else \
        {"hidden": False, "display_name": "", "note": ""}
    after = {"hidden": hidden, "display_name": name, "note": note}
    await db.batch([
        ("INSERT OR REPLACE INTO menu_overrides VALUES (?,?,?,?,?,?)", (menu_id, int(hidden), name, note, now(), actor)),
        ("INSERT INTO audit (at,actor,action,target,before,after) VALUES (?,?,?,?,?,?)",
         (now(), actor, "메뉴 수정", f"{menu_id} {original_name}",
          json.dumps(before, ensure_ascii=False), json.dumps(after, ensure_ascii=False))),
    ])
    return after


async def menu_rows(db: DB, menus: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    try:
        saved = {row[0]: row[1:] for row in await db.rows(
            "SELECT menu_id,hidden,display_name,note,updated_at,updated_by FROM menu_overrides")}
    except DatabaseError:
        saved = {}
    return admin.build_menu_rows(menus, query, saved)


async def summary(db: DB, days: int = 14) -> dict[str, Any]:
    days = max(1, min(days, 90))
    current = now()
    start, _ = admin.summary_start(days, current)
    await db.run("DELETE FROM events WHERE at < ?", current - admin.EVENT_DAYS * 86400)
    events = await db.rows("SELECT at,kind,visitor,detail FROM events WHERE at >= ?", start)
    first = await db.first("SELECT MIN(at) FROM events")
    first_seen = {visitor: at for visitor, at in await db.rows(
        "SELECT visitor, MIN(at) FROM events WHERE kind='visit' GROUP BY visitor")}
    past = await db.rows("SELECT day,home,recommend,chat,stores FROM past_requests ORDER BY day")
    calls = await db.rows("SELECT at,purpose,ms,prompt_tokens,output_tokens,status FROM ai_calls WHERE at >= ?", start)
    feedback = Counter(status for status, in await db.rows("SELECT status FROM feedback"))
    reviews = Counter(status for status, in await db.rows("SELECT status FROM chats"))
    result = admin.build_summary(days, current, events, first[0] if first else None, first_seen, past, calls,
                                 feedback, reviews)
    usage = await db.rows("SELECT day,calls,prompt_tokens,output_tokens,neurons,usd FROM ai_usage_daily "
                          "ORDER BY day DESC LIMIT 31")
    result["ai_usage"] = [{"day": d, "calls": c, "prompt_tokens": p, "output_tokens": o,
                           "neurons": round(float(n or 0), 1), "usd": round(float(u or 0), 4)}
                          for d, c, p, o, n, u in usage]
    return result


async def chats(db: DB, status: str = "", limit: int = 50) -> list[dict[str, Any]]:
    await db.run("DELETE FROM chats WHERE at < ?", now() - admin.CHAT_DAYS * 86400)
    sql = f"SELECT {admin.CHAT_COLUMNS} FROM chats"
    args: tuple[Any, ...] = ()
    if status in admin.REVIEW_STATES:
        sql += " WHERE status=?"
        args = (status,)
    rows = await db.rows(sql + " ORDER BY id DESC LIMIT ?", *args, max(1, min(limit, 200)))
    return [admin.chat_row(r) for r in rows]


async def _review(db: DB, table: str, item_id: int, payload: Any, actor: str, states: dict[str, str],
                  invalid: str, missing: str, action: str, target: str, columns: tuple[str, str]) -> None:
    if not isinstance(payload, dict) or payload.get("status") not in states:
        raise ValueError(invalid)
    note = admin.clip(payload.get("note"), 300)
    row = await db.first(f"SELECT status,note FROM {table} WHERE id=?", item_id)
    if row is None:
        raise LookupError(missing)
    at_column, by_column = columns
    await db.batch([
        (f"UPDATE {table} SET status=?,note=?,{at_column}=?,{by_column}=? WHERE id=?",
         (payload["status"], note, now(), actor, item_id)),
        ("INSERT INTO audit (at,actor,action,target,before,after) VALUES (?,?,?,?,?,?)",
         (now(), actor, action, target,
          json.dumps({"status": row[0], "note": row[1]}, ensure_ascii=False),
          json.dumps({"status": payload["status"], "note": note}, ensure_ascii=False))),
    ])


async def review_chat(db: DB, chat_id: int, payload: Any, actor: str) -> None:
    await _review(db, "chats", chat_id, payload, actor, admin.REVIEW_STATES, "검수 결과를 골라 주세요.",
                  "대화를 찾을 수 없어요.", "AI 결과 검수", f"대화 #{chat_id}", ("reviewed_at", "reviewer"))


async def update_feedback(db: DB, feedback_id: int, payload: Any, actor: str) -> None:
    await _review(db, "feedback", feedback_id, payload, actor, admin.FEEDBACK_STATES, "처리 상태를 골라 주세요.",
                  "의견을 찾을 수 없어요.", "피드백 처리", f"의견 #{feedback_id}", ("updated_at", "updated_by"))


async def feedback_rows(db: DB, status: str = "") -> list[dict[str, Any]]:
    sql = f"SELECT {admin.FEEDBACK_COLUMNS} FROM feedback"
    args: tuple[Any, ...] = ()
    if status in admin.FEEDBACK_STATES:
        sql += " WHERE status=?"
        args = (status,)
    return [admin.feedback_row(r) for r in await db.rows(sql + " ORDER BY id DESC LIMIT 200", *args)]


async def ai_calls(db: DB, limit: int = 100) -> list[dict[str, Any]]:
    rows = await db.rows(f"SELECT {admin.AI_CALL_COLUMNS} FROM ai_calls ORDER BY id DESC LIMIT ?",
                         max(1, min(limit, 500)))
    return [admin.ai_call_row(r) for r in rows]


async def audit_rows(db: DB, limit: int = 100) -> list[dict[str, Any]]:
    rows = await db.rows(f"SELECT {admin.AUDIT_COLUMNS} FROM audit ORDER BY id DESC LIMIT ?", max(1, min(limit, 500)))
    return [admin.audit_row(r) for r in rows]


async def cleanup(db: DB) -> None:
    """예약 작업(Cron): 만료 세션·지난 대화·오래된 사용 기록·만료 캐시를 지운다."""
    current = now()
    await db.batch([
        ("DELETE FROM sessions WHERE expires_at <= ?", (current,)),
        ("DELETE FROM chats WHERE at < ?", (current - admin.CHAT_DAYS * 86400,)),
        ("DELETE FROM events WHERE at < ?", (current - admin.EVENT_DAYS * 86400,)),
        ("DELETE FROM ai_cache WHERE expires_at <= ?", (current,)),
        ("DELETE FROM rate_counters WHERE expires_at <= ?", (current,)),
        ("DELETE FROM login_failures WHERE since <= ?", (current - 3600,)),
    ])
