# Legal Document Collaboration Platform

A local collaborative legal-workspace prototype built for the **IIT Kanpur Exploration Lab — Workspace Developer Assignment** (all five required tasks: **Tasks 01–05**).

> **Important Note:** The sample cases (`Mehta & Rao Legal`, `Iyer & Menon Associates`), client documents, and 2027 dates inside `sample_data/` are fictional scenarios provided for this assessment, not real legal templates or deadlines.

---

## 1. Overview & Objectives

Law firms handle confidential matters for multiple clients simultaneously, sometimes inviting outside specialists to review a single agreement. This prototype enables teams to:

- Isolate every firm's and client's confidential cases and files strictly on the server.
- Edit English/Hindi legal drafts with stable paragraph anchors, DOCX/PDF support, and source-linked review findings.
- Collaborate in real time with offline queuing, idempotent retries, crash recovery, and explicit conflict handling.
- Branch drafts safely, run 3-way clause merges from a dynamically discovered LCA, bind partner approvals to exact snapshots, and commit merges atomically.
- Run a guarded AI rewrite assistant in **demo mode** (no API keys or model downloads required) that blocks stale, cancelled, duplicate, unauthorised, or context-changed replies.

---

## 2. Architecture & System Workflow

See [ARCHITECTURE.md](./ARCHITECTURE.md) for the full ER diagram and 26-table schema rationale.

- **Single-process local prototype:** Next.js 15 App Router frontend communicates with a FastAPI REST + WebSocket backend backed by a single **SQLite database in WAL mode** (`PRAGMA foreign_keys = ON`, `PRAGMA journal_mode = WAL`, `PRAGMA synchronous = FULL`, `PRAGMA busy_timeout = 5000`).
- **Atomic writes:** Multi-table operations (merges, idempotent saves, invitations, approvals, AI accepts) execute inside `atomic_write_transaction(db)` using `BEGIN IMMEDIATE` on SQLite so either every record commits or everything rolls back cleanly.
- **Encrypted storage:** Original uploaded documents are stored encrypted at rest using Fernet (`cryptography`) at opaque UUID paths under `backend/storage/encrypted_files/`.
- **Tab-isolated multi-user testing:** Browser sessions store tokens in `sessionStorage` so reviewers can sign in as multiple accounts side by side in separate tabs on the same computer.

---

## 3. Technology Stack & Key Libraries

| Layer | Technology |
| --- | --- |
| **Frontend** | Next.js 15 (React 19, App Router), TypeScript, TipTap (`@tiptap/react`, `@tiptap/pm`, `@tiptap/starter-kit`) |
| **Backend** | Python 3.10+, FastAPI, Uvicorn, SQLAlchemy 2.0, Pydantic v2, `pydantic-settings` |
| **Database** | SQLite (WAL mode, `synchronous=FULL`, `foreign_keys=ON`) — portable to PostgreSQL via `DATABASE_URL` |
| **Auth & Crypto** | `bcrypt` password hashing, SHA-256 hashed DB-backed sessions & invitations, `cryptography` (Fernet) |
| **DOCX / PDF** | `python-docx` + OOXML XML parsing/export, `pdfplumber` (with `pypdf` fallback) |
| **Real-Time** | FastAPI WebSockets scoped to `(document_id, branch_id)` + SSE revocation stream |
| **Testing** | `pytest` / Python runners, FastAPI `TestClient`, Next.js `tsc --noEmit` & `next build` |

---

## 4. Features Mapped to All Five Assignment Tasks

