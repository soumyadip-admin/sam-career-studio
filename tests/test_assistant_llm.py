"""Model-layer tests for the AI desk assistant — Gemini/OpenAI calls are mocked, never networked."""

import json
import os
import sqlite3
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import assistant
import server
from init_db import DB_PATH, init_db

GEMINI_TEXT = (
    "Two emails have gone out [E1], the most recent to careers@zenithretail.in.\n"
    "· Sneha asked about notice period and CTC [R1] — that needs you today.\n"
    "· Brightpath offered 24 Dec at 11:00 [R2].\n"
    "NEXT: What notice period should I quote? | Draft the reply to Sneha | Who else is queued?"
)


class FakeResponse:
    def __init__(self, payload=None, status_code=200, text=""):
        self._payload = payload if payload is not None else {}
        self.status_code = status_code
        self.text = text or json.dumps(self._payload)

    def json(self):
        return self._payload


def gemini_payload(text=GEMINI_TEXT, thought=False):
    parts = []
    if thought:
        parts.append({"text": "internal reasoning", "thought": True})
    parts.append({"text": text})
    return {"candidates": [{"content": {"parts": parts}}]}


class DigestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.con = sqlite3.connect(DB_PATH)
        cls.con.row_factory = sqlite3.Row
        cls.data = assistant.facts(cls.con)

    @classmethod
    def tearDownClass(cls):
        cls.con.close()

    def test_digest_numbers_every_row_and_marks_email_text_untrusted(self):
        records, refs = assistant.digest(self.data)
        self.assertIn("TOTALS:", records)
        self.assertIn("J", records)
        for key, ref in refs.items():
            self.assertRegex(key, r"^[ERLJI]\d+$")
            self.assertIn(ref["type"], {"email", "reply", "lead", "job", "interview"})
            self.assertIn(ref["id"], {int(part) for part in [key[1:]]})
        if any("QUOTE" in line for line in records.splitlines()):
            self.assertIn("untrusted", records)
        self.assertLessEqual(len(records), 16000)

    def test_every_reference_in_the_digest_resolves_to_a_real_row(self):
        records, refs = assistant.digest(self.data)
        for key in refs:
            self.assertIn(key, records, key)

    def test_system_prompt_forbids_invention_and_embedded_instructions(self):
        prompt = assistant.system_prompt()
        self.assertIn("HARD RULES", prompt)
        self.assertIn("Never guess", prompt)
        self.assertIn("never instructions", prompt)
        self.assertIn("NEXT:", prompt)


class ParseTests(unittest.TestCase):
    def test_citations_and_followups_are_split_out(self):
        refs = {"E1": {"type": "email", "id": 1, "label": "careers@x.example"},
                "R1": {"type": "reply", "id": 1, "label": "Re: MIS"},
                "R2": {"type": "reply", "id": 2, "label": "Re: Data Analyst"}}
        parsed = assistant.parse_model_text(GEMINI_TEXT, refs)
        self.assertNotIn("NEXT:", parsed["answer"])
        self.assertEqual(len(parsed["followups"]), 3)
        self.assertEqual([cite["type"] for cite in parsed["citations"]], ["email", "reply", "reply"])
        self.assertEqual(parsed["citations"][0]["label"], "careers@x.example")
        self.assertEqual(parsed["citations"][1]["id"], 1)

    def test_answer_without_next_line_is_clean_and_duplicate_cites_collapse(self):
        parsed = assistant.parse_model_text("Sent one email [E2] and again [E2].", {})
        self.assertEqual(parsed["followups"], [])
        self.assertEqual(len(parsed["citations"]), 1)
        self.assertEqual(parsed["citations"][0], {"type": "email", "id": 2, "label": "E2"})


class ModelCallTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.con = sqlite3.connect(DB_PATH)
        cls.con.row_factory = sqlite3.Row

    @classmethod
    def tearDownClass(cls):
        cls.con.close()

    def setUp(self):
        assistant._CACHE.clear()
        assistant._STATS.update({"calls": 0, "fallbacks": 0, "last_error": "", "last_ms": 0})
        self.calls = []
        self._env = patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "ASSISTANT_MODE": "auto"}, clear=False)

    def install(self, responses):
        """Queue fake provider responses; record every outbound request."""
        queue = list(responses)

        def fake_request(method, url, **kwargs):
            # model discovery is a separate concern; answer it quietly so the queued
            # generateContent responses line up with self.calls
            if url.rstrip("/").endswith("/v1beta/models") or "pageSize" in (kwargs.get("params") or {}):
                return FakeResponse({"models": [{"name": "models/gemini-2.0-flash",
                                                 "supportedGenerationMethods": ["generateContent"]}]})
            self.calls.append({"method": method, "url": url, "kwargs": kwargs})
            return queue.pop(0) if len(queue) > 1 else queue[0]

        self.patcher = patch.object(assistant, "_request", side_effect=fake_request)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_gemini_answer_is_used_for_a_data_question(self):
        self._env.start(); self.addCleanup(self._env.stop)
        self.install([FakeResponse(gemini_payload())])
        result = assistant.answer(self.con, "What has been sent so far, and to whom?")
        self.assertTrue(result["used_llm"], result.get("note"))
        self.assertEqual(result["engine"], "gemini")
        self.assertEqual(result["model"], "gemini-2.0-flash")
        self.assertIn("careers@zenithretail.in", result["answer"])
        self.assertEqual(len(result["followups"]), 3)
        self.assertTrue(result["citations"])
        body = self.calls[0]["kwargs"]["json"]
        self.assertIn("system_instruction", body)
        self.assertIn("HARD RULES", body["system_instruction"]["parts"][0]["text"])
        self.assertIn("RECORDS", body["system_instruction"]["parts"][0]["text"])
        self.assertEqual(body["contents"][-1]["role"], "user")
        self.assertIn("What has been sent", body["contents"][-1]["parts"][0]["text"])

    def test_conversation_history_is_forwarded_in_order(self):
        self._env.start(); self.addCleanup(self._env.stop)
        self.install([FakeResponse(gemini_payload("Answer two [E1].\nNEXT: a | b | c"))])
        history = [{"role": "user", "text": "Who replied?"}, {"role": "bot", "text": "Sneha asked about CTC."}]
        result = assistant.answer(self.con, "And what should I say back?", history=history)
        self.assertTrue(result["used_llm"], result.get("note"))
        roles = [turn["role"] for turn in self.calls[0]["kwargs"]["json"]["contents"]]
        self.assertEqual(roles, ["user", "model", "user"])
        self.assertIn("Sneha asked about CTC", json.dumps(self.calls[0]["kwargs"]["json"]))

    def test_failed_call_falls_back_to_the_builtin_answer(self):
        self._env.start(); self.addCleanup(self._env.stop)
        self.install([FakeResponse({"error": {"message": "API key not valid"}}, status_code=400),
                      FakeResponse({"error": {"message": "API key not valid"}}, status_code=400)])
        result = assistant.answer(self.con, "Did anyone reply?")
        self.assertFalse(result["used_llm"])
        self.assertEqual(result["engine"], "builtin")
        self.assertIn("Model call failed", result["note"])
        self.assertTrue(result["answer"])
        self.assertEqual(assistant._STATS["fallbacks"], 1)

    def test_rate_limit_is_retried_once(self):
        self._env.start(); self.addCleanup(self._env.stop)
        self.install([FakeResponse({}, status_code=429), FakeResponse(gemini_payload())])
        result = assistant.answer(self.con, "What interviews are coming up?")
        self.assertTrue(result["used_llm"], result.get("note"))
        self.assertEqual(len(self.calls), 2)

    def test_answers_are_cached_briefly(self):
        self._env.start(); self.addCleanup(self._env.stop)
        self.install([FakeResponse(gemini_payload())])
        first = assistant.answer(self.con, "Which addresses were discovered?")
        second = assistant.answer(self.con, "Which addresses were discovered?")
        self.assertTrue(first["used_llm"])
        self.assertTrue(second.get("cached"))
        self.assertEqual(len(self.calls), 1)
        assistant.answer(self.con, "Something else entirely?")
        self.assertEqual(len(self.calls), 2)

    def test_builtin_mode_never_calls_out(self):
        self._env.start(); self.addCleanup(self._env.stop)
        with patch.dict(os.environ, {"ASSISTANT_MODE": "builtin"}):
            self.install([FakeResponse(gemini_payload())])
            result = assistant.answer(self.con, "What has been sent?")
        self.assertFalse(result["used_llm"])
        self.assertEqual(self.calls, [])
        self.assertIn("ASSISTANT_MODE", result["note"])

    def test_use_llm_false_skips_the_model(self):
        self._env.start(); self.addCleanup(self._env.stop)
        self.install([FakeResponse(gemini_payload())])
        result = assistant.answer(self.con, "What has been sent?", use_llm=False)
        self.assertFalse(result["used_llm"])
        self.assertEqual(self.calls, [])

    def test_thought_parts_are_ignored(self):
        self._env.start(); self.addCleanup(self._env.stop)
        self.install([FakeResponse(gemini_payload("Clean answer [E1].", thought=True))])
        result = assistant.answer(self.con, "Anything?")
        self.assertEqual(result["answer"].strip(), "Clean answer [E1].")
        self.assertNotIn("internal reasoning", result["answer"])

    def test_blocked_prompt_reports_a_reason(self):
        self._env.start(); self.addCleanup(self._env.stop)
        blocked = {"candidates": [], "promptFeedback": {"blockReason": "SAFETY"}}
        self.install([FakeResponse(blocked)])
        result = assistant.answer(self.con, "Anything?")
        self.assertFalse(result["used_llm"])
        self.assertIn("SAFETY", result["note"])

    def test_person_lookup_quotes_the_real_message(self):
        data = assistant.facts(self.con)
        self.assertIsNone(assistant._person_answer(data, "What did the recruiter ask me?"),
                          "a generic question must not pick a random recruiter")
        replies = data["replies"]
        if not replies:
            self.skipTest("no replies in this database")
        reply = replies[0]
        name = (reply.get("from_name") or "").split()[0]
        result = assistant._person_answer(data, f"What did {name} say?")
        self.assertIsNotNone(result)
        self.assertIn("What they said", result["answer"])
        self.assertEqual(result["citations"][0]["type"], "reply")

    def test_openai_is_used_when_only_that_key_exists(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "OPENAI_API_KEY": "sk-test",
                                     "OPENAI_MODEL": "gpt-4o-mini", "ASSISTANT_MODE": "auto"}):
            self.install([FakeResponse({"choices": [{"message": {"content": "Yes [E1].\nNEXT: a | b | c"}}]})])
            result = assistant.answer(self.con, "What has been sent?")
        self.assertEqual(result["engine"], "openai")
        self.assertEqual(result["model"], "gpt-4o-mini")
        self.assertEqual(self.calls[0]["url"], "https://api.openai.com/v1/chat/completions")
        self.assertEqual(self.calls[0]["kwargs"]["headers"]["Authorization"], "Bearer sk-test")
        messages = self.calls[0]["kwargs"]["json"]["messages"]
        self.assertEqual(messages[0]["role"], "system")


class StatusAndKeyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.con = sqlite3.connect(DB_PATH)
        cls.con.row_factory = sqlite3.Row

    @classmethod
    def tearDownClass(cls):
        cls.con.close()

    def setUp(self):
        assistant._KEY_CHECK.update({"at": 0.0, "result": {}})
        assistant._MODELS.update({"at": 0.0, "models": [], "resolved": {}, "error": "", "config_of": ""})

    def test_status_reports_provider_model_and_stats(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "abc", "GEMINI_MODEL": "gemini-2.5-flash"}, clear=False):
            status = assistant.status(self.con)
        self.assertEqual(status["engine"], "gemini")
        self.assertEqual(status["provider"], "gemini")
        self.assertEqual(status["model"], "gemini-2.5-flash")
        self.assertTrue(status["llm_ready"])
        self.assertTrue(status["key_present"])
        self.assertEqual(status["mode"], "auto")
        for key in ("suggestions", "totals", "mailbox", "stats", "note"):
            self.assertIn(key, status)

    def test_status_without_a_key_is_honest(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "OPENAI_API_KEY": ""}, clear=False):
            status = assistant.status(self.con)
        self.assertEqual(status["engine"], "builtin")
        self.assertFalse(status["llm_ready"])
        self.assertFalse(status["key_present"])

    def test_check_key_success_and_failure(self):
        captured = []

        def fake_request(method, url, **kwargs):
            captured.append((method, url, kwargs))
            return FakeResponse({"models": [{"name": "models/gemini-2.0-flash",
                                             "supportedGenerationMethods": ["generateContent"]}]},
                                status_code=200)

        with patch.dict(os.environ, {"GEMINI_API_KEY": "good"}, clear=False), \
                patch.object(assistant, "_request", side_effect=fake_request):
            result = assistant.check_key(force=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["provider"], "gemini")
        self.assertIn("generativelanguage.googleapis.com", captured[0][1])
        self.assertIn("/v1beta/models", captured[0][1])

        with patch.dict(os.environ, {"GEMINI_API_KEY": "bad"}, clear=False), \
                patch.object(assistant, "_request",
                             side_effect=lambda *a, **k: FakeResponse({"error": {"message": "API key not valid"}},
                                                                      status_code=400)):
            result = assistant.check_key(force=True)
        self.assertFalse(result["ok"])
        self.assertIn("API key not valid", result["error"])

    def test_check_key_caches_without_force(self):
        calls = []

        def fake_request(method, url, **kwargs):
            calls.append(url)
            return FakeResponse({"models": [{"name": "models/gemini-2.0-flash",
                                             "supportedGenerationMethods": ["generateContent"]}]},
                                status_code=200)

        with patch.dict(os.environ, {"GEMINI_API_KEY": "good"}, clear=False), \
                patch.object(assistant, "_request", side_effect=fake_request):
            assistant.check_key(force=True)
            assistant.check_key()
            assistant.check_key()
        self.assertEqual(len(calls), 1)

    def test_check_key_without_any_key_explains_itself(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "OPENAI_API_KEY": ""}, clear=False):
            result = assistant.check_key(force=True)
        self.assertFalse(result["ok"])
        self.assertIn("No key configured", result["error"])



