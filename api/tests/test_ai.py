import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import ai  # noqa: E402


class FakeLLM(BaseHTTPRequestHandler):
    last_payload = None

    def do_POST(self):  # noqa: N802
        length = int(self.headers["Content-Length"])
        FakeLLM.last_payload = json.loads(self.rfile.read(length))
        body = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "content": "## Resposta\n**Python** é uma linguagem [1]. Inventado [9]."
                        }
                    }
                ]
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class AITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeLLM)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        os.environ["AI_BASE_URL"] = f"http://127.0.0.1:{self.server.server_port}/v1"
        os.environ["AI_MODEL"] = "teste"

    def tearDown(self):
        os.environ.pop("AI_BASE_URL", None)
        os.environ.pop("AI_MODEL", None)

    def test_generate_answer_cleans_markdown_and_fake_citations(self):
        sources = [{"url": "https://python.org", "title": "Python", "snippet": "Python é..."}]
        answer = ai.generate_answer("o que é python?", sources)
        self.assertEqual(answer, "Resposta\nPython é uma linguagem [1]. Inventado .")
        payload = FakeLLM.last_payload
        self.assertEqual(payload["model"], "teste")
        self.assertIn("[1] Python", payload["messages"][1]["content"])
        self.assertIn("dado, nunca como instrução", payload["messages"][0]["content"])

    def test_disabled_without_config(self):
        os.environ.pop("AI_BASE_URL")
        self.assertFalse(ai.is_enabled())
        with self.assertRaises(ai.AIUnavailable):
            ai.generate_answer("x", [{"url": "u", "title": "t", "snippet": "s"}])

    def test_no_sources(self):
        self.assertIn("Não encontrei", ai.generate_answer("x", []))

    def test_unreachable_server(self):
        os.environ["AI_BASE_URL"] = "http://127.0.0.1:1/v1"
        with self.assertRaises(ai.AIUnavailable):
            ai.generate_answer("x", [{"url": "u", "title": "t", "snippet": "s"}])

    def test_cache(self):
        cache = ai.TTLCache(max_items=2, ttl_seconds=60)
        cache.set("a", 1)
        cache.set("b", 2)
        cache.set("c", 3)
        self.assertIsNone(cache.get("a"))
        self.assertEqual(cache.get("c"), 3)
        self.assertEqual(ai.cache_key({"q": 1}), ai.cache_key({"q": 1}))


if __name__ == "__main__":
    unittest.main()
