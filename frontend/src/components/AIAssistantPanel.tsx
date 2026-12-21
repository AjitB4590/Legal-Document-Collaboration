"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";

interface ContextOption {
  id: string;
  title: string;
  content: string;
  version: number;
  source_label: string | null;
}

interface AIAttemptItem {
  id: string;
  attempt_number: number;
  status: string;
  demo_scenario: string | null;
  proposed_text: string | null;
  error_message: string | null;
  rejected_reason: string | null;
  is_duplicate: boolean;
}

interface AIRequestItem {
  id: string;
  input_version_number: number | null;
  requested_by_name: string;
  service_key: string;
  instruction: string;
  selected_text: string;
  context_snapshot: Array<{ id: string; version: number; title: string }>;
  status: string;
  progress_pct: number;
  active_attempt_id: string | null;
  active_attempt: AIAttemptItem | null;
  attempts: AIAttemptItem[];
  is_stale: boolean;
  stale_reasons: string[];
  accepted_revision_id: string | null;
  undo_revision_id: string | null;
  feedback_rating: string | null;
  feedback_note: string | null;
}

interface AIAssistantPanelProps {
  matterId: string;
  documentId: string;
  branchId: string;
  canEdit: boolean;
  capturedBlockId: string | null;
  capturedText: string;
  onRevisionChanged: () => Promise<void>;
}

function statusBadge(status: string): string {
  if (status === "completed") return "badge-ok";
  if (status === "failed" || status === "cancelled" || status === "rejected") return "badge-danger";
  if (status === "waiting_for_review") return "badge-info";
  return "badge-warn";
}

