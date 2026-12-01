"""Cloudflare Worker 코드 단위 시험(CPython + 가짜 D1·가짜 AI). 실행: cloudflare 폴더에서 npm test."""

import asyncio
import base64
import dataclasses
import hashlib
import json
import os
import secrets
import sys
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "pickmenu"), str(ROOT / "cloudflare" / "src"), str(Path(__file__).resolve().parent)]

from cryptography.fernet import Fernet

os.environ["PICKMENU_ACCOUNT_KEYS"] = json.dumps({"encryption": Fernet.generate_key().decode(),
                                                  "lookup": secrets.token_hex(32)})

import auth
import llm
from cf import accounts
from cf.ai import config, service, workers_ai
from cf.ai.base import Completion, ProviderError
from cf.d1 import DB, DatabaseError
from fake_d1 import FakeD1


def run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def request(text: str = "국물", purpose: str = llm.PURPOSE_CONDITIONS, wait: bool = True) -> llm.ChatRequest:
    return llm.ChatRequest(purpose, "조건을 JSON으로", {"history": [text]}, wait=wait)


class FakeProvider:
    name = "fake"

    def __init__(self, outcomes: list[Any] | None = None, delay: float = 0.0) -> None:
        self.outcomes = list(outcomes or [])
        self.delay = delay
        self.calls = 0

    def model_for(self, req: llm.ChatRequest) -> str:
        return config.DEFAULT_MOOD_MODEL if req.purpose == llm.PURPOSE_MOOD else config.DEFAULT_MODEL

    async def complete(self, req: llm.ChatRequest, model: str) -> Completion:
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        outcome = self.outcomes.pop(0) if self.outcomes else {"soup": "yes"}
        if isinstance(outcome, Exception):
            raise outcome
        return Completion(outcome, model, prompt_tokens=1000, output_tokens=200)


def settings(**changes: Any) -> config.Settings:
    base = dataclasses.replace(config.settings(), timeout_seconds=2.0, retries=2, daily_neurons=9000.0,
                               monthly_usd=0.0, user_daily=40, cache_hours=12.0)
    return dataclasses.replace(base, **changes)


class AIServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.d1 = FakeD1()
        patcher = mock.patch.object(service, "BACKOFF_SECONDS", 0.0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make(self, provider: Any, **changes: Any) -> service.AIService:
        return service.AIService(DB(self.d1), provider, settings(**changes))

    def test_success_records_usage_and_cost(self) -> None:
        provider = FakeProvider([{"soup": "yes", "spice": "mild"}])
        result = run(self.make(provider).complete(request(), subject="user:1"))
        self.assertEqual(result, {"soup": "yes", "spice": "mild"})
        self.assertEqual(self.d1.scalar("SELECT status FROM ai_calls"), "ok")
        self.assertEqual(self.d1.scalar("SELECT prompt_tokens FROM ai_calls"), 1000)
        calls, neurons, usd = self.d1.conn.execute("SELECT calls, neurons, usd FROM ai_usage_daily").fetchone()
        expected_usd, expected_neurons = config.cost(config.DEFAULT_MODEL, 1000, 200)
        self.assertEqual(calls, 1)
        self.assertAlmostEqual(neurons, expected_neurons)
        self.assertAlmostEqual(usd, expected_usd)
        # qwen3.8-27b: 입력 $0.45/M, 출력 $3.20/M
        self.assertAlmostEqual(expected_usd, (1000 * 0.45 + 200 * 3.20) / 1e6)

    def test_local_ollama_is_not_billed(self) -> None:
        provider = FakeProvider()
        provider.name = "ollama"
        run(self.make(provider).complete(request()))
        self.assertEqual(self.d1.scalar("SELECT neurons FROM ai_usage_daily"), 0)
        self.assertEqual(self.d1.scalar("SELECT prompt_tokens FROM ai_usage_daily"), 1000)

    def test_same_request_uses_cache(self) -> None:
        provider = FakeProvider([{"soup": "yes"}, {"soup": "no"}])
        ai = self.make(provider)
        first = run(ai.complete(request("국물"), subject="user:1"))
        second = run(ai.complete(request("국물"), subject="user:2"))
        self.assertEqual(first, second)
        self.assertEqual(provider.calls, 1)
        run(ai.complete(request("다른 말"), subject="user:1"))
        self.assertEqual(provider.calls, 2)

    def test_daily_budget_stops_only_ai(self) -> None:
        self.d1.conn.execute("INSERT INTO ai_usage_daily (day,calls,prompt_tokens,output_tokens,neurons,usd) "
                             "VALUES (?,1,0,0,9000,0)", (service.usage_day(),))
        provider = FakeProvider()
        with self.assertRaises(llm.Unavailable) as caught:
            run(self.make(provider).complete(request()))
        self.assertEqual(str(caught.exception), service.BUDGET)
        self.assertEqual(provider.calls, 0)
        self.assertEqual(self.d1.scalar("SELECT status FROM ai_calls"), "budget")

    def test_monthly_overage_cap(self) -> None:
        day = service.usage_day()
        self.d1.conn.execute("INSERT INTO ai_usage_daily (day,calls,prompt_tokens,output_tokens,neurons,usd) "
                             "VALUES (?,1,0,0,12000,0)", (day,))
        # 일일 상한을 무료량보다 높게 잡아도 월 초과 비용 상한(0달러)이면 무료량 소진 뒤 멈춘다.
        with self.assertRaises(llm.Unavailable):
            run(self.make(FakeProvider(), daily_neurons=50000.0, monthly_usd=0.0).complete(request()))
        # 월 상한 1달러: 초과 2,000 neurons = $0.022 → 허용
        result = run(self.make(FakeProvider(), daily_neurons=50000.0, monthly_usd=1.0).complete(request("x")))
        self.assertEqual(result, {"soup": "yes"})

    def test_user_daily_quota(self) -> None:
        provider = FakeProvider()
        ai = self.make(provider, user_daily=2)
        run(ai.complete(request("하나"), subject="user:7"))
        run(ai.complete(request("둘"), subject="user:7"))
        with self.assertRaises(llm.Unavailable) as caught:
            run(ai.complete(request("셋"), subject="user:7"))
        self.assertEqual(str(caught.exception), service.USER_LIMIT)
        run(ai.complete(request("셋"), subject="user:8"))  # 다른 사용자는 영향 없음
        run(ai.complete(request("하나"), subject="user:7"))  # 캐시된 답은 한도를 쓰지 않는다
        self.assertEqual(provider.calls, 3)
        stored = [key for key, in self.d1.conn.execute("SELECT key FROM rate_counters")]
        self.assertTrue(all("user:7" not in key for key in stored))  # 사용자 식별값은 해시로만

    def test_transient_errors_retry_with_limit(self) -> None:
        provider = FakeProvider([ProviderError("429", transient=True), ProviderError("503", transient=True),
                                 {"soup": "yes"}])
        self.assertEqual(run(self.make(provider).complete(request())), {"soup": "yes"})
        self.assertEqual(provider.calls, 3)

        provider = FakeProvider([ProviderError("busy", transient=True)] * 10)
        with self.assertRaises(llm.Unavailable) as caught:
            run(self.make(provider, retries=2).complete(request("y")))
        self.assertEqual(str(caught.exception), service.FAILED)
        self.assertEqual(provider.calls, 3)  # 1회 + 재시도 2회, 무한 재시도 없음

    def test_backoff_grows_exponentially(self) -> None:
        sleeps: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)

        provider = FakeProvider([ProviderError("busy", transient=True)] * 3)
        with (mock.patch.object(service, "BACKOFF_SECONDS", 0.5),
              mock.patch.object(service.random, "uniform", return_value=0.0),
              mock.patch.object(service.asyncio, "sleep", fake_sleep),
              self.assertRaises(llm.Unavailable)):
            run(self.make(provider, retries=2).complete(request()))
        self.assertEqual(sleeps, [0.5, 1.0])

    def test_permanent_error_and_optional_requests_do_not_retry(self) -> None:
        provider = FakeProvider([ProviderError("invalid json"), {"soup": "yes"}])
        with self.assertRaises(llm.Unavailable):
            run(self.make(provider).complete(request()))
        self.assertEqual(provider.calls, 1)
        provider = FakeProvider([ProviderError("busy", transient=True), {"mood": "x"}])
        with self.assertRaises(llm.Unavailable):
            run(self.make(provider).complete(request(purpose=llm.PURPOSE_MOOD, wait=False)))
        self.assertEqual(provider.calls, 1)

    def test_timeout(self) -> None:
        provider = FakeProvider(delay=1.0)
        with self.assertRaises(llm.Unavailable):
            run(self.make(provider, timeout_seconds=0.05, retries=0).complete(request()))
        self.assertEqual(self.d1.scalar("SELECT status FROM ai_calls"), "timeout")

    def test_provider_off_and_database_failure(self) -> None:
        with self.assertRaises(llm.Unavailable) as caught:
            run(self.make(None).complete(request()))
        self.assertEqual(str(caught.exception), service.OFF)
        self.d1.fail = True
        with self.assertRaises(llm.Unavailable):
            run(self.make(FakeProvider()).complete(request()))

    def test_logs_do_not_contain_user_text(self) -> None:
        run(self.make(FakeProvider()).complete(request("내 비밀 메시지"), subject="user:1"))
        dump = "\n".join(self.d1.conn.iterdump())  # 기록·캐시(키는 sha256, 값은 모델 출력)에 입력 원문이 없다
        self.assertNotIn("내 비밀 메시지", dump)
        self.assertNotIn("user:1", dump)


