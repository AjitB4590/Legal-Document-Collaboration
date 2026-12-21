from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db, get_sqlite_pragmas, init_db
from app.models import (
    Client,
    Document,
    DocumentBranch,
    DocumentRevision,
    Firm,
    Matter,
    MatterMembership,
    SourceFileRevision,
    User,
)
from app.routers import ai, auth, collab, documents, editor, versioning, workspace

settings = get_settings()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Ensure database schema and storage directories exist on startup.
    settings.ensure_storage_dirs()
    init_db()
    yield


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description=(
        "IIT Kanpur Exploration Lab Legal Document Collaboration Platform "
        "(Tasks 01–05 complete: Workspace/RBAC, Evidence-Linked Editor, Real-Time Sync, "
        "Git-Style Merge, and Guarded AI Rewrite Assistant)."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(workspace.router)
app.include_router(documents.router)
app.include_router(editor.router)
app.include_router(collab.router)
app.include_router(versioning.router)
app.include_router(ai.router)


@app.get("/api/health", tags=["system"])
def health_check(db: Session = Depends(get_db)) -> dict[str, object]:
    """Liveness + database durability check."""
    return {
        "status": "ok",
        "phase": "phase-1-workspace",
        "ai_demo_mode": settings.ai_demo_mode,
        "database": get_sqlite_pragmas(db),
    }


@app.get("/api/meta/status", tags=["system"])
def workspace_status(db: Session = Depends(get_db)) -> dict[str, object]:
    """Non-sensitive aggregate counts confirming seed data readiness (no private names or text)."""
    return {
        "phase": "Phase 1: Workspace, Auth, RBAC & Encrypted Files",
        "counts": {
            "firms": db.scalar(select(func.count(Firm.id))) or 0,
            "clients": db.scalar(select(func.count(Client.id))) or 0,
            "matters": db.scalar(select(func.count(Matter.id))) or 0,
            "users": db.scalar(select(func.count(User.id))) or 0,
            "memberships": db.scalar(select(func.count(MatterMembership.id))) or 0,
            "documents": db.scalar(select(func.count(Document.id))) or 0,
            "source_file_revisions": db.scalar(select(func.count(SourceFileRevision.id))) or 0,
            "branches": db.scalar(select(func.count(DocumentBranch.id))) or 0,
            "revisions": db.scalar(select(func.count(DocumentRevision.id))) or 0,
        },
        "phases": [
            {"id": 0, "name": "Architecture & Setup", "status": "complete"},
            {"id": 1, "name": "Workspace, Auth, RBAC & Encrypted Files", "status": "complete"},
            {"id": 2, "name": "Evidence-Linked Editor, DOCX/PDF & Review Table", "status": "complete"},
            {"id": 3, "name": "Real-Time Editing & Crash Recovery", "status": "complete"},
            {"id": 4, "name": "Git-Style Revisions, 3-Way Merge & Approval", "status": "complete"},
            {"id": 5, "name": "AI Rewrite Agent UI & Context Guards", "status": "complete"},
        ],
    }
