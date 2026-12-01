"""네이버 클라우드 Maps 주소 찾기(Worker용 비동기 fetch). 응답 해석은 기존 naver_maps.parse_* 를 쓴다.

키는 파일 대신 Secret(PICKMENU_NAVER_CLIENT_ID / PICKMENU_NAVER_CLIENT_SECRET)으로 받는다.
주소·좌표는 이 호출에만 쓰고 저장하거나 로그에 남기지 않는다. 인스턴스마다 분당 호출 수를 제한한다.
"""

import json
import os
import time
from collections import deque
from typing import Any
from urllib.parse import quote

import naver_maps

_calls: deque[float] = deque()


def credentials() -> tuple[str, str] | None:
    client_id = os.environ.get("PICKMENU_NAVER_CLIENT_ID", "").strip()
    secret = os.environ.get("PICKMENU_NAVER_CLIENT_SECRET", "").strip()
    return (client_id, secret) if client_id and secret else None


def available() -> bool:
    return credentials() is not None


async def _call(url: str) -> dict[str, Any]:
    keys = credentials()
    if keys is None:
        raise naver_maps.Unavailable("주소 검색을 아직 쓸 수 없어요. 지도에서 직접 찍어 주세요.")
    current = time.monotonic()
    while _calls and current - _calls[0] > 60:
        _calls.popleft()
    if len(_calls) >= naver_maps.PER_MINUTE:
        raise naver_maps.Unavailable("주소 검색이 많아요. 잠시 뒤 다시 시도해 주세요.")
    _calls.append(current)
    try:
        from js import fetch  # type: ignore[import-not-found]

        from .ai.workers_ai import _js

        response = await fetch(url, _js({"headers": {"x-ncp-apigw-api-key-id": keys[0],
                                                     "x-ncp-apigw-api-key": keys[1], "Accept": "application/json"}}))
        if not response.ok:
            raise ValueError(f"status {response.status}")
        text = await response.text()
        if len(text) > 200_000:
            raise ValueError("large response")
        value = json.loads(text)
        if not isinstance(value, dict):
            raise ValueError("object required")  # noqa: TRY004
        return value
    except Exception as error:
        raise naver_maps.Unavailable("주소를 찾지 못했어요. 잠시 뒤 다시 시도하거나 지도에서 찍어 주세요.") from error


async def geocode(query: str) -> list[dict[str, Any]]:
    return naver_maps.parse_geocode(await _call(naver_maps.GEOCODE + quote(query)), query)


async def reverse(lat: float, lng: float) -> str | None:
    return naver_maps.parse_reverse(await _call(naver_maps.REVERSE + quote(f"{lng},{lat}")))
