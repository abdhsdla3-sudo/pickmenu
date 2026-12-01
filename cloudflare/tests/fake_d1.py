"""단위 시험용 D1 대역. 실제 마이그레이션 SQL을 메모리 SQLite에 적용하고 D1 바인딩과 같은 모양으로 답한다."""

import sqlite3
from pathlib import Path
from typing import Any

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


class _Statement:
    def __init__(self, db: "FakeD1", sql: str, params: tuple[Any, ...] = ()) -> None:
        self.db, self.sql, self.params = db, sql, params

    def bind(self, *params: Any) -> "_Statement":
        return _Statement(self.db, self.sql, params)

    def _execute(self) -> sqlite3.Cursor:
        if self.db.fail:
            raise RuntimeError("D1_ERROR: simulated")
        self.db.calls.append(self.sql)
        return self.db.conn.execute(self.sql, self.params)

    async def all(self) -> dict[str, Any]:
        cursor = self._execute()
        names = [column[0] for column in cursor.description or []]
        return {"results": [dict(zip(names, row)) for row in cursor.fetchall()], "success": True}

    async def raw(self) -> list[list[Any]]:
        return [list(row) for row in self._execute().fetchall()]

    async def run(self) -> dict[str, Any]:
        cursor = self._execute()
        self.db.conn.commit()
        return {"success": True, "meta": {"last_row_id": cursor.lastrowid, "changes": cursor.rowcount}}


class FakeD1:
    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        for path in sorted(MIGRATIONS.glob("*.sql")):
            self.conn.executescript(path.read_text(encoding="utf-8"))
        self.calls: list[str] = []
        self.fail = False

    def prepare(self, sql: str) -> _Statement:
        return _Statement(self, sql)

    async def batch(self, statements: list[_Statement]) -> list[Any]:
        """D1처럼 한 트랜잭션: 하나라도 실패하면 전부 되돌린다."""
        if self.fail:
            raise RuntimeError("D1_ERROR: simulated")
        try:
            for statement in statements:
                self.calls.append(statement.sql)
                self.conn.execute(statement.sql, statement.params)
        except Exception:
            self.conn.rollback()
            raise
        self.conn.commit()
        return [{"success": True} for _ in statements]

    def scalar(self, sql: str, *params: Any) -> Any:
        row = self.conn.execute(sql, params).fetchone()
        return row[0] if row else None