class WorkersAITest(unittest.TestCase):
    def test_build_inputs_for_qwen(self) -> None:
        req = llm.condition_request(["안 매운 국물"], ["한식"])
        inputs = workers_ai.build_inputs(req, "@cf/qwen/qwen3.8-27b", settings(reasoning="low"))
        self.assertEqual(inputs["reasoning_effort"], "low")
        self.assertEqual(inputs["max_completion_tokens"], settings().condition_max_tokens)
        self.assertNotIn("max_tokens", inputs)
        self.assertIn(inputs["response_format"]["type"], {"json_schema", "json_object"})
        self.assertFalse(inputs["stream"])
        self.assertEqual(inputs["messages"][0]["role"], "system")

    def test_reasoning_off_disables_thinking(self) -> None:
        req = llm.condition_request(["국물"], ["한식"])
        inputs = workers_ai.build_inputs(req, "@cf/qwen/qwen3.8-27b", settings(reasoning="off"))
        self.assertEqual(inputs["chat_template_kwargs"], {"enable_thinking": False})
        self.assertNotIn("reasoning_effort", inputs)
        mood = llm.ChatRequest(llm.PURPOSE_MOOD, "지시", {"stores": []})
        inputs = workers_ai.build_inputs(mood, "@cf/google/gemma-4-26b-a4b-it", settings(reasoning="low"))
        self.assertEqual(inputs["chat_template_kwargs"], {"enable_thinking": False})  # 한마디는 기본 off
        inputs = workers_ai.build_inputs(mood, "@cf/meta/llama-3.3-70b-instruct-fp8-fast", settings())
        self.assertNotIn("chat_template_kwargs", inputs)

    def test_build_inputs_limits_input_and_plain_fallback(self) -> None:
        req = llm.ChatRequest(llm.PURPOSE_CONDITIONS, "지시", {"history": ["가" * 10000]})
        inputs = workers_ai.build_inputs(req, "@cf/meta/llama-3.3-70b-instruct-fp8-fast", settings(max_input_chars=100),
                                         structured=False)
        self.assertLessEqual(len(inputs["messages"][1]["content"]), 100)
        self.assertIn("max_tokens", inputs)
        self.assertNotIn("reasoning_effort", inputs)
        self.assertNotIn("response_format", inputs)

    def test_read_output_formats(self) -> None:
        self.assertEqual(workers_ai.read_output({"response": "{}", "usage": {"prompt_tokens": 5, "completion_tokens": 2}}),
                         ("{}", 5, 2))
        self.assertEqual(workers_ai.read_output({"choices": [{"message": {"content": "{\"a\":1}"}}]}),
                         ("{\"a\":1}", None, None))
        with self.assertRaises(ProviderError):
            workers_ai.read_output({"response": ""})

    def test_parse_json_object_strips_thinking(self) -> None:
        text = "<think>음... {\"no\": 1}</think>\n```json\n{\"soup\": \"yes\"}\n```"
        self.assertEqual(llm.parse_json_object(text), {"soup": "yes"})
        with self.assertRaises(ValueError):
            llm.parse_json_object("모르겠어요")

    def test_provider_retries_without_response_format_once(self) -> None:
        class Binding:
            def __init__(self) -> None:
                self.inputs: list[dict[str, Any]] = []

            async def run(self, model: str, inputs: dict[str, Any]) -> Any:
                self.inputs.append(inputs)
                if "response_format" in inputs:
                    raise RuntimeError("AiError: response_format is not supported")
                return {"response": "{\"soup\": \"no\"}", "usage": {"prompt_tokens": 10, "completion_tokens": 3}}

        binding = Binding()
        provider = workers_ai.WorkersAIProvider(binding, settings())
        completion = run(provider.complete(request(), config.DEFAULT_MODEL))
        self.assertEqual(completion.data, {"soup": "no"})
        self.assertEqual(len(binding.inputs), 2)
        self.assertEqual((completion.prompt_tokens, completion.output_tokens), (10, 3))

    def test_transient_detection(self) -> None:
        self.assertTrue(workers_ai.transient(RuntimeError("3040: Capacity temporarily exceeded")))
        self.assertFalse(workers_ai.transient(RuntimeError("5006: invalid input")))

    def test_deprecated_models_are_known(self) -> None:
        self.assertNotIn(config.DEFAULT_MODEL, config.DEPRECATED)
        self.assertIn(config.DEFAULT_MODEL, config.PRICES)
        self.assertIn(config.DEFAULT_MOOD_MODEL, config.PRICES)


class AccountsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.d1 = FakeD1()
        self.db = DB(self.d1)

    def test_signup_login_profile_logout(self) -> None:
        token, account = run(accounts.signup(self.db, {"username": "tester_1", "password": "pass-word-1",
                                                        "profile": {"nickname": "시험", "spice": "mild"}}))
        self.assertEqual(account["user"]["username"], "t***")
        stored = self.d1.conn.execute("SELECT username, profile, password_hash FROM users").fetchone()
        self.assertNotIn("tester_1", stored[0])  # 아이디는 HMAC
        self.assertNotIn("시험", stored[1])  # 프로필은 암호화
        self.assertTrue(stored[2].startswith("scrypt$"))
        self.assertIsNone(self.d1.scalar("SELECT 1 FROM sessions WHERE token_hash=?", token))  # 토큰 원문 저장 안 함
        user_id = run(accounts.session_user_id(self.db, token))
        self.assertIsNotNone(user_id)
        profile = run(accounts.save_profile(self.db, user_id, {"soup": "yes"}))
        self.assertEqual((profile["soup"], profile["spice"]), ("yes", "mild"))
        run(accounts.logout(self.db, token))
        self.assertIsNone(run(accounts.session_user_id(self.db, token)))
        token, account = run(accounts.login(self.db, {"username": "tester_1", "password": "pass-word-1"}))
        self.assertEqual(account["profile"]["soup"], "yes")

    def test_duplicate_and_lockout(self) -> None:
        payload = {"username": "tester_2", "password": "pass-word-2", "profile": {}}
        run(accounts.signup(self.db, payload))
        with self.assertRaises(auth.AuthError) as caught:
            run(accounts.signup(self.db, payload))
        self.assertEqual(caught.exception.status, 409)
        for _ in range(auth.LOCK_FAILURES):
            with self.assertRaises(auth.AuthError) as caught:
                run(accounts.login(self.db, {"username": "tester_2", "password": "wrong-pass"}))
            self.assertEqual(caught.exception.status, 401)
        with self.assertRaises(auth.AuthError) as caught:
            run(accounts.login(self.db, payload))  # 맞는 비밀번호도 잠금 중에는 거절
        self.assertEqual(caught.exception.status, 429)

    def test_unknown_user_and_missing_keys(self) -> None:
        with self.assertRaises(auth.AuthError) as caught:
            run(accounts.login(self.db, {"username": "nobody_1", "password": "whatever-1"}))
        self.assertEqual(caught.exception.status, 401)
        with mock.patch.dict(os.environ, {"PICKMENU_ACCOUNT_KEYS": ""}), self.assertRaises(accounts.KeysMissing):
            run(accounts.signup(self.db, {"username": "tester_3", "password": "pass-word-3", "profile": {}}))

    def test_session_expiry(self) -> None:
        token, _ = run(accounts.signup(self.db, {"username": "tester_4", "password": "pass-word-4", "profile": {}}))
        self.d1.conn.execute("UPDATE sessions SET expires_at=?", (int(time.time()) - 1,))
        self.assertIsNone(run(accounts.session_user_id(self.db, token)))


