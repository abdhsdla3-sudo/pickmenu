"""배포·로컬 Worker 동작 시험(실제 HTTP). 빌드 성공이 아니라 사용자 흐름이 동작하는지 본다.

  python -X utf8 scripts/smoke_test.py http://127.0.0.1:8787            # 로컬(wrangler dev)
  python -X utf8 scripts/smoke_test.py https://pickmenu-staging.<계정>.workers.dev --ai

시험용 계정(smoke_<임의값>)을 만들고 마지막에 로그아웃한다(계정 행은 남는다: 스테이징에서만 쓴다).
--ai를 주면 AI 대화 추천(Workers AI 호출, 비용 발생 가능)과 가게 한마디까지 시험한다.
"""

import argparse
import json
import secrets
import sys
import time
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from typing import Any

results: list[tuple[str, bool, str]] = []
# Cloudflare는 기본 Python-urllib User-Agent를 봇으로 막는다(오류 1010).
USER_AGENT = "pickmenu-smoke-test/1.0"


class Client:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

    def call(self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None,
             timeout: float = 90) -> tuple[int, Any, dict[str, str]]:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers={"Content-Type": "application/json", "User-Agent": USER_AGENT,
                                                  **(headers or {})})
        try:
            with self.opener.open(request, timeout=timeout) as response:
                raw, status, got = response.read(), response.status, dict(response.headers)
        except urllib.error.HTTPError as error:
            raw, status, got = error.read(), error.code, dict(error.headers)
        try:
            return status, json.loads(raw), got
        except ValueError:
            return status, raw.decode("utf-8", "replace"), got