- **Task 01 — Workspace, Permissions & Encrypted Files:** Login/logout, DB-backed revocable sessions, firms/clients/matters, `partner`/`editor`/`invited_reviewer` RBAC on both firm & case level, single-use expiring invitations, nested folders (cycle-checked), upload validation (extension, MIME, magic bytes, size), rename/move, case-scoped search, inline PDF/DOCX preview, authorised downloads, Fernet encrypted storage at rest, and immediate revocation with live SSE/WS eviction.
- **Task 02 — Evidence-Linked Editor, DOCX/PDF & Review Table:** TipTap rich-text editor (H1/H2/P, bold, italic, bullet/numbered lists, undo/redo, move block up/down), persistent UUID `block_id`s, autosave, English/Hindi DOCX round-trip tested on `03_bilingual_client_note.docx`, inline PDF preview side by side, anchored comments (`anchored`, `moved`, `unresolved`), real-text Review Table (Effective date, Liability cap, Notice period = `Unknown — do not show 0 days`), lawyer corrections (clearly labeled *NOT partner approved*), V1→V2 source replacement (`Older version` / `Source unavailable` without redirecting V1 pins).
- **Task 03 — Real-Time Editing & Recovery:** `(document_id, branch_id)` WebSocket rooms, live presence, `Saved` / `Saving` / `Offline` / `Conflict` badges, Simulate Offline toggle + per-tab offline queue, disjoint 3-way auto-merge + explicit same-block `409 EditConflict` resolution UI, `operation_id` idempotency keys persisted in the same transaction, backend restart durability, and immediate revocation blocking pending offline edits.
- **Task 04 — Git-Style Revisions, 3-Way Merge & Approval:** Immutable revision DAG with parent & `second_parent_revision_id`, branching from any revision, restore-as-new-version, block-level diff view, dynamic Lowest Common Ancestor (LCA) BFS supporting repeated merges, 3-way clause merge preserving open comments & requiring written reasons, 5-state review workflow (`Draft`, `In Review`, `Changes Requested`, `Approved`, `Merged`), partner-only approval bound to `(source_revision_id, target_revision_id, combined_sha256)`, automatic invalidation/superseding on branch or wording change, idempotent approvals/merges, atomic all-or-nothing merge commits, and approved DOCX export.
- **Task 05 — AI Rewrite Agent, Demo Mode & Context:** Private case-context CRUD with source links and version bumping, partner-controlled AI egress policy (`external_llm` **blocked by default**), `sample_data/ai_cases.json` demo mode, 6-state lifecycle (`queued`, `running`, `waiting_for_review`, `completed`, `failed`, `cancelled`), per-attempt UUID identity guards, stale doc/selection/context rejection, duplicate/cancel/failure/retry/feedback, accept (immutable `ai_accept` revision) / reject / undo (`ai_undo` revision), and sanitized audit trail.

---

## 5. Folder Structure

```text
Workspace_Assignment/
├── ARCHITECTURE.md            # Stack rationale, atomicity config & 26-table schema
├── README.md                  # This evaluator setup & usage guide
├── DEMO_VIDEO_SCRIPT.md       # Timed 3–4 min manual recording script
├── HANDWRITTEN_ANSWERS.md     # Reference draft for the 10 handwritten answers
├── .env.example               # Combined environment template (no real secrets)
├── .gitignore
├── sample_data/               # Untouched supplied JSON fixtures & 9 legal source files
├── backend/
│   ├── .env.example
│   ├── requirements.txt
│   ├── app/
│   │   ├── main.py            # FastAPI entrypoint & router wiring
│   │   ├── config.py          # Pydantic settings
│   │   ├── database.py        # SQLAlchemy 2.0 + SQLite WAL/FULL/BEGIN IMMEDIATE
│   │   ├── crypto.py          # Fernet encryption & SHA-256 helpers
│   │   ├── security.py        # bcrypt & opaque token hashing
│   │   ├── models.py          # 26 ORM models covering Tasks 01–05
│   │   ├── schemas.py         # Pydantic request/response schemas
│   │   ├── rbac.py            # Role matrix, session auth, firm+case gates, audit helper
│   │   ├── events.py          # Async SSE broker for live revocation
│   │   ├── file_utils.py      # Upload validation & PDF/DOCX extraction
│   │   ├── docx_io.py         # OOXML DOCX import/export (English/Hindi/lists/bold/italic)
│   │   ├── review_extractor.py# Real-text Review Table extraction
│   │   ├── collab.py          # 3-way block merge, idempotent save, WS room manager
│   │   ├── merge_engine.py    # DAG LCA discovery, diff, clause 3-way merge
│   │   └── routers/           # auth, workspace, documents, editor, collab, versioning, ai
│   ├── scripts/
│   │   └── seed_reset.py      # Repeatable --reset / default seed CLI
│   └── tests/                 # test_phase0.py .. test_phase5.py + test_phase6_e2e.py
└── frontend/
    ├── .env.example
    ├── package.json
    ├── tsconfig.json
    ├── next.config.ts
    └── src/
        ├── lib/               # config.ts, api.ts, editorBlocks.ts
        ├── components/        # RichEditor.tsx, AIAssistantPanel.tsx
        └── app/               # /, /login, /invite, /matters/[matterId],
                               # /documents/[documentId]/editor, /documents/[documentId]/reviews
```

