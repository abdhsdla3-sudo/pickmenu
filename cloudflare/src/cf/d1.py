"""Cloudflare D1 바인딩을 감싼 작은 비동기 도우미.

Worker 안에서는 `env.DB`(D1)를, 단위 시험에서는 같은 메서드를 가진 SQLite 가짜 객체(tests/fake_d1.py)를 받는다.
SQL은 항상 자리표시자(?)와 bind로 넘긴다(SQL 주입 방지). 한 문장의 자리표시자는 D1 한도(100개) 안에서 쓴다.
"""

from typing import Any

MAX_PARAMS = 100


class DatabaseError(Exception):
    """D1 오류. 메시지에 SQL 값이나 개인정보를 넣지 않는다."""


def to_py(value: Any) -> Any:
    """JS 객체(JsProxy)면 파이썬 값으로 바꾼다."""
    convert = getattr(value, "to_py", None)
    return convert() if callable(convert) else value


def _null() -> Any:
    """D1 bind에는 undefined 대신 null을 넘겨야 한다(파이썬 None은 undefined가 될 수 있다)."""
    try:
        from js import JSON  # type: ignore[import-not-found]

        return JSON.parse("null")
    except ImportError:  # CPython 시험
        return None


_NULL: Any = None
_NULL_READY = False


def _bindable(params: tuple[Any, ...]) -> list[Any]:
    global _NULL, _NULL_READY
    if not _NULL_READY:
        _NULL, _NULL_READY = _null(), True
    values = []
    for value in params:
        if value is None:
            values.append(_NULL)
        elif isinstance(value, bool):
            values.append(int(value))
        else:
            values.append(value)
    return values


class DB:
    def __init__(self, binding: Any) -> None:
        self.binding = binding

    def _statement(self, sql: str, params: tuple[Any, ...]) -> Any:
        if len(params) > MAX_PARAMS:
            raise DatabaseError("too many parameters")
        statement = self.binding.prepare(sql)
        return statement.bind(*_bindable(params)) if params else statement

    async def all(self, sql: str, *params: Any) -> list[dict[str, Any]]:
        """행을 딕셔너리 목록으로."""
        try:
            result = to_py(await self._statement(sql, params).all())
        except DatabaseError:
            raise
        except Exception as error:
            raise DatabaseError(type(error).__name__) from error
        rows = result["results"] if isinstance(result, dict) else to_py(result.results)
        return [dict(to_py(row)) for row in rows or []]

    async def rows(self, sql: str, *params: Any) -> list[tuple[Any, ...]]:
        """행을 튜플 목록으로(열 순서는 SELECT 순서)."""
        try:
            raw = to_py(await self._statement(sql, params).raw())
        except Exception as error:
            raise DatabaseError(type(error).__name__) from error
        return [tuple(to_py(row)) for row in raw or []]

    async def first(self, sql: str, *params: Any) -> tuple[Any, ...] | None:
        rows = await self.rows(sql, *params)
        return rows[0] if rows else None

    async def run(self, sql: str, *params: Any) -> dict[str, Any]:
        """쓰기. {"last_row_id", "changes"}를 돌려준다."""
        try:
            result = to_py(await self._statement(sql, params).run())
        except Exception as error:
            raise DatabaseError(type(error).__name__) from error
        meta = result.get("meta", {}) if isinstance(result, dict) else to_py(getattr(result, "meta", {}))
        if not isinstance(meta, dict):
            meta = {"last_row_id": getattr(meta, "last_row_id", None), "changes": getattr(meta, "changes", None)}
        return {"last_row_id": meta.get("last_row_id"), "changes": meta.get("changes")}

    async def batch(self, statements: list[tuple[str, tuple[Any, ...]]]) -> None:
        """여러 쓰기를 한 번에(D1에서는 한 트랜잭션으로 실행된다)."""
        if not statements:
            return
        try:
            # Workers Python SDK의 D1 래퍼는 파이썬 목록을 그대로 받는다(to_js로 바꾸면 프록시가 사라진다).
            prepared = [self._statement(sql, params) for sql, params in statements]
            await self.binding.batch(prepared)
        except Exception as error:
            raise DatabaseError(type(error).__name__) from error


def is_unique_error(error: BaseException) -> bool:
    text = f"{error} {error.__cause__ or ''}"
    return "UNIQUE" in text.upper() or "CONSTRAINT" in text.upper()