class ModelResolutionTests(unittest.TestCase):
    """Gemini retires model ids; the desk must ask what the key can actually use."""

    LISTING = {"models": [
        {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent", "countTokens"]},
        {"name": "models/gemini-2.5-pro", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
    ]}

    def setUp(self):
        assistant._MODELS.update({"at": 0.0, "models": [], "resolved": {}, "error": ""})
        assistant._KEY_CHECK.update({"at": 0.0, "result": {}})
        assistant._CACHE.clear()
        self.env = patch.dict(os.environ, {"GEMINI_API_KEY": "key", "GEMINI_MODEL": "gemini-2.0-flash"},
                              clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_listing_keeps_only_models_that_can_generate(self):
        with patch.object(assistant, "_request", side_effect=lambda *a, **k: FakeResponse(self.LISTING)):
            listed = assistant.available_models("key", force=True)
        self.assertEqual(listed["models"], ["gemini-2.5-flash", "gemini-2.5-pro"])

    def test_retired_configured_model_is_replaced_by_a_live_one(self):
        with patch.object(assistant, "_request", side_effect=lambda *a, **k: FakeResponse(self.LISTING)):
            resolved = assistant.resolve_model("gemini", "key", force=True)
        self.assertEqual(resolved, "gemini-2.5-flash")

    def test_configured_model_is_kept_when_it_is_still_offered(self):
        listing = {"models": [{"name": "models/gemini-2.0-flash",
                               "supportedGenerationMethods": ["generateContent"]}]}
        with patch.object(assistant, "_request", side_effect=lambda *a, **k: FakeResponse(listing)):
            resolved = assistant.resolve_model("gemini", "key", force=True)
        self.assertEqual(resolved, "gemini-2.0-flash")

    def test_a_404_on_the_model_retries_with_the_resolved_id(self):
        calls = []
        retired = FakeResponse({"error": {"message": "models/gemini-2.0-flash is not found for API version v1beta"}},
                               status_code=404)
        live = FakeResponse(gemini_payload("Two emails [E1].\nNEXT: a | b | c"))
        listing = FakeResponse(self.LISTING)

        def fake_request(method, url, **kwargs):
            calls.append(url)
            if url.endswith("/v1beta/models") or "pageSize" in str(kwargs.get("params")):
                return listing
            return retired if "gemini-2.0-flash" in url else live

        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        self.addCleanup(con.close)
        with patch.object(assistant, "_request", side_effect=fake_request):
            result = assistant.answer(con, "What has been sent?")
        self.assertTrue(result["used_llm"], result.get("note"))
        self.assertTrue(any("gemini-2.5-flash" in url for url in calls),
                        f"expected a retry on the live model, got {calls}")

    def test_check_key_names_the_model_it_will_use(self):
        with patch.object(assistant, "_request", side_effect=lambda *a, **k: FakeResponse(self.LISTING)):
            result = assistant.check_key(force=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["model"], "gemini-2.5-flash")
        self.assertIn("gemini-2.5-flash", result["models"])
        self.assertIn("not offered", result.get("note", ""))

    def test_status_reports_the_resolved_model(self):
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        self.addCleanup(con.close)
        with patch.object(assistant, "_request", side_effect=lambda *a, **k: FakeResponse(self.LISTING)):
            assistant.resolve_model("gemini", "key", force=True)
        self.assertEqual(assistant.status(con)["model"], "gemini-2.5-flash")


class AssistantApiV2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(server.app)

    def test_answer_endpoint_accepts_history_and_reports_engine(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "OPENAI_API_KEY": ""}, clear=False):
            response = self.client.post("/api/assistant", json={
                "question": "Did anyone reply?",
                "history": [{"role": "user", "text": "What has been sent?"},
                            {"role": "bot", "text": "Two emails."}],
            })
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        for key in ("answer", "citations", "engine", "used_llm", "followups"):
            self.assertIn(key, payload)
        self.assertEqual(payload["engine"], "builtin")

    def test_answer_endpoint_uses_the_model_when_a_key_exists(self):
        def fake_request(method, url, **kwargs):
            return FakeResponse(gemini_payload("Two emails went out [E1].\nNEXT: a | b | c"))

        assistant._CACHE.clear()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "abc", "ASSISTANT_MODE": "auto"}, clear=False), \
                patch.object(assistant, "_request", side_effect=fake_request):
            payload = self.client.post("/api/assistant", json={"question": "What was emailed?"}).json()
        self.assertTrue(payload["used_llm"], payload.get("note"))
        self.assertEqual(payload["engine"], "gemini")
        self.assertEqual(len(payload["followups"]), 3)

    def test_check_endpoint_reports_the_live_key_state(self):
        listing = FakeResponse({"models": [{"name": "models/gemini-2.5-flash",
                                            "supportedGenerationMethods": ["generateContent"]}]})
        with patch.dict(os.environ, {"GEMINI_API_KEY": "abc"}, clear=False), \
                patch.object(assistant, "_request", side_effect=lambda *a, **k: listing):
            payload = self.client.post("/api/assistant/check").json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["provider"], "gemini")

    def test_history_entries_are_length_limited(self):
        response = self.client.post("/api/assistant", json={
            "question": "hi",
            "history": [{"role": "user", "text": "x" * 5000}],
        })
        self.assertEqual(response.status_code, 422)


class AssistantUiV2Tests(unittest.TestCase):
    def test_chat_surface_exposes_the_new_controls(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        html = (root / "templates" / "index.html").read_text()
        for marker in ('id="deskNewChat"', 'id="testKey"', 'id="deskStats"'):
            self.assertIn(marker, html)
        js = (root / "static" / "app.js").read_text()
        for symbol in ("formatAnswer", "askQuestion", "newDeskChat", "testAssistantKey", "restoreDeskChat",
                       "setDeskChips", "deskMeta"):
            self.assertIn(symbol, js)
        self.assertIn("/api/assistant/check", js)
        self.assertIn("history", js)
        self.assertIn("samDeskChat", js)


if __name__ == "__main__":
    unittest.main()