export default function AIAssistantPanel({
  matterId,
  documentId,
  branchId,
  canEdit,
  capturedBlockId,
  capturedText,
  onRevisionChanged,
}: AIAssistantPanelProps) {
  const [contexts, setContexts] = useState<ContextOption[]>([]);
  const [requests, setRequests] = useState<AIRequestItem[]>([]);
  const [selectedContextIds, setSelectedContextIds] = useState<string[]>([]);
  const [selectedText, setSelectedText] = useState(capturedText);
  const [selectedBlockId, setSelectedBlockId] = useState<string | null>(capturedBlockId);
  const [instruction, setInstruction] = useState(
    "Make this clause clearer without changing the liability amount."
  );
  const [serviceKey, setServiceKey] = useState("demo_local");
  const [demoScenario, setDemoScenario] = useState("NORMAL");
  const [notice, setNotice] = useState<{ kind: "ok" | "error" | "warn"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (capturedText) {
      setSelectedText(capturedText);
      setSelectedBlockId(capturedBlockId);
    }
  }, [capturedBlockId, capturedText]);

  const loadData = useCallback(async () => {
    try {
      const [ctxRes, reqRes] = await Promise.all([
        apiFetch<{ contexts: ContextOption[] }>(`/api/matters/${matterId}/contexts`),
        apiFetch<{ ai_requests: AIRequestItem[] }>(
          `/api/documents/${documentId}/ai-requests?branch_id=${encodeURIComponent(branchId)}`
        ),
      ]);
      setContexts(ctxRes.contexts);
      setRequests(reqRes.ai_requests);
    } catch {
      // ignore if revoked; parent handles lockout
    }
  }, [branchId, documentId, matterId]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  async function handleStart(e: FormEvent) {
    e.preventDefault();
    if (!selectedText.trim()) return;
    setBusy(true);
    setNotice(null);
    try {
      await apiFetch(`/api/documents/${documentId}/ai-requests`, {
        method: "POST",
        body: JSON.stringify({
          branch_id: branchId,
          service_key: serviceKey,
          instruction: instruction.trim(),
          selected_block_id: selectedBlockId,
          selected_text: selectedText.trim(),
          context_ids: selectedContextIds,
          demo_scenario: demoScenario,
        }),
      });
      setNotice({ kind: "ok", text: "AI rewrite request queued (demo mode)." });
      await loadData();
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not queue AI request.",
      });
    } finally {
      setBusy(false);
    }
  }

  async function callAction(
    path: string,
    body: Record<string, unknown> | undefined,
    successMsg: string,
    refreshEditor = false
  ) {
    setNotice(null);
    try {
      await apiFetch(path, {
        method: "POST",
        body: body ? JSON.stringify(body) : undefined,
      });
      setNotice({ kind: "ok", text: successMsg });
      await loadData();
      if (refreshEditor) {
        await onRevisionChanged();
      }
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Action failed.",
      });
      await loadData();
    }
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.75rem" }}>
      <div className="alert" style={{ marginBottom: 0, fontSize: "0.78rem" }}>
        <strong>Demo Mode Active:</strong> Uses prepared replies from{" "}
        <span className="mono">ai_cases.json</span> — no API key or model download needed.
        External LLM egress is blocked by default.
      </div>

      {notice ? (
        <div
          className={`alert ${
            notice.kind === "ok"
              ? "alert-ok"
              : notice.kind === "warn"
              ? "alert-warn"
              : "alert-error"
          }`}
          style={{ marginBottom: 0, fontSize: "0.8rem" }}
        >
          {notice.text}
        </div>
      ) : null}

      {canEdit ? (
        <form
          onSubmit={handleStart}
          style={{ paddingBottom: "0.75rem", borderBottom: "1px solid var(--border)" }}
        >
          <div className="field">
            <label htmlFor="ai-sel-text">Selected text (or click + AI Rewrite in toolbar)</label>
            <textarea
              id="ai-sel-text"
              className="input"
              rows={2}
              value={selectedText}
              onChange={(e) => setSelectedText(e.target.value)}
              placeholder="Select a clause sentence in the editor..."
              required
            />
          </div>
          <div className="field">
            <label htmlFor="ai-instr">Instruction</label>
            <input
              id="ai-instr"
              className="input"
              value={instruction}
              onChange={(e) => setInstruction(e.target.value)}
              required
            />
          </div>
          <div style={{ display: "flex", gap: "0.45rem", marginBottom: "0.65rem" }}>
            <div style={{ flex: 1 }}>
              <label style={{ fontSize: "0.74rem", fontWeight: 600, color: "var(--muted)" }}>
                Service
              </label>
              <select
                className="select"
                value={serviceKey}
                onChange={(e) => setServiceKey(e.target.value)}
              >
                <option value="demo_local">demo_local (allowed)</option>
                <option value="external_llm">external_llm (egress test)</option>
              </select>
            </div>
            <div style={{ flex: 1 }}>
              <label style={{ fontSize: "0.74rem", fontWeight: 600, color: "var(--muted)" }}>
                Scenario
              </label>
              <select
                className="select"
                value={demoScenario}
                onChange={(e) => setDemoScenario(e.target.value)}
              >
                <option value="NORMAL">NORMAL</option>
                <option value="DELAYED_RESULT">DELAYED_RESULT</option>
                <option value="FAILED">FAILED</option>
              </select>
            </div>
          </div>

          {contexts.length > 0 ? (
            <div className="field">
              <label>Include private case context (snapshot pinned)</label>
              <div style={{ display: "flex", flexDirection: "column", gap: "0.25rem" }}>
                {contexts.map((c) => (
                  <label
                    key={c.id}
                    style={{ display: "flex", gap: "0.4rem", alignItems: "center", fontSize: "0.76rem", fontWeight: 400 }}
                  >
                    <input
                      type="checkbox"
                      checked={selectedContextIds.includes(c.id)}
                      onChange={(e) =>
                        setSelectedContextIds((prev) =>
                          e.target.checked ? [...prev, c.id] : prev.filter((x) => x !== c.id)
                        )
                      }
                    />
                    <span>
                      {c.title} <span className="muted">(v{c.version})</span>
                    </span>
                  </label>
                ))}
              </div>
            </div>
          ) : null}

          <button type="submit" className="btn btn-primary btn-sm" disabled={busy || !selectedText.trim()}>
            Queue AI Rewrite
          </button>
        </form>
      ) : null}

      <div style={{ display: "flex", flexDirection: "column", gap: "0.65rem" }}>
        {requests.length === 0 ? (
          <p className="muted" style={{ fontSize: "0.82rem", margin: 0 }}>
            No AI rewrite requests on this branch yet.
          </p>
        ) : (
          requests.map((r) => {
            const att = r.active_attempt;
            return (
              <div key={r.id} className="comment-card">
                <div style={{ display: "flex", justifyContent: "space-between", gap: "0.35rem", flexWrap: "wrap" }}>
                  <strong style={{ fontSize: "0.8rem" }}>
                    Req {r.id.slice(0, 6)}… · Attempt #{att?.attempt_number ?? 1}
                  </strong>
                  <span className={`badge ${statusBadge(r.status)}`}>{r.status}</span>
                </div>

                <div style={{ margin: "0.35rem 0", height: 5, background: "#e2e8f0", borderRadius: 99 }}>
                  <div
                    style={{
                      width: `${r.progress_pct}%`,
                      height: "100%",
                      borderRadius: 99,
                      background: r.status === "failed" || r.status === "cancelled" ? "#dc2626" : "#1d4ed8",
                    }}
                  />
                </div>

                <div className="muted" style={{ fontSize: "0.73rem" }}>
                  Input v{r.input_version_number ?? "?"} · {r.service_key}
                  {r.context_snapshot.length > 0
                    ? ` · ${r.context_snapshot.map((c) => `${c.title} v${c.version}`).join(", ")}`
                    : ""}
                </div>

                {r.is_stale ? (
                  <div className="alert alert-error" style={{ margin: "0.4rem 0", padding: "0.4rem 0.55rem", fontSize: "0.75rem" }}>
                    <strong>Stale — cannot auto-apply:</strong> {r.stale_reasons.join(" ")}
                  </div>
                ) : null}

                <div className="comment-quote" style={{ fontSize: "0.76rem" }}>
                  <strong>Original:</strong> {r.selected_text}
                </div>

                {att?.proposed_text ? (
                  <div
                    className="comment-quote"
                    style={{ fontSize: "0.76rem", borderLeftColor: "#16a34a", color: "#14532d" }}
                  >
                    <strong>Proposed:</strong> {att.proposed_text}
                  </div>
                ) : null}

                {att?.error_message ? (
                  <div className="muted" style={{ fontSize: "0.75rem", color: "var(--danger)" }}>
                    Error: {att.error_message}
                  </div>
                ) : null}

                {att?.rejected_reason ? (
                  <div className="muted" style={{ fontSize: "0.74rem", color: "var(--danger)" }}>
                    Note: {att.rejected_reason}
                  </div>
                ) : null}

                {canEdit ? (
                  <div style={{ display: "flex", gap: "0.3rem", flexWrap: "wrap", marginTop: "0.45rem" }}>
                    {r.status === "queued" && att ? (
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() =>
                          void callAction(`/api/ai-requests/${r.id}/advance`, undefined, "Moved to running.")
                        }
                      >
                        Run
                      </button>
                    ) : null}

                    {(r.status === "queued" || r.status === "running") && att ? (
                      <>
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          onClick={() =>
                            void callAction(
                              `/api/ai-requests/${r.id}/deliver`,
                              { attempt_id: att.id, demo_scenario: att.demo_scenario ?? "NORMAL" },
                              "Demo reply delivered."
                            )
                          }
                        >
                          Deliver Reply
                        </button>
                        <button
                          type="button"
                          className="btn btn-danger btn-sm"
                          onClick={() =>
                            void callAction(`/api/ai-requests/${r.id}/cancel`, undefined, "Request cancelled.")
                          }
                        >
                          Cancel
                        </button>
                      </>
                    ) : null}

                    {r.status === "waiting_for_review" && att ? (
                      <>
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          disabled={r.is_stale || att.status !== "waiting_for_review"}
                          onClick={() =>
                            void callAction(
                              `/api/ai-requests/${r.id}/accept`,
                              { attempt_id: att.id, idempotency_key: `ui-accept-${r.id}-${att.id}` },
                              "AI suggestion accepted as a new revision!",
                              true
                            )
                          }
                        >
                          Accept
                        </button>
                        <button
                          type="button"
                          className="btn btn-danger btn-sm"
                          onClick={() =>
                            void callAction(
                              `/api/ai-requests/${r.id}/reject`,
                              { reason: "Rejected during review" },
                              "Proposal rejected."
                            )
                          }
                        >
                          Reject
                        </button>
                      </>
                    ) : null}

                    {r.status === "completed" && !r.undo_revision_id ? (
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() =>
                          void callAction(
                            `/api/ai-requests/${r.id}/undo`,
                            undefined,
                            "AI edit undone via new restore revision.",
                            true
                          )
                        }
                      >
                        Undo
                      </button>
                    ) : null}

                    {(r.status === "failed" || r.status === "cancelled" || r.is_stale) ? (
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() =>
                          void callAction(
                            `/api/ai-requests/${r.id}/retry`,
                            undefined,
                            "Created new retry attempt."
                          )
                        }
                      >
                        Retry (New Attempt)
                      </button>
                    ) : null}
                  </div>
                ) : null}

                {r.status !== "queued" && r.status !== "running" ? (
                  <div style={{ display: "flex", gap: "0.3rem", alignItems: "center", marginTop: "0.4rem" }}>
                    <span className="muted" style={{ fontSize: "0.72rem" }}>Feedback:</span>
                    <button
                      type="button"
                      className={`btn btn-sm ${r.feedback_rating === "up" ? "btn-primary" : ""}`}
                      style={{ padding: "0.12rem 0.45rem", fontSize: "0.7rem" }}
                      onClick={() =>
                        void callAction(`/api/ai-requests/${r.id}/feedback`, { rating: "up" }, "Feedback saved.")
                      }
                    >
                      Helpful
                    </button>
                    <button
                      type="button"
                      className={`btn btn-sm ${r.feedback_rating === "down" ? "btn-danger" : ""}`}
                      style={{ padding: "0.12rem 0.45rem", fontSize: "0.7rem" }}
                      onClick={() =>
                        void callAction(`/api/ai-requests/${r.id}/feedback`, { rating: "down" }, "Feedback saved.")
                      }
                    >
                      Not helpful
                    </button>
                  </div>
                ) : null}
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}
