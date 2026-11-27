"""Wire-схемы auth (request/response)."""

from __future__ import annotations

from pydantic import BaseModel, Field



# ========== Схемы auth ==========


class AdminRegisterRequest(BaseModel):
    """Регистрация администратора"""

    email: str = Field(..., min_length=1, max_length=255)
    password: str = Field(..., min_length=8, max_length=100)
    name: str = Field(..., min_length=1, max_length=100)




class AdminLoginRequest(BaseModel):
    """Вход администратора"""

    email: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)




class TokenResponse(BaseModel):
    """Ответ с токеном"""

    access_token: str
    token_type: str = "bearer"