---

## 6. Prerequisites & Supported Operating Systems

- **OS:** Windows 10/11, macOS, or Linux (tested on Windows 11).
- **Python:** 3.10 or newer (tested on Python 3.10.0).
- **Node.js:** 18 or newer (tested on Node v24.13.0, npm 11.12.1).
- No Docker, external database server, GPU, model download, or paid API keys required.

---

## 7. Environment Setup & Installation

### Optional Environment Files
Defaults work out of the box for local testing. To customize, copy:

```powershell
# Windows PowerShell
Copy-Item backend\.env.example backend\.env
Copy-Item frontend\.env.example frontend\.env.local
```

```bash
# macOS / Linux
cp backend/.env.example backend/.env
cp frontend/.env.example frontend/.env.local
```

### Install Backend Dependencies
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```
*(macOS/Linux: `source .venv/bin/activate`)*

### Install Frontend Dependencies
```powershell
cd frontend
npm install
```

---

## 8. Database Setup & Seed / Reset Command

SQLite creates `backend/storage/vaidh_workspace.db` and `backend/storage/encrypted_files/` automatically (plus a local `master.key` if `FILE_ENCRYPTION_KEY` is blank).

To **reset and cleanly seed** all starting firms, clients, matters, users, memberships, AI egress policies, Sahyadri's initial private context, V1 Review Table findings, and encrypted source files (**holding back `07_acquisition_agreement_v2.docx`** for the Task 02 replacement check):

```powershell
cd backend
python scripts/seed_reset.py --reset
```

Optional flags:
- `python scripts/seed_reset.py` — seed only if the database is empty
- `python scripts/seed_reset.py --reset --include-v2` — reset and also import agreement V2

*(SHA-256 hashes of all supplied files in `sample_data/sources/` are verified against `source_manifest.json` during seeding.)*

---

## 9. Starting the Application

Run in two terminals:

```powershell
# Terminal 1 — FastAPI Backend (port 8000)
cd backend
uvicorn app.main:app --reload --host localhost --port 8000