class LegacyCompatibilityTest(unittest.TestCase):
    """기존 서버(hashlib.scrypt)로 만든 해시를 Pyodide(hashlib.scrypt 없음) 경로로 검증한다."""

    def test_hash_from_hashlib_verifies_without_hashlib_scrypt(self) -> None:
        if not hasattr(hashlib, "scrypt"):
            self.skipTest("이 Python에는 hashlib.scrypt가 없다")
        legacy = auth.hash_password("legacy-pass-123")
        saved = hashlib.scrypt
        del hashlib.scrypt
        try:
            self.assertTrue(auth.verify_password("legacy-pass-123", legacy))
            self.assertFalse(auth.verify_password("legacy-pass-124", legacy))
            made_on_worker = auth.hash_password("worker-pass-1")
        finally:
            hashlib.scrypt = saved
        self.assertTrue(auth.verify_password("worker-pass-1", made_on_worker))  # Worker가 만든 해시를 기존 서버도 검증

    def test_same_digest(self) -> None:
        if not hasattr(hashlib, "scrypt"):
            self.skipTest("이 Python에는 hashlib.scrypt가 없다")
        salt = base64.b64decode("AAAAAAAAAAAAAAAAAAAAAA==")
        expected = hashlib.scrypt(b"pw", salt=salt, **auth.SCRYPT, dklen=64)
        saved = hashlib.scrypt
        del hashlib.scrypt
        try:
            self.assertEqual(auth._scrypt(b"pw", salt, **auth.SCRYPT), expected)
        finally:
            hashlib.scrypt = saved


