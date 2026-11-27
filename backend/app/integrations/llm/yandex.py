"""YandexGPT / Yandex AI Studio adapter on top of OpenAI-compatible client."""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

from app.integrations.llm.exceptions import InvalidLLMConfigError
from app.integrations.llm.openai_compatible import OpenAICompatibleProvider
from app.integrations.llm.presets import YANDEX_DEFAULT_BASE_URL, YANDEX_DEFAULT_MODEL

logger = logging.getLogger(__name__)

_FOLDER_FROM_URI = re.compile(
    r"^(?:gpt|ds|emb|art)://(?P<folder>[^/]+)/",
    re.IGNORECASE,
)


def extract_folder_id_from_model(model: str) -> Optional[str]:
    match = _FOLDER_FROM_URI.match(model or "")
    return match.group("folder") if match else None


def resolve_yandex_model(model: str, folder_id: str) -> str:
    """Build a Yandex model URI.

    Accepts a full URI (``gpt://<folder>/yandexgpt/latest``) or a short name
    (``yandexgpt/latest`` / ``yandexgpt``) that is expanded with folder_id.
    """
    cleaned = (model or "").strip() or YANDEX_DEFAULT_MODEL
    if "://" in cleaned:
        return cleaned
    folder = folder_id.strip()
    if not folder:
        raise InvalidLLMConfigError("YandexGPT requires folder_id")
    path = cleaned.lstrip("/")
    if "/" not in path:
        # Bare alias like "yandexgpt" → yandexgpt/latest
        path = f"{path}/latest"
    return f"gpt://{folder}/{path}"


class YandexProvider(OpenAICompatibleProvider):
    """OpenAI-compatible client with Yandex Cloud folder / logging headers.

    Official OpenAI-compatible surface (AI Studio)::

        base_url = https://ai.api.cloud.yandex.net/v1
        Authorization: Bearer <API_KEY>   (via OpenAI SDK api_key)
        project / x-folder-id = <FOLDER_ID>
        model = gpt://<FOLDER_ID>/<model>/latest

    ``x-data-logging-enabled: false`` asks Yandex not to log prompts on their
    side. This does not guarantee that data is never processed or stored.
    """

    DEFAULT_BASE_URL = YANDEX_DEFAULT_BASE_URL

    def __init__(
        self,
        api_key: str,
        folder_id: str,
        model: str = YANDEX_DEFAULT_MODEL,
        base_url: Optional[str] = None,
        timeout: int = 30,
        *,
        disable_logging: bool = True,
        http_client: Any = None,
    ):
        folder = (folder_id or "").strip()
        if not folder:
            from_model = extract_folder_id_from_model(model)
            folder = (from_model or "").strip()
        if not folder:
            raise InvalidLLMConfigError(
                "YandexGPT requires folder_id (Yandex Cloud folder ID)"
            )

        resolved_model = resolve_yandex_model(model, folder)
        resolved_base = (base_url or self.DEFAULT_BASE_URL).rstrip("/")

        headers = {
            "x-folder-id": folder,
        }
        if disable_logging:
            headers["x-data-logging-enabled"] = "false"

        logger.info(
            "Инициализация YandexProvider folder_id=%s model=%s base_url=%s logging_disabled=%s",
            folder,
            resolved_model,
            resolved_base,
            disable_logging,
            extra={"event": "llm.provider.initialized", "provider": "yandex", "model": resolved_model},
        )

        super().__init__(
            api_key=api_key,
            base_url=resolved_base,
            model=resolved_model,
            timeout=timeout,
            send_stream_options=True,
            default_headers=headers,
            project=folder,
            http_client=http_client,
        )
        self.folder_id = folder
        self.disable_logging = disable_logging
