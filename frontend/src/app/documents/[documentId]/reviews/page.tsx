"use client";

import { FormEvent, Suspense, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import {
  ApiError,
  apiFetch,
  apiFetchBlob,
  clearStoredSession,
  getStoredToken,
} from "@/lib/api";
import { BrandLogo } from "@/components/BrandLogo";

interface BranchItem {
  id: string;
  name: string;
  is_default: boolean;
  status: string;
  head_revision_id: string | null;
  head_version_number: number;
  head_sha256: string | null;
  revision_count: number;
}

interface AttachedComment {
  id: string;
  author_name: string;
  anchor_quote: string;
  body: string;
  status: string;
}

interface ClauseEntry {
  block_id: string;
  outcome: string;
  base_text: string;
  source_text: string;
  target_text: string;
  chosen_text: string | null;
  resolved?: boolean;
  choice?: string | null;
  reason?: string;
  open_comments: AttachedComment[];
}

interface ApprovalEntry {
  id: string;
  decision: string;
  approver_name: string;
  source_revision_id: string;
  target_revision_id: string;
  combined_sha256: string;
  note: string | null;
  superseded_reason: string | null;
  created_at: string;
}

interface ReviewRequestItem {
  id: string;
  document_id: string;
  matter_id: string;
  title: string;
  description: string;
  state: string;
  requested_by_name: string;
  source_branch: { id: string; name: string; head_revision_id: string | null };
  target_branch: { id: string; name: string; head_revision_id: string | null };
  base_revision: { id: string; version_number: number; content_sha256: string } | null;
  is_snapshot_stale: boolean;
  stale_reason: string | null;
  latest_preview: {
    id: string;
    combined_sha256: string;
    combined_plain_text: string;
    conflicts: ClauseEntry[];
    has_unresolved_conflicts: boolean;
    is_stale: boolean;
  } | null;
  active_approval: ApprovalEntry | null;
  approval_history: ApprovalEntry[];
  merge_commit: {
    id: string;
    base_revision_id: string;
    source_revision_id: string;
    target_revision_id: string;
    merged_revision_id: string;
    created_at: string;
  } | null;
  clauses?: ClauseEntry[];
}

function makeKey(prefix: string): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `${prefix}-${crypto.randomUUID()}`;
  }
  return `${prefix}-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`;
}

function stateBadgeClass(state: string): string {
  if (state === "Approved" || state === "Merged") return "badge-ok";
  if (state === "Changes Requested") return "badge-danger";
  if (state === "In Review") return "badge-info";
  return "badge-warn";
}