class MenuReviewPackTest(unittest.TestCase):
    """메뉴별 JSON 묶음으로 계산한 근거·가게 집계가 기존 행 단위 SQL(trace JOIN review) 결과와 같은지."""

    def setUp(self) -> None:
        import random

        from cf import data

        sys.path.insert(0, str(ROOT / "cloudflare" / "scripts"))
        import export_d1

        self.data = data
        data.reset()
        rng = random.Random(5)
        districts = ["장안구", "권선구", "팔달구", "영통구", None]
        self.triples = []
        for menu in range(40):
            count = 4000 if menu == 0 else rng.randint(0, 30)  # 0번은 여러 조각으로 나뉘는 큰 메뉴
            reviews = rng.sample(range(100_000), count)
            for review in sorted(reviews):
                store = None if rng.random() < 0.02 else f"SW_{rng.randint(0, 60):04d}"
                self.triples.append((f"MN_{menu:03d}", f"R{review:06d}", store, rng.choice(districts)))
        self.d1 = FakeD1()
        for statement in export_d1.inserts("menu_review_pack", "menu_id,part,data", export_d1.pack_rows(self.triples)):
            self.d1.conn.execute(statement)
        self.parts = self.d1.scalar("SELECT max(part) FROM menu_review_pack WHERE menu_id='MN_000'")
        self.old = sqlite3_memory(self.triples)

    def test_same_counts_as_row_sql(self) -> None:
        self.assertGreater(self.parts, 0)
        db = DB(self.d1)
        cases = [["MN_000", "MN_001", "MN_002"], [f"MN_{i:03d}" for i in range(40)], ["MN_005"], ["MN_999"]]
        for ids in cases:
            for district in ("", "팔달구", "영통구"):
                where = f"menu_id IN ({','.join('?' * len(ids))})" + (" AND district=?" if district else "")
                params = [*ids, *([district] if district else [])]
                reviews, stores = self.old.execute(
                    f"SELECT count(DISTINCT review_id), count(DISTINCT store_id) FROM menu_review WHERE {where}",
                    params).fetchone()
                self.assertEqual(run(self.data.evidence(db, ids, district)), {"reviews": reviews, "stores": stores})
                expected = sorted(self.old.execute(
                    f"SELECT menu_id, store_id, district, count(DISTINCT review_id) FROM menu_review WHERE {where} "
                    "GROUP BY menu_id, store_id, district", params).fetchall(), key=repr)
                self.assertEqual(sorted(run(self.data.store_rows(db, ids, district)), key=repr), expected)

    def test_small_cache_does_not_drop_menus(self) -> None:
        db = DB(self.d1)
        ids = [f"MN_{i:03d}" for i in range(40)]
        expected = run(self.data.evidence(db, ids, ""))
        self.data.reset()
        with mock.patch.object(self.data, "PACK_CACHE_TRIPLES", 10):
            self.assertEqual(run(self.data.evidence(db, ids, "")), expected)
            self.assertEqual(run(self.data.evidence(db, ids, "")), expected)

    def test_parts_fit_statement_limit(self) -> None:
        sizes = [len(data.encode("utf-8")) for data, in self.d1.conn.execute("SELECT data FROM menu_review_pack")]
        self.assertLessEqual(max(sizes), 60_000)

    def test_cache_cleared_on_data_version_change(self) -> None:
        db = DB(self.d1)
        run(self.data.evidence(db, ["MN_001"], ""))
        self.assertIn("MN_001", self.data._packs)
        self.data._state["version"] = "next"
        self.d1.conn.execute("DELETE FROM menu_review_pack")
        self.assertEqual(run(self.data.evidence(db, ["MN_001"], "")), {"reviews": 0, "stores": 0})