# Terminal 2 — Next.js Frontend (port 3001)
cd frontend
npm run dev
```

- **Local Web App:** **http://localhost:3001** *(port `3001` avoids conflicts if another service uses `3000`; both `3000` and `3001` are allowed in `CORS_ORIGINS`.)*
- **OpenAPI Docs:** **http://localhost:8000/docs**
- **Health Check:** **http://localhost:8000/api/health**

---

## 10. Local Demo Login Accounts

Password for all 5 local demo accounts (configured via `SEED_DEFAULT_PASSWORD`, demo only): **`LocalDemo!2026`**

| Name | Email | Role | Firm | Starting Case Access |
| --- | --- | --- | --- | --- |
| Maya Sen | `maya@mehtarao.example` | `partner` | Mehta & Rao Legal | Sahyadri (`A-ACQ-001`), Aravali (`A-RESTRICTED-002`) |
| Arjun Rao | `arjun@mehtarao.example` | `editor` | Mehta & Rao Legal | Sahyadri (`A-ACQ-001`), Aravali (`A-RESTRICTED-002`) |
| Nisha Verma | `nisha@mehtarao.example` | `editor` | Mehta & Rao Legal | Sahyadri (`A-ACQ-001`) only |
| Kabir Das | `kabir@reviewer.example` | `invited_reviewer` | Mehta & Rao Legal (invited) | Sahyadri (`A-ACQ-001`) only |
| Leena Shah | `leena@iyermenon.example` | `partner` | Iyer & Menon Associates | Malabar (`B-MATTER-001`) only |

---

## 11. Key API Endpoints

- **System:** `GET /api/health`, `GET /api/meta/status`
- **Auth:** `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me`
- **Workspace & RBAC:** `GET /api/workspace`, `GET /api/matters/{id}`, `GET /api/matters/{id}/members`, `PATCH/DELETE /api/matters/{id}/members/{user_id}`, `GET /api/matters/{id}/events` (SSE)
- **Invitations:** `GET/POST /api/matters/{id}/invitations`, `DELETE /api/matters/{id}/invitations/{inv_id}`, `GET /api/invitations/validate`, `POST /api/invitations/accept`
- **Folders, Files & Search:** `POST /api/matters/{id}/folders`, `PATCH /api/folders/{id}`, `POST /api/folders/{id}/move`, `POST /api/matters/{id}/documents/upload`, `GET/PATCH /api/documents/{id}`, `POST /api/documents/{id}/move`, `GET /api/documents/{id}/preview` (`?revision_id=&raw=true`), `GET /api/documents/{id}/download`, `GET /api/matters/{id}/search`, `GET /api/search`
- **Editor, Comments, DOCX & Review Table:** `GET /api/documents/{id}/editor`, `GET/POST /api/documents/{id}/revisions`, `GET /api/documents/{id}/export/docx`, `POST /api/documents/{id}/source-revisions/upload`, `POST /api/source-revisions/{rev_id}/availability`, `GET/POST /api/documents/{id}/comments`, `PATCH /api/comments/{id}`, `GET /api/matters/{id}/review-table`, `POST /api/matters/{id}/review-table/extract`, `PATCH /api/matters/{id}/review-table/{finding_id}/correction`
- **Real-Time Sync & Conflicts:** `WS /api/ws/documents/{id}?branch_id=...&token=...`, `POST /api/documents/{id}/collab/sync`, `GET /api/documents/{id}/conflicts`, `POST /api/conflicts/{id}/resolve`
- **Branches, Diff, Review & Atomic Merge:** `GET/POST /api/documents/{id}/branches`, `POST /api/documents/{id}/revisions/{rev_id}/restore`, `GET /api/documents/{id}/diff`, `GET/POST /api/documents/{id}/review-requests`, `GET /api/review-requests/{id}`, `POST /api/review-requests/{id}/{preview|submit|request-changes|approve|merge}`
- **AI Demo Mode & Private Context:** `GET /api/ai/demo-cases`, `GET/POST /api/matters/{id}/contexts`, `PATCH/DELETE /api/matters/{id}/contexts/{ctx_id}`, `GET /api/matters/{id}/ai-policies`, `PATCH /api/matters/{id}/ai-policies/{service_key}`, `GET/POST /api/documents/{id}/ai-requests`, `POST /api/ai-requests/{id}/{advance|deliver|accept|reject|undo|cancel|retry|feedback}`

---

## 12. Running Tests & Checks

### Backend Test Suite (28 Automated Tests — Phases 0–6)
```powershell
cd backend
pytest -v
```
*(Covers schema/pragmas, cross-firm & restricted isolation, encryption, invitations, revocation, Hindi DOCX round-trip, comment anchors, V1/V2 review table, live WS sync & latency, offline conflict, idempotency, restart recovery, LCA/3-way merge, approval invalidation, mid-merge crash rollback, all 8 `ai_cases.json` scenarios, auth check across all 66 protected routes, and the page-12 connected E2E workflow.)*

### Frontend Type Check & Production Build
```powershell
cd frontend
npm run lint
npm run build
```

---

## 13. Manual Testing Scenarios

- **Cross-firm & restricted isolation:** Open **Maya** (`A-ACQ-001`, `A-RESTRICTED-002`) in Tab 1 and **Leena** (`B-MATTER-001`) in Tab 2; search `"Sahyadri"` as Leena → `0 results`. Try **Nisha** opening Aravali → blocked.
- **DOCX/Hindi round-trip:** Open `Sahyadri English/Hindi client note` → edit → **Export DOCX** → reopen in Word/LibreOffice to confirm headings, bold, italic, bullet/numbered lists, and Hindi text (`सूचना की अवधि अभी तय नहीं हुई है।`).
- **V2 source replacement:** In the editor **Source** tab, upload `sample_data/sources/07_acquisition_agreement_v2.docx` → return to **Review Table** → V1 links stay pinned and show **`Older version`**.
- **Real-time & offline conflict:** Open `Sahyadri acquisition` in two tabs (**Arjun** & **Nisha**), click **Simulate Offline** on both, edit the Liability cap differently, reconnect both → resolve conflict explicitly.
- **Instant revocation while offline:** Put **Nisha** offline with an edit; **Maya** revokes Nisha in **Team & Invitations**; reconnect Nisha → blocked and unsent text clearly marked **NOT saved**.
- **Branching, approval & atomic merge:** Click **`+ Branch`** in the editor, make edits on two branches, open **Reviews & Merge**, resolve conflicts with reasons, approve as **Maya**, edit a branch to confirm approval invalidation, then re-preview, re-approve, and merge.
- **AI Demo Mode:** Select text in editor → **`+ AI Rewrite`** → test `external_llm` (blocked `403`), `NORMAL` (accept/undo), `DELAYED_RESULT`, `FAILED`, and context edit/delete staleness.

---

## 14. Collaboration Method & Measured Latency

- **Method:** Server-authoritative WebSockets scoped to `(document_id, branch_id)` with **optimistic block-level versioning + explicit conflict resolution** and transactional `idempotency_keys`.
- **Measured propagation latency:** **`294.33 ms`** (latest full-suite run; earlier runs ranged `215–343 ms` in `test_ws_live_updates_presence_branch_isolation_and_latency`).
  - *How measured:* `time.perf_counter()` from Arjun calling `ws_arjun.send_json({"type": "save_op", ...})` to Nisha receiving `revision_committed` (includes SQLite WAL `synchronous=FULL` `BEGIN IMMEDIATE` commit, anchor reconciliation, audit logging, and fresh per-recipient DB RBAC check).
  - *Delay/order note:* Because commits are serialized server-side via `BEGIN IMMEDIATE` against `base_revision_id`, CRDT-style out-of-order character convergence does not occur; delayed/stale edits safely auto-merge on disjoint blocks or surface an explicit `409` conflict on the same block.

---

## 15. Security, Privacy & Known Limitations

- **Enforced guarantees:** Server-side firm + active case RBAC on all **66 protected HTTP routes** and WebSocket connect/message/broadcast; generic `404` non-leaking denials; `Cache-Control: no-store, private` on previews/downloads; bcrypt passwords; SHA-256 hashed session & invite tokens; Fernet encrypted files at rest; external LLM egress blocked by default; audit logs sanitized against secrets and document text.
- **Honest limitations:**
  1. **Already-downloaded files:** Revoking a user blocks future reads, previews, downloads, searches, and live updates, but cannot erase a file already downloaded to the user's device.
  2. **Single-node local prototype:** In-memory WebSocket/SSE registries and SQLite WAL run cleanly in one local backend process (PostgreSQL + Redis pub/sub would be used for multi-worker deployment).
  3. **DOCX formatting:** Fonts, margins, and page breaks may differ on export; text, headings, bullet/numbered lists, bold, italic, and Hindi are preserved.
  4. **Reactivation UX:** Revoked members are reactivated via a fresh single-use invitation link rather than a one-click restore button.

---

## 16. Libraries, Tools & AI Assistance

- **Libraries:** FastAPI, Uvicorn, SQLAlchemy, Pydantic, `cryptography`, `bcrypt`, `python-docx`, `pdfplumber`, `python-multipart`, `websockets`, `pytest`, `httpx`, Next.js, React, TypeScript, TipTap (`@tiptap/react`, `@tiptap/pm`, `@tiptap/starter-kit`).
- **AI assistance:** AI coding assistance was used to help scaffold code, design tests, debug TypeScript/tooling issues, and draft documentation.

---

## 17. Final Submission Contents

- **Code ZIP:** `Legal_Workspace_Submission.zip` (clean source, tests, `sample_data/`, `README.md`, `ARCHITECTURE.md`, `DEMO_VIDEO_SCRIPT.md`, `HANDWRITTEN_ANSWERS.md`, `.env.example`; excludes `node_modules`, `.next`, `.venv`, `__pycache__`, `backend/storage/`, `.env`, keys/DBs).
- **Demo video (manual recording required):** Follow [DEMO_VIDEO_SCRIPT.md](./DEMO_VIDEO_SCRIPT.md) (3–4 min) and upload link to the submission form.
- **Handwritten answers PDF (manual handwriting + scan required):** Write out the 10 concise answers drafted in [HANDWRITTEN_ANSWERS.md](./HANDWRITTEN_ANSWERS.md) by hand and scan into **one PDF**.
- **Submission deadline:** **23 December 2026, 11:00 AM IST**.
