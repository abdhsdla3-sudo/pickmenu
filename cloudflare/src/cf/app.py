"""픽메뉴 API 라우터(Cloudflare Worker). 기존 server.py Handler의 경로·요청·응답 형식을 그대로 따른다.

플랫폼에 묶이지 않게 `Req`(메서드·경로·헤더·본문)를 받아 `Resp`를 돌려준다. entry.py가 Workers의
Request/Response로 바꾸고, 단위 시험은 이 함수를 직접 부른다.
"""

import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass, field
from http.cookies import CookieError, SimpleCookie
from typing import Any
from urllib.parse import parse_qs

import account_crypto
import admin
import auth
import llm
import menu_reco
import menu_stores
import naver_maps
import server as srv
from recommend import DISTRICTS, Profile, recommend_relaxed

from . import accounts, data, naver, ops, reviews
from .ai.config import settings as ai_settings
from .ai.service import AIService, make_provider
from .d1 import DB, DatabaseError

VERSION_FILE = "VERSION"
CSP = ("default-src 'self'; script-src 'self' https://cdnjs.cloudflare.com; "
       "style-src 'self' https://cdnjs.cloudflare.com; "
       "img-src 'self' data: https://cdnjs.cloudflare.com https://tile.openstreetmap.org; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
SECURITY_HEADERS = [("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"),
                    ("Content-Security-Policy", CSP)]
STATE_CHANGING = {"POST", "PUT", "DELETE", "PATCH"}


@dataclass
class Req:
    method: str
    path: str
    query: str = ""
    headers: dict[str, str] = field(default_factory=dict)  # 소문자 이름
    body: bytes = b""
    host: str = ""

    def header(self, name: str, default: str = "") -> str:
        return self.headers.get(name.lower(), default)


@dataclass
class Resp:
    status: int
    body: bytes = b""
    content_type: str = "application/json; charset=utf-8"
    headers: list[tuple[str, str]] = field(default_factory=list)
    cache: str = "no-store"
    asset: str | None = None  # 정적 파일을 보내라는 뜻(entry.py가 ASSETS에서 읽는다)

    def all_headers(self) -> list[tuple[str, str]]:
        return [*self.headers, ("Content-Type", self.content_type), ("Cache-Control", self.cache), *SECURITY_HEADERS]


class Invalid(Exception):
    def __init__(self, response: Resp) -> None:
        super().__init__("invalid")
        self.response = response


def send_json(status: int, value: Any, headers: list[tuple[str, str]] | None = None) -> Resp:
    return Resp(status, json.dumps(value, ensure_ascii=False).encode("utf-8"), headers=headers or [])


def error(status: int, message: str) -> Resp:
    return send_json(status, {"error": message})


def version() -> str:
    try:
        return (srv.BASE / VERSION_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


class App:
    """요청 하나를 처리한다(인스턴스는 요청마다 새로 만든다)."""

    def __init__(self, env: Any, req: Req, db: DB | None = None) -> None:
        self.env = env
        self.req = req
        self.db = db or DB(env.DB)
        self.ai = AIService(self.db, make_provider(env, ai_settings()), ai_settings())

    # ---------- 공통 ----------
    def cookie(self, name: str) -> str | None:
        try:
            cookie = SimpleCookie(self.req.header("cookie"))
        except CookieError:
            return None
        morsel = cookie.get(name)
        return morsel.value if morsel and morsel.value else None

    def session_token(self) -> str | None:
        return self.cookie(srv.SESSION_COOKIE)

    def visitor(self) -> str:
        value = self.cookie(srv.VISITOR_COOKIE) or ""
        return value if srv.VISITOR.fullmatch(value) else "-"

    def client_key(self) -> str:
        """요청 제한 키(IP 해시). 원문 IP는 저장·기록하지 않는다."""
        ip = self.req.header("cf-connecting-ip") or "-"
        return hashlib.sha256(("ip:" + ip).encode()).hexdigest()[:24]

    def read_json(self, maximum: int = 4096) -> Any:
        content_type = self.req.header("content-type").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise Invalid(error(415, "입력 형식을 확인해 주세요."))
        try:
            declared = self.req.header("content-length")
            if declared and not 0 < int(declared) <= maximum:
                raise ValueError
            if not 0 < len(self.req.body) <= maximum:
                raise ValueError
            return json.loads(self.req.body.decode("utf-8"))
        except ValueError:
            raise Invalid(error(400, "입력 형식 또는 길이를 확인해 주세요.")) from None

    def authorize_api(self) -> None:
        token = os.environ.get("PICKMENU_API_TOKEN")
        if not token:
            return
        authorization = self.req.header("authorization").encode("utf-8")
        if not hmac.compare_digest(authorization, f"Bearer {token}".encode()):
            raise Invalid(error(401, "API 인증이 필요해요."))

    def same_origin(self) -> None:
        """CSRF 보강: 상태를 바꾸는 요청에 다른 사이트 Origin이 붙어 오면 거절한다(같은 출처 화면은 그대로)."""
        origin = self.req.header("origin")
        if self.req.method in STATE_CHANGING and origin:
            host = origin.split("://", 1)[-1].rstrip("/")
            if host != self.req.host:
                raise Invalid(error(403, "허용되지 않은 요청이에요."))

    async def rate_limited(self, binding: str, key: str) -> None:
        """Workers Rate Limiting 바인딩(없으면 통과)."""
        limiter = getattr(self.env, binding, None)
        if limiter is None:
            return
        try:
            from .ai.workers_ai import _js

            outcome = await limiter.limit(_js({"key": key}))
            success = getattr(outcome, "success", None)
            if success is None and isinstance(outcome, dict):
                success = outcome.get("success")
        except Exception:  # noqa: BLE001
            return  # 제한기 오류가 서비스를 막지 않는다.
        if success is False:
            raise Invalid(error(429, "요청이 많아요. 잠시 뒤 다시 시도해 주세요."))

    async def load(self, *, original: bool = False) -> list[dict[str, Any]]:
        try:
            await data.ensure(self.db)
            menus = data.prepared_menus()
            return menus if original else admin.apply_overrides(menus, await ops.overrides(self.db))
        except (DatabaseError, ValueError) as failure:
            print(f"카탈로그 오류 {type(failure).__name__}")
            raise Invalid(error(503, "추천 데이터를 열 수 없어요. 전처리를 완료한 뒤 다시 시도해 주세요.")) from None

    async def reference(self) -> menu_reco.Data:
        try:
            await data.ensure(self.db)
            value = data.reference()
            if value is None:
                raise ValueError("no reference")
            return value
        except (DatabaseError, ValueError):
            raise Invalid(error(503, "가게 추천 자료를 불러올 수 없어요. 잠시 뒤 다시 시도해 주세요.")) from None

    async def session_user(self) -> int | None:
        try:
            return await accounts.session_user_id(self.db, self.session_token())
        except DatabaseError:
            return None

    async def is_member(self) -> bool:
        if os.environ.get("PICKMENU_REQUIRE_LOGIN") != "1":
            return True
        return await self.session_user() is not None

    async def require_session(self, guest_ok: bool = False) -> None:
        if os.environ.get("PICKMENU_REQUIRE_LOGIN") != "1" or (guest_ok and srv.guest_allowed()):
            return
        try:
            if await accounts.session_user_id(self.db, self.session_token()) is not None:
                return
        except DatabaseError:
            raise Invalid(error(503, "로그인 상태를 확인할 수 없어요. 잠시 뒤 다시 시도해 주세요.")) from None
        raise Invalid(error(401, "로그인하고 메뉴를 추천받아 주세요."))

    async def with_admin(self, user_id: int, account: dict[str, Any]) -> dict[str, Any]:
        return {**account, "user": {**account["user"], "admin": await ops.is_admin(self.db, user_id)}}

    async def admin_actor(self) -> str:
        try:
            found = await accounts.current(self.db, self.session_token())
        except (DatabaseError, account_crypto.StorageError):
            raise Invalid(error(503, "로그인 상태를 확인할 수 없어요.")) from None
        if found is None:
            raise Invalid(error(401, "관리자 계정으로 로그인해 주세요."))
        if not await ops.is_admin(self.db, found[0]):
            raise Invalid(error(403, "관리자 권한이 없는 계정이에요."))
        return str(found[1]["user"]["username"])

    # ---------- 진입 ----------
    async def handle(self) -> Resp:
        try:
            return await self.route()
        except Invalid as invalid:
            return invalid.response

    async def route(self) -> Resp:
        method, path = self.req.method, self.req.path
        if path.startswith("/api/"):
            self.same_origin()
        if method in {"GET", "HEAD"}:
            return await self.get(path)
        if method == "POST":
            return await self.post(path)
        if method in {"PUT", "DELETE"}:
            if path != "/api/profile":
                return error(404, "페이지를 찾을 수 없어요.")
            self.authorize_api()
            return await self.handle_auth(path)
        return error(405, "지원하지 않는 요청이에요.")

    async def get(self, path: str) -> Resp:
        if path == "/healthz":
            return await self.health()
        if path.startswith("/api/"):
            self.authorize_api()
        if path in {"/", "/admin"}:
            headers = []
            if path == "/" and self.visitor() == "-":
                headers.append(("Set-Cookie", srv.visitor_cookie(secrets.token_urlsafe(18))))
            # 정적 자산의 HTML 경로 규칙상 /index.html은 /로 바뀌므로 같은 경로로 읽는다.
            return Resp(200, content_type="text/html; charset=utf-8", headers=headers, asset=path)
        if path.startswith("/api/admin/"):
            return await self.admin_get(path)
        if path == "/api/auth/me":
            return await self.handle_auth(path)
        if path == "/api/v2/stores":
            await self.require_session(guest_ok=True)
            params = parse_qs(self.req.query)
            foods = [f for f in params.get("food", []) if f.strip()][:5]
            district = (params.get("district") or [""])[0]
            if not foods or any(len(f) > 40 for f in foods) or district not in ("", *menu_reco.DISTRICTS):
                return error(400, "가게를 찾을 메뉴 이름과 지역을 확인해 주세요.")
            return send_json(200, menu_reco.stores_for_foods(await self.reference(), foods, district))
        if path == "/api/stores/reviews":
            return await self.store_reviews()
        if path == "/api/location/status":
            await self.require_session()
            return send_json(200, {"address_search": naver.available()})
        if path == "/api/v2/options":
            await self.require_session()
            reference = await self.reference()
            return send_json(200, {"districts": list(menu_reco.DISTRICTS),
                                   "groups": menu_reco.public_groups(reference), "batch_id": reference.batch_id})
        if path == "/api/catalog":
            menus = await self.load()
            return send_json(200, {"categories": srv.categories(menus), "menu_count": len(menus),
                                   "period": srv.REVIEW_PERIOD})
        if path.startswith("/api/menus/"):
            await self.require_session(guest_ok=True)
            menus = await self.load()
            mid = path.removeprefix("/api/menus/")
            selected = next((menu for menu in menus if menu["standard_menu_id"] == mid), None)
            return send_json(200, srv.public_menu(selected)) if selected else error(404, "메뉴를 찾을 수 없어요.")
        return error(404, "페이지를 찾을 수 없어요.")

    async def store_reviews(self) -> Resp:
        """매장 상세의 실제 리뷰 원문. 둘러보기(비로그인)에는 주지 않는다."""
        try:
            if await accounts.session_user_id(self.db, self.session_token()) is None:
                return error(401, "로그인하면 실제 리뷰를 볼 수 있어요.")
        except DatabaseError:
            return error(503, "로그인 상태를 확인할 수 없어요. 잠시 뒤 다시 시도해 주세요.")
        await self.rate_limited("API_LIMITER", "rev:" + self.client_key())
        params = parse_qs(self.req.query)

        def param(name: str) -> str:
            return (params.get(name) or [""])[0]

        menu_id, store_id, kind, offset = param("menu"), param("store"), param("kind") or "positive", param("offset") or "0"
        if (not srv.MENU_ID.fullmatch(menu_id) or not reviews.STORE_ID.fullmatch(store_id)
                or kind not in reviews.KINDS or not offset.isdigit() or int(offset) > 10_000):
            return error(400, "리뷰를 볼 메뉴와 매장을 확인해 주세요.")
        try:
            return send_json(200, await reviews.store_reviews(self.db, menu_id, store_id, kind, int(offset)))
        except DatabaseError as failure:
            print(f"리뷰 조회 오류 {type(failure).__name__}")
            return error(503, "리뷰를 불러오지 못했어요. 잠시 뒤 다시 시도해 주세요.")

    async def health(self) -> Resp:
        """헬스체크: DB 연결과 카탈로그 행 수. 비밀값·개인정보는 내보내지 않는다."""
        checks: dict[str, Any] = {"version": version(), "ai_provider": ai_settings().provider,
                                  "ai_model": ai_settings().model}
        try:
            row = await self.db.first("SELECT count(*) FROM catalog")
            checks["catalog_menus"] = int(row[0]) if row else 0
            checks["data_version"] = await data.data_version(self.db)
            checks["db"] = "ok"
        except DatabaseError:
            checks["db"] = "error"
        checks["account_keys"] = bool(os.environ.get("PICKMENU_ACCOUNT_KEYS"))
        ok = checks["db"] == "ok" and checks.get("catalog_menus", 0) > 0
        return send_json(200 if ok else 503, {"ok": ok, **checks})

    async def post(self, path: str) -> Resp:
        if path in {"/api/location/search", "/api/location/address"}:
            self.authorize_api()
            await self.require_session()
            await self.rate_limited("API_LIMITER", "loc:" + self.client_key())
            return await self.location_request(path, self.read_json())
        if path == "/api/chat":
            return await self.chat()
        if path in {"/api/events", "/api/feedback"}:
            self.authorize_api()
            await self.rate_limited("API_LIMITER", "rec:" + self.client_key())
            return await self.client_record(path)
        if path.startswith("/api/admin/"):
            self.authorize_api()
            return await self.admin_post(path)
        if path in {"/api/auth/signup", "/api/auth/login", "/api/auth/logout"}:
            self.authorize_api()
            return await self.handle_auth(path)
        if path == "/api/v2/recommend":
            self.authorize_api()
            await self.require_session()
            payload = self.read_json()
            reference = await self.reference()
            try:
                query = menu_reco.Query.parse(payload, set(reference.visible_groups),
                                              set(reference.visible_groups) | set(reference.group_columns))
            except ValueError as failure:
                return error(400, str(failure))
            return send_json(200, menu_reco.recommend(reference, query))
        if path not in {"/api/recommend", "/api/recommend/stores"}:
            return error(404, "페이지를 찾을 수 없어요.")
        self.authorize_api()
        await self.require_session(guest_ok=True)
        payload = self.read_json()
        menus = await self.load()
        if path == "/api/recommend/stores":
            return await self.menu_stores(payload, menus)
        try:
            profile = Profile.parse(payload, srv.categories(menus))
            recent = srv.recent_foods(payload)
        except ValueError as failure:
            return error(400, str(failure))
        result = await self.recommendation(menus, profile, recent)
        await ops.record_event(self.db, "recommend", self.visitor(), srv.search_words(profile))
        return send_json(200, result)

    # ---------- 계정 ----------
    async def handle_auth(self, path: str) -> Resp:
        try:
            if path in {"/api/auth/signup", "/api/auth/login"}:
                await self.rate_limited("AUTH_LIMITER", "auth:" + self.client_key())
                payload = self.read_json()
                signup = path.endswith("signup")
                token, account = await (accounts.signup(self.db, payload) if signup
                                        else accounts.login(self.db, payload))
                if (found := await accounts.current(self.db, token)) is not None:
                    account = await self.with_admin(found[0], account)
                return send_json(201 if signup else 200, account, [("Set-Cookie", srv.session_cookie(token))])
            if path == "/api/auth/logout":
                await accounts.logout(self.db, self.session_token())
                return send_json(200, {"user": None}, [("Set-Cookie", srv.session_cookie(None))])
            if path == "/api/auth/me":
                found = await accounts.current(self.db, self.session_token())
                body = await self.with_admin(*found) if found else {"user": None, "profile": None}
                return send_json(200, {**body, "guest": srv.guest_allowed()})
            # /api/profile
            if (user_id := await accounts.session_user_id(self.db, self.session_token())) is None:
                return error(401, "로그인이 필요해요.")
            payload = None if self.req.method == "DELETE" else self.read_json()
            return send_json(200, {"profile": await accounts.save_profile(self.db, user_id, payload)})
        except auth.AuthError as failure:
            return error(failure.status, str(failure))
        except (DatabaseError, account_crypto.StorageError) as failure:
            print(f"회원 DB 오류 {type(failure).__name__} {str(failure.__cause__ or '')[:200]}")
            return error(503, "계정 정보를 처리할 수 없어요. 잠시 뒤 다시 시도해 주세요.")

    # ---------- 이야기 추천 (LLM) ----------
    async def chat(self) -> Resp:
        self.authorize_api()
        await self.require_session()
        user_id = await self.session_user()
        subject = f"user:{user_id}" if user_id is not None else f"visitor:{self.visitor()}:{self.client_key()}"
        await self.rate_limited("CHAT_LIMITER", "chat:" + hashlib.sha256(subject.encode()).hexdigest()[:24])
        payload = self.read_json(16384)
        try:
            history = llm.read_history(payload)
            recent = srv.recent_foods(payload)
            menus = await self.load()
            groups = srv.categories(menus)
            saved = Profile.parse(payload.get("profile"), groups)
            ai_output = await self.ai.complete(llm.condition_request(history, groups), subject=subject)
            profile = llm.resolve_story(history, saved, groups, srv.foods(menus), result=ai_output)
            if asked := llm.clarify(history, profile, saved):
                await self.remember_chat(history, profile, saved, [], ai_output, clarified=True)
                return send_json(200, {"reply": asked[0], "clarify": {"options": asked[1]},
                                       "result": None, "conditions": vars(profile)})
            result = await self.recommendation(menus, profile, recent, conversation=True)
            answer = llm.reply(result, history, taste=profile.taste, profile=profile, saved=saved)
            await self.remember_chat(history, profile, saved,
                                     [family["name"] for family in result.get("families", [])], ai_output)
            return send_json(200, {"reply": answer, "result": result, "conditions": vars(profile)})
        except ValueError as failure:
            return error(400, str(failure))
        except llm.Unavailable as failure:
            return error(503, str(failure))

    async def remember_chat(self, history: list[str], profile: Profile, saved: Profile, menus: list[str],
                            ai_output: dict[str, Any] | None, *, clarified: bool = False) -> None:
        conditions = {key: value for key, value in vars(profile).items()
                      if value != getattr(saved, key) and key != "district"}
        await ops.record_chat(self.db, history, ai_output, conditions, menus, clarified)
        await ops.record_event(self.db, "chat", self.visitor(), srv.search_words(profile))

    # ---------- 추천 결과 ----------
    async def recommendation(self, menus: list[dict[str, Any]], profile: Profile, recent: list[str] | None = None,
                             *, conversation: bool = False) -> dict[str, Any]:
        result, used = recommend_relaxed(menus, profile, recent or [], conversation=conversation)
        result["active_filters"] = {"spice": used.spice, "soup": used.soup}
        result["items"] = [srv.public_menu(menu) for menu in result["items"]]
        result["families"] = [await self.family(family, used.district) for family in result["families"]]
        return result

    async def family(self, family: dict[str, Any], district: str) -> dict[str, Any]:
        ids = [member["standard_menu_id"] for member in family["members"]]
        best = srv.public_menu(family["best"])
        has_franchise = False
        evidence: dict[str, int] | None
        try:
            evidence = await data.evidence(self.db, ids, district)
            if not (best.get("nutrition") or best.get("references")):
                nutrition = menu_stores.franchise_nutrition()
                if {menu_id for _, menu_id in nutrition}.intersection(ids):
                    rows = await data.store_rows(self.db, ids, district)
                    if district and not rows:
                        rows = await data.store_rows(self.db, ids, "")
                    has_franchise = menu_stores.franchise_in_rows(nutrition, rows)
        except DatabaseError as failure:
            print(f"대표 메뉴 집계 오류 {type(failure).__name__}")
            evidence = None
        return {**family, "best": best, "evidence": evidence, "has_franchise_nutrition": has_franchise}

    async def menu_stores(self, payload: Any, menus: list[dict[str, Any]]) -> Resp:
        ids = payload.get("menu_ids") if isinstance(payload, dict) else None
        district = payload.get("district", "") if isinstance(payload, dict) else None
        if (not isinstance(ids, list) or not 0 < len(ids) <= 30 or district not in DISTRICTS
                or not all(isinstance(mid, str) and srv.MENU_ID.fullmatch(mid) for mid in ids)):
            return error(400, "메뉴와 지역을 확인해 주세요.")
        try:
            origin = srv.user_location(payload)
        except ValueError as failure:
            return error(400, str(failure))
        by_id = {menu["standard_menu_id"]: menu for menu in menus}
        selected = [by_id[mid] for mid in dict.fromkeys(ids) if mid in by_id]
        if not selected:
            return error(404, "메뉴를 찾을 수 없어요.")
        try:
            selected_ids = [menu["standard_menu_id"] for menu in selected]
            rows = await data.store_rows(self.db, selected_ids, district)
            citywide = bool(district) and not rows
            if citywide:
                rows = await data.store_rows(self.db, selected_ids, "")
            result = menu_stores.stores_from_rows(rows, citywide, selected, district, origin=origin)
        except DatabaseError as failure:
            print(f"매장 집계 오류 {type(failure).__name__}")
            return error(503, "매장 자료를 열 수 없어요. 잠시 뒤 다시 시도해 주세요.")
        generated: dict[str, Any] = {}
        # 둘러보기(로그인 전) 요청은 AI를 쓰지 않고 사실 문장만 붙인다(기존과 같음).
        if await self.is_member() and (request := llm.store_mood_request(result)) is not None:
            try:
                generated = await self.ai.complete(request)
            except llm.Unavailable:
                generated = {}
        llm.store_comments(result, generated=generated)
        return send_json(200, result)

    async def location_request(self, path: str, payload: Any) -> Resp:
        try:
            if path == "/api/location/search":
                value = payload.get("query") if isinstance(payload, dict) else None
                query = value.strip() if isinstance(value, str) else ""
                if not 2 <= len(query) <= 80 or any(ord(c) < 32 for c in query):
                    return error(400, "찾을 주소를 2~80자로 입력해 주세요.")
                return send_json(200, {"results": await naver.geocode(query)})
            origin = srv.user_location({"location": payload})
            if origin is None:
                raise ValueError("위치를 확인해 주세요.")
            return send_json(200, {"address": await naver.reverse(*origin)})
        except ValueError as failure:
            return error(400, str(failure))
        except naver_maps.Unavailable as failure:
            return error(503, str(failure))

    # ---------- 사용 기록·의견 ----------
    async def client_record(self, path: str) -> Resp:
        payload = self.read_json(2048)
        if path == "/api/events":
            kind = payload.get("kind") if isinstance(payload, dict) else None
            detail = payload.get("detail", "") if isinstance(payload, dict) else ""
            if kind not in admin.CLIENT_EVENTS or not isinstance(detail, str) or len(detail) > 80:
                return error(400, "기록 형식을 확인해 주세요.")
            await ops.record_event(self.db, kind, self.visitor(), detail)
            return send_json(200, {"ok": True})
        try:
            feedback_id = await ops.add_feedback(self.db, payload)
        except ValueError as failure:
            return error(400, str(failure))
        except DatabaseError as failure:
            print(f"운영 DB 오류 {type(failure).__name__}")
            return error(503, "의견을 저장하지 못했어요. 잠시 뒤 다시 시도해 주세요.")
        return send_json(201, {"id": feedback_id})

    # ---------- 관리자 ----------
    async def admin_get(self, path: str) -> Resp:
        self.authorize_api()
        actor = await self.admin_actor()
        params = parse_qs(self.req.query)

        def param(name: str, default: str = "") -> str:
            return (params.get(name) or [default])[0][:80]

        try:
            if path == "/api/admin/me":
                return send_json(200, {"user": actor})
            if path == "/api/admin/summary":
                days = param("days", "14")
                return send_json(200, await ops.summary(self.db, int(days) if days.isdigit() else 14))
            if path == "/api/admin/chats":
                return send_json(200, {"chats": await ops.chats(self.db, param("status")), "keep_days": admin.CHAT_DAYS})
            if path == "/api/admin/feedback":
                return send_json(200, {"feedback": await ops.feedback_rows(self.db, param("status")),
                                       "kinds": admin.FEEDBACK_KINDS})
            if path == "/api/admin/ai-calls":
                return send_json(200, {"calls": await ops.ai_calls(self.db)})
            if path == "/api/admin/audit":
                return send_json(200, {"audit": await ops.audit_rows(self.db)})
            if path == "/api/admin/menus":
                return send_json(200, {"menus": await ops.menu_rows(self.db, await self.load(original=True),
                                                                     param("q"))})
            return error(404, "페이지를 찾을 수 없어요.")
        except DatabaseError as failure:
            print(f"운영 DB 오류 {type(failure).__name__}")
            return error(503, "운영 자료를 열 수 없어요.")

    async def admin_post(self, path: str) -> Resp:
        actor = await self.admin_actor()
        payload = self.read_json(2048)
        try:
            if match := srv.ADMIN_ITEM.fullmatch(path):
                if match.group(1) == "chats":
                    await ops.review_chat(self.db, int(match.group(2)), payload, actor)
                else:
                    await ops.update_feedback(self.db, int(match.group(2)), payload, actor)
                return send_json(200, {"ok": True})
            mid = path.removeprefix("/api/admin/menus/")
            if path.startswith("/api/admin/menus/") and srv.MENU_ID.fullmatch(mid):
                menus = await self.load(original=True)
                found = next((menu for menu in menus if menu["standard_menu_id"] == mid), None)
                if found is None:
                    return error(404, "메뉴를 찾을 수 없어요.")
                return send_json(200, await ops.update_menu(self.db, mid, payload, actor, found["name"]))
            return error(404, "페이지를 찾을 수 없어요.")
        except ValueError as failure:
            return error(400, str(failure))
        except LookupError as failure:
            return error(404, str(failure))
        except DatabaseError as failure:
            print(f"운영 DB 오류 {type(failure).__name__}")
            return error(503, "운영 자료를 저장하지 못했어요.")


def route_label(path: str) -> str:
    """로그용 경로 이름(임의 식별자·질의·본문·IP는 남기지 않는다)."""
    if path.startswith("/api/admin/"):
        return "/api/admin"
    if path.startswith("/api/menus/"):
        return "/api/menus/:id"
    if path.startswith("/api/") or path in {"/", "/admin", "/healthz"}:
        return path
    return "other"


async def handle(env: Any, req: Req, db: DB | None = None) -> Resp:
    started = time.monotonic()
    response = await App(env, req, db).handle()
    print(f"{req.method} {route_label(req.path)} {response.status} {int((time.monotonic() - started) * 1000)}ms")
    return response
