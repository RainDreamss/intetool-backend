# app/schemas/auth_schema.py
from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, strip_whitespace=True)
    password: str = Field(..., min_length=1)