class StoreReviewsTest(unittest.TestCase):
    """매장 상세의 실제 리뷰: 이 메뉴·이 매장 리뷰만, 긍정/아쉬움(부정·혼합) 구분, 최근순 페이지."""

    def setUp(self) -> None:
        from cf import data, reviews

        sys.path.insert(0, str(ROOT / "cloudflare" / "scripts"))
        import export_d1

        self.reviews = reviews
        data.reset()
        self.d1 = FakeD1()
        triples = [("MN_001", f"R{i:02d}", "SW_A" if i < 12 else "SW_B", "권선구") for i in range(15)]
        triples.append(("MN_002", "R99", "SW_A", "권선구"))
        for statement in export_d1.inserts("menu_review_pack", "menu_id,part,data", export_d1.pack_rows(triples)):
            self.d1.conn.execute(statement)
        labels = ["긍정"] * 7 + ["부정", "혼합", "혼합", "중립", ""] + ["긍정"] * 3
        for i, label in enumerate(labels):
            self.d1.conn.execute("INSERT INTO review_text VALUES (?,?,?,?,?,?)",
                                 (f"R{i:02d}", label, 5, f"2026-08-{i + 1:02d}", "BAEMIN", f"리뷰 {i}"))
        self.d1.conn.execute("INSERT INTO review_text VALUES ('R99','긍정',5,'2026-09-30','BAEMIN','다른 메뉴')")
        self.db = DB(self.d1)

    def test_only_this_menu_and_store(self) -> None:
        result = run(self.reviews.store_reviews(self.db, "MN_001", "SW_A", "positive", 0))
        self.assertEqual(result["counts"], {"positive": 7, "mixed": 2, "negative": 1, "neutral": 1, "other": 1})
        self.assertEqual((result["total"], result["linked"], result["next"]), (7, 12, 5))
        self.assertEqual([r["text"] for r in result["reviews"]], ["리뷰 6", "리뷰 5", "리뷰 4", "리뷰 3", "리뷰 2"])
        self.assertEqual(result["reviews"][0]["date"], "2026-08-07")
        more = run(self.reviews.store_reviews(self.db, "MN_001", "SW_A", "positive", 5))
        self.assertEqual(([r["text"] for r in more["reviews"]], more["next"]), (["리뷰 1", "리뷰 0"], None))

    def test_negative_includes_mixed(self) -> None:
        result = run(self.reviews.store_reviews(self.db, "MN_001", "SW_A", "negative", 0))
        self.assertEqual([r["sentiment"] for r in result["reviews"]], ["혼합", "혼합", "부정"])
        self.assertEqual(run(self.reviews.store_reviews(self.db, "MN_001", "SW_X", "positive", 0))["total"], 0)

    def test_export_masks_contacts_and_skips_empty(self) -> None:
        import csv
        import tempfile

        import export_reviews

        self.assertEqual(export_reviews.mask("문의 010-1234-5678 a.b@test.co.kr"), "문의 (연락처 가림) (이메일 가림)")
        self.assertEqual(export_reviews.mask("2026.8.16 15000원 맛있어요"), "2026.8.16 15000원 맛있어요")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "reviews.csv"
            with path.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["review_row_id", "content", "rating", "created_at_KST", "platform", "reviewer"])
                writer.writerow(["R1", " 맛있어요\n최고 ", "5", "2026-08-01 12:00:00", "BAEMIN", "작성자"])
                writer.writerow(["R2", "  ", "4", "2026-08-02 12:00:00", "YOGIYO", "작성자"])
                writer.writerow(["R1", "중복", "5", "2026-08-01 12:00:00", "BAEMIN", "작성자"])
                writer.writerow(["R3", "별로", "-", "2026-08-03 12:00:00", "CPEATS", "작성자"])
            rows = list(export_reviews.review_rows(path, {"R1": "긍정"}))
        self.assertEqual(rows, [("R1", "긍정", 5, "2026-08-01", "BAEMIN", "맛있어요 최고"),
                                ("R3", "", None, "2026-08-03", "CPEATS", "별로")])
        self.assertNotIn("작성자", repr(rows))


def sqlite3_memory(triples: list[tuple[Any, ...]]) -> Any:
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE menu_review (menu_id TEXT, review_id TEXT, store_id TEXT, district TEXT, "
                 "PRIMARY KEY (menu_id, review_id))")
    conn.executemany("INSERT INTO menu_review VALUES (?,?,?,?)", triples)
    return conn


class D1WrapperTest(unittest.TestCase):
    def test_params_limit_and_errors(self) -> None:
        db = DB(FakeD1())
        with self.assertRaises(DatabaseError):
            run(db.all("SELECT 1", *range(101)))
        with self.assertRaises(DatabaseError):
            run(db.all("SELECT * FROM no_such_table"))

    def test_batch_is_atomic(self) -> None:
        d1 = FakeD1()
        db = DB(d1)
        with self.assertRaises(DatabaseError):
            run(db.batch([("INSERT INTO app_meta (key,value) VALUES (?,?)", ("a", "1")),
                          ("INSERT INTO no_such_table VALUES (1)", ())]))
        self.assertIsNone(d1.scalar("SELECT value FROM app_meta WHERE key='a'"))


if __name__ == "__main__":
    unittest.main()
