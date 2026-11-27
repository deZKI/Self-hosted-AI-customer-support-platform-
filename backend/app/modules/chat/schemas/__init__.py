"""Wire-схемы Chat."""

from app.modules.chat.schemas.chat import (
    ATTACHMENT_MAX_FILE_BYTES,
    ATTACHMENT_MAX_FILES,
    ChatRequest,
    ChatResponse,
    ContextRequest,
    ContextResponse,
    PrechatSubmission,
)
from app.modules.chat.schemas.feedback import MessageFeedbackRequest
from app.modules.chat.schemas.macro import (
    MACRO_BODY_MAX_LENGTH,
    MACRO_NAME_MAX_LENGTH,
    MacroCreateRequest,
    MacroListResponse,
    MacroUpdateRequest,
)
from app.modules.chat.schemas.session import SessionEndResponse, SessionListResponse

__all__ = [
    "ATTACHMENT_MAX_FILES",
    "ATTACHMENT_MAX_FILE_BYTES",
    "PrechatSubmission",
    "ChatRequest",
    "ChatResponse",
    "ContextRequest",
    "ContextResponse",
    "SessionListResponse",
    "SessionEndResponse",
    "MessageFeedbackRequest",
    "MACRO_NAME_MAX_LENGTH",
    "MACRO_BODY_MAX_LENGTH",
    "MacroCreateRequest",
    "MacroUpdateRequest",
    "MacroListResponse",
]
