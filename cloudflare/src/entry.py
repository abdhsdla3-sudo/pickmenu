"""픽메뉴 Cloudflare Worker 진입점(Python Workers).

- /api/*, /, /admin, /healthz 는 Worker가 처리한다(wrangler.jsonc의 run_worker_first).
- 나머지 정적 파일(app.js, style.css, 메뉴 사진 등)은 Workers Static Assets가 바로 보낸다.
- 예약 작업(Cron Triggers)은 만료 세션·지난 기록·만료 캐시를 지운다.
"""

import os
from urllib.parse import urlsplit

from cf import app, ops
from cf.d1 import DB
from workers import Response, WorkerEntrypoint

ENV_PREFIX = "PICKMENU_"


def load_env(env) -> None:
    """vars·Secrets(문자열 바인딩)를 os.environ에 넣는다. 기존 모듈은 os.environ으로 설정을 읽는다."""
    from js import Object

    raw = getattr(env, "_env", None) or getattr(env, "js_object", None) or env
    try:
        names = [str(name) for name in Object.keys(raw)]
    except Exception:  # noqa: BLE001 - JS 객체가 아니면 dir()로 찾는다
        names = [name for name in dir(env) if name.startswith(ENV_PREFIX)]
    for name in names:
        if name.startswith(ENV_PREFIX):
            value = getattr(env, name, None)
            if value is not None and not callable(value):
                os.environ[name] = str(value)


async def to_req(request) -> app.Req:
    url = urlsplit(str(request.url))
    raw = request.headers
    pairs = raw.items() if hasattr(raw, "items") else raw
    headers = {str(name).lower(): str(value) for name, value in pairs}
    body = b""
    if request.method in {"POST", "PUT", "DELETE", "PATCH"}:
        # 본문은 라우터가 크기를 검사한다. 지나치게 큰 본문은 여기서 먼저 자른다(64KB).
        text = await request.text()
        body = text.encode("utf-8")[:65537]
    return app.Req(str(request.method), url.path or "/", url.query, headers, body, url.netloc)


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        load_env(self.env)
        req = await to_req(request)
        resp = await app.handle(self.env, req, DB(self.env.DB))
        if resp.asset is not None:
            from js import Request

            asset = await self.env.ASSETS.fetch(Request.new(f"https://assets.local{resp.asset}"))
            html = await asset.text()
            return Response(html, status=200, headers=dict(resp.all_headers()))
        body = resp.body if req.method != "HEAD" else b""
        return Response(body, status=resp.status, headers=dict(resp.all_headers()))

    async def scheduled(self, controller, env=None, ctx=None):
        load_env(self.env)
        await ops.cleanup(DB(self.env.DB))