def check(name: str, ok: bool, detail: Any = "") -> bool:
    results.append((name, ok, str(detail)[:160]))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {str(detail)[:160] if not ok else ''}")
    return ok


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("base")
    parser.add_argument("--ai", action="store_true")
    args = parser.parse_args()
    c = Client(args.base)

    status, body, _ = c.call("GET", "/healthz")
    check("헬스체크", status == 200 and body.get("ok") is True, body)
    status, body, headers = c.call("GET", "/")
    check("첫 화면 HTML", status == 200 and "<html" in str(body).lower(), status)
    check("보안 헤더(CSP)", "frame-ancestors 'none'" in headers.get("Content-Security-Policy", ""), headers)
    for path in ("/app.js", "/style.css", "/admin", "/menu-photos/001.webp"):
        request = urllib.request.Request(c.base + path, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=60) as response:
            check(f"정적 파일 {path}", response.status == 200, response.status)
    status, body, _ = c.call("GET", "/api/catalog")
    check("카탈로그 API", status == 200 and body.get("menu_count", 0) > 0, body)
    categories = body.get("categories", []) if isinstance(body, dict) else []

    status, body, _ = c.call("GET", "/api/auth/me")
    check("로그인 전 /api/auth/me", status == 200 and body.get("user") is None, body)
    status, body, _ = c.call("POST", "/api/recommend", {"goal": "balance"})
    guest = status == 200
    check("둘러보기 추천(로그인 전)", status in (200, 401), status)

    username = "smoke_" + secrets.token_hex(4)
    password = secrets.token_urlsafe(12)
    status, body, _ = c.call("POST", "/api/auth/signup", {"username": username, "password": password,
                                                           "profile": {"spice": "mild"}})
    check("회원가입", status == 201 and body["user"]["username"].endswith("***"), body)
    status, body, _ = c.call("POST", "/api/auth/signup", {"username": username, "password": password, "profile": {}})
    check("중복 아이디 거절(409)", status == 409, body)
    status, body, _ = c.call("POST", "/api/auth/logout", {})
    check("로그아웃", status == 200 and body.get("user") is None, body)
    status, body, _ = c.call("POST", "/api/auth/login", {"username": username, "password": "wrong-password"})
    check("틀린 비밀번호 거절(401)", status == 401, body)
    status, body, _ = c.call("POST", "/api/auth/login", {"username": username, "password": password})
    check("로그인", status == 200 and body["profile"]["spice"] == "mild", body)
    status, body, _ = c.call("PUT", "/api/profile", {"soup": "yes"})
    check("프로필 저장", status == 200 and body["profile"]["soup"] == "yes" and body["profile"]["spice"] == "mild", body)
    status, body, _ = c.call("GET", "/api/auth/me")
    check("세션 유지", status == 200 and body["user"] is not None and body["profile"]["soup"] == "yes", body)

    status, body, _ = c.call("POST", "/api/recommend", {"goal": "balance", "category": categories[0] if categories else ""})
    ok = check("선택지 추천", status == 200 and body.get("families"), status)
    families = body.get("families", []) if ok else []
    if families:
        family = families[0]
        check("대표 메뉴 근거(리뷰·매장 수)", isinstance(family.get("evidence"), dict), family.get("evidence"))
        mid = family["best"]["standard_menu_id"]
        status, body, _ = c.call("GET", f"/api/menus/{mid}")
        check("메뉴 상세", status == 200 and body.get("standard_menu_id") == mid, status)
        ids = [member["standard_menu_id"] for member in family["members"]][:30]
        status, body, _ = c.call("POST", "/api/recommend/stores", {"menu_ids": ids, "district": ""})
        check("가게 목록", status == 200 and "stores" in body, body if status != 200 else "")
        stores = body.get("stores", []) if status == 200 else []
        check("가게 추천이유(사실 문장)", bool(stores) and all("comment_facts" in s for s in stores[:10]), stores[:1])
        status, body, _ = c.call("POST", "/api/recommend/stores",
                                 {"menu_ids": ids, "district": "", "location": {"lat": 37.28, "lng": 127.04}})
        check("위치 기반 가게 정렬", status == 200 and body.get("location_used") is True, status)
    status, body, _ = c.call("POST", "/api/recommend", {"goal": "nope"})
    check("잘못된 입력 400", status == 400, body)
    status, body, _ = c.call("POST", "/api/recommend", "x" * 5000)
    check("긴 본문 400", status == 400, body)

    status, body, _ = c.call("GET", "/api/v2/options")
    check("v2 선택지(참고자료)", status == 200 and body.get("groups"), status)
    status, body, _ = c.call("POST", "/api/v2/recommend", {"goal": "balance"})
    check("v2 추천", status == 200, status)
    status, body, _ = c.call("POST", "/api/events", {"kind": "menu_click", "detail": "시험"})
    check("사용 기록", status == 200, body)
    status, body, _ = c.call("POST", "/api/feedback", {"kind": "idea", "message": "스모크 시험 의견"})
    check("의견 보내기", status == 201, body)
    status, body, _ = c.call("GET", "/api/admin/summary")
    check("관리자 아님 → 403", status == 403, body)
    status, body, _ = c.call("POST", "/api/feedback", {"kind": "idea", "message": "x"}, {"Origin": "https://evil.example"})
    check("다른 사이트 Origin 거절(CSRF)", status == 403, body)

    if args.ai:
        started = time.monotonic()
        status, body, _ = c.call("POST", "/api/chat", {"messages": ["오늘 비 오는데 안 매운 국물 요리 먹고 싶어"],
                                                       "profile": {}}, timeout=120)
        elapsed = time.monotonic() - started
        ok = check(f"AI 대화 추천 ({elapsed:.1f}s)", status == 200 and isinstance(body.get("reply"), str), body)
        if ok:
            conditions = body.get("conditions", {})
            check("AI 조건 해석(국물·맵기)", conditions.get("soup") == "yes" and conditions.get("spice") == "mild",
                  conditions)
            print("  답변:", body["reply"][:120])
        status, body, _ = c.call("POST", "/api/chat", {"messages": ["x" * 301]})
        check("대화 길이 제한 400", status == 400, body)

    c.call("POST", "/api/auth/logout", {})
    failed = [name for name, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} 통과" + (f" · 실패: {', '.join(failed)}" if failed else ""))
    print("둘러보기 상태:", "로그인 없이 추천 가능" if guest else "로그인 필요")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
