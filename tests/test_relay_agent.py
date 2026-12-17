import importlib.util
import unittest
from pathlib import Path


AGENT_PATH = Path(__file__).resolve().parents[1] / "cloudflare" / "agent.py"
SPEC = importlib.util.spec_from_file_location("relay_agent_under_test", AGENT_PATH)
relay_agent = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(relay_agent)


class RelayAgentAllowlistTests(unittest.TestCase):
    def test_exact_console_and_engine_routes_are_allowed(self):
        allowed = (
            ("GET", "/"),
            ("GET", "/api/health"),
            ("GET", "/api/state"),
            ("GET", "/api/frame?format=jpeg&quality=72&max_width=1280"),
            ("GET", "/api/audio_tokens?seconds=2&require_wake=0"),
            ("GET", "/api/agent/state"),
            ("POST", "/api/action"),
            ("POST", "/api/batch"),
            ("POST", "/api/controller/action"),
            ("POST", "/api/frame_pump/start"),
            ("POST", "/api/settings"),
        )
        for method, path in allowed:
            with self.subTest(method=method, path=path):
                self.assertTrue(relay_agent.is_allowed_route(method, path))
                self.assertEqual(relay_agent.validate_route(method, path), path)

    def test_method_must_match_the_exact_path(self):
        refused = (
            ("POST", "/"),
            ("POST", "/api/health"),
            ("GET", "/api/action"),
            ("DELETE", "/api/state"),
            ("PUT", "/api/settings"),
            ("get", "/api/health"),
            ("post", "/api/action"),
        )
        for method, path in refused:
            with self.subTest(method=method, path=path):
                self.assertFalse(relay_agent.is_allowed_route(method, path))

    def test_unknown_and_near_miss_paths_are_refused(self):
        refused = (
            ("GET", "/health"),
            ("POST", "/action"),
            ("GET", "/api"),
            ("GET", "/api/"),
            ("GET", "/api/health/"),
            ("GET", "/api/health/extra"),
            ("GET", "/api/healthcheck"),
            ("POST", "/api/action/extra"),
            ("GET", "/api/unknown"),
            ("GET", "/api/stream"),
            ("GET", "/api/voice_stream"),
            ("GET", "/api/visual_stream"),
            ("GET", "/api/audio_stream"),
        )
        for method, path in refused:
            with self.subTest(method=method, path=path):
                self.assertFalse(relay_agent.is_allowed_route(method, path))

    def test_traversal_and_encoded_paths_are_refused(self):
        refused = (
            "/api/../api/health",
            "/api/%2e%2e/api/health",
            "/api%2fhealth",
            "/api%5chealth",
            "/api\\health",
            "//api/health",
            "api/health",
            "",
            " /api/health",
            "/api/health ",
            "/api/health#fragment",
        )
        for path in refused:
            with self.subTest(path=path):
                self.assertFalse(relay_agent.is_allowed_route("GET", path))

    def test_absolute_urls_are_refused(self):
        refused = (
            "http://127.0.0.1:8765/health",
            "https://example.com/api/health",
            "//example.com/api/health",
        )
        for path in refused:
            with self.subTest(path=path):
                self.assertFalse(relay_agent.is_allowed_route("GET", path))

    def test_query_credentials_are_refused(self):
        refused = (
            "/api/health?token=secret",
            "/api/health?access_token=secret",
            "/api/health?gate=secret",
            "/api/health?authorization=secret",
            "/api/health?api_key=secret",
            "/api/health?TOKEN=secret",
        )
        for path in refused:
            with self.subTest(path=path):
                self.assertFalse(relay_agent.is_allowed_route("GET", path))

    def test_ordinary_query_values_are_preserved(self):
        path = "/api/find?name=Save&control_type=Button"
        self.assertEqual(relay_agent.validate_route("GET", path), path)

    def test_non_text_method_or_path_is_refused(self):
        self.assertFalse(relay_agent.is_allowed_route(None, "/api/health"))
        self.assertFalse(relay_agent.is_allowed_route("GET", None))
        self.assertFalse(relay_agent.is_allowed_route("GET", 123))


if __name__ == "__main__":
    unittest.main()
