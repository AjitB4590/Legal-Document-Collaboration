# 3–4 Minute Demo Video Script

> **Note:** Record this manually on your computer (e.g., OBS Studio, Xbox Game Bar `Win+G`, or Loom). Do **not** show real personal passwords, API keys, or private files. Keep total length between **3:00 and 4:00 minutes**.

## Pre-Recording Checklist (Do Once Before Pressing Record)

1. Reset to a clean starting state:
   ```powershell
   cd backend
   python scripts/seed_reset.py --reset
   ```
2. Start both servers:
   - Terminal 1: `cd backend` → `uvicorn app.main:app --reload --host localhost --port 8000`
   - Terminal 2: `cd frontend` → `npm run dev` (opens on **http://localhost:3001**)
3. Prepare **3 browser tabs** (sessions are isolated per tab via `sessionStorage`!):
   - **Tab 1:** Logged in as **Maya Sen** (`maya@mehtarao.example`, `partner`) on `/`
   - **Tab 2:** Logged in as **Arjun Rao** (`arjun@mehtarao.example`, `editor`) on **Sahyadri acquisition**
   - **Tab 3:** Logged in as **Nisha Verma** (`nisha@mehtarao.example`, `editor`) on **Sahyadri acquisition**
   *(Keep **Leena Shah** `leena@iyermenon.example` ready for a quick cross-firm isolation peek in Tab 4 or incognito window.)*
4. Close unrelated notifications and zoom browser to ~100–110% so text reads sharply.

---

## Timed Script (Target: ~3 min 40 sec)

### `0:00 – 0:25` | Intro & Private Cases (Task 01)
- **Show:** Tab 1 (**Maya**) showing **Sahyadri acquisition** + **Aravali restricted review**. Quickly flip to **Leena's** tab showing **Malabar only** and searching `"Sahyadri"` → `0 results`.
- **Say:** *"Hi, I'm demonstrating my local prototype of the Legal Document Collaboration Platform covering all five tasks. It uses Next.js, TypeScript, FastAPI, and SQLite in WAL mode with Fernet-encrypted file storage. Notice Maya sees both Mehta & Rao cases, while Iyer & Menon's partner Leena sees only Malabar—searching Sahyadri returns zero results because every endpoint checks both firm membership and active case access."*

### `0:25 – 1:05` | Evidence-Linked Editor, Review Table & Hindi DOCX (Task 02)
- **Show:** On **Maya's** tab → **Sahyadri acquisition → Review Table**. Point out:
  - `Effective date`: `15 June 2027` vs `1 July 2027 (proposed)` — conflict
  - `Liability cap`: `INR 3,000,000` vs `INR 5,000,000 (proposed)` — conflict
  - `Notice period`: **`Unknown — do not show 0 days`**
  - Click **Open Exact Source (v1)** → editor opens with pinned V1 source highlighted beside TipTap!
  - *(Optional 5s peek)* Show `Sahyadri English/Hindi client note` with Devanagari text, bold, italic, and lists + **Export DOCX**.
- **Say:** *"In Task 02, our review table extracts dates, amounts, and notice periods directly from real document text—never inventing zero days when a notice clause is missing. Clicking Open Exact Source pins to V1 specifically, even if V2 is uploaded later. Our TipTap editor assigns stable UUID block IDs to every paragraph so comments track moves and become 'Unresolved' if deleted instead of reattaching to unrelated text."*

### `1:05 – 1:50` | Real-Time Collaboration & Offline Conflict (Task 03)
- **Show:** Place **Tab 2 (Arjun)** and **Tab 3 (Nisha)** side by side on **Sahyadri acquisition → Open Editor**.
  - Point out **`Online: Arjun Rao, Nisha Verma`**, **`Live`**, and **`Sync: XX ms`**.
  - Click **Simulate Offline** in *both* tabs.
  - Arjun changes `INR 3,000,000` → `INR 4,000,000`; Nisha changes it → `INR 5,000,000`.
  - Click **Reconnect** in Arjun's tab (saves v2). Click **Reconnect** in Nisha's tab → **Resolve Edit Conflict** banner appears showing **both** texts!
  - Pick **Use Custom Text** (`INR 4,500,000`) with a reason → both tabs update live!
- **Say:** *"Task 03 uses WebSockets scoped to `(document_id, branch_id)` with optimistic block-level versioning and idempotent `operation_id` keys. When Arjun and Nisha edit the same block offline and reconnect, neither edit is silently lost—the backend raises a 409 conflict with both versions persisted until resolved explicitly. Retries reuse the same `operation_id` so a lost 'Saved' reply never creates a duplicate revision."*

### `1:50 – 2:40` | Branches, 3-Way Merge, Approval & Invalidation (Task 04)
- **Show:** In **Arjun's** editor, click **`+ Branch`** (`arjun-draft`), make a small edit, save. Switch to **Reviews & Merge** (with a pre-prepared or newly created review against `main` or `nisha-draft`).
  - Show **LCA (`Shared starting copy`)**, **clause-by-clause merge table**, **Approval History**.
  - As **Maya**, click **Approve Exact Snapshot** (note the `combined_sha256` hash).
  - Click **Commit Atomic Merge** → state becomes **`Merged`**, **Export Approved DOCX** appears.
- **Say:** *"In Task 04, revisions form an immutable parent DAG. We discover the shared starting version dynamically with Lowest Common Ancestor BFS across both parents so repeated merges never re-apply old edits. Only partners can approve, and approval binds to the exact source revision, target revision, and combined text hash. If either branch or the combined wording changes after approval, the old approval is automatically marked superseded and blocked with 409. The final merge writes the 2-parent revision, preserved comments, merge record, and audit entry inside a single `BEGIN IMMEDIATE` transaction."*

### `2:40 – 3:20` | Guarded AI Rewrite & Demo Mode (Task 05)
- **Show:** On **Arjun's** editor → select a sentence → click **`+ AI Rewrite`** → **AI Rewrite** tab.
  - Show **Demo Mode** badge (uses `sample_data/ai_cases.json`, no API key needed).
  - Switch Service to **`external_llm`** → click **Queue AI Rewrite** → show `403` egress block!
  - Switch back to **`demo_local`**, scenario **`NORMAL`** → **Queue AI Rewrite → Run → Deliver Reply → Accept → Undo**.
  - *(Optional highlight)* Mention `DELAYED_RESULT` / `RETRY_OLD_REPLY` / `ACCESS_REMOVED` guards!
- **Say:** *"In Task 05, external LLMs are blocked by default per case. Our demo mode uses `ai_cases.json` with a full six-state lifecycle. Every request pins the input version, selected text, attempt ID, and private case-context snapshot—so late, cancelled, duplicate, or old retry replies cannot overwrite newer edits."*

### `3:20 – 3:45` | Closing, Tests & Honest Limits
- **Show:** Briefly flash terminal output showing **`28 / 28` backend tests passed** and **`tsc --noEmit` + `next build` passed**.
- **Say:** *"All 28 automated tests pass, covering cross-firm isolation, Hindi DOCX round-trip, live WS sync, mid-merge crash rollback, and all eight `ai_cases.json` scenarios. One important limitation is that revoking access blocks future reads and live sockets, though it cannot erase files already downloaded. In addition, the prototype runs in-process on a single SQLite WAL instance rather than a multi-node distributed setup. Thanks for watching!"*
