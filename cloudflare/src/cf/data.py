"""카탈로그·참고자료를 D1에서 읽어 기존 계산 모듈(menu_reco, menu_stores, recommend)의 캐시에 넣는다.

기존 서버는 SQLite 파일과 PostgreSQL을 직접 읽었다. Worker는 같은 행을 D1에서 한 번 읽어 인스턴스 메모리에 두고,
`app_meta.data_version`이 바뀌었을 때만 다시 읽는다(D1 읽기 비용 절약). 계산은 기존 함수를 그대로 쓴다.
"""

import json
import time
from typing import Any

import menu_reco
import menu_stores
from recommend import apply_reference, reference_tags

from .d1 import DB

# 기존 캐시(menu_reco·menu_stores)는 300초 뒤 PostgreSQL을 다시 읽으려 한다. 그보다 짧은 주기로 값을 다시 넣는다.
REFRESH_SECONDS = 120
REF_KINDS = ("menus", "columns", "groups", "pairs", "batch", "names_scores", "names_review", "names_survey",
             "facts", "summaries", "nutrition", "coords")

_state: dict[str, Any] = {"version": None, "checked": float("-inf"), "catalog": None, "prepared": None,
                          "reference": None, "extras": None}


def now() -> float:
    return time.monotonic()


async def data_version(db: DB) -> str:
    row = await db.first("SELECT value FROM app_meta WHERE key='data_version'")
    return str(row[0]) if row else ""


async def _load_reference(db: DB) -> dict[str, list[Any]]:
    grouped: dict[str, list[Any]] = {kind: [] for kind in REF_KINDS}
    for kind, data in await db.rows("SELECT kind, data FROM ref_rows ORDER BY kind, seq"):
        if kind in grouped:
            grouped[kind].append(json.loads(data))
    return grouped


def _tuples(rows: list[Any]) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in rows]


def build_reference(grouped: dict[str, list[Any]]) -> tuple[menu_reco.Data | None, dict[str, Any]]:
    """ref_rows → (menu_reco.Data, menu_stores용 값). 참고자료가 비어 있으면 Data는 None(카탈로그만으로 추천)."""
    reference = None
    if grouped["menus"] and grouped["columns"]:
        batch = grouped["batch"][0] if grouped["batch"] else ""
        reference = menu_reco.build_data(str(batch), grouped["menus"], grouped["columns"],
                                         grouped["groups"], grouped["pairs"])
    extras = {
        "names": menu_stores.build_store_names([_tuples(grouped["names_scores"]), _tuples(grouped["names_review"]),
                                                _tuples(grouped["names_survey"])])
        if grouped["names_scores"] or grouped["names_review"] or grouped["names_survey"] else None,
        "facts": menu_stores.build_store_facts(_tuples(grouped["facts"])) if grouped["facts"] else None,
        "summaries": menu_stores.build_review_summaries(_tuples(grouped["summaries"])),
        "nutrition": menu_stores.build_franchise_nutrition(grouped["nutrition"]),
        "locations": menu_stores.build_locations(grouped["coords"]),
    }
    return reference, extras


def _prime() -> None:
    reference, extras = _state["reference"], _state["extras"]
    if reference is not None:
        menu_reco.prime(reference)
    if extras is not None:
        menu_stores.prime(**extras)


async def ensure(db: DB) -> None:
    """카탈로그와 참고자료를 준비한다. 바뀌지 않았으면 D1을 한 행만 읽는다."""
    current = now()
    if _state["prepared"] is not None and current - _state["checked"] < REFRESH_SECONDS:
        return
    version = await data_version(db)
    if _state["prepared"] is None or version != _state["version"]:
        catalog = [json.loads(value) for value, in await db.rows("SELECT data FROM catalog ORDER BY id")]
        if not catalog:
            raise ValueError("빈 카탈로그")
        reference, extras = build_reference(await _load_reference(db))
        prepared = apply_reference(catalog, reference_tags(reference.columns, reference.menus) if reference else None)
        _state.update(version=version, catalog=catalog, prepared=prepared, reference=reference, extras=extras)
    _state["checked"] = current
    _prime()


def prepared_menus() -> list[dict[str, Any]]:
    """참고자료를 붙인 카탈로그(server.prepared_menus와 같은 값). ensure() 뒤에 쓴다."""
    menus = _state["prepared"]
    if menus is None:
        raise ValueError("카탈로그 준비 전")
    return menus


