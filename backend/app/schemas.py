from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=1, max_length=255)


class FolderCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    parent_folder_id: Optional[str] = None


class FolderRenameRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)


class FolderMoveRequest(BaseModel):
    parent_folder_id: Optional[str] = None


class DocumentRenameRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)


class DocumentMoveRequest(BaseModel):
    folder_id: Optional[str] = None


class InvitationCreateRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)
    role: str = Field(default="invited_reviewer")
    expires_in_minutes: Optional[int] = Field(default=None, ge=1, le=60 * 24 * 14)


class InvitationAcceptRequest(BaseModel):
    token: str = Field(..., min_length=10, max_length=300)
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    password: Optional[str] = Field(default=None, min_length=6, max_length=255)


class MemberRoleUpdateRequest(BaseModel):
    role: str = Field(..., min_length=1, max_length=40)


class UserSummary(BaseModel):
    id: str
    code: str
    name: str
    email: str
    firm_id: str
    firm_name: str
    firm_role: str


class LoginResponse(BaseModel):
    token: str
    expires_at: datetime
    user: UserSummary
