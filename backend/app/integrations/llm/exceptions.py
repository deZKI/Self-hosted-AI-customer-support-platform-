"""Classified LLM failures shared by every provider adapter."""

from __future__ import annotations


class LLMError(Exception):
    """Base exception for classified LLM failures."""

    code = "PROVIDER_ERROR"


class APIKeyInvalidError(LLMError):
    code = "API_KEY_INVALID"


class APIKeyMissingError(LLMError):
    code = "API_KEY_MISSING"


class ProviderPermissionError(LLMError):
    code = "PROVIDER_PERMISSION_DENIED"


class InvalidLLMConfigError(LLMError):
    code = "INVALID_LLM_CONFIG"


class ProviderRateLimitedError(LLMError):
    code = "PROVIDER_RATE_LIMITED"


class ProviderUnavailableError(LLMError):
    code = "PROVIDER_UNAVAILABLE"


class ProviderTimeoutError(LLMError):
    code = "PROVIDER_TIMEOUT"


class ModelNotFoundError(LLMError):
    code = "MODEL_NOT_FOUND"


class UnknownProviderError(InvalidLLMConfigError):
    code = "UNKNOWN_PROVIDER"


def classify_llm_error(error: Exception) -> LLMError:
    """Normalize provider-specific exceptions into stable error codes."""

    if isinstance(error, LLMError):
        return error

    status_code = getattr(error, "status_code", None)
    response = getattr(error, "response", None)
    if status_code is None and response is not None:
        status_code = getattr(response, "status_code", None)

    error_name = type(error).__name__.lower()
    message = str(error)
    lowered_message = message.lower()

    if isinstance(error, TimeoutError) or "timeout" in error_name or "timed out" in lowered_message:
        return ProviderTimeoutError(message)

    if (
        status_code == 401
        or "authenticationerror" in error_name
        or "invalid api key" in lowered_message
        or "incorrect api key" in lowered_message
        or ("api key" in lowered_message and ("invalid" in lowered_message or "expired" in lowered_message))
    ):
        return APIKeyInvalidError(message)

    if (
        status_code == 403
        or "permissiondenied" in error_name
        or "permission denied" in lowered_message
        or "forbidden" in lowered_message
        or "access denied" in lowered_message
    ):
        return ProviderPermissionError(message)

    if (
        status_code == 404
        or "notfounderror" in error_name
        or "model not found" in lowered_message
        or "unknown model" in lowered_message
        or ("does not exist" in lowered_message and "model" in lowered_message)
    ):
        return ModelNotFoundError(message)

    if (
        status_code == 429
        or "ratelimiterror" in error_name
        or "rate limit" in lowered_message
        or "too many requests" in lowered_message
        or "quota" in lowered_message
    ):
        return ProviderRateLimitedError(message)

    if (
        "connection" in lowered_message
        or "unavailable" in lowered_message
        or "temporarily down" in lowered_message
        or "service unavailable" in lowered_message
        or "apiconnectionerror" in error_name
        or "apierror" in error_name
        or status_code in {500, 502, 503, 504}
    ):
        return ProviderUnavailableError(message)

    return LLMError(message)