def reference() -> menu_reco.Data | None:
    return _state["reference"]


def reset() -> None:
    """시험용: 인스턴스 캐시를 비운다."""
    _state.update(version=None, checked=float("-inf"), catalog=None, prepared=None, reference=None, extras=None)
    _packs.clear()
    _pack_version[0] = None


# 메뉴-리뷰 근거(menu_review_pack) 인스턴스 캐시: 메뉴 ID → [(review_id, store_id, district)]
PACK_CACHE_TRIPLES = 80_000  # 메모리 상한(대략). 넘으면 오래된 메뉴부터 버린다.
IN_CHUNK = 90  # 한 문장 자리표시자 100개 한도 안
_packs: dict[str, list[tuple[str, str | None, str | None]]] = {}
_pack_version: list[Any] = [None]


def _remember(menu_id: str, triples: list[tuple[str, str | None, str | None]]) -> None:
    _packs[menu_id] = triples
    total = sum(len(value) for value in _packs.values())
    while total > PACK_CACHE_TRIPLES and len(_packs) > 1:
        oldest = next(iter(_packs))
        if oldest == menu_id:
            break
        total -= len(_packs.pop(oldest))


async def _triples(db: DB, menu_ids: list[str]) -> list[tuple[str, str, str | None, str | None]]:
    """(menu_id, review_id, store_id, district). 기존 trace JOIN review와 같은 행 집합."""
    if _pack_version[0] != _state["version"]:
        _packs.clear()
        _pack_version[0] = _state["version"]
    wanted = list(dict.fromkeys(menu_ids))
    # 이번 요청의 값은 여기 모은다(캐시 상한으로 도중에 밀려나도 결과에서 빠지지 않게).
    current: dict[str, list[tuple[str, str | None, str | None]]] = {
        menu_id: _packs[menu_id] for menu_id in wanted if menu_id in _packs}
    missing = [menu_id for menu_id in wanted if menu_id not in current]
    for start in range(0, len(missing), IN_CHUNK):
        chunk = missing[start:start + IN_CHUNK]
        loaded: dict[str, list[tuple[str, str | None, str | None]]] = {menu_id: [] for menu_id in chunk}
        rows = await db.rows(f"SELECT menu_id, data FROM menu_review_pack WHERE menu_id IN "
                             f"({','.join('?' * len(chunk))}) ORDER BY menu_id, part", *chunk)
        for menu_id, data in rows:
            loaded[menu_id].extend((str(r), s, d) for r, s, d in json.loads(data))
        current.update(loaded)
        for menu_id, triples in loaded.items():
            _remember(menu_id, triples)
    found: list[tuple[str, str, str | None, str | None]] = []
    for menu_id in wanted:
        found.extend((menu_id, r, s, d) for r, s, d in current[menu_id])
    return found


async def store_review_ids(db: DB, menu_id: str, store_id: str) -> list[str]:
    """이 메뉴가 연결된 이 매장의 리뷰 ID(매장 목록의 리뷰 수와 같은 집합)."""
    return sorted({review for _, review, store, _ in await _triples(db, [menu_id]) if store == store_id})


async def evidence(db: DB, menu_ids: list[str], district: str) -> dict[str, int]:
    """menu_stores.evidence와 같은 값(대표 메뉴 전체의 중복 없는 리뷰 수와 매장 수)."""
    reviews: set[str] = set()
    stores: set[str] = set()
    for _, review, store, place in await _triples(db, menu_ids):
        if district and place != district:
            continue
        reviews.add(review)
        if store is not None:
            stores.add(store)
    return {"reviews": len(reviews), "stores": len(stores)}


async def store_rows(db: DB, menu_ids: list[str], district: str) -> list[tuple[str, str, str, int]]:
    """menu_stores.store_rows와 같은 값: (메뉴 ID, 매장 ID, 구, 리뷰 수)."""
    counts: dict[tuple[str, Any, Any], set[str]] = {}
    for menu_id, review, store, place in await _triples(db, menu_ids):
        if district and place != district:
            continue
        counts.setdefault((menu_id, store, place), set()).add(review)
    return [(menu_id, store, place, len(reviews)) for (menu_id, store, place), reviews in counts.items()]
