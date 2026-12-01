"""회원가입·로그인·세션·프로필(D1). 검증·해시·암호화는 기존 auth.py / account_crypto.py 함수를 그대로 쓴다.

기존과 같은 점: 아이디는 HMAC으로만 저장, 프로필은 Fernet 암호화, 세션 토큰은 sha256만 저장, 30일 만료,
로그인 5회 실패 시 5분 잠금(기존 메모리 → 여러 인스턴스가 공유하도록 D1), 없는 아이디도 같은 계산 시간.
"""

import os
import time
from typing import Any

import account_crypto as privacy
import auth

from .d1 import DB, DatabaseError, is_unique_error


class KeysMissing(DatabaseError):
    """PICKMENU_ACCOUNT_KEYS 비밀값이 없다. Worker의 임시 파일에 새 키를 만들면 회원 정보를 잃으므로 멈춘다."""


def _path() -> Any:
    if not os.environ.get("PICKMENU_ACCOUNT_KEYS"):
        raise KeysMissing("account keys missing")
    return auth.users_path()  # 환경 키를 쓰므로 경로는 키 계산에 쓰이지 않는다.


async def _new_session(db: DB, user_id: int) -> str:
    import secrets

    token = secrets.token_urlsafe(32)
    now = int(time.time())
    await db.batch([("DELETE FROM sessions WHERE expires_at <= ?", (now,)),
                    ("INSERT INTO sessions VALUES (?, ?, ?)", (auth._token_hash(token), user_id, now + auth.SESSION_SECONDS))])
    return token


def _account(owner: str, masked: str, profile: str | None) -> dict[str, Any]:
    saved = privacy.decrypt(profile, owner, _path())
    if saved and saved.get("birth_date"):
        saved["age"] = auth.age_from_birth(saved["birth_date"])
    return {"user": {"username": masked}, "profile": saved}


async def signup(db: DB, payload: Any) -> tuple[str, dict[str, Any]]:
    username, password = auth.credentials(payload)
    if not auth.USERNAME.fullmatch(username):
        raise auth.AuthError("아이디는 영문 소문자, 숫자, 밑줄(_)로 4~20자여야 해요.")
    if not auth.PASSWORD_MIN <= len(password) <= auth.PASSWORD_MAX:
        raise auth.AuthError(f"비밀번호는 {auth.PASSWORD_MIN}~{auth.PASSWORD_MAX}자로 정해 주세요.")
    profile = auth.clean_profile(payload.get("profile"))
    password_hash = auth.hash_password(password)
    path = _path()
    owner = privacy.lookup(username, path)
    encrypted = privacy.encrypt(profile, owner, path)
    try:
        result = await db.run(
            "INSERT INTO users (username, password_hash, created_at,profile,username_masked,nickname_masked) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            owner, password_hash, int(time.time()), encrypted, privacy.mask(username), privacy.mask(profile["nickname"]))
    except DatabaseError as error:
        if is_unique_error(error):
            raise auth.AuthError("이미 사용 중인 아이디예요.", 409) from None
        raise
    user_id = result.get("last_row_id")
    if not user_id:
        row = await db.first("SELECT id FROM users WHERE username=?", owner)
        user_id = row[0] if row else 0
    token = await _new_session(db, int(user_id))
    return token, _account(owner, privacy.mask(username), encrypted)


async def _check_lock(db: DB, owner: str) -> None:
    now = int(time.time())
    row = await db.first("SELECT count, since FROM login_failures WHERE owner=?", owner)
    if row and now - int(row[1]) < auth.LOCK_SECONDS and int(row[0]) >= auth.LOCK_FAILURES:
        raise auth.AuthError("로그인 시도가 많아요. 5분 뒤 다시 시도해 주세요.", 429)


async def _record_failure(db: DB, owner: str) -> None:
    now = int(time.time())
    await db.batch([
        ("DELETE FROM login_failures WHERE since <= ?", (now - auth.LOCK_SECONDS,)),
        (("INSERT INTO login_failures (owner,count,since) VALUES (?,1,?) "
          "ON CONFLICT(owner) DO UPDATE SET count=count+1"), (owner, now)),
    ])


async def login(db: DB, payload: Any) -> tuple[str, dict[str, Any]]:
    username, password = auth.credentials(payload)
    owner = privacy.lookup(username, _path())
    await _check_lock(db, owner)
    row = await db.first("SELECT id, password_hash, profile,username_masked FROM users WHERE username = ?", owner)
    stored = row[1] if row else auth.dummy_hash()  # 없는 아이디도 같은 계산 시간
    if not auth.verify_password(password, stored) or row is None:
        if row is not None:
            await _record_failure(db, owner)
        raise auth.AuthError("아이디 또는 비밀번호가 맞지 않아요.", 401)
    await db.run("DELETE FROM login_failures WHERE owner=?", owner)
    token = await _new_session(db, int(row[0]))
    return token, _account(owner, row[3], row[2])


async def logout(db: DB, token: str | None) -> None:
    if token:
        await db.run("DELETE FROM sessions WHERE token_hash = ?", auth._token_hash(token))


async def session_user_id(db: DB, token: str | None) -> int | None:
    if not token:
        return None
    row = await db.first("SELECT user_id FROM sessions WHERE token_hash = ? AND expires_at > ?",
                         auth._token_hash(token), int(time.time()))
    return int(row[0]) if row else None


async def current(db: DB, token: str | None) -> tuple[int, dict[str, Any]] | None:
    if not token:
        return None
    row = await db.first(
        "SELECT users.id, users.username, users.profile,users.username_masked FROM sessions "
        "JOIN users ON users.id = sessions.user_id "
        "WHERE sessions.token_hash = ? AND sessions.expires_at > ?",
        auth._token_hash(token), int(time.time()))
    return (int(row[0]), _account(row[1], row[3], row[2])) if row else None


async def save_profile(db: DB, user_id: int, value: Any) -> dict[str, str] | None:
    row = await db.first("SELECT username,profile FROM users WHERE id=?", user_id)
    if row is None:
        raise auth.AuthError("로그인이 필요해요.", 401)
    if value is not None and not isinstance(value, dict):
        raise auth.AuthError("프로필 형식을 확인해 주세요.")
    path = _path()
    previous = privacy.decrypt(row[1], row[0], path) or {}
    profile = None if value is None else auth.clean_profile({**previous, **value})
    encrypted = privacy.encrypt(profile, row[0], path) if profile else None
    await db.run("UPDATE users SET profile=?,nickname_masked=? WHERE id=?",
                 encrypted, privacy.mask(profile["nickname"]) if profile else None, user_id)
    return profile