function ReviewsContent() {
  const params = useParams<{ documentId: string }>();
  const router = useRouter();
  const documentId = params?.documentId ?? "";

  const [branches, setBranches] = useState<BranchItem[]>([]);
  const [reviews, setReviews] = useState<ReviewRequestItem[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [clauses, setClauses] = useState<ClauseEntry[]>([]);
  const [permissions, setPermissions] = useState<Record<string, boolean>>({});
  const [docTitle, setDocTitle] = useState("");
  const [matterId, setMatterId] = useState("");
  const [matterCode, setMatterCode] = useState("");
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState<{ kind: "ok" | "error" | "warn"; text: string } | null>(null);

  // Create form
  const [srcBranchId, setSrcBranchId] = useState("");
  const [tgtBranchId, setTgtBranchId] = useState("");
  const [rrTitle, setRrTitle] = useState("");
  const [rrDesc, setRrDesc] = useState("");

  // Conflict resolution drafts keyed by block_id
  const [resDraft, setResDraft] = useState<
    Record<string, { choice: "keep_source" | "keep_target" | "custom"; custom_text: string; reason: string }>
  >({});
  const [approvalNote, setApprovalNote] = useState("");

  const loadAll = useCallback(async () => {
    if (!documentId) return;
    setLoading(true);
    try {
      const [ed, br, rrs] = await Promise.all([
        apiFetch<{
          document: { title: string; matter_id: string; matter_code: string };
          permissions: Record<string, boolean>;
        }>(`/api/documents/${documentId}/editor`),
        apiFetch<{ branches: BranchItem[] }>(`/api/documents/${documentId}/branches`),
        apiFetch<{ review_requests: ReviewRequestItem[] }>(
          `/api/documents/${documentId}/review-requests`
        ),
      ]);
      setDocTitle(ed.document.title);
      setMatterId(ed.document.matter_id);
      setMatterCode(ed.document.matter_code);
      setPermissions(ed.permissions);
      setBranches(br.branches);
      setReviews(rrs.review_requests);

      if (br.branches.length > 0 && !tgtBranchId) {
        const def = br.branches.find((b) => b.is_default) ?? br.branches[0];
        setTgtBranchId(def.id);
        const nonDef = br.branches.find((b) => b.id !== def.id);
        if (nonDef) setSrcBranchId(nonDef.id);
      }

      if (rrs.review_requests.length > 0 && !selectedId) {
        setSelectedId(rrs.review_requests[0].id);
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clearStoredSession();
        router.replace("/login");
        return;
      }
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not load reviews.",
      });
    } finally {
      setLoading(false);
    }
  }, [documentId, router, selectedId, tgtBranchId]);

  useEffect(() => {
    if (!getStoredToken()) {
      router.replace("/login");
      return;
    }
    void loadAll();
  }, [loadAll, router]);

  const selected = reviews.find((r) => r.id === selectedId) ?? null;

  async function handleCreateReview(e: FormEvent) {
    e.preventDefault();
    setNotice(null);
    try {
      const created = await apiFetch<ReviewRequestItem>(
        `/api/documents/${documentId}/review-requests`,
        {
          method: "POST",
          body: JSON.stringify({
            source_branch_id: srcBranchId,
            target_branch_id: tgtBranchId,
            title: rrTitle.trim(),
            description: rrDesc.trim(),
          }),
        }
      );
      setRrTitle("");
      setRrDesc("");
      setSelectedId(created.id);
      setNotice({ kind: "ok", text: "Review request created (Draft)." });
      await loadAll();
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not create review request.",
      });
    }
  }

  async function handleGeneratePreview(rr: ReviewRequestItem) {
    setNotice(null);
    const resolutions = Object.entries(resDraft)
      .filter(([, val]) => val.reason.trim().length > 0)
      .map(([block_id, val]) => ({
        block_id,
        choice: val.choice,
        custom_text: val.choice === "custom" ? val.custom_text : undefined,
        reason: val.reason.trim(),
      }));

    try {
      const updated = await apiFetch<ReviewRequestItem>(
        `/api/review-requests/${rr.id}/preview`,
        {
          method: "POST",
          body: JSON.stringify({ resolutions }),
        }
      );
      setClauses(updated.clauses ?? []);
      setReviews((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
      setNotice({
        kind: updated.latest_preview?.has_unresolved_conflicts ? "warn" : "ok",
        text: updated.latest_preview?.has_unresolved_conflicts
          ? "Preview generated with unresolved conflict(s). Provide resolution & reason for each."
          : `Fresh merge preview ready (hash ${updated.latest_preview?.combined_sha256.slice(0, 12)}).`,
      });
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not generate preview.",
      });
    }
  }

  async function handleSubmitReview(rr: ReviewRequestItem) {
    setNotice(null);
    try {
      const updated = await apiFetch<ReviewRequestItem>(
        `/api/review-requests/${rr.id}/submit`,
        { method: "POST" }
      );
      setReviews((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
      setNotice({ kind: "ok", text: "Submitted for partner review (In Review)." });
    } catch (err) {
      setNotice({ kind: "error", text: err instanceof Error ? err.message : "Submit failed." });
    }
  }

  async function handleRequestChanges(rr: ReviewRequestItem) {
    setNotice(null);
    try {
      const updated = await apiFetch<ReviewRequestItem>(
        `/api/review-requests/${rr.id}/request-changes`,
        {
          method: "POST",
          body: JSON.stringify({
            merge_preview_id: rr.latest_preview?.id,
            note: approvalNote.trim() || "Changes requested.",
          }),
        }
      );
      setApprovalNote("");
      setReviews((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
      setNotice({ kind: "warn", text: "Marked as Changes Requested." });
    } catch (err) {
      setNotice({ kind: "error", text: err instanceof Error ? err.message : "Action failed." });
    }
  }

  async function handleApprove(rr: ReviewRequestItem) {
    if (!rr.latest_preview) return;
    setNotice(null);
    try {
      const updated = await apiFetch<ReviewRequestItem>(
        `/api/review-requests/${rr.id}/approve`,
        {
          method: "POST",
          body: JSON.stringify({
            merge_preview_id: rr.latest_preview.id,
            expected_combined_sha256: rr.latest_preview.combined_sha256,
            note: approvalNote.trim() || "Approved exact preview snapshot.",
            idempotency_key: makeKey("approve"),
          }),
        }
      );
      setApprovalNote("");
      setReviews((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
      setNotice({
        kind: "ok",
        text: `Approved exact snapshot (${rr.latest_preview.combined_sha256.slice(0, 12)}).`,
      });
    } catch (err) {
      setNotice({ kind: "error", text: err instanceof Error ? err.message : "Approval failed." });
      await loadAll();
    }
  }

  async function handleMerge(rr: ReviewRequestItem) {
    if (!rr.active_approval || !rr.latest_preview) return;
    setNotice(null);
    try {
      const updated = await apiFetch<ReviewRequestItem>(
        `/api/review-requests/${rr.id}/merge`,
        {
          method: "POST",
          body: JSON.stringify({
            merge_preview_id: rr.latest_preview.id,
            expected_combined_sha256: rr.active_approval.combined_sha256,
            idempotency_key: makeKey("merge"),
          }),
        }
      );
      setReviews((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
      setNotice({ kind: "ok", text: "Atomic merge committed successfully!" });
      await loadAll();
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Merge blocked.",
      });
      await loadAll();
    }
  }

  async function handleExportMergedDocx(revisionId: string) {
    try {
      const { blob, filename } = await apiFetchBlob(
        `/api/documents/${documentId}/export/docx?revision_id=${encodeURIComponent(revisionId)}`
      );
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename || `${docTitle}_approved.docx`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setNotice({ kind: "error", text: err instanceof Error ? err.message : "Export failed." });
    }
  }

  if (loading) {
    return (
      <main className="container">
        <p className="muted">Loading reviews &amp; merge engine...</p>
      </main>
    );
  }

  return (
    <>
      <header className="topbar">
        <div className="topbar-inner" style={{ maxWidth: 1280 }}>
          <div style={{ display: "flex", alignItems: "center", gap: "0.75rem", flexWrap: "wrap" }}>
            <Link href="/" aria-label="VAIDH Workspace Home">
              <BrandLogo tone="light" compact />
            </Link>
            <span style={{ color: "rgba(148,163,184,0.4)" }}>|</span>
            <Link href={`/documents/${documentId}/editor`} className="btn btn-sm">
              ← Editor
            </Link>
            {matterId ? (
              <Link href={`/matters/${matterId}`} className="btn btn-sm">
                {matterCode}
              </Link>
            ) : null}
            <strong style={{ fontSize: "0.96rem" }}>Reviews &amp; 3-Way Merge: {docTitle}</strong>
          </div>
          <span className="badge badge-info">Git-Style DAG</span>
        </div>
      </header>

      <main className="container" style={{ maxWidth: 1280 }}>
        {notice ? (
          <div
            className={`alert ${
              notice.kind === "ok"
                ? "alert-ok"
                : notice.kind === "warn"
                ? "alert-warn"
                : "alert-error"
            }`}
          >
            {notice.text}
          </div>
        ) : null}

        {permissions.can_request_review && branches.length >= 2 ? (
          <section className="card" style={{ marginBottom: "1rem" }}>
            <h2>Create Review Request Between Branches</h2>
            <form
              onSubmit={handleCreateReview}
              style={{ display: "flex", gap: "0.6rem", flexWrap: "wrap", alignItems: "end" }}
            >
              <div className="field" style={{ width: 180, marginBottom: 0 }}>
                <label htmlFor="rr-src">Source branch</label>
                <select
                  id="rr-src"
                  className="select"
                  value={srcBranchId}
                  onChange={(e) => setSrcBranchId(e.target.value)}
                >
                  {branches.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.name} (v{b.head_version_number})
                    </option>
                  ))}
                </select>
              </div>
              <div className="field" style={{ width: 180, marginBottom: 0 }}>
                <label htmlFor="rr-tgt">Target branch</label>
                <select
                  id="rr-tgt"
                  className="select"
                  value={tgtBranchId}
                  onChange={(e) => setTgtBranchId(e.target.value)}
                >
                  {branches.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.name} (v{b.head_version_number})
                    </option>
                  ))}
                </select>
              </div>
              <div className="field" style={{ flex: 1, minWidth: 200, marginBottom: 0 }}>
                <label htmlFor="rr-title">Review Title</label>
                <input
                  id="rr-title"
                  className="input"
                  placeholder="e.g., Merge liability cap amendments"
                  value={rrTitle}
                  onChange={(e) => setRrTitle(e.target.value)}
                  required
                />
              </div>
              <button type="submit" className="btn btn-primary">
                Create Review
              </button>
            </form>
          </section>
        ) : (
          <div className="alert">
            Create at least two branches inside the editor (e.g., from <strong>main</strong>) to open a merge review request.
          </div>
        )}

        <div className="split-layout" style={{ gridTemplateColumns: "290px 1fr" }}>
          <aside className="card" style={{ alignSelf: "start" }}>
            <h3>Review Requests ({reviews.length})</h3>
            {reviews.length === 0 ? (
              <p className="muted">No review requests yet.</p>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
                {reviews.map((r) => (
                  <button
                    key={r.id}
                    type="button"
                    className={`folder-item ${selectedId === r.id ? "active" : ""}`}
                    style={{
                      flexDirection: "column",
                      alignItems: "flex-start",
                      border: "1px solid var(--border)",
                      padding: "0.55rem 0.65rem",
                    }}
                    onClick={() => {
                      setSelectedId(r.id);
                      setClauses([]);
                    }}
                  >
                    <div style={{ fontWeight: 600, fontSize: "0.84rem" }}>{r.title}</div>
                    <div style={{ display: "flex", gap: "0.35rem", marginTop: "0.25rem", flexWrap: "wrap" }}>
                      <span className={`badge ${stateBadgeClass(r.state)}`}>{r.state}</span>
                      <span className="muted mono" style={{ fontSize: "0.7rem" }}>
                        {r.source_branch.name} → {r.target_branch.name}
                      </span>
                    </div>
                  </button>
                ))}
              </div>
            )}
          </aside>

          <section style={{ display: "flex", flexDirection: "column", gap: "1rem", minWidth: 0 }}>
            {selected ? (
              <>
                <div className="card">
                  <div style={{ display: "flex", justifyContent: "space-between", gap: "0.5rem", flexWrap: "wrap" }}>
                    <div>
                      <h2 style={{ marginBottom: "0.2rem" }}>{selected.title}</h2>
                      <div className="muted mono" style={{ fontSize: "0.78rem" }}>
                        {selected.source_branch.name} → {selected.target_branch.name} · Requested by {selected.requested_by_name}
                      </div>
                    </div>
                    <span className={`badge ${stateBadgeClass(selected.state)}`}>
                      {selected.state}
                    </span>
                  </div>

                  {selected.base_revision ? (
                    <p className="muted mono" style={{ fontSize: "0.76rem", marginTop: "0.6rem" }}>
                      Shared starting copy (LCA): {selected.base_revision.id.slice(0, 8)}… (v
                      {selected.base_revision.version_number})
                    </p>
                  ) : null}

                  {selected.is_snapshot_stale ? (
                    <div className="alert alert-error" style={{ marginTop: "0.65rem" }}>
                      <strong>Stale preview / approval:</strong> {selected.stale_reason} Generate a
                      fresh preview and obtain partner approval again.
                    </div>
                  ) : null}

                  {selected.latest_preview ? (
                    <p className="muted mono" style={{ fontSize: "0.75rem", margin: "0.3rem 0 0.75rem" }}>
                      Preview hash: {selected.latest_preview.combined_sha256.slice(0, 16)}…{" "}
                      {selected.active_approval ? (
                        <span className="badge badge-ok" style={{ marginLeft: "0.4rem" }}>
                          Approved by {selected.active_approval.approver_name}
                        </span>
                      ) : null}
                    </p>
                  ) : null}

                  <div style={{ display: "flex", gap: "0.45rem", flexWrap: "wrap", alignItems: "center" }}>
                    {selected.state !== "Merged" && permissions.can_request_review ? (
                      <>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => void handleGeneratePreview(selected)}
                        >
                          {selected.latest_preview ? "Refresh Merge Preview" : "Generate Merge Preview"}
                        </button>
                        {selected.latest_preview && selected.state !== "In Review" && selected.state !== "Approved" ? (
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => void handleSubmitReview(selected)}
                          >
                            Submit for Review
                          </button>
                        ) : null}
                      </>
                    ) : null}

                    {selected.state !== "Merged" && permissions.can_approve && selected.latest_preview ? (
                      <>
                        <input
                          className="input"
                          style={{ maxWidth: 210, padding: "0.3rem 0.55rem", fontSize: "0.8rem" }}
                          placeholder="Partner note / reason"
                          value={approvalNote}
                          onChange={(e) => setApprovalNote(e.target.value)}
                        />
                        <button
                          type="button"
                          className="btn btn-danger btn-sm"
                          onClick={() => void handleRequestChanges(selected)}
                        >
                          Request Changes
                        </button>
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          disabled={selected.is_snapshot_stale || selected.latest_preview.has_unresolved_conflicts}
                          onClick={() => void handleApprove(selected)}
                        >
                          Approve Exact Snapshot
                        </button>
                      </>
                    ) : null}

                    {selected.state === "Approved" && selected.active_approval && permissions.can_merge ? (
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        disabled={selected.is_snapshot_stale}
                        onClick={() => void handleMerge(selected)}
                      >
                        Commit Atomic Merge
                      </button>
                    ) : null}

                    {selected.merge_commit ? (
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => void handleExportMergedDocx(selected.merge_commit!.merged_revision_id)}
                      >
                        Export Approved DOCX
                      </button>
                    ) : null}
                  </div>
                </div>

                {/* Conflicts / Clause-by-Clause Resolution */}
                {(selected.latest_preview?.conflicts?.length ?? 0) > 0 && selected.state !== "Merged" ? (
                  <div className="card" style={{ borderColor: "#f59e0b" }}>
                    <h3>Conflicts Requiring Resolution &amp; Reason</h3>
                    <div style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
                      {selected.latest_preview!.conflicts.map((c) => {
                        const draft = resDraft[c.block_id] ?? {
                          choice: "keep_source" as const,
                          custom_text: c.chosen_text ?? c.source_text,
                          reason: c.reason ?? "",
                        };
                        return (
                          <div key={c.block_id} className="comment-card" style={{ background: "#fffbeb" }}>
                            <div style={{ display: "flex", justifyContent: "space-between", marginBottom: "0.4rem" }}>
                              <span className="muted mono" style={{ fontSize: "0.72rem" }}>
                                block_id: {c.block_id}
                              </span>
                              <span className={`badge ${c.resolved ? "badge-ok" : "badge-danger"}`}>
                                {c.resolved ? `Resolved (${c.choice})` : "Unresolved"}
                              </span>
                            </div>
                            <div className="grid" style={{ gridTemplateColumns: "1fr 1fr 1fr", gap: "0.5rem" }}>
                              <div className="card" style={{ padding: "0.5rem" }}>
                                <div className="badge badge-info">Base (LCA)</div>
                                <div style={{ fontSize: "0.82rem", marginTop: "0.25rem" }}>{c.base_text}</div>
                              </div>
                              <div className="card" style={{ padding: "0.5rem" }}>
                                <div className="badge badge-warn">Source ({selected.source_branch.name})</div>
                                <div style={{ fontSize: "0.82rem", marginTop: "0.25rem" }}>{c.source_text}</div>
                              </div>
                              <div className="card" style={{ padding: "0.5rem" }}>
                                <div className="badge badge-info">Target ({selected.target_branch.name})</div>
                                <div style={{ fontSize: "0.82rem", marginTop: "0.25rem" }}>{c.target_text}</div>
                              </div>
                            </div>
                            {c.open_comments?.length > 0 ? (
                              <div style={{ marginTop: "0.45rem" }}>
                                <div className="muted" style={{ fontSize: "0.75rem", fontWeight: 600 }}>
                                  Preserved Open Comments:
                                </div>
                                {c.open_comments.map((cm) => (
                                  <div key={cm.id} className="comment-quote">
                                    <strong>{cm.author_name}:</strong> {cm.body}
                                  </div>
                                ))}
                              </div>
                            ) : null}
                            <div style={{ display: "flex", gap: "0.45rem", marginTop: "0.5rem", flexWrap: "wrap" }}>
                              <select
                                className="select"
                                style={{ maxWidth: 160 }}
                                value={draft.choice}
                                onChange={(e) =>
                                  setResDraft((prev) => ({
                                    ...prev,
                                    [c.block_id]: {
                                      ...draft,
                                      choice: e.target.value as "keep_source" | "keep_target" | "custom",
                                    },
                                  }))
                                }
                              >
                                <option value="keep_source">Keep Source</option>
                                <option value="keep_target">Keep Target</option>
                                <option value="custom">Custom Text</option>
                              </select>
                              {draft.choice === "custom" ? (
                                <input
                                  className="input"
                                  style={{ flex: 1, minWidth: 180 }}
                                  placeholder="Combined wording..."
                                  value={draft.custom_text}
                                  onChange={(e) =>
                                    setResDraft((prev) => ({
                                      ...prev,
                                      [c.block_id]: { ...draft, custom_text: e.target.value },
                                    }))
                                  }
                                />
                              ) : null}
                              <input
                                className="input"
                                style={{ flex: 1, minWidth: 180 }}
                                placeholder="Required reason for decision..."
                                value={draft.reason}
                                onChange={(e) =>
                                  setResDraft((prev) => ({
                                    ...prev,
                                    [c.block_id]: { ...draft, reason: e.target.value },
                                  }))
                                }
                              />
                            </div>
                          </div>
                        );
                      })}
                      <div>
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          onClick={() => void handleGeneratePreview(selected)}
                        >
                          Apply Resolutions &amp; Refresh Preview
                        </button>
                      </div>
                    </div>
                  </div>
                ) : null}

                {clauses.length > 0 ? (
                  <div className="card">
                    <h3>Clause-by-Clause Merge Plan</h3>
                    <div className="table-wrap">
                      <table>
                        <thead>
                          <tr>
                            <th>Outcome</th>
                            <th>Combined Result</th>
                          </tr>
                        </thead>
                        <tbody>
                          {clauses.map((cl) => (
                            <tr key={cl.block_id}>
                              <td>
                                <span
                                  className={`badge ${
                                    cl.outcome.includes("unresolved")
                                      ? "badge-danger"
                                      : cl.outcome === "unchanged"
                                      ? "badge-info"
                                      : "badge-ok"
                                  }`}
                                >
                                  {cl.outcome}
                                </span>
                              </td>
                              <td style={{ fontSize: "0.84rem" }}>
                                {cl.chosen_text || cl.target_text || "[DELETED]"}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                ) : null}

                {selected.approval_history.length > 0 ? (
                  <div className="card">
                    <h3>Approval History (Immutable)</h3>
                    <div className="table-wrap">
                      <table>
                        <thead>
                          <tr>
                            <th>Decision</th>
                            <th>Partner</th>
                            <th>Combined Hash</th>
                            <th>Note / Reason</th>
                          </tr>
                        </thead>
                        <tbody>
                          {selected.approval_history.map((a) => (
                            <tr key={a.id}>
                              <td>
                                <span
                                  className={`badge ${
                                    a.decision === "approved"
                                      ? "badge-ok"
                                      : a.decision === "superseded"
                                      ? "badge-warn"
                                      : "badge-danger"
                                  }`}
                                >
                                  {a.decision}
                                </span>
                              </td>
                              <td>{a.approver_name}</td>
                              <td className="mono">{a.combined_sha256.slice(0, 12)}…</td>
                              <td className="muted">
                                {a.superseded_reason ? `${a.superseded_reason} ` : ""}
                                {a.note}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                ) : null}
              </>
            ) : (
              <div className="card">
                <p className="muted" style={{ margin: 0 }}>
                  Select or create a review request to inspect LCA, conflicts, approvals, and atomic merges.
                </p>
              </div>
            )}
          </section>
        </div>
      </main>
    </>
  );
}

export default function DocumentReviewsPage() {
  return (
    <Suspense fallback={<main className="container">Loading reviews...</main>}>
      <ReviewsContent />
    </Suspense>
  );
}
