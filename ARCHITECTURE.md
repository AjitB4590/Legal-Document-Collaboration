# Architecture & Database Design (Phase 0)

This document captures the finalized technology stack, design rationale, and complete 26-table relational schema supporting all five assignment tasks.

## 1. Technology Stack & Rationale

| Layer | Choice | Why Chosen | Alternative Considered |
| --- | --- | --- | --- |
| **Frontend** | Next.js 15 (React 19) + TypeScript | Matches Vaidh's preferred stack; clean App Router layout and strict typing. | Vite + React SPA |
| **Backend** | Python + FastAPI + SQLAlchemy 2.0 | Matches Vaidh's preferred stack; native async WebSockets, Pydantic validation, clean RBAC dependencies, and strong DOCX/PDF library ecosystem. | Node.js / Express |
| **Database** | **SQLite (WAL mode, `synchronous=FULL`, `foreign_keys=ON`)** via SQLAlchemy 2.0 | Zero-setup local execution for evaluators on any OS while providing real ACID transactions, `BEGIN IMMEDIATE` write serialization (atomic merges), foreign-key enforcement, and crash durability. SQLAlchemy keeps the schema portable to PostgreSQL via `DATABASE_URL`. | PostgreSQL (Docker) or MongoDB |
| **Real-Time Sync (Task 03)** | Server-authoritative WebSockets + **optimistic block-level versioning & explicit conflict resolution** | Simple to audit, explain, test, and enforce server-side RBAC on *every single edit*; guarantees offline edits are never silently discarded. | Yjs CRDT (`y-websocket`) |
| **Encryption & Auth** | `cryptography` (Fernet: AES-128-CBC + HMAC-SHA256), `bcrypt`, DB-backed opaque sessions | Standard vetted cryptographic libraries; server-side session & membership tables make instant revocation across open tabs and reconnects reliable. | Stateless JWTs (harder to revoke immediately) |
| **DOCX / PDF** | `python-docx` + OOXML inspection, `pdfplumber` | Preserves UTF-8 Hindi (Devanagari), headings, bold, italic, and bullet/numbered lists cleanly. | LibreOffice headless conversion |
| **AI Mode (Task 05)** | Demo mode using prepared replies from `sample_data/ai_cases.json` | Zero model download or paid API keys required while exercising real permission, attempt, cancellation, and version guards. | External LLM API (optional) |

## 2. Database Atomicity Configuration

For Task 04 (all-or-nothing merges) and Task 03 (crash-safe saves), `backend/app/database.py` configures every SQLite connection with:

- `PRAGMA foreign_keys = ON;`
- `PRAGMA journal_mode = WAL;`
- `PRAGMA synchronous = FULL;`
- `PRAGMA busy_timeout = 5000;`

All critical multi-table writes use `atomic_write_transaction(db)`, which executes `BEGIN IMMEDIATE` on SQLite so the merged `DocumentRevision`, branch head pointer, `ReviewRequest.state = "Merged"`, `MergeCommit`, and `AuditLog` commit together or roll back completely.

## 3. Complete 26-Table Schema Overview

```mermaid
erDiagram
    firms ||--o{ clients : represents
    firms ||--o{ matters : owns
    firms ||--o{ users : employs
    clients ||--o{ matters : has
    users ||--o{ matter_memberships : assigned
    matters ||--o{ matter_memberships : grants
    users ||--o{ sessions : authenticates
    matters ||--o{ invitations : invites
    matters ||--o{ folders : organizes
    folders ||--o{ folders : nests
    matters ||--o{ documents : contains
    documents ||--o{ source_file_revisions : archives
    documents ||--o{ document_branches : branches
    document_branches ||--o{ document_revisions : versions
    documents ||--o{ comments : discusses
    matters ||--o{ review_findings : tracks
    review_findings ||--o{ review_finding_sources : cites
    documents ||--o{ review_requests : reviews
    review_requests ||--o{ merge_previews : previews
    review_requests ||--o{ approvals : records
    review_requests ||--o| merge_commits : commits
    matters ||--o{ case_contexts : stores
    matters ||--o{ ai_service_policies : governs
    documents ||--o{ ai_requests : rewrites
    ai_requests ||--o{ ai_attempts : tracks
```

### Tables by Task

- **Task 01 (Workspace, RBAC & Encrypted Files):**
  `firms`, `clients`, `matters`, `users`, `matter_memberships`, `sessions`, `invitations`, `folders`, `documents`, `source_file_revisions`, `audit_logs`
- **Task 02 (Evidence-Linked Editor, Comments & Review Table):**
  `document_branches`, `document_revisions`, `comments`, `review_findings`, `review_finding_sources`
- **Task 03 (Real-Time Editing, Idempotency & Recovery):**
  `idempotency_keys`, `edit_conflicts`
- **Task 04 (Git-Style Revisions, 3-Way Merge & Approval):**
  `review_requests`, `merge_previews`, `approvals`, `merge_commits`
- **Task 05 (AI Rewrite Assistant, Attempts & Context Guards):**
  `case_contexts`, `ai_service_policies`, `ai_requests`, `ai_attempts`

## 4. Core Design Guarantees Built into the Schema

1. **Instant Revocation (Task 01):** `matter_memberships.status` (`active` / `revoked`) and `access_version` + DB-backed `sessions` ensure every REST and WebSocket call rechecks live access.
2. **Non-Leaking Storage (Task 01):** Uploaded files live at opaque server-generated paths (`storage/encrypted_files/<matter>/<uuid>.enc`), encrypted with Fernet. `audit_logs` never store sensitive document text or secrets.
3. **Immutable Sources & Exact Citations (Task 02):** `source_file_revisions` never overwrite prior files (`replaces_revision_id` tracks replacements). `review_finding_sources` pin exact `source_file_revision_id` / `document_revision_id` and allow `extracted_value = NULL` for unknown fields (never `0 days`).
4. **Stable Comment Anchors (Task 02):** `comments` store `anchor_block_id`, `anchor_quote`, prefix/suffix context, and explicit `anchor_status` (`anchored`, `moved`, `unresolved`, `source_unavailable`).
5. **Idempotency & Conflict Safety (Task 03):** `idempotency_keys` enforces `UNIQUE(scope, key)` so retried saves, approvals, and merges execute exactly once.
6. **Git-Style DAG & Snapshot Approval (Task 04):** `document_revisions` store `parent_revision_id` and `second_parent_revision_id` for dynamic LCA discovery and restore-as-new-version. `approvals` bind to `(source_revision_id, target_revision_id, combined_sha256)`.
7. **AI Attempt Identity & Egress Control (Task 05):** `ai_requests.active_attempt_id` + `ai_attempts` prevent late/cancelled/retried replies from overwriting newer attempts. `context_snapshot_hash` detects changed/deleted case context. `ai_service_policies` blocks unauthorised services per matter.
