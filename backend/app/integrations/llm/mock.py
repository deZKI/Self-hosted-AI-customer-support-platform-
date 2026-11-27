"""Mock LLM provider for automated tests and demos."""

from __future__ import annotations

import html
import logging
from typing import AsyncGenerator, Dict, List, Optional

from app.integrations.llm.base import BaseLLMService

logger = logging.getLogger(__name__)


class MockProvider(BaseLLMService):
    """Deterministic responses — never used as a silent production fallback."""

    def __init__(self, model: str = "mock-model"):
        super().__init__(model=model)
        logger.warning("Using Mock LLM provider — tests/demos only")

    async def chat_completion(
        self,
        messages: List[Dict[str, str]],
        system_prompt: Optional[str] = None,
        stream: bool = True,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> AsyncGenerator[str, None]:
        user_message = ""
        for msg in reversed(messages):
            if msg.get("role") == "user":
                user_message = msg.get("content", "")
                break

        mock_response = self._generate_mock_response(user_message, system_prompt)

        if stream:
            words = mock_response.split()
            for i, word in enumerate(words):
                if i > 0:
                    word = " " + word
                yield word
        else:
            yield mock_response

    def _generate_mock_response(
        self, user_message: str, system_prompt: Optional[str] = None
    ) -> str:
        if not user_message:
            return "Hello! How can I help you?"

        if system_prompt and "小唯" in system_prompt:
            prefix = "我是小唯，"
        else:
            prefix = "I am an AI assistant. "

        lowered = user_message.lower()
        if "你好" in user_message or "hello" in lowered:
            return f"{prefix}Hello! Glad to help."
        if "тест" in lowered or "test" in lowered or "测试" in user_message:
            return f"{prefix}This is a mock reply for the test environment."
        if "спасибо" in lowered or "thank" in lowered or "谢谢" in user_message:
            return f"{prefix}You're welcome!"

        sanitized_message = html.escape(user_message)
        return (
            f"{prefix}Mock LLM is active. Configure a real provider API key "
            f"to enable production chat.\n\nYour question: {sanitized_message}"
        )

    async def test_connection(self) -> bool:
        return True


# Historical name kept for existing test fixtures.
MockLLMService = MockProvider
