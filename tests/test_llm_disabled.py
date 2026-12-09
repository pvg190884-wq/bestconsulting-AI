"""Regression tests: the safe mode must make zero external LLM requests."""
import unittest

from app.config import settings
from app.services.llm_service import LLMService
from app.core.exceptions import LLMUnavailableException


class NoNetworkClient:
    def __init__(self):
        self.calls = 0

    async def post(self, *args, **kwargs):
        self.calls += 1
        raise AssertionError("Unexpected outbound LLM request")


class LLMDisabledTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.original_enabled = settings.LLM_ENABLED
        self.original_key = settings.OPENROUTER_API_KEY
        settings.LLM_ENABLED = False
        # Even with a configured secret, disabled mode must remain closed.
        settings.OPENROUTER_API_KEY = "test-secret-must-not-be-used"
        self.service = LLMService()
        self.network = NoNetworkClient()
        self.service.http = self.network

    async def asyncTearDown(self):
        settings.LLM_ENABLED = self.original_enabled
        settings.OPENROUTER_API_KEY = self.original_key

    async def test_all_provider_routes_are_blocked_before_network(self):
        self.assertFalse(self.service.is_available())
        for provider in ("openai", "deepseek", "claude", "qwen"):
            with self.subTest(provider=provider):
                with self.assertRaises(LLMUnavailableException):
                    await self.service.generate(provider, [{"role": "user", "content": "hello"}])
        self.assertEqual(self.network.calls, 0)

    async def test_web_search_is_disabled_before_network(self):
        result = await self.service.web_search("latest news")
        self.assertIn("отключён", result.lower())
        self.assertEqual(self.network.calls, 0)


if __name__ == "__main__":
    unittest.main()